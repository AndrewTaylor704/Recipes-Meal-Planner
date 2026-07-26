"""End-to-end tests for generate_plan()/replace_meal()/mark_plan_cooked() against a
real (file-based) SQLite database - these functions each open their own DB connection
via mealplanner.planner.DB_PATH, so an in-memory sqlite:///:memory: fixture wouldn't be
visible to them; we monkeypatch DB_PATH to a temp file that both the test setup and the
functions under test connect to."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import mealplanner.planner as planner_module
from mealplanner.models import (
    Base,
    Ingredient,
    IngredientProductMatch,
    PriceObservation,
    Product,
    Recipe,
    RecipeIngredient,
    Supermarket,
)


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "test.db"
    monkeypatch.setattr(planner_module, "DB_PATH", path)
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    return path


def _seed(db_path, family_size=4):
    """Populates a minimal but complete week's worth of data: two supermarkets, three
    main-course recipes each with ingredients that fully match products at one
    supermarket (cheap) and only partly at the other (so the planner has a real choice
    to make, not just one option that happens to work)."""
    engine = create_engine(f"sqlite:///{db_path}")
    with Session(engine) as session:
        cheap_mart = Supermarket(slug="cheapmart", name="CheapMart")
        pricey_mart = Supermarket(slug="priceymart", name="PriceyMart")
        session.add_all([cheap_mart, pricey_mart])
        session.flush()

        ingredients = {
            name: Ingredient(name=name)
            for name in ["chicken breast", "onion", "rice", "broccoli", "salmon", "pasta"]
        }
        session.add_all(ingredients.values())
        session.flush()

        recipes_spec = [
            ("Chicken and rice", 650, ["chicken breast", "onion", "rice"]),
            ("Broccoli pasta bake", 600, ["pasta", "broccoli", "onion"]),
            ("Salmon and rice", 700, ["salmon", "rice", "broccoli"]),
        ]
        for title, calories, ingredient_names in recipes_spec:
            recipe = Recipe(
                title=title,
                url=f"https://example.com/{title.replace(' ', '-').lower()}",
                calories=calories,
                serves=4,
                courses="dinner|main-course",
            )
            session.add(recipe)
            session.flush()
            for name in ingredient_names:
                recipe.ingredients.append(
                    RecipeIngredient(ingredient=ingredients[name], raw_text=name, quantity=200, unit="g")
                )
        session.flush()

        # CheapMart has a matching product for every ingredient - a fully coverable plan.
        for name, ingredient in ingredients.items():
            product = Product(
                supermarket_id=cheap_mart.id, external_id=f"cheap-{name}",
                name=f"CheapMart {name.title()} 500g", url="https://example.com/p", size="500g",
            )
            session.add(product)
            session.flush()
            product.price_observations.append(PriceObservation(price=1.50))
            session.add(IngredientProductMatch(ingredient=ingredient, product=product, confidence=90))

        # PriceyMart only stocks two of the six ingredients - below the coverage bar.
        for name in ["chicken breast", "onion"]:
            product = Product(
                supermarket_id=pricey_mart.id, external_id=f"pricey-{name}",
                name=f"PriceyMart {name.title()} 500g", url="https://example.com/p", size="500g",
            )
            session.add(product)
            session.flush()
            product.price_observations.append(PriceObservation(price=5.00))
            session.add(IngredientProductMatch(ingredient=ingredients[name], product=product, confidence=90))

        session.commit()


class TestGenerateShortlist:
    def test_returns_shortlist_and_best_supermarket(self, db_path):
        _seed(db_path)
        slug, shortlist = planner_module.generate_shortlist(family_size=4, num_meals=1, seed=1, shortlist_size=10)
        assert slug == "cheapmart"  # the only fully-covered supermarket in _seed()
        assert len(shortlist) == 3  # only 3 recipes exist total, all pass filters
        assert all(isinstance(item, planner_module.ShortlistItem) for item in shortlist)

    def test_buyable_fraction_reflects_full_coverage_at_chosen_supermarket(self, db_path):
        _seed(db_path)
        _, shortlist = planner_module.generate_shortlist(family_size=4, num_meals=1, seed=1, shortlist_size=10)
        assert all(item.buyable_fraction == 1.0 for item in shortlist)

    def test_shortlist_sorted_by_buyable_fraction_descending(self, db_path):
        _seed(db_path)
        # PriceyMart only stocks 2 of the 6 ingredients - a real spread of buyable
        # fractions across the three recipes to verify sort order against.
        _, shortlist = planner_module.generate_shortlist(
            family_size=4, num_meals=1, seed=1, shortlist_size=10, supermarkets=["priceymart"],
        )
        fractions = [item.buyable_fraction for item in shortlist]
        assert fractions == sorted(fractions, reverse=True)

    def test_shortlist_size_caps_the_pool(self, db_path):
        _seed(db_path)
        _, shortlist = planner_module.generate_shortlist(family_size=4, num_meals=1, seed=1, shortlist_size=2)
        assert len(shortlist) == 2

    def test_default_shortlist_size_is_a_multiple_of_num_meals(self, db_path):
        # Regression test: a fixed 50-candidate shortlist regardless of num_meals gave a
        # 2-meal request the exact same enormous pile of options as a 21-meal one. With
        # 10 available recipes and num_meals=2, the default (no shortlist_size passed)
        # should cap at SHORTLIST_SIZE_MULTIPLIER x 2 = 8, not all 10.
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            supermarket = Supermarket(slug="cheapmart", name="CheapMart")
            session.add(supermarket)
            session.flush()
            ingredient = Ingredient(name="onion")
            session.add(ingredient)
            session.flush()
            product = Product(
                supermarket_id=supermarket.id, external_id="onion",
                name="CheapMart Onion 500g", url="https://example.com/p", size="500g",
            )
            session.add(product)
            session.flush()
            product.price_observations.append(PriceObservation(price=1.50))
            session.add(IngredientProductMatch(ingredient=ingredient, product=product, confidence=90))
            for i in range(10):
                recipe = Recipe(
                    title=f"Onion soup {i}", url=f"https://example.com/onion-soup-{i}",
                    calories=650, serves=4, courses="dinner|main-course",
                )
                session.add(recipe)
                session.flush()
                recipe.ingredients.append(RecipeIngredient(ingredient=ingredient, raw_text="onion", quantity=200, unit="g"))
            session.commit()

        assert planner_module.SHORTLIST_SIZE_MULTIPLIER == 4
        _, shortlist = planner_module.generate_shortlist(family_size=4, num_meals=2, seed=1)

        assert len(shortlist) == 8

    def test_cuisine_request_offers_a_multiple_of_options_not_just_count(self, db_path):
        # Regression test: a cuisine_requests={"italian": 1} used to reserve *exactly*
        # 1 slot for Italian - pre-picking the recipe on the user's behalf rather than
        # giving them anything to choose from. With 5 Italian recipes available, a
        # request for 1 should offer SHORTLIST_SIZE_MULTIPLIER x 1 = 4 options.
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            supermarket = Supermarket(slug="cheapmart", name="CheapMart")
            session.add(supermarket)
            session.flush()
            ingredient = Ingredient(name="onion")
            session.add(ingredient)
            session.flush()
            product = Product(
                supermarket_id=supermarket.id, external_id="onion",
                name="CheapMart Onion 500g", url="https://example.com/p", size="500g",
            )
            session.add(product)
            session.flush()
            product.price_observations.append(PriceObservation(price=1.50))
            session.add(IngredientProductMatch(ingredient=ingredient, product=product, confidence=90))
            for i in range(5):
                recipe = Recipe(
                    title=f"Italian dish {i}", url=f"https://example.com/italian-{i}",
                    calories=650, serves=4, courses="dinner|main-course", cuisine="italian",
                )
                session.add(recipe)
                session.flush()
                recipe.ingredients.append(RecipeIngredient(ingredient=ingredient, raw_text="onion", quantity=200, unit="g"))
            session.commit()

        _, shortlist = planner_module.generate_shortlist(
            family_size=4, num_meals=1, seed=1, cuisine_requests={"italian": 1},
        )

        assert len(shortlist) == 4
        assert all(item.recipe.cuisine == "italian" for item in shortlist)

    def test_no_matching_recipes_raises(self, db_path):
        _seed(db_path)
        with pytest.raises(ValueError, match="No recipes match"):
            planner_module.generate_shortlist(family_size=4, num_meals=1, seed=1, dietary_filters={"vegan": True})

    def test_no_matching_supermarkets_raises(self, db_path):
        _seed(db_path)
        with pytest.raises(ValueError, match="No matching supermarkets"):
            planner_module.generate_shortlist(family_size=4, num_meals=1, seed=1, supermarkets=["nonexistent"])

    def test_lunch_tagged_recipes_excluded_from_shortlist(self, db_path):
        _seed_with_lunches(db_path)
        _, shortlist = planner_module.generate_shortlist(family_size=4, num_meals=3, seed=1, shortlist_size=10)
        titles = {item.recipe.title for item in shortlist}
        assert titles == {"Chicken and rice", "Broccoli pasta bake", "Salmon and rice"}


class TestBuildPlanFromSelection:
    def test_builds_plan_from_selected_recipe_ids(self, db_path):
        _seed(db_path)
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            chosen = session.query(Recipe).filter(Recipe.title.in_(["Chicken and rice", "Broccoli pasta bake"])).all()
            ids = [r.id for r in chosen]

        plan = planner_module.build_plan_from_selection(ids, family_size=4, supermarket_slug="cheapmart")

        assert {pm.recipe.title for pm in plan.meals} == {"Chicken and rice", "Broccoli pasta bake"}
        assert all(pm.meal_type == "dinner" for pm in plan.meals)
        assert plan.ingredient_coverage == 1.0

    def test_recipe_history_is_accessible_after_session_closes(self, db_path):
        # Regression test: the Streamlit UI reads planned_meal.recipe.history (to show
        # "cooked 3x, last 2 Jan") after build_plan_from_selection has already returned
        # and its internal session has closed - if Recipe.history isn't eagerly loaded
        # inside that session, accessing it afterwards raises DetachedInstanceError
        # rather than lazily querying (there's no session left to query with).
        _seed(db_path)
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            recipe_id = session.query(Recipe).filter_by(title="Chicken and rice").first().id

        plan = planner_module.build_plan_from_selection([recipe_id], family_size=4, supermarket_slug="cheapmart")

        for planned_meal in plan.meals:
            assert planned_meal.recipe.history == []

    def test_unknown_recipe_id_raises(self, db_path):
        _seed(db_path)
        with pytest.raises(ValueError, match="Unknown recipe id"):
            planner_module.build_plan_from_selection([999999], family_size=4, supermarket_slug="cheapmart")

    def test_unknown_supermarket_raises(self, db_path):
        _seed(db_path)
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            recipe_id = session.query(Recipe).first().id
        with pytest.raises(ValueError, match="Unknown supermarket"):
            planner_module.build_plan_from_selection([recipe_id], family_size=4, supermarket_slug="nonexistent")

    def test_no_recipes_selected_raises(self, db_path):
        _seed(db_path)
        with pytest.raises(ValueError, match="No recipes selected"):
            planner_module.build_plan_from_selection([], family_size=4, supermarket_slug="cheapmart")

    def test_low_coverage_does_not_raise_just_reports_it(self, db_path):
        # Unlike generate_plan, a hand-picked selection with poor coverage should be
        # returned (not raise) - the user already chose these recipes with buyability
        # hints in front of them, so the UI surfaces this via ingredient_coverage /
        # unmatched_ingredients instead of a hard failure.
        _seed(db_path)
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            recipe_id = session.query(Recipe).filter_by(title="Salmon and rice").first().id

        plan = planner_module.build_plan_from_selection([recipe_id], family_size=4, supermarket_slug="priceymart")

        assert plan.ingredient_coverage < planner_module.MIN_INGREDIENT_COVERAGE
        assert plan.unmatched_ingredients

    def test_include_lunches_auto_fills_lunch_slot(self, db_path):
        _seed_with_lunches(db_path)
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            dinner_id = session.query(Recipe).filter_by(title="Chicken and rice").first().id

        plan = planner_module.build_plan_from_selection(
            [dinner_id], family_size=4, supermarket_slug="cheapmart", include_lunches=True, num_lunches=1,
        )

        assert sum(1 for pm in plan.meals if pm.meal_type == "dinner") == 1
        assert sum(1 for pm in plan.meals if pm.meal_type == "lunch") == 1


def _seed_three_stores(db_path):
    """Two ingredients, three supermarkets - storeb is cheaper than storea at equal
    (full) coverage, and storec is far cheaper still but only stocks one of the two
    ingredients, so a naive "pick the cheapest" rule would wrongly pick storec."""
    engine = create_engine(f"sqlite:///{db_path}")
    with Session(engine) as session:
        storea = Supermarket(slug="storea", name="Store A")
        storeb = Supermarket(slug="storeb", name="Store B")
        storec = Supermarket(slug="storec", name="Store C")
        session.add_all([storea, storeb, storec])
        session.flush()

        ingredients = {name: Ingredient(name=name) for name in ["chicken breast", "onion"]}
        session.add_all(ingredients.values())
        session.flush()

        recipe = Recipe(
            title="Chicken and onion", url="https://example.com/chicken-and-onion",
            calories=650, serves=4, courses="dinner|main-course",
        )
        session.add(recipe)
        session.flush()
        for name in ["chicken breast", "onion"]:
            recipe.ingredients.append(
                RecipeIngredient(ingredient=ingredients[name], raw_text=name, quantity=200, unit="g")
            )
        session.flush()

        for name in ["chicken breast", "onion"]:
            product = Product(
                supermarket_id=storea.id, external_id=f"storea-{name}",
                name=f"Store A {name.title()} 500g", url="https://example.com/p", size="500g",
            )
            session.add(product)
            session.flush()
            product.price_observations.append(PriceObservation(price=2.00))
            session.add(IngredientProductMatch(ingredient=ingredients[name], product=product, confidence=90))

        for name in ["chicken breast", "onion"]:
            product = Product(
                supermarket_id=storeb.id, external_id=f"storeb-{name}",
                name=f"Store B {name.title()} 500g", url="https://example.com/p", size="500g",
            )
            session.add(product)
            session.flush()
            product.price_observations.append(PriceObservation(price=1.00))
            session.add(IngredientProductMatch(ingredient=ingredients[name], product=product, confidence=90))

        product = Product(
            supermarket_id=storec.id, external_id="storec-chicken-breast",
            name="Store C Chicken Breast 500g", url="https://example.com/p", size="500g",
        )
        session.add(product)
        session.flush()
        product.price_observations.append(PriceObservation(price=0.10))
        session.add(IngredientProductMatch(ingredient=ingredients["chicken breast"], product=product, confidence=90))

        session.commit()
        return recipe.id


class TestBuildPlanAtBestValueSupermarket:
    def test_picks_cheaper_store_among_equal_coverage(self, db_path):
        recipe_id = _seed_three_stores(db_path)

        plan, comparison = planner_module.build_plan_at_best_value_supermarket(
            [recipe_id], family_size=4, supermarket_slugs=["storea", "storeb", "storec"],
        )

        assert plan.supermarket == "Store B"
        assert plan.ingredient_coverage == 1.0

    def test_does_not_pick_a_cheaper_but_much_lower_coverage_store(self, db_path):
        # Store C is far cheaper but only covers half the ingredients - "best value"
        # shouldn't mean "cheapest regardless of what's actually in the trolley".
        recipe_id = _seed_three_stores(db_path)

        plan, comparison = planner_module.build_plan_at_best_value_supermarket(
            [recipe_id], family_size=4, supermarket_slugs=["storea", "storeb", "storec"],
        )

        assert plan.supermarket != "Store C"

    def test_comparison_lists_every_candidate_cheapest_first(self, db_path):
        recipe_id = _seed_three_stores(db_path)

        _, comparison = planner_module.build_plan_at_best_value_supermarket(
            [recipe_id], family_size=4, supermarket_slugs=["storea", "storeb", "storec"],
        )

        assert [row["name"] for row in comparison] == ["Store C", "Store B", "Store A"]
        assert [row["is_winner"] for row in comparison] == [False, True, False]

    def test_unknown_supermarket_raises(self, db_path):
        recipe_id = _seed_three_stores(db_path)
        with pytest.raises(ValueError, match="Unknown supermarket"):
            planner_module.build_plan_at_best_value_supermarket(
                [recipe_id], family_size=4, supermarket_slugs=["storea", "nonexistent"],
            )

    def test_no_supermarkets_raises(self, db_path):
        recipe_id = _seed_three_stores(db_path)
        with pytest.raises(ValueError, match="No supermarkets given"):
            planner_module.build_plan_at_best_value_supermarket(
                [recipe_id], family_size=4, supermarket_slugs=[],
            )


class TestGeneratePlan:
    def test_picks_the_only_viable_supermarket(self, db_path):
        _seed(db_path)
        plan = planner_module.generate_plan(family_size=4, num_meals=3, seed=1)
        assert plan.supermarket == "CheapMart"
        assert plan.ingredient_coverage == 1.0
        assert len(plan.meals) == 3

    def test_no_viable_supermarket_raises(self, db_path):
        _seed(db_path)
        with pytest.raises(ValueError, match="No supermarket could cover"):
            planner_module.generate_plan(family_size=4, num_meals=3, seed=1, supermarkets=["priceymart"])

    def test_no_matching_recipes_raises(self, db_path):
        _seed(db_path)
        with pytest.raises(ValueError, match="No recipes match"):
            planner_module.generate_plan(family_size=4, num_meals=3, seed=1, dietary_filters={"vegan": True})

    def test_same_seed_is_deterministic(self, db_path):
        _seed(db_path)
        plan_a = planner_module.generate_plan(family_size=4, num_meals=3, seed=42)
        plan_b = planner_module.generate_plan(family_size=4, num_meals=3, seed=42)
        assert [pm.recipe.title for pm in plan_a.meals] == [pm.recipe.title for pm in plan_b.meals]

    def test_shopping_list_cost_is_positive_and_matches_line_items(self, db_path):
        _seed(db_path)
        plan = planner_module.generate_plan(family_size=4, num_meals=3, seed=1)
        assert plan.total_cost > 0
        assert plan.total_cost == round(sum(i.line_cost for i in plan.shopping_list), 2)

    def test_avoid_recent_days_excludes_just_cooked_meals(self, db_path):
        _seed(db_path)
        plan = planner_module.generate_plan(family_size=4, num_meals=3, seed=1)
        planner_module.mark_plan_cooked(plan, family_size=4)

        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            for recipe in session.query(Recipe).all():
                assert recipe.last_planned_at is not None if recipe.title in [pm.recipe.title for pm in plan.meals] else True

        # Only 3 recipes exist total and all 3 were just cooked - nothing left to plan.
        with pytest.raises(ValueError):
            planner_module.generate_plan(family_size=4, num_meals=3, seed=2, avoid_recent_days=21)

    def test_protein_target_is_reported_on_the_plan(self, db_path):
        _seed(db_path)
        plan = planner_module.generate_plan(
            family_size=4, num_meals=3, seed=1, protein_per_person_per_meal=30
        )
        assert plan.target_protein_g == 30 * 4 * 3


class TestReplaceMeal:
    def test_swaps_only_the_targeted_meal(self, db_path):
        _seed(db_path)
        plan = planner_module.generate_plan(family_size=4, num_meals=3, seed=1)
        original_titles = [pm.recipe.title for pm in plan.meals]

        # There are only 3 candidate recipes and all 3 are already in the plan, so a
        # swap has no alternative to pick - this documents that current behaviour
        # (raises) rather than silently no-opping.
        with pytest.raises(ValueError, match="No alternative recipes"):
            planner_module.replace_meal(plan, 0, family_size=4)

    def test_swap_picks_from_recipes_not_already_in_the_plan(self, db_path):
        _seed(db_path)
        plan = planner_module.generate_plan(family_size=4, num_meals=2, seed=1)
        new_plan = planner_module.replace_meal(plan, 0, family_size=4)

        assert new_plan.meals[0].recipe.title not in [plan.meals[0].recipe.title]
        assert new_plan.meals[1].recipe.title == plan.meals[1].recipe.title
        assert new_plan.supermarket == plan.supermarket


def _seed_with_swap_candidates(db_path):
    """Three recipes matching cheapmart's small ingredient set (same shape as _seed),
    plus three additional swap candidates: one that only fits if max_total_time is
    ignored, one that only fits if avoid_recent_days is ignored, and one that should
    legitimately win when both constraints are honoured."""
    engine = create_engine(f"sqlite:///{db_path}")
    with Session(engine) as session:
        cheap_mart = Supermarket(slug="cheapmart", name="CheapMart")
        session.add(cheap_mart)
        session.flush()

        onion = Ingredient(name="onion")
        session.add(onion)
        session.flush()

        product = Product(
            supermarket_id=cheap_mart.id, external_id="cheap-onion",
            name="CheapMart Onion 500g", url="https://example.com/p", size="500g",
        )
        session.add(product)
        session.flush()
        product.price_observations.append(PriceObservation(price=1.00))
        session.add(IngredientProductMatch(ingredient=onion, product=product, confidence=90))

        # The three recipes already in the plan (mirrors _seed's shape so num_meals=3
        # fills the plan completely, leaving these three as the only swap candidates).
        for i in range(3):
            recipe = Recipe(
                title=f"In-plan recipe {i}", url=f"https://example.com/in-plan-{i}",
                calories=650, serves=4, courses="dinner|main-course",
            )
            session.add(recipe)
            session.flush()
            recipe.ingredients.append(RecipeIngredient(ingredient=onion, raw_text="onion", quantity=100, unit="g"))

        def _candidate(title, total_time_mins, last_planned_at=None):
            recipe = Recipe(
                title=title, url=f"https://example.com/{title.replace(' ', '-').lower()}",
                calories=650, serves=4, courses="dinner|main-course",
                total_time_mins=total_time_mins, prep_time_mins=total_time_mins,
                cook_time_mins=0, last_planned_at=last_planned_at,
            )
            session.add(recipe)
            session.flush()
            recipe.ingredients.append(RecipeIngredient(ingredient=onion, raw_text="onion", quantity=100, unit="g"))
            return recipe

        _candidate("Slow braised beef", total_time_mins=180)
        _candidate("Recently cooked omelette", total_time_mins=15, last_planned_at=datetime.now(timezone.utc) - timedelta(days=1))
        _candidate("Fast tofu stir fry", total_time_mins=15)

        session.commit()


class TestReplaceMealHonoursConstraints:
    """Regression tests for the bug where replace_meal() silently ignored the cook-time
    limit, the repeat cooldown, and the protein target that generate_plan() enforced -
    every Swap/Never-again action in the UI could reintroduce any of the three."""

    def test_swap_respects_max_total_time(self, db_path):
        _seed_with_swap_candidates(db_path)
        plan = planner_module.generate_plan(family_size=4, num_meals=3, seed=1, max_total_time=None)
        new_plan = planner_module.replace_meal(plan, 0, family_size=4, max_total_time=30)

        assert new_plan.meals[0].recipe.title == "Fast tofu stir fry"

    def test_swap_respects_avoid_recent_days(self, db_path):
        _seed_with_swap_candidates(db_path)
        plan = planner_module.generate_plan(family_size=4, num_meals=3, seed=1, max_total_time=None)
        new_plan = planner_module.replace_meal(
            plan, 0, family_size=4, max_total_time=30, avoid_recent_days=21
        )

        assert new_plan.meals[0].recipe.title == "Fast tofu stir fry"

    def test_swap_preserves_protein_target(self, db_path):
        _seed_with_swap_candidates(db_path)
        plan = planner_module.generate_plan(
            family_size=4, num_meals=3, seed=1, protein_per_person_per_meal=30
        )
        new_plan = planner_module.replace_meal(plan, 0, family_size=4, max_total_time=30)

        assert new_plan.target_protein_g == plan.target_protein_g
        assert new_plan.protein_per_person_per_meal == 30

    def test_swap_recomputes_target_calories_for_current_family_size(self, db_path):
        _seed_with_swap_candidates(db_path)
        plan = planner_module.generate_plan(family_size=4, num_meals=3, seed=1)

        # Simulate the user changing the family-size widget before clicking Swap.
        new_plan = planner_module.replace_meal(plan, 0, family_size=6, max_total_time=30)

        assert new_plan.target_calories == plan.calories_per_person_per_meal * 6 * 3


class TestPricePlanDimensionMismatch:
    """Regression test for the bug where an ingredient used with two different unit
    dimensions across the week's recipes (e.g. "cloves" vs "g" of garlic) had one
    occurrence's needed amount silently dropped instead of both being bought."""

    def test_both_dimensions_are_bought_not_dropped(self, db_path):
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            mart = Supermarket(slug="testmart", name="TestMart")
            session.add(mart)
            session.flush()

            garlic = Ingredient(name="garlic")
            session.add(garlic)
            session.flush()

            product = Product(
                supermarket_id=mart.id, external_id="garlic-1",
                name="Garlic Bulb", url="https://example.com/p", size="1 per pack",
            )
            session.add(product)
            session.flush()
            product.price_observations.append(PriceObservation(price=0.50))
            session.add(IngredientProductMatch(ingredient=garlic, product=product, confidence=90))

            recipe_a = Recipe(
                title="Recipe A", url="https://example.com/a", calories=500, serves=4,
                courses="dinner|main-course",
            )
            recipe_a.ingredients.append(RecipeIngredient(ingredient=garlic, raw_text="3 cloves garlic", quantity=3, unit=None))
            recipe_b = Recipe(
                title="Recipe B", url="https://example.com/b", calories=500, serves=4,
                courses="dinner|main-course",
            )
            recipe_b.ingredients.append(RecipeIngredient(ingredient=garlic, raw_text="50g garlic", quantity=50, unit="g"))
            session.add_all([recipe_a, recipe_b])
            session.commit()

            shopping_list, unmatched, total_cost = planner_module._price_plan_at_supermarket(
                session, [recipe_a, recipe_b], family_size=4, supermarket=mart
            )

            # Both the count-dimension need (3 cloves, scaled) and the mass-dimension
            # need (50g, scaled) must appear - not just one of them.
            assert len(shopping_list) == 2
            assert sum(item.packs for item in shopping_list) > 0


