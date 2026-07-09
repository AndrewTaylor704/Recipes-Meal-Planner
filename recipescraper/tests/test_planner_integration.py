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
