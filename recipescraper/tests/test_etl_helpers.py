import math

from mealplanner.etl import (
    _ensure_columns_exist,
    _singularize,
    _words,
    build_ingredient_product_matches,
    parse_rating,
    parse_serves,
    parse_time_to_minutes,
    reclassify_store_cupboard,
)
from mealplanner.models import Ingredient, Product, Recipe


class TestParseTimeToMinutes:
    def test_hours_and_minutes(self):
        assert parse_time_to_minutes("1 hr 30 min") == 90

    def test_minutes_only(self):
        assert parse_time_to_minutes("45 min") == 45

    def test_hours_only(self):
        assert parse_time_to_minutes("2 hr") == 120

    def test_none_returns_none(self):
        assert parse_time_to_minutes(None) is None

    def test_blank_string_returns_none(self):
        assert parse_time_to_minutes("") is None
        assert parse_time_to_minutes("   ") is None

    def test_no_time_pattern_returns_none(self):
        assert parse_time_to_minutes("not a time") is None

    def test_float_input_returns_none(self):
        # Documents real (surprising) behaviour: parse_time_to_minutes treats ANY float
        # input as "missing" (a pandas-NaN proxy), even a legitimate numeric value like
        # 45.0 - callers must fall back to int-coercion themselves for numeric minutes.
        # See load_recipes' `parse_time_to_minutes(x) or _to_int(x)` pattern.
        assert parse_time_to_minutes(45.0) is None

    def test_nan_returns_none(self):
        assert parse_time_to_minutes(float("nan")) is None


class TestParseServes:
    def test_extracts_leading_number(self):
        assert parse_serves("Serves 4") == 4

    def test_extracts_number_from_range(self):
        assert parse_serves("Serves 4-6") == 4

    def test_none_returns_none(self):
        assert parse_serves(None) is None

    def test_no_number_returns_none(self):
        assert parse_serves("Serves several") is None

    def test_plain_int_string(self):
        assert parse_serves("6") == 6


class TestParseRating:
    def test_extracts_rating_out_of_five(self):
        assert parse_rating("A star rating of 4.8 out of 5.") == 4.8

    def test_none_returns_none(self):
        assert parse_rating(None) is None

    def test_no_match_returns_none(self):
        assert parse_rating("no rating here") is None

    def test_empty_rating_string(self):
        assert parse_rating("") is None


class TestSingularize:
    def test_plural_ies_to_y(self):
        assert _singularize("berries") == "berry"

    def test_plural_s(self):
        assert _singularize("onions") == "onion"

    def test_double_s_not_stripped(self):
        assert _singularize("glass") == "glass"

    def test_singular_word_unchanged(self):
        assert _singularize("chicken") == "chicken"

    def test_short_word_not_stripped(self):
        # len(word) > 3 guard - "his", "yes" etc shouldn't be mangled
        assert _singularize("gas") == "gas"

    def test_xes_suffix(self):
        assert _singularize("boxes") == "box"


class TestWords:
    def test_extracts_lowercase_words_of_length_3_plus(self):
        assert _words("Fresh Onions") == {"fresh", "onion"}

    def test_strips_stopwords(self):
        result = _words("lime pickle from a jar")
        assert "from" not in result
        assert "lime" in result
        assert "pickle" in result
        assert "jar" in result

    def test_short_words_excluded(self):
        # "a", "of" etc are under the 3-char minimum and never even reach the stopword set
        result = _words("a bag of rice")
        assert "bag" in result
        assert "rice" in result
        assert "a" not in result
        assert "of" not in result

    def test_empty_string(self):
        assert _words("") == set()


class TestBuildIngredientProductMatches:
    def test_matches_ingredient_to_product_sharing_a_word(self, session, supermarket, make_product):
        ingredient = Ingredient(name="onion")
        session.add(ingredient)
        make_product(supermarket, name="Morrisons Onions 1kg")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1
        assert ingredient.product_matches[0].product.name == "Morrisons Onions 1kg"

    def test_no_match_when_no_shared_words(self, session, supermarket, make_product):
        ingredient = Ingredient(name="onion")
        session.add(ingredient)
        make_product(supermarket, name="Chocolate Digestive Biscuits")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_stopword_only_overlap_does_not_match(self, session, supermarket, make_product):
        # Regression guard for the "lime pickle from a jar" -> "Apple Juice from
        # Concentrate" false-positive bug found and fixed this session: sharing only a
        # stopword like "from" must not produce a match.
        ingredient = Ingredient(name="pickle from a jar")
        session.add(ingredient)
        make_product(supermarket, name="Apple Juice from Concentrate")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_confidence_below_min_score_is_not_recorded(self, session, supermarket, make_product):
        ingredient = Ingredient(name="chicken breast fillets diced")
        session.add(ingredient)
        # shares only "chicken" (1 of 4 significant words) -> 25% containment, below the
        # default 60 min_score threshold
        make_product(supermarket, name="Chicken Stock Cubes")
        session.commit()

        build_ingredient_product_matches(session, min_score=60.0)

        assert ingredient.product_matches == []

    def test_no_products_is_a_noop(self, session):
        ingredient = Ingredient(name="onion")
        session.add(ingredient)
        session.commit()

        build_ingredient_product_matches(session)  # should not raise

        assert ingredient.product_matches == []


