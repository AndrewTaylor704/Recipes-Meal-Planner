"""Generates a randomized, calorie-targeted, price-optimized weekly meal plan that
can be bought in a single shop at one supermarket.

Usage:
    .venv/Scripts/python.exe -m mealplanner.planner --family-size 4 --meals 7 \\
        --calories-per-person-per-meal 650 --max-total-time 45 --vegetarian
"""

from __future__ import annotations

import argparse
import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, selectinload

from mealplanner.etl import DB_PATH
from mealplanner.models import IngredientProductMatch, MealHistory, Product, Recipe, RecipeIngredient, Supermarket
from mealplanner.units import Quantity, packs_required, parse_ingredient_quantity, parse_product_size

# Rendered as UI checkboxes / CLI flags generically (see streamlit_app.py and main()
# below) - each is a plain attribute on Recipe, whether a stored column (most of these)
# or a computed @property (low_salt, low_saturated_fat), read via getattr in
# _passes_filters.
DIETARY_FLAGS = (
    "vegetarian", "vegan", "healthy", "high_protein", "low_calorie", "low_fat",
    "freezable", "low_sugar", "gluten_free", "dairy_free", "egg_free", "keto", "low_carb",
    "high_fibre", "low_salt", "nut_free", "low_saturated_fat",
)

MIN_MATCH_CONFIDENCE = 65.0
MIN_INGREDIENT_COVERAGE = 0.5  # a supermarket plan needs to cover at least this fraction
                                # of the week's distinct ingredients to count as viable -
                                # otherwise "one shop, one supermarket" isn't actually true.
                                # Held back from something stricter by current ingredient-
                                # matching data quality; see unmatched_ingredients on the
                                # returned plan to see exactly what's missing.


@dataclass
class ShoppingLineItem:
    ingredient_name: str
    product_name: str
    packs: int
    unit_price: float
    line_cost: float
    leftover: float | None  # amount left over after the week's recipes use what they need;
                             # None means dimension mismatch, waste unknown
    is_deal: bool = False  # current price is >=10% below this product's historical average
    is_store_cupboard: bool = False  # a staple (oil, salt, spices) typically already on
                                      # hand, vs. bought fresh for this week's meals


@dataclass
class PlannedMeal:
    recipe: Recipe
    meal_type: str  # "dinner" or "lunch"


@dataclass
class WeeklyPlan:
    supermarket: str
    meals: list[PlannedMeal]
    shopping_list: list[ShoppingLineItem]
    unmatched_ingredients: list[str]
    total_cost: float
    total_calories: float  # combined dinner+lunch total
    target_calories: float  # combined dinner+lunch target
    ingredient_coverage: float
    total_protein_g: float = 0.0
    target_protein_g: float | None = None
    # Per-person-per-meal rates the plan was built against, kept alongside the totals so
    # replace_meal() can recompute target_calories/target_protein_g against the *current*
    # family_size/meal count instead of copying stale totals from generation time.
    calories_per_person_per_meal: float = 0.0  # dinner rate
    protein_per_person_per_meal: float | None = None
    # None means lunches weren't part of this plan - kept distinct from "0 lunches" so
    # replace_meal() knows whether swapping a lunch slot is even meaningful here.
    lunch_calories_per_person_per_meal: float | None = None


MIN_MEAL_CALORIES = 200
MAX_MEAL_CALORIES = 1500  # generous ceiling to catch outlier/bad data (e.g. a recipe
                          # whose "per serving" calories look like they're actually for
                          # the whole dish), without excluding genuinely hearty meals.

# BBC Good Food tags every recipe scraped here with "dinner" (that's the search filter
# used to find them), but "dinner" alone doesn't mean "main course" - desserts, cakes and
# condiments get tagged "dinner" too if they're commonly served as part of one. Excluding
# on these course tags is far more precise than the old calorie-floor-only heuristic.
NON_MEAL_COURSES = {
    "dessert", "cake", "baking", "biscuits", "drinks", "cocktails",
    "condiment", "snack", "breakfast", "afternoon-tea", "treat",
}