class TestCheapestPurchaseOption:
    """Unit tests for the cost-per-unit / bulk-buying optimisation: picking whichever
    matched product+pack-count combination is cheapest in total for the amount actually
    needed, not just whichever single pack has the lowest sticker price."""

    def test_picks_bigger_pack_when_cheaper_in_total(self):
        from mealplanner.units import Quantity

        small_pack = Product(name="Rice 500g", size="500g")
        big_pack = Product(name="Rice 1kg", size="1kg")
        # Needing 1kg: 2x 500g @ £1.20 = £2.40, vs 1x 1kg @ £1.80 - the big pack wins
        # even though its own sticker price (£1.80) is higher than the small one's (£1.20).
        priced = [(small_pack, 1.20), (big_pack, 1.80)]

        product, price, packs, leftover = planner_module._cheapest_purchase_option(
            priced, Quantity(1000, "g")
        )

        assert product is big_pack
        assert packs == 1
        assert price == 1.80

    def test_picks_cheaper_single_pack_when_only_one_is_needed(self):
        from mealplanner.units import Quantity

        small_pack = Product(name="Rice 500g", size="500g")
        big_pack = Product(name="Rice 1kg", size="1kg")
        # Needing only 300g: one small pack (£1.20) covers it, one big pack (£1.80)
        # would too but costs more for no benefit - the small pack should win here.
        priced = [(small_pack, 1.20), (big_pack, 1.80)]

        product, price, packs, leftover = planner_module._cheapest_purchase_option(
            priced, Quantity(300, "g")
        )

        assert product is small_pack
        assert packs == 1

    def test_single_candidate_is_returned(self):
        from mealplanner.units import Quantity

        only_option = Product(name="Rice 500g", size="500g")

        product, price, packs, leftover = planner_module._cheapest_purchase_option(
            [(only_option, 1.20)], Quantity(1000, "g")
        )

        assert product is only_option
        assert packs == 2  # 1000g needed / 500g pack, rounded up


