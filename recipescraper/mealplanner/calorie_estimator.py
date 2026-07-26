"""Estimates missing nutrition values (calories, protein_g, fat_g, carbs_g, salt_g,
saturates_g) from ingredient-similar recipes that DO have them, for sources that never
publish structured nutrition data at all - confirmed by inspecting their JSON-LD
directly: archanaskitchen (99.9% missing), koreanbapsang and vickypham (100%),
hotthaikitchen (91.8%), and others just don't have a "nutrition" field, this isn't an
extraction bug. Without this, every recipe missing calories is invisible to the planner
(generate_plan._passes_filters hard-requires a calorie value), silently excluding
~10,000 scraped recipes from ever being suggested.

This is the FALLBACK method, used only for whatever usda_nutrition.estimate_nutrition_
from_usda couldn't confidently fill in - that module deconstructs a recipe into its
ingredients and sums real USDA per-100g values, which is far more accurate when it can
match confidently, but leaves plenty of recipes uncovered (an unrecognized ingredient
name, a quantity/unit that doesn't convert to grams, ...). This module never requires an
external food database at all, at the cost of being a cruder estimate.

Similarity is cosine similarity over each recipe's *mass-weighted* ingredient profile
(normalized grams per ingredient, not just which ingredients are present) - two recipes
that both use flour/sugar/butter but in very different proportions (a bread vs. a glaze)
score lower here than two recipes using the same ingredients in similar proportions,
which a plain Jaccard-over-ingredient-sets similarity (the original approach here) can't
distinguish at all since it ignores quantity entirely. Grams are approximated with
mealplanner.units.parse_ingredient_quantity - "ml" is treated as 1g (crude, but this is
only used to rank *similarity*, not to compute an exact mass, so the same approximation
used elsewhere in this codebase is good enough here) and a bare count ("2 onions", no
unit) is given a flat nominal weight, since this module doesn't have per-ingredient
portion data (that's usda_nutrition.py's job) - every count-based ingredient gets the
same placeholder weight, so recipes are still ranked consistently relative to each other
even without a real gram figure for those lines.

Blocked the same way build_ingredient_product_matches() blocks candidate products - a
naive all-pairs comparison across ~30,000+ recipes would be too slow. A field on a
recipe is only filled in if it has enough (MIN_NEIGHBOURS) reasonably similar (>=
MIN_SIMILARITY) neighbours that have THAT SPECIFIC field known - a recipe whose
ingredients are too unusual to find real matches, or a field too rarely recorded among
its similar neighbours, is left as None rather than guessing from a weak basis.
"""

from sqlalchemy.orm import Session, selectinload

from mealplanner.models import Recipe
from mealplanner.units import parse_ingredient_quantity

NUTRITION_FIELDS = ("calories", "protein_g", "fat_g", "carbs_g", "salt_g", "saturates_g")

MIN_SIMILARITY = 0.5
MIN_NEIGHBOURS = 3
TOP_K = 8

# Candidate generation blocks on a recipe's rarest ingredients only, not all of them - a
# staple like "salt" or "onion" appears in thousands of recipes, so blocking on it (as
# blocking on every ingredient used to) produces a candidate set nearly the size of the
# whole recipe table for almost every recipe, then scores every one of them just to keep
# a handful. Rare ingredients are also the more discriminative signal for "is this really
# a similar recipe" anyway - two recipes that both happen to use salt tells you nothing,
# two that both use "harissa paste" is a real signal.
BLOCKING_INGREDIENTS_PER_RECIPE = 6

# A generic "one item" weight for a bare count quantity (e.g. "2 onions", no unit) -
# deliberately not ingredient-specific (unlike usda_nutrition.COUNT_FALLBACK_GRAMS),
# since this module's similarity ranking only needs count-based lines to contribute
# *some* consistent mass, not an accurate one.
COUNT_ITEM_NOMINAL_GRAMS = 100.0