def _passes_filters(
    recipe: Recipe,
    max_total_time: int | None,
    required_flags: dict[str, bool],
    excluded_ingredients: list[str] | None = None,
    avoid_recent_days: int | None = None,
    included_cuisines: list[str] | None = None,
    excluded_cuisines: list[str] | None = None,
    excluded_dietary_flags: list[str] | None = None,
) -> bool:
    if recipe.is_disliked:
        return False
    if recipe.calories is None or recipe.serves is None or not recipe.serves:
        return False
    if not (MIN_MEAL_CALORIES <= recipe.calories <= MAX_MEAL_CALORIES):
        return False
    if recipe.courses:
        recipe_courses = set(recipe.courses.split("|"))
        if recipe_courses & NON_MEAL_COURSES:
            return False
    if max_total_time is not None:
        # `or` on the raw minute values would treat a genuine 0 (e.g. a no-cook recipe
        # with prep_time_mins=0) the same as "unknown" - use `is not None` throughout so
        # zero is a real, known total rather than a missing one.
        total = recipe.total_time_mins
        if total is None and (recipe.prep_time_mins is not None or recipe.cook_time_mins is not None):
            total = (recipe.prep_time_mins or 0) + (recipe.cook_time_mins or 0)
        if total is None or total > max_total_time:
            return False
    for flag, required in required_flags.items():
        if required and not getattr(recipe, flag, False):
            return False
    # The opposite direction of required_flags - "never a vegetarian meal" rather than
    # "only vegetarian meals" - checkboxes alone can't express this (checked = required,
    # unchecked = don't care), so this is a separate list.
    if excluded_dietary_flags and any(getattr(recipe, flag, False) for flag in excluded_dietary_flags):
        return False
    if excluded_ingredients:
        recipe_ingredient_names = " ".join(ri.ingredient.name for ri in recipe.ingredients)
        if any(term in recipe_ingredient_names for term in excluded_ingredients):
            return False
    # Favourites are exempt from the cooldown - the whole point of favouriting a recipe is
    # to repeat it, so multi-week memory shouldn't fight that.
    if avoid_recent_days and recipe.last_planned_at and not recipe.is_favorite:
        cutoff = datetime.now(timezone.utc) - timedelta(days=avoid_recent_days)
        planned_at = recipe.last_planned_at
        if planned_at.tzinfo is None:
            planned_at = planned_at.replace(tzinfo=timezone.utc)
        if planned_at >= cutoff:
            return False
    if included_cuisines and not any(_matches_cuisine(recipe, c) for c in included_cuisines):
        return False
    if excluded_cuisines and any(_matches_cuisine(recipe, c) for c in excluded_cuisines):
        return False
    return True


def _matches_cuisine(recipe: Recipe, keyword: str) -> bool:
    """Substring match rather than exact equality - our own cuisine_tags spider stores
    bare single-word values ("indian"), but some scraped sources give richer regional
    strings ("North Indian", "South Indian Recipes"); a coarse keyword like "indian"
    should catch all of those rather than only an exact "indian" match."""
    keyword = keyword.lower()
    if recipe.cuisine:
        return keyword in recipe.cuisine.lower()
    haystack = f"{recipe.title or ''} {recipe.keywords or ''}".lower()
    return keyword in haystack


def _is_lunch_candidate(recipe: Recipe) -> bool:
    """Restricts lunch slots to recipes actually tagged "lunch" by their source (about a
    quarter of the corpus) - unlike the general dinner pool, which accepts anything not
    excluded by NON_MEAL_COURSES, lunch selection needs a positive signal so dinner-only
    dishes (a Sunday roast, a slow-braised curry) don't get suggested for a lunch slot."""
    if not recipe.courses:
        return False
    return "lunch" in {c.strip().lower() for c in recipe.courses.split("|")}


def mark_plan_cooked(plan: WeeklyPlan, family_size: int) -> None:
    """Stamps last_planned_at on this week's meals so future generate_plan() calls (with
    avoid_recent_days set) won't repeat them until the cooldown passes, and appends a
    MealHistory row for each so the UI can show real cooking history rather than just
    the latest occurrence. Call this once you've actually committed to a plan - not on
    every regenerate/swap."""
    engine = create_engine(f"sqlite:///{DB_PATH}")
    now = datetime.now(timezone.utc)
    with Session(engine) as session:
        for planned_meal in plan.meals:
            db_recipe = session.get(Recipe, planned_meal.recipe.id)
            db_recipe.last_planned_at = now
            db_recipe.history.append(
                MealHistory(meal_type=planned_meal.meal_type, family_size=family_size, planned_at=now)
            )
        session.commit()