class TestPricePlanBulkBuying:
    def test_prefers_larger_pack_across_combined_recipe_demand(self, db_path):
        # Two recipes each need rice, and their combined weekly demand (1kg) is exactly
        # where the bug would bite: naively picking the cheapest *single pack* (500g @
        # £1.20) and buying two of them costs £2.40, when a single 1kg pack at £1.80
        # covers the same combined need for less.
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            mart = Supermarket(slug="testmart", name="TestMart")
            session.add(mart)
            session.flush()

            rice = Ingredient(name="rice")
            session.add(rice)
            session.flush()

            small_pack = Product(supermarket_id=mart.id, external_id="rice-500g", name="Rice 500g", url="https://example.com/p1", size="500g")
            big_pack = Product(supermarket_id=mart.id, external_id="rice-1kg", name="Rice 1kg", url="https://example.com/p2", size="1kg")
            session.add_all([small_pack, big_pack])
            session.flush()
            small_pack.price_observations.append(PriceObservation(price=1.20))
            big_pack.price_observations.append(PriceObservation(price=1.80))
            session.add(IngredientProductMatch(ingredient=rice, product=small_pack, confidence=90))
            session.add(IngredientProductMatch(ingredient=rice, product=big_pack, confidence=90))

            recipe_a = Recipe(title="Recipe A", url="https://example.com/a", calories=500, serves=4, courses="dinner|main-course")
            recipe_a.ingredients.append(RecipeIngredient(ingredient=rice, raw_text="250g rice", quantity=250, unit="g"))
            recipe_b = Recipe(title="Recipe B", url="https://example.com/b", calories=500, serves=4, courses="dinner|main-course")
            recipe_b.ingredients.append(RecipeIngredient(ingredient=rice, raw_text="250g rice", quantity=250, unit="g"))
            session.add_all([recipe_a, recipe_b])
            session.commit()

            # family_size == serves, so scale is 1:1 - combined need is 250 + 250 = 500g
            # per recipe... doubled by needing it named the same way; use family_size=8
            # (2x serves) so the combined scaled need lands exactly on 1kg.
            shopping_list, unmatched, total_cost = planner_module._price_plan_at_supermarket(
                session, [recipe_a, recipe_b], family_size=8, supermarket=mart
            )

            assert len(shopping_list) == 1
            item = shopping_list[0]
            assert item.product_name == "Rice 1kg"
            assert item.packs == 1
            assert item.line_cost == 1.80