class TestLoadRecipesTotalTime:
    """Regression tests for the bug where total_time_mins = (prep + cook) or None
    conflated a genuine zero (a real, known no-extra-cook-time recipe) with "unknown",
    verified against the live DB to silently exclude ~31% of recipes from any
    cook-time-limited plan."""

    def _load(self, session, tmp_path, prep_time, cook_time):
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([{
            "title": "Test recipe", "recipe_url": "https://example.com/r",
            "calories": 500, "serves": 4, "prep_time": prep_time, "cook_time": cook_time,
            "ingredients_json": "[]",
        }]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path)
        return session.query(Recipe).filter_by(url="https://example.com/r").one()

    def test_both_zero_is_a_real_zero_not_none(self, session, tmp_path):
        recipe = self._load(session, tmp_path, prep_time=0, cook_time=0)
        assert recipe.total_time_mins == 0

    def test_both_missing_is_none(self, session, tmp_path):
        import numpy as np
        recipe = self._load(session, tmp_path, prep_time=np.nan, cook_time=np.nan)
        assert recipe.total_time_mins is None

    def test_one_zero_one_missing_sums_the_known_one(self, session, tmp_path):
        import numpy as np
        recipe = self._load(session, tmp_path, prep_time=0, cook_time=np.nan)
        assert recipe.total_time_mins == 0

    def test_normal_values_sum_correctly(self, session, tmp_path):
        recipe = self._load(session, tmp_path, prep_time=10, cook_time=20)
        assert recipe.total_time_mins == 30


class TestLoadRecipesClassifiesNewIngredients:
    def test_new_ingredient_is_classified_on_insert(self, session, tmp_path):
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([{
            "title": "Test recipe", "recipe_url": "https://example.com/r",
            "calories": 500, "serves": 4,
            "ingredients_json": '[{"quantity_text": "1 tbsp", "name": "olive oil", "note": ""}]',
        }]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path)

        ingredient = session.query(Ingredient).filter_by(name="olive oil").one()
        assert ingredient.is_store_cupboard is True