class _WeekBuilder:
    """Accumulates a week of meals slot by slot, keeping the running state (which
    recipes/ingredients are already in the basket) shared across calls so that cuisine-
    reserved slots and the general fill both contribute to the same variety/waste scoring."""

    def __init__(
        self,
        target_calories_per_meal: float,
        rng: random.Random,
        matchable_ingredient_ids: set[int],
        allow_repeats: bool = False,
        top_k: int = 12,
        target_protein_g_per_meal: float | None = None,
    ):
        self.target_calories_per_meal = target_calories_per_meal
        self.rng = rng
        self.matchable_ingredient_ids = matchable_ingredient_ids
        self.allow_repeats = allow_repeats
        self.top_k = top_k
        self.target_protein_g_per_meal = target_protein_g_per_meal
        self.chosen: list[Recipe] = []
        self.used_ids: set[int] = set()
        self.ingredient_pool: set[str] = set()
        # A recipe's ingredient name/id sets never change between scoring calls, but
        # fill() calls _score() once per remaining candidate on every slot - without this
        # cache the same sets get rebuilt from scratch up to num_meals times per recipe.
        self._ingredient_sets_cache: dict[int, tuple[set[str], set[int]]] = {}

    def _ingredient_sets(self, recipe: Recipe) -> tuple[set[str], set[int]]:
        cached = self._ingredient_sets_cache.get(recipe.id)
        if cached is None:
            cached = (
                {ri.ingredient.name for ri in recipe.ingredients},
                {ri.ingredient_id for ri in recipe.ingredients},
            )
            self._ingredient_sets_cache[recipe.id] = cached
        return cached

    def _score(self, recipe: Recipe) -> float:
        calorie_fit = -abs(recipe.calories - self.target_calories_per_meal) / self.target_calories_per_meal
        recipe_ingredient_names, recipe_ingredient_ids = self._ingredient_sets(recipe)
        overlap = len(recipe_ingredient_names & self.ingredient_pool) / max(1, len(recipe_ingredient_names))
        favorite_bonus = 0.3 if recipe.is_favorite else 0.0
        # Centred on 3 stars (neutral/unrated territory) so a 5-star recipe gets the same
        # +0.3 nudge as a favourite, a 1-star recipe gets an equal -0.3 penalty, and an
        # unrated recipe (None) is treated as neutral rather than penalised for the
        # absence of a rating.
        rating_bias = (recipe.user_rating - 3) * 0.15 if recipe.user_rating else 0.0
        protein_fit = 0.0
        if self.target_protein_g_per_meal and recipe.protein_g:
            protein_fit = -abs(recipe.protein_g - self.target_protein_g_per_meal) / self.target_protein_g_per_meal
        buyable = len(recipe_ingredient_ids & self.matchable_ingredient_ids) / max(1, len(recipe_ingredient_ids))
        return calorie_fit + 0.4 * overlap + favorite_bonus + rating_bias + 1.2 * buyable + 0.5 * protein_fit

    def fill(self, candidates: list[Recipe], num_meals: int) -> None:
        """Greedily picks num_meals recipes from candidates, at each step picking
        randomly (weighted toward better scores) among the top-K remaining ones. This
        keeps the week varied and calorie-appropriate while nudging toward recipes that
        share ingredients already in the basket (less waste), favourites, and recipes
        whose ingredients are actually buyable at the target supermarket - otherwise the
        "one shop" plan ends up full of gaps regardless of how good the meals look on paper."""
        for _ in range(num_meals):
            available = [r for r in candidates if self.allow_repeats or r.id not in self.used_ids]
            if not available:
                break

            scored = [(self._score(r), r) for r in available]
            scored.sort(key=lambda x: x[0], reverse=True)
            top = scored[: self.top_k]
            weights = list(range(len(top), 0, -1))  # rank-based weights, avoids needing
                                                     # all scores positive for softmax
            pick = self.rng.choices(top, weights=weights, k=1)[0][1]

            self.chosen.append(pick)
            self.used_ids.add(pick.id)
            self.ingredient_pool.update(ri.ingredient.name for ri in pick.ingredients)