class TestShoppingListStoreCupboardFlag:
    """Regression test that a shopping line item's is_store_cupboard reflects the
    underlying Ingredient's classification, so the UI/PDF can split fresh vs staple
    items - added alongside the store-cupboard-vs-meal-specific feature."""

    def test_staple_and_fresh_ingredients_are_flagged_correctly(self, db_path):
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            mart = Supermarket(slug="testmart", name="TestMart")
            session.add(mart)
            session.flush()

            oil = Ingredient(name="olive oil", is_store_cupboard=True)
            chicken = Ingredient(name="chicken breast", is_store_cupboard=False)
            session.add_all([oil, chicken])
            session.flush()

            for ingredient, external_id, size in [(oil, "oil-1", "1 litre"), (chicken, "chicken-1", "500g")]:
                product = Product(
                    supermarket_id=mart.id, external_id=external_id,
                    name=f"{ingredient.name.title()} Product", url="https://example.com/p", size=size,
                )
                session.add(product)
                session.flush()
                product.price_observations.append(PriceObservation(price=2.00))
                session.add(IngredientProductMatch(ingredient=ingredient, product=product, confidence=90))

            recipe = Recipe(
                title="Recipe", url="https://example.com/recipe", calories=500, serves=4,
                courses="dinner|main-course",
            )
            recipe.ingredients.append(RecipeIngredient(ingredient=oil, raw_text="50ml olive oil", quantity=50, unit="ml"))
            recipe.ingredients.append(RecipeIngredient(ingredient=chicken, raw_text="500g chicken breast", quantity=500, unit="g"))
            session.add(recipe)
            session.commit()

            shopping_list, unmatched, total_cost = planner_module._price_plan_at_supermarket(
                session, [recipe], family_size=4, supermarket=mart
            )

            by_name = {item.ingredient_name: item for item in shopping_list}
            assert by_name["olive oil"].is_store_cupboard is True
            assert by_name["chicken breast"].is_store_cupboard is False