class TestLoadRecipesMaxRecipes:
    """Regression tests for capping a source's recipes via random sampling at load time
    (not at crawl time) - crawl/sitemap order tends to follow publish date or category,
    so capping there would silently bias which recipes get in."""

    def _make_csv(self, tmp_path, count):
        import pandas as pd

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([
            {
                "title": f"Test recipe {i}", "recipe_url": f"https://example.com/r{i}",
                "calories": 500, "serves": 4, "ingredients_json": "[]",
            }
            for i in range(count)
        ]).to_csv(csv_path, index=False)
        return csv_path

    def test_under_cap_loads_everything(self, session, tmp_path):
        from mealplanner.etl import load_recipes

        csv_path = self._make_csv(tmp_path, count=10)
        load_recipes(session, csv_path, max_recipes=50)

        assert session.query(Recipe).count() == 10

    def test_over_cap_samples_down_to_exactly_the_cap(self, session, tmp_path):
        from mealplanner.etl import load_recipes

        csv_path = self._make_csv(tmp_path, count=100)
        load_recipes(session, csv_path, max_recipes=20)

        assert session.query(Recipe).count() == 20

    def test_no_cap_loads_everything_regardless_of_size(self, session, tmp_path):
        from mealplanner.etl import load_recipes

        csv_path = self._make_csv(tmp_path, count=100)
        load_recipes(session, csv_path, max_recipes=None)

        assert session.query(Recipe).count() == 100

    def test_sampling_is_deterministic_and_reloads_dont_accumulate(self, session, tmp_path):
        # Reloading the same, unchanged CSV should pick the identical subset each time
        # (a fixed random seed) and upsert those same rows again - not silently grow
        # past the cap by adding a fresh random 20 on top of the previous 20.
        from mealplanner.etl import load_recipes

        csv_path = self._make_csv(tmp_path, count=100)
        load_recipes(session, csv_path, max_recipes=20)
        first_urls = {r.url for r in session.query(Recipe).all()}

        load_recipes(session, csv_path, max_recipes=20)
        second_urls = {r.url for r in session.query(Recipe).all()}

        assert first_urls == second_urls
        assert len(second_urls) == 20

    def test_favourited_recipe_always_kept_despite_cap(self, session, tmp_path):
        # Pre-existing recipe the user has favourited - must never be silently dropped
        # by a re-sample just because the cap is smaller than the full catalogue.
        from mealplanner.etl import load_recipes

        csv_path = self._make_csv(tmp_path, count=100)
        session.add(Recipe(
            url="https://example.com/r7", title="Test recipe 7", calories=500, serves=4,
            is_favorite=True,
        ))
        session.commit()

        load_recipes(session, csv_path, max_recipes=10)

        urls = {r.url for r in session.query(Recipe).all()}
        assert "https://example.com/r7" in urls
        assert len(urls) == 10  # the favourite fills one of the 10 slots, not extra

    def test_disliked_recipe_always_kept_so_never_again_persists(self, session, tmp_path):
        from mealplanner.etl import load_recipes

        csv_path = self._make_csv(tmp_path, count=100)
        session.add(Recipe(
            url="https://example.com/r3", title="Test recipe 3", calories=500, serves=4,
            is_disliked=True,
        ))
        session.commit()

        load_recipes(session, csv_path, max_recipes=10)

        kept = session.query(Recipe).filter_by(url="https://example.com/r3").one()
        assert kept.is_disliked is True

    def test_rated_recipe_always_kept(self, session, tmp_path):
        from mealplanner.etl import load_recipes

        csv_path = self._make_csv(tmp_path, count=100)
        session.add(Recipe(
            url="https://example.com/r9", title="Test recipe 9", calories=500, serves=4,
            user_rating=5,
        ))
        session.commit()

        load_recipes(session, csv_path, max_recipes=10)

        assert session.query(Recipe).filter_by(url="https://example.com/r9").count() == 1

    def test_cooked_recipe_always_kept(self, session, tmp_path):
        from datetime import datetime, timezone
        from mealplanner.etl import load_recipes

        csv_path = self._make_csv(tmp_path, count=100)
        session.add(Recipe(
            url="https://example.com/r1", title="Test recipe 1", calories=500, serves=4,
            last_planned_at=datetime.now(timezone.utc),
        ))
        session.commit()

        load_recipes(session, csv_path, max_recipes=10)

        assert session.query(Recipe).filter_by(url="https://example.com/r1").count() == 1

    def test_engaged_recipes_can_exceed_the_cap(self, session, tmp_path):
        # If the user has engaged with more recipes than the cap, none get dropped -
        # the cap is a soft target for how much extra variety to pull in, never a hard
        # ceiling that would sacrifice user data.
        from mealplanner.etl import load_recipes

        csv_path = self._make_csv(tmp_path, count=100)
        for i in range(15):
            session.add(Recipe(
                url=f"https://example.com/r{i}", title=f"Test recipe {i}", calories=500,
                serves=4, is_favorite=True,
            ))
        session.commit()

        load_recipes(session, csv_path, max_recipes=10)

        assert session.query(Recipe).count() == 15


class TestLoadRecipesSalt:
    def test_salt_g_loaded_from_csv(self, session, tmp_path):
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([{
            "title": "Test recipe", "recipe_url": "https://example.com/r",
            "calories": 500, "serves": 4, "salt_g": 1.2,
            "ingredients_json": "[]",
        }]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path)

        recipe = session.query(Recipe).filter_by(url="https://example.com/r").one()
        assert recipe.salt_g == 1.2

    def test_missing_salt_column_is_none(self, session, tmp_path):
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([{
            "title": "Test recipe", "recipe_url": "https://example.com/r",
            "calories": 500, "serves": 4, "ingredients_json": "[]",
        }]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path)

        recipe = session.query(Recipe).filter_by(url="https://example.com/r").one()
        assert recipe.salt_g is None

    def test_saturates_g_loaded_from_csv(self, session, tmp_path):
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([{
            "title": "Test recipe", "recipe_url": "https://example.com/r",
            "calories": 500, "serves": 4, "saturates_g": 3.5,
            "ingredients_json": "[]",
        }]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path)

        recipe = session.query(Recipe).filter_by(url="https://example.com/r").one()
        assert recipe.saturates_g == 3.5

    def test_nut_free_flag_loaded_from_csv(self, session, tmp_path):
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([{
            "title": "Test recipe", "recipe_url": "https://example.com/r",
            "calories": 500, "serves": 4, "nut_free": True,
            "ingredients_json": "[]",
        }]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path)

        recipe = session.query(Recipe).filter_by(url="https://example.com/r").one()
        assert recipe.nut_free is True