def _price_plan_at_supermarket(
    session: Session, meals: list[Recipe], family_size: int, supermarket: Supermarket
) -> tuple[list[ShoppingLineItem], list[str], float]:
    # Keyed by (ingredient_id, dimension) rather than just ingredient_id - an ingredient
    # used with incompatible units across different recipes this week (e.g. "3 cloves
    # garlic" vs "50g garlic") can't be summed into one amount, but both still need
    # buying. Keying on the pair keeps both as separate lines instead of one silently
    # overwriting/dropping the other, which is what a plain per-ingredient dict did.
    needed: dict[tuple[int, str], float] = {}
    name_by_ingredient: dict[int, str] = {}
    store_cupboard_by_ingredient: dict[int, bool] = {}

    for recipe in meals:
        scale = family_size / recipe.serves
        for ri in recipe.ingredients:
            qty = parse_ingredient_quantity(ri.quantity, ri.unit)
            key = (ri.ingredient_id, qty.dimension)
            needed[key] = needed.get(key, 0.0) + qty.amount * scale
            name_by_ingredient[ri.ingredient_id] = ri.ingredient.name
            store_cupboard_by_ingredient[ri.ingredient_id] = ri.ingredient.is_store_cupboard

    shopping_list = []
    unmatched = []

    # One batched query for every ingredient this week instead of one query per
    # ingredient - the latter was 30-60+ round trips per supermarket evaluated.
    ingredient_ids = {ingredient_id for ingredient_id, _ in needed}
    matches_by_ingredient: dict[int, list[IngredientProductMatch]] = {}
    if ingredient_ids:
        rows = (
            session.query(IngredientProductMatch)
            .join(Product)
            .filter(
                IngredientProductMatch.ingredient_id.in_(ingredient_ids),
                Product.supermarket_id == supermarket.id,
                IngredientProductMatch.confidence >= MIN_MATCH_CONFIDENCE,
            )
            .all()
        )
        for match in rows:
            matches_by_ingredient.setdefault(match.ingredient_id, []).append(match)

    for (ingredient_id, dimension), needed_amount in needed.items():
        needed_qty = Quantity(needed_amount, dimension)

        candidates = matches_by_ingredient.get(ingredient_id, [])
        if not candidates:
            unmatched.append(name_by_ingredient[ingredient_id])
            continue

        priced = [(m.product, m.product.latest_price) for m in candidates if m.product.latest_price is not None]
        if not priced:
            unmatched.append(name_by_ingredient[ingredient_id])
            continue
        product, price = min(priced, key=lambda p: p[1])

        pack_size = parse_product_size(product.size)
        packs, leftover = packs_required(needed_qty, pack_size)

        shopping_list.append(
            ShoppingLineItem(
                ingredient_name=name_by_ingredient[ingredient_id],
                product_name=product.name,
                packs=packs,
                unit_price=price,
                line_cost=round(packs * price, 2),
                leftover=leftover,
                is_deal=product.is_good_deal,
                is_store_cupboard=store_cupboard_by_ingredient[ingredient_id],
            )
        )

    unmatched = list(dict.fromkeys(unmatched))  # dedupe (an ingredient split across
                                                 # two dimensions could hit the unmatched
                                                 # branch twice), preserving order
    total_cost = round(sum(item.line_cost for item in shopping_list), 2)
    return shopping_list, unmatched, total_cost