def _seed_with_lunches(db_path):
    """Six recipes at one supermarket with fully matched ingredients: three dinner-only
    (no "lunch" course tag) and three tagged "lunch" - enough for generate_plan(
    include_lunches=True, num_meals=3, num_lunches=3) to fill every slot from the
    intended pool without falling back to the other type."""
    engine = create_engine(f"sqlite:///{db_path}")
    with Session(engine) as session:
        mart = Supermarket(slug="cheapmart", name="CheapMart")
        session.add(mart)
        session.flush()

        ingredient_names = [
            "chicken breast", "onion", "rice", "broccoli", "salmon", "pasta",
            "ham", "cheese", "bread", "tomato", "lettuce", "tuna",
        ]
        ingredients = {name: Ingredient(name=name) for name in ingredient_names}
        session.add_all(ingredients.values())
        session.flush()

        dinner_specs = [
            ("Chicken and rice", 650, ["chicken breast", "onion", "rice"]),
            ("Broccoli pasta bake", 600, ["pasta", "broccoli", "onion"]),
            ("Salmon and rice", 700, ["salmon", "rice", "broccoli"]),
        ]
        lunch_specs = [
            ("Ham and cheese sandwich", 450, ["ham", "cheese", "bread"]),
            ("Tuna salad", 400, ["tuna", "lettuce", "tomato"]),
            ("Cheese and tomato toastie", 420, ["cheese", "tomato", "bread"]),
        ]
        for title, calories, ingredient_list in dinner_specs:
            recipe = Recipe(
                title=title, url=f"https://example.com/{title.replace(' ', '-').lower()}",
                calories=calories, serves=4, courses="dinner|main-course",
            )
            session.add(recipe)
            session.flush()
            for name in ingredient_list:
                recipe.ingredients.append(RecipeIngredient(ingredient=ingredients[name], raw_text=name, quantity=200, unit="g"))
        for title, calories, ingredient_list in lunch_specs:
            recipe = Recipe(
                title=title, url=f"https://example.com/{title.replace(' ', '-').lower()}",
                calories=calories, serves=4, courses="lunch",
            )
            session.add(recipe)
            session.flush()
            for name in ingredient_list:
                recipe.ingredients.append(RecipeIngredient(ingredient=ingredients[name], raw_text=name, quantity=200, unit="g"))
        session.flush()

        for name, ingredient in ingredients.items():
            product = Product(
                supermarket_id=mart.id, external_id=f"cheap-{name}",
                name=f"CheapMart {name.title()} 500g", url="https://example.com/p", size="500g",
            )
            session.add(product)
            session.flush()
            product.price_observations.append(PriceObservation(price=1.50))
            session.add(IngredientProductMatch(ingredient=ingredient, product=product, confidence=90))

        session.commit()