class TestLoadRecipesInfersMissingTimes:
    """Regression tests for filling prep_time_mins/cook_time_mins gaps (e.g. Jamie Oliver
    recipes with no structured prepTime) by scanning the method text - see
    time_inference.py. Should never override a real scraped value, and should flag
    inferred recipes via times_inferred."""

    def _load(self, session, tmp_path, method, prep_time=None, cook_time=None):
        import numpy as np
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([{
            "title": "Test recipe", "recipe_url": "https://example.com/r",
            "calories": 500, "serves": 4,
            "prep_time": prep_time if prep_time is not None else np.nan,
            "cook_time": cook_time if cook_time is not None else np.nan,
            "method": method, "ingredients_json": "[]",
        }]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path)
        return session.query(Recipe).filter_by(url="https://example.com/r").one()

    def test_missing_cook_time_inferred_from_method(self, session, tmp_path):
        recipe = self._load(session, tmp_path, method="Fry the onions for 10 minutes until soft.")
        assert recipe.cook_time_mins == 10
        assert recipe.times_inferred is True

    def test_scraped_value_is_never_overridden(self, session, tmp_path):
        recipe = self._load(
            session, tmp_path, prep_time=5, cook_time=99,
            method="Fry the onions for 10 minutes until soft.",
        )
        assert recipe.cook_time_mins == 99
        assert recipe.times_inferred is False

    def test_no_inferrable_duration_leaves_times_inferred_false(self, session, tmp_path):
        recipe = self._load(session, tmp_path, method="Season with salt and pepper to taste.")
        assert recipe.cook_time_mins is None
        assert recipe.times_inferred is False


class TestReclassifyStoreCupboard:
    def test_updates_stale_classification_to_match_current_list(self, session):
        # Simulates an ingredient inserted under an older/different curated list -
        # reclassify_store_cupboard should bring it in line with the current one.
        stale = Ingredient(name="olive oil", is_store_cupboard=False)
        session.add(stale)
        session.commit()

        updated = reclassify_store_cupboard(session)

        assert updated == 1
        assert stale.is_store_cupboard is True

    def test_already_correct_is_not_counted_as_updated(self, session):
        ingredient = Ingredient(name="chicken breast", is_store_cupboard=False)
        session.add(ingredient)
        session.commit()

        updated = reclassify_store_cupboard(session)

        assert updated == 0
        assert ingredient.is_store_cupboard is False


class TestEnsureColumnsExist:
    def test_backfills_missing_columns_on_a_pre_migration_database(self, tmp_path):
        from sqlalchemy import create_engine

        db_path = tmp_path / "old.db"
        engine = create_engine(f"sqlite:///{db_path}")
        with engine.connect() as conn:
            # Bare-bones tables as they'd exist before any of these columns were added.
            conn.exec_driver_sql("CREATE TABLE recipe (id INTEGER PRIMARY KEY, title TEXT)")
            conn.exec_driver_sql("CREATE TABLE ingredient (id INTEGER PRIMARY KEY, name TEXT)")
            conn.commit()

        _ensure_columns_exist(engine)

        with engine.connect() as conn:
            recipe_cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(recipe)")}
            ingredient_cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(ingredient)")}
        assert {"times_inferred", "salt_g", "saturates_g", "nut_free", "user_rating"} <= recipe_cols
        assert "is_store_cupboard" in ingredient_cols

    def test_is_idempotent_when_columns_already_exist(self, tmp_path):
        from sqlalchemy import create_engine

        db_path = tmp_path / "already_migrated.db"
        engine = create_engine(f"sqlite:///{db_path}")
        with engine.connect() as conn:
            conn.exec_driver_sql("CREATE TABLE recipe (id INTEGER PRIMARY KEY, title TEXT)")
            conn.exec_driver_sql("CREATE TABLE ingredient (id INTEGER PRIMARY KEY, name TEXT)")
            conn.commit()

        _ensure_columns_exist(engine)
        _ensure_columns_exist(engine)  # should not raise on the second pass