def generate_plan(
    family_size: int = 4,
    num_meals: int = 7,
    calories_per_person_per_meal: float = 650.0,
    max_total_time: int | None = None,
    dietary_filters: dict[str, bool] | None = None,
    supermarkets: list[str] | None = None,
    allow_repeats: bool = False,
    seed: int | None = None,
    excluded_ingredients: list[str] | None = None,
    cuisine_requests: dict[str, int] | None = None,
    avoid_recent_days: int | None = 21,
    protein_per_person_per_meal: float | None = None,
    include_lunches: bool = False,
    num_lunches: int | None = None,
    lunch_calories_per_person_per_meal: float | None = None,
    included_cuisines: list[str] | None = None,
    excluded_cuisines: list[str] | None = None,
    excluded_dietary_flags: list[str] | None = None,
    dietary_requests: dict[str, int] | None = None,
) -> WeeklyPlan:
    """excluded_ingredients: substrings matched against ingredient names - e.g. ["lamb"]
    drops any recipe containing an ingredient with "lamb" in its name (allergies/dislikes).
    cuisine_requests: e.g. {"italian": 1, "curry": 1} reserves that many meal slots for
    recipes matching that keyword - uses Recipe.cuisine when set (from a proper
    cuisine-filtered crawl), otherwise falls back to a title/keyword text match.
    included_cuisines/excluded_cuisines: unlike cuisine_requests (a soft "reserve N
    slots" ask that silently falls back to other recipes if the pool is thin),
    these are hard filters applied to every candidate up front - "only Italian and
    Indian" or "never Korean", not "at least one Indian meal".
    excluded_dietary_flags: e.g. ["vegetarian"] hard-excludes any recipe with that flag
    set - the opposite direction of dietary_filters (which can only require a flag,
    not forbid one - a checkbox is either "required" or "don't care").
    dietary_requests: e.g. {"vegetarian": 1} reserves that many slots for recipes with
    that flag set - same soft "at least N, falls back if the pool is thin" behaviour as
    cuisine_requests, just keyed by dietary flag instead of cuisine.
    avoid_recent_days: recipes planned within this many days are excluded (favourites are
    exempt, since repeating those is the point of favouriting). Set to None to disable.
    protein_per_person_per_meal: optional target in grams; nudges meal selection toward
    matching it in addition to the calorie target.
    include_lunches: when set, also plans num_lunches (defaults to num_meals - one lunch
    per day, matching the dinner period) from recipes tagged "lunch", bought in the same
    shop. Both calorie targets are soft/approximate - see _WeekBuilder._score - never a
    hard cutoff, so "specific" here means "aimed for", not guaranteed exactly."""
    engine = create_engine(f"sqlite:///{DB_PATH}")
    dietary_filters = dietary_filters or {}
    excluded_ingredients = [e.lower() for e in (excluded_ingredients or [])]
    cuisine_requests = cuisine_requests or {}
    dietary_requests = dietary_requests or {}
    rng = random.Random(seed)
    if include_lunches:
        num_lunches = num_meals if num_lunches is None else num_lunches
        lunch_target_per_serving = (
            calories_per_person_per_meal if lunch_calories_per_person_per_meal is None
            else lunch_calories_per_person_per_meal
        )

    with Session(engine) as session:
        all_recipes = (
            session.query(Recipe)
            .options(
                selectinload(Recipe.ingredients).selectinload(RecipeIngredient.ingredient),
                selectinload(Recipe.history),
            )
            .all()
        )
        candidates = [
            r for r in all_recipes
            if _passes_filters(
                r, max_total_time, dietary_filters, excluded_ingredients, avoid_recent_days,
                included_cuisines, excluded_cuisines, excluded_dietary_flags,
            )
        ]
        if not candidates:
            raise ValueError("No recipes match the given filters.")

        lunch_candidates = [r for r in candidates if _is_lunch_candidate(r)] if include_lunches else []
        if include_lunches and not lunch_candidates:
            raise ValueError("No lunch-suitable recipes match the given filters.")
        # Partitioned so a lunch-tagged recipe can't also be picked for a dinner slot in
        # the same plan (and vice versa) - without this, the general dinner fill (which
        # doesn't require a "dinner" tag) could pick straight from the lunch pool by
        # chance, leaving fewer than requested for the dedicated lunch fill afterwards.
        dinner_candidates = (
            [r for r in candidates if r.id not in {lr.id for lr in lunch_candidates}]
            if include_lunches else candidates
        )

        # Recipe.calories is per serving, so the score target for a single meal is just
        # the per-person target - not multiplied by family_size (that would compare a
        # per-serving figure against a whole-family total and systematically favour
        # absurdly high-calorie recipes).
        target_calories_per_serving = calories_per_person_per_meal

        available_supermarkets = session.query(Supermarket).all()
        if supermarkets:
            available_supermarkets = [s for s in available_supermarkets if s.slug in supermarkets]
        if not available_supermarkets:
            raise ValueError("No matching supermarkets with scraped product data.")

        best_plan: WeeklyPlan | None = None
        for supermarket in available_supermarkets:
            matchable_ingredient_ids = {
                row[0]
                for row in session.query(IngredientProductMatch.ingredient_id)
                .join(Product)
                .filter(
                    Product.supermarket_id == supermarket.id,
                    IngredientProductMatch.confidence >= MIN_MATCH_CONFIDENCE,
                )
                .distinct()
            }
            builder = _WeekBuilder(
                target_calories_per_serving, rng, matchable_ingredient_ids, allow_repeats,
                target_protein_g_per_meal=protein_per_person_per_meal,
            )

            remaining_meals = num_meals
            for cuisine, count in cuisine_requests.items():
                cuisine_pool = [r for r in dinner_candidates if _matches_cuisine(r, cuisine)]
                take = min(count, remaining_meals)
                if cuisine_pool and take > 0:
                    builder.fill(cuisine_pool, take)
                    remaining_meals -= take
            for flag, count in dietary_requests.items():
                flag_pool = [r for r in dinner_candidates if getattr(r, flag, False)]
                take = min(count, remaining_meals)
                if flag_pool and take > 0:
                    builder.fill(flag_pool, take)
                    remaining_meals -= take

            builder.fill(dinner_candidates, remaining_meals)
            num_dinners_picked = len(builder.chosen)

            num_lunches_picked = 0
            if include_lunches:
                # Reuses the same builder (shared used_ids/ingredient_pool) rather than a
                # fresh one, so a recipe already picked for dinner this week isn't also
                # picked for lunch, and lunches sharing an ingredient with a dinner already
                # in the basket score higher (less waste) via the same overlap bonus.
                builder.target_calories_per_meal = lunch_target_per_serving
                builder.fill(lunch_candidates, num_lunches)
                num_lunches_picked = len(builder.chosen) - num_dinners_picked

            planned_meals = [
                PlannedMeal(r, "dinner") for r in builder.chosen[:num_dinners_picked]
            ] + [
                PlannedMeal(r, "lunch") for r in builder.chosen[num_dinners_picked:]
            ]
            meals_recipes = [pm.recipe for pm in planned_meals]

            shopping_list, unmatched, total_cost = _price_plan_at_supermarket(
                session, meals_recipes, family_size, supermarket
            )
            num_ingredients = len(shopping_list) + len(unmatched)
            coverage = len(shopping_list) / num_ingredients if num_ingredients else 0.0
            if coverage < MIN_INGREDIENT_COVERAGE:
                continue

            total_calories = sum(r.calories for r in meals_recipes) * family_size
            total_protein_g = sum(r.protein_g or 0 for r in meals_recipes) * family_size
            target_calories = target_calories_per_serving * family_size * num_dinners_picked
            if include_lunches:
                target_calories += lunch_target_per_serving * family_size * num_lunches_picked
            plan = WeeklyPlan(
                supermarket=supermarket.name,
                meals=planned_meals,
                shopping_list=shopping_list,
                unmatched_ingredients=unmatched,
                total_cost=total_cost,
                total_calories=total_calories,
                target_calories=target_calories,
                ingredient_coverage=coverage,
                total_protein_g=total_protein_g,
                target_protein_g=(
                    protein_per_person_per_meal * family_size * len(planned_meals)
                    if protein_per_person_per_meal else None
                ),
                calories_per_person_per_meal=calories_per_person_per_meal,
                protein_per_person_per_meal=protein_per_person_per_meal,
                lunch_calories_per_person_per_meal=lunch_target_per_serving if include_lunches else None,
            )
            if best_plan is None or plan.total_cost < best_plan.total_cost:
                best_plan = plan

        if best_plan is None:
            raise ValueError(
                f"No supermarket could cover at least {MIN_INGREDIENT_COVERAGE:.0%} of this "
                "plan's ingredients - try relaxing filters or scraping more product data."
            )
        return best_plan