class TestGeneratePlanWithLunches:
    def test_include_lunches_false_produces_only_dinners(self, db_path):
        _seed_with_lunches(db_path)
        plan = planner_module.generate_plan(family_size=4, num_meals=3, seed=1)
        assert all(pm.meal_type == "dinner" for pm in plan.meals)
        assert plan.lunch_calories_per_person_per_meal is None

    def test_include_lunches_adds_lunch_tagged_recipes_only(self, db_path):
        _seed_with_lunches(db_path)
        plan = planner_module.generate_plan(
            family_size=4, num_meals=3, seed=1, include_lunches=True,
            lunch_calories_per_person_per_meal=420,
        )
        dinners = [pm for pm in plan.meals if pm.meal_type == "dinner"]
        lunches = [pm for pm in plan.meals if pm.meal_type == "lunch"]
        assert len(dinners) == 3
        assert len(lunches) == 3
        assert all("lunch" in (pm.recipe.courses or "") for pm in lunches)
        assert plan.lunch_calories_per_person_per_meal == 420

    def test_num_lunches_defaults_to_num_meals(self, db_path):
        _seed_with_lunches(db_path)
        plan = planner_module.generate_plan(
            family_size=4, num_meals=2, seed=1, include_lunches=True,
        )
        num_lunches = sum(1 for pm in plan.meals if pm.meal_type == "lunch")
        assert num_lunches == 2

    def test_no_lunch_candidates_raises(self, db_path):
        _seed(db_path)  # no recipe here is tagged "lunch"
        with pytest.raises(ValueError, match="No lunch-suitable recipes"):
            planner_module.generate_plan(family_size=4, num_meals=3, seed=1, include_lunches=True)

    def test_combined_target_calories_sums_both_rates(self, db_path):
        _seed_with_lunches(db_path)
        plan = planner_module.generate_plan(
            family_size=4, num_meals=3, seed=1, calories_per_person_per_meal=650,
            include_lunches=True, lunch_calories_per_person_per_meal=420,
        )
        assert plan.target_calories == 650 * 4 * 3 + 420 * 4 * 3