def _mass_vector(recipe: Recipe) -> dict[int, float]:
    """A recipe's ingredients as a proportions vector (grams per ingredient, normalized
    to sum to 1) - normalizing means a recipe scaled up for 8 servings and the same
    recipe for 2 servings still look identical for similarity purposes, since what
    matters is relative composition, not batch size."""
    grams_by_ingredient: dict[int, float] = {}
    for ri in recipe.ingredients:
        quantity = parse_ingredient_quantity(ri.quantity, ri.unit, ri.ingredient.name)
        if quantity.dimension == "count":
            grams = quantity.amount * COUNT_ITEM_NOMINAL_GRAMS
        else:
            # "g" is exact; "ml" is approximated 1:1 as grams (see module docstring).
            grams = quantity.amount
        grams_by_ingredient[ri.ingredient_id] = grams_by_ingredient.get(ri.ingredient_id, 0.0) + grams

    total_grams = sum(grams_by_ingredient.values())
    if total_grams <= 0:
        return {}
    return {ingredient_id: grams / total_grams for ingredient_id, grams in grams_by_ingredient.items()}


def _cosine_similarity(vector_a: dict[int, float], vector_b: dict[int, float]) -> float:
    shared_ids = vector_a.keys() & vector_b.keys()
    if not shared_ids:
        return 0.0
    dot_product = sum(vector_a[i] * vector_b[i] for i in shared_ids)
    norm_a = sum(v * v for v in vector_a.values()) ** 0.5
    norm_b = sum(v * v for v in vector_b.values()) ** 0.5
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot_product / (norm_a * norm_b)


def estimate_missing_nutrition(session: Session) -> dict[str, int]:
    """Fills in whichever of NUTRITION_FIELDS are missing on each recipe, using a
    similarity-weighted average of its most mass-profile-similar recipes that have that
    field known. Never overwrites a real, source-provided value. Returns the number of
    recipes filled in per field."""
    recipes = session.query(Recipe).options(selectinload(Recipe.ingredients)).all()

    mass_vectors: list[dict[int, float]] = []
    ingredient_index: dict[int, list[int]] = {}
    # A frozen snapshot of each field's original (pre-estimate) value, taken before any
    # mutation - estimates must only ever be grounded in genuine source data, never in
    # another recipe's estimate computed earlier in this same pass (which would let
    # errors compound silently across chained estimates).
    original_values: dict[str, list[float | None]] = {field: [] for field in NUTRITION_FIELDS}

    for idx, recipe in enumerate(recipes):
        vector = _mass_vector(recipe)
        mass_vectors.append(vector)
        for ingredient_id in vector:
            ingredient_index.setdefault(ingredient_id, []).append(idx)
        for field in NUTRITION_FIELDS:
            original_values[field].append(getattr(recipe, field))

    filled_counts = {field: 0 for field in NUTRITION_FIELDS}
    estimated_recipe_ids: set[int] = set()

    for idx, recipe in enumerate(recipes):
        vector = mass_vectors[idx]
        if not vector:
            continue
        missing_fields = [f for f in NUTRITION_FIELDS if original_values[f][idx] is None]
        if not missing_fields:
            continue

        # Only ingredients shared with at least one *other* recipe can ever produce a
        # candidate - an ingredient name unique to this one recipe (common given messy
        # scraped names with one-off artifacts) would otherwise look maximally "rare"
        # and crowd out a limited blocking slot for nothing.
        shareable = [i for i in vector if len(ingredient_index.get(i, [])) > 1]
        if not shareable:
            continue
        blocking_ingredients = sorted(shareable, key=lambda i: len(ingredient_index[i]))[
            :BLOCKING_INGREDIENTS_PER_RECIPE
        ]
        candidate_idx = set()
        for ingredient_id in blocking_ingredients:
            candidate_idx.update(ingredient_index.get(ingredient_id, []))
        candidate_idx.discard(idx)
        if not candidate_idx:
            continue

        scored = []
        for cidx in candidate_idx:
            similarity = _cosine_similarity(vector, mass_vectors[cidx])
            if similarity >= MIN_SIMILARITY:
                scored.append((similarity, cidx))
        if not scored:
            continue
        scored.sort(key=lambda x: x[0], reverse=True)

        for field in missing_fields:
            field_values = original_values[field]
            field_scored = [(score, cidx) for score, cidx in scored if field_values[cidx] is not None][:TOP_K]
            if len(field_scored) < MIN_NEIGHBOURS:
                continue
            weight_total = sum(score for score, _ in field_scored)
            estimate = sum(score * field_values[cidx] for score, cidx in field_scored) / weight_total
            setattr(recipe, field, round(estimate, 1))
            filled_counts[field] += 1
            estimated_recipe_ids.add(recipe.id)

    for recipe in recipes:
        if recipe.id in estimated_recipe_ids:
            recipe.nutrition_estimated = True

    session.commit()
    return filled_counts