def replace_meal(
    plan: WeeklyPlan,
    meal_index: int,
    family_size: int,
    dietary_filters: dict[str, bool] | None = None,
    excluded_ingredients: list[str] | None = None,
    seed: int | None = None,
    max_total_time: int | None = None,
    avoid_recent_days: int | None = 21,
    included_cuisines: list[str] | None = None,
    excluded_cuisines: list[str] | None = None,
    excluded_dietary_flags: list[str] | None = None,
) -> WeeklyPlan:
    """Swaps out one rejected meal for a different one and re-prices the plan, keeping
    everything else (supermarket, other meals) the same - for a "I don't want this one"
    action in the UI rather than regenerating the whole week from scratch. Honours the
    same cook-time limit, repeat cooldown, and protein target the original plan was
    generated with (via plan.calories_per_person_per_meal/protein_per_person_per_meal),
    the same way generate_plan() does - a swap shouldn't be able to reintroduce a
    constraint violation the original plan was built to avoid. Swapping a lunch slot
    stays within lunch-tagged recipes and targets plan.lunch_calories_per_person_per_meal;
    swapping a dinner slot behaves exactly as before."""
    engine = create_engine(f"sqlite:///{DB_PATH}")
    dietary_filters = dietary_filters or {}
    excluded_ingredients = [e.lower() for e in (excluded_ingredients or [])]
    rng = random.Random(seed)
    meal_type = plan.meals[meal_index].meal_type

    with Session(engine) as session:
        supermarket = session.query(Supermarket).filter_by(name=plan.supermarket).one()
        matchable_ingredient_ids = {
            row[0]
            for row in session.query(IngredientProductMatch.ingredient_id)
            .join(Product)
            .filter(
                Product.supermarket_id == supermarket.id,
                IngredientProductMatch.confidence >= MIN_MATCH_CONFIDENCE,
            )
            .distinct()
        }

        all_recipes = session.query(Recipe).options(
            selectinload(Recipe.ingredients).selectinload(RecipeIngredient.ingredient),
            selectinload(Recipe.history),
        ).all()
        current_ids = {pm.recipe.id for pm in plan.meals}
        candidates = [
            r for r in all_recipes
            if r.id not in current_ids
            and _passes_filters(
                r, max_total_time, dietary_filters, excluded_ingredients, avoid_recent_days,
                included_cuisines, excluded_cuisines, excluded_dietary_flags,
            )
        ]
        # Mirrors generate_plan()'s dinner/lunch pool partition - a lunch slot only swaps
        # in a lunch-tagged recipe, and (when this plan has lunches at all) a dinner slot
        # won't swap in a recipe that's exclusively meant for lunch.
        if meal_type == "lunch":
            candidates = [r for r in candidates if _is_lunch_candidate(r)]
        elif any(pm.meal_type == "lunch" for pm in plan.meals):
            candidates = [r for r in candidates if not _is_lunch_candidate(r)]
        if not candidates:
            raise ValueError("No alternative recipes available to swap in.")

        same_type_meals = [pm.recipe for pm in plan.meals if pm.meal_type == meal_type]
        if meal_type == "lunch":
            fallback_rate = plan.lunch_calories_per_person_per_meal
        else:
            fallback_rate = plan.calories_per_person_per_meal
        target_calories_per_meal = fallback_rate or (
            sum(r.calories for r in same_type_meals) / len(same_type_meals)
        )
        builder = _WeekBuilder(
            target_calories_per_meal, rng, matchable_ingredient_ids,
            target_protein_g_per_meal=plan.protein_per_person_per_meal,
        )
        builder.ingredient_pool = {
            ri.ingredient.name
            for i, pm in enumerate(plan.meals) if i != meal_index
            for ri in pm.recipe.ingredients
        }
        builder.fill(candidates, 1)

        new_meals = list(plan.meals)
        new_meals[meal_index] = PlannedMeal(builder.chosen[0], meal_type)
        new_recipes = [pm.recipe for pm in new_meals]

        shopping_list, unmatched, total_cost = _price_plan_at_supermarket(
            session, new_recipes, family_size, supermarket
        )
        num_ingredients = len(shopping_list) + len(unmatched)
        coverage = len(shopping_list) / num_ingredients if num_ingredients else 0.0
        total_calories = sum(r.calories for r in new_recipes) * family_size
        total_protein_g = sum(r.protein_g or 0 for r in new_recipes) * family_size
        num_dinners = sum(1 for pm in new_meals if pm.meal_type == "dinner")
        num_lunches = len(new_meals) - num_dinners

        # Recomputed from the plan's stated per-person rates against the *current*
        # family_size/meal counts, rather than copied from generation time - those can
        # differ if family_size changed on a later rerun before this swap.
        target_calories = (plan.calories_per_person_per_meal or 0) * family_size * num_dinners
        if plan.lunch_calories_per_person_per_meal:
            target_calories += plan.lunch_calories_per_person_per_meal * family_size * num_lunches

        return WeeklyPlan(
            supermarket=supermarket.name,
            meals=new_meals,
            shopping_list=shopping_list,
            unmatched_ingredients=unmatched,
            total_cost=total_cost,
            total_calories=total_calories,
            target_calories=target_calories,
            ingredient_coverage=coverage,
            total_protein_g=total_protein_g,
            target_protein_g=(
                plan.protein_per_person_per_meal * family_size * len(new_meals)
                if plan.protein_per_person_per_meal else None
            ),
            calories_per_person_per_meal=plan.calories_per_person_per_meal,
            protein_per_person_per_meal=plan.protein_per_person_per_meal,
            lunch_calories_per_person_per_meal=plan.lunch_calories_per_person_per_meal,
        )