class TestReplaceMealWithLunches:
    def test_swapping_a_lunch_slot_stays_within_lunch_candidates(self, db_path):
        _seed_with_lunches(db_path)
        # Only 2 of the 3 lunch-tagged recipes, so one genuinely spare candidate remains
        # to swap in - with all 3 in the plan already, there'd be nothing left to pick.
        plan = planner_module.generate_plan(
            family_size=4, num_meals=3, seed=1, include_lunches=True,
            num_lunches=2, lunch_calories_per_person_per_meal=420,
        )
        lunch_index = next(i for i, pm in enumerate(plan.meals) if pm.meal_type == "lunch")

        new_plan = planner_module.replace_meal(plan, lunch_index, family_size=4)

        swapped = new_plan.meals[lunch_index]
        assert swapped.meal_type == "lunch"
        assert "lunch" in (swapped.recipe.courses or "")

    def test_swapping_a_dinner_slot_stays_a_dinner(self, db_path):
        _seed_with_lunches(db_path)
        plan = planner_module.generate_plan(
            family_size=4, num_meals=2, seed=1, include_lunches=True,
            lunch_calories_per_person_per_meal=420,
        )
        dinner_index = next(i for i, pm in enumerate(plan.meals) if pm.meal_type == "dinner")

        new_plan = planner_module.replace_meal(plan, dinner_index, family_size=4)

        assert new_plan.meals[dinner_index].meal_type == "dinner"