def print_plan(plan: WeeklyPlan) -> None:
    print(f"\n=== Plan: {plan.supermarket} ===")
    print(f"Calories: {plan.total_calories:.0f} (target {plan.target_calories:.0f})")
    if plan.target_protein_g:
        print(f"Protein: {plan.total_protein_g:.0f}g (target {plan.target_protein_g:.0f}g)")
    print(f"Ingredient coverage: {plan.ingredient_coverage:.0%}")
    print(f"\nMeals ({len(plan.meals)}):")
    for i, planned_meal in enumerate(plan.meals, 1):
        recipe = planned_meal.recipe
        fav = " (favourite)" if recipe.is_favorite else ""
        cuisine = f" [{recipe.cuisine}]" if recipe.cuisine else ""
        print(f"  {i}. [{planned_meal.meal_type}] {recipe.title} - {recipe.calories:.0f} kcal/serving{cuisine}{fav}")

    print(f"\nShopping list ({len(plan.shopping_list)} items, £{plan.total_cost:.2f} total):")
    for item in sorted(plan.shopping_list, key=lambda i: -i.line_cost):
        deal = "  [DEAL]" if item.is_deal else ""
        print(f"  {item.packs}x {item.product_name} - £{item.line_cost:.2f}  (for: {item.ingredient_name}){deal}")

    if plan.unmatched_ingredients:
        print(f"\nCouldn't find a product match for {len(plan.unmatched_ingredients)} ingredients:")
        print(f"  {', '.join(plan.unmatched_ingredients)}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate a meal plan for any planning period.")
    parser.add_argument("--family-size", type=int, default=4)
    parser.add_argument(
        "--meals", type=int, default=7,
        help="Number of dinners to plan for - one per day, so e.g. 3 for a 3-day plan, 14 for 2 weeks",
    )
    parser.add_argument("--calories-per-person-per-meal", type=float, default=650.0)
    parser.add_argument("--max-total-time", type=int, default=None, help="Minutes")
    parser.add_argument("--supermarkets", type=str, default=None, help="Comma-separated slugs")
    parser.add_argument("--allow-repeats", action="store_true")
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--exclude", type=str, default=None, help="Comma-separated ingredient terms to avoid (allergies/dislikes)")
    parser.add_argument("--cuisine", action="append", default=[], help="cuisine:count, e.g. --cuisine italian:1 --cuisine curry:1")
    parser.add_argument("--include-cuisine", type=str, default=None, help="Comma-separated - only these cuisines (hard filter)")
    parser.add_argument("--exclude-cuisine", type=str, default=None, help="Comma-separated - never these cuisines (hard filter)")
    parser.add_argument("--exclude-dietary", type=str, default=None, help="Comma-separated dietary flags to hard-exclude, e.g. vegetarian,vegan")
    parser.add_argument("--dietary-request", action="append", default=[], help="flag:count, e.g. --dietary-request vegetarian:1")
    parser.add_argument("--avoid-recent-days", type=int, default=21, help="Don't repeat a recipe planned within this many days (0 to disable)")
    parser.add_argument("--protein-per-person-per-meal", type=float, default=None, help="Grams")
    parser.add_argument("--include-lunches", action="store_true", help="Also plan and buy lunches, one per day by default")
    parser.add_argument("--num-lunches", type=int, default=None, help="Defaults to --meals (one lunch per dinner-day)")
    parser.add_argument("--lunch-calories-per-person-per-meal", type=float, default=None, help="Defaults to --calories-per-person-per-meal")
    parser.add_argument("--mark-cooked", action="store_true", help="Record this plan's meals as planned (for multi-week memory)")
    for flag in DIETARY_FLAGS:
        parser.add_argument(f"--{flag.replace('_', '-')}", action="store_true")
    args = parser.parse_args()

    dietary_filters = {flag: getattr(args, flag) for flag in DIETARY_FLAGS}
    supermarkets = args.supermarkets.split(",") if args.supermarkets else None
    excluded_ingredients = args.exclude.split(",") if args.exclude else None
    cuisine_requests = {}
    for entry in args.cuisine:
        name, _, count = entry.partition(":")
        cuisine_requests[name.strip()] = int(count) if count else 1
    included_cuisines = args.include_cuisine.split(",") if args.include_cuisine else None
    excluded_cuisines = args.exclude_cuisine.split(",") if args.exclude_cuisine else None
    excluded_dietary_flags = args.exclude_dietary.split(",") if args.exclude_dietary else None
    dietary_requests = {}
    for entry in args.dietary_request:
        name, _, count = entry.partition(":")
        dietary_requests[name.strip()] = int(count) if count else 1

    plan = generate_plan(
        family_size=args.family_size,
        num_meals=args.meals,
        calories_per_person_per_meal=args.calories_per_person_per_meal,
        max_total_time=args.max_total_time,
        dietary_filters=dietary_filters,
        supermarkets=supermarkets,
        allow_repeats=args.allow_repeats,
        seed=args.seed,
        excluded_ingredients=excluded_ingredients,
        cuisine_requests=cuisine_requests,
        avoid_recent_days=args.avoid_recent_days or None,
        protein_per_person_per_meal=args.protein_per_person_per_meal,
        include_lunches=args.include_lunches,
        num_lunches=args.num_lunches,
        lunch_calories_per_person_per_meal=args.lunch_calories_per_person_per_meal,
        included_cuisines=included_cuisines,
        excluded_cuisines=excluded_cuisines,
        excluded_dietary_flags=excluded_dietary_flags,
        dietary_requests=dietary_requests,
    )
    print_plan(plan)

    if args.mark_cooked:
        mark_plan_cooked(plan, args.family_size)
        print("\nMarked these meals as planned.")


if __name__ == "__main__":
    main()