class TestMarkPlanCookedWithLunches:
    def test_stamps_last_planned_at_for_both_meal_types(self, db_path):
        _seed_with_lunches(db_path)
        plan = planner_module.generate_plan(
            family_size=4, num_meals=3, seed=1, include_lunches=True,
            lunch_calories_per_person_per_meal=420,
        )
        planner_module.mark_plan_cooked(plan, family_size=4)

        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            planned_titles = {pm.recipe.title for pm in plan.meals}
            for recipe in session.query(Recipe).filter(Recipe.title.in_(planned_titles)).all():
                assert recipe.last_planned_at is not None


class TestDietaryRequestsAndExclusions:
    def test_dietary_request_reserves_a_slot(self, db_path):
        _seed(db_path)
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            session.query(Recipe).filter_by(title="Broccoli pasta bake").update({"vegetarian": True})
            session.commit()

        plan = planner_module.generate_plan(
            family_size=4, num_meals=3, seed=1, dietary_requests={"vegetarian": 1},
        )
        assert any(pm.recipe.vegetarian for pm in plan.meals)

    def test_excluded_dietary_flags_removes_matching_recipes(self, db_path):
        _seed(db_path)
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            session.query(Recipe).filter_by(title="Broccoli pasta bake").update({"vegetarian": True})
            session.commit()

        plan = planner_module.generate_plan(
            family_size=4, num_meals=2, seed=1, excluded_dietary_flags=["vegetarian"],
        )
        assert all(not pm.recipe.vegetarian for pm in plan.meals)


class TestBritishSiteBias:
    def test_default_bias_reserves_the_only_slot_for_a_british_source(self, db_path):
        # _seed()'s recipes all default to source="bbcgoodfood" (the Recipe model
        # default) - retag one as a non-British source so there's something for the
        # bias to prefer against.
        _seed(db_path)
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            session.query(Recipe).filter_by(title="Salmon and rice").update({"source": "archanaskitchen"})
            session.commit()

        # num_meals=1 -> default british_meal_target rounds to 1, reserving the sole
        # slot for a British-sourced recipe regardless of random seed.
        for seed in range(10):
            plan = planner_module.generate_plan(family_size=4, num_meals=1, seed=seed)
            assert plan.meals[0].recipe.title != "Salmon and rice"

    def test_british_meal_target_zero_allows_non_british_to_be_picked(self, db_path):
        _seed(db_path)
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            session.query(Recipe).filter_by(title="Salmon and rice").update({"source": "archanaskitchen"})
            session.commit()

        picked_non_british = any(
            planner_module.generate_plan(
                family_size=4, num_meals=1, seed=seed, british_meal_target=0
            ).meals[0].recipe.title == "Salmon and rice"
            for seed in range(10)
        )
        assert picked_non_british


class TestMarkPlanCookedHistory:
    def test_appends_a_history_row_per_meal(self, db_path):
        _seed(db_path)
        plan = planner_module.generate_plan(family_size=4, num_meals=3, seed=1)
        planner_module.mark_plan_cooked(plan, family_size=4)

        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            planned_titles = {pm.recipe.title for pm in plan.meals}
            for recipe in session.query(Recipe).filter(Recipe.title.in_(planned_titles)).all():
                assert len(recipe.history) == 1
                assert recipe.history[0].family_size == 4
                assert recipe.history[0].meal_type == "dinner"

    def test_repeated_cooking_accumulates_history_not_overwrites(self, db_path):
        _seed(db_path)
        plan = planner_module.generate_plan(family_size=4, num_meals=3, seed=1)
        planner_module.mark_plan_cooked(plan, family_size=4)
        planner_module.mark_plan_cooked(plan, family_size=6)

        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            recipe = session.query(Recipe).filter_by(title=plan.meals[0].recipe.title).one()
            assert len(recipe.history) == 2
            assert {h.family_size for h in recipe.history} == {4, 6}
