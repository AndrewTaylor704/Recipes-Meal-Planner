from datetime import datetime, timedelta

from mealplanner.models import (
    LOW_SALT_MAX_G_PER_SERVING,
    LOW_SATURATED_FAT_MAX_G_PER_SERVING,
    Ingredient,
    IngredientProductAuditFlag,
    IngredientProductMatch,
    PriceObservation,
    Product,
)


def _add_observation(product, price, days_ago):
    product.price_observations.append(
        PriceObservation(price=price, observed_at=datetime.now() - timedelta(days=days_ago))
    )


class TestLatestPrice:
    def test_no_observations_is_none(self, session, supermarket, make_product):
        product = make_product(supermarket, price=None)
        assert product.latest_price is None

    def test_single_observation(self, session, supermarket, make_product):
        product = make_product(supermarket, price=1.99)
        assert product.latest_price == 1.99

    def test_picks_the_most_recent_by_observed_at_not_insertion_order(self, session, supermarket, make_product):
        product = make_product(supermarket, price=None)
        _add_observation(product, price=2.50, days_ago=10)
        _add_observation(product, price=1.99, days_ago=1)
        _add_observation(product, price=3.00, days_ago=20)
        session.flush()
        assert product.latest_price == 1.99


class TestHistoricalAveragePrice:
    def test_no_observations_is_none(self, session, supermarket, make_product):
        product = make_product(supermarket, price=None)
        assert product.historical_average_price is None

    def test_single_observation_is_none(self, session, supermarket, make_product):
        # Can't have a "historical average" excluding the only observation there is.
        product = make_product(supermarket, price=1.99)
        assert product.historical_average_price is None

    def test_excludes_the_latest_observation(self, session, supermarket, make_product):
        product = make_product(supermarket, price=None)
        _add_observation(product, price=2.00, days_ago=60)
        _add_observation(product, price=4.00, days_ago=30)
        _add_observation(product, price=1.00, days_ago=1)  # latest, excluded from the average
        session.flush()
        assert product.historical_average_price == 3.00


class TestIsGoodDeal:
    def test_no_price_history_is_not_a_deal(self, session, supermarket, make_product):
        product = make_product(supermarket, price=1.99)
        assert product.is_good_deal is False

    def test_price_drop_of_ten_percent_or_more_is_a_deal(self, session, supermarket, make_product):
        product = make_product(supermarket, price=None)
        _add_observation(product, price=2.00, days_ago=60)
        _add_observation(product, price=2.00, days_ago=30)
        _add_observation(product, price=1.80, days_ago=1)  # exactly 10% below average of 2.00
        session.flush()
        assert product.is_good_deal is True

    def test_small_price_drop_is_not_a_deal(self, session, supermarket, make_product):
        product = make_product(supermarket, price=None)
        _add_observation(product, price=2.00, days_ago=30)
        _add_observation(product, price=1.95, days_ago=1)  # only 2.5% below average
        session.flush()
        assert product.is_good_deal is False

    def test_price_increase_is_not_a_deal(self, session, supermarket, make_product):
        product = make_product(supermarket, price=None)
        _add_observation(product, price=1.00, days_ago=30)
        _add_observation(product, price=1.50, days_ago=1)
        session.flush()
        assert product.is_good_deal is False


class TestLowSalt:
    def test_missing_salt_data_is_not_low_salt(self, make_recipe):
        # Unknown is treated as "not low salt" rather than a free pass - consistent with
        # every other data-quality gate in this codebase (e.g. missing calories).
        recipe = make_recipe(salt_g=None)
        assert recipe.low_salt is False

    def test_salt_at_or_under_threshold_is_low_salt(self, make_recipe):
        recipe = make_recipe(salt_g=LOW_SALT_MAX_G_PER_SERVING)
        assert recipe.low_salt is True

    def test_salt_over_threshold_is_not_low_salt(self, make_recipe):
        recipe = make_recipe(salt_g=LOW_SALT_MAX_G_PER_SERVING + 0.1)
        assert recipe.low_salt is False


class TestLowSaturatedFat:
    def test_missing_data_is_not_low_saturated_fat(self, make_recipe):
        recipe = make_recipe(saturates_g=None)
        assert recipe.low_saturated_fat is False

    def test_at_or_under_threshold_is_low_saturated_fat(self, make_recipe):
        recipe = make_recipe(saturates_g=LOW_SATURATED_FAT_MAX_G_PER_SERVING)
        assert recipe.low_saturated_fat is True

    def test_over_threshold_is_not_low_saturated_fat(self, make_recipe):
        recipe = make_recipe(saturates_g=LOW_SATURATED_FAT_MAX_G_PER_SERVING + 0.1)
        assert recipe.low_saturated_fat is False


class TestForeignKeyCascadeOnDelete:
    """Regression tests for a real data-corruption bug: a raw bulk Query.delete() (used
    once to purge stale Aldi products after a site redesign) bypasses SQLAlchemy's own
    ORM-level cascade="all, delete-orphan" handling entirely, since that only fires for
    session.delete() on individual objects - it left ~19,000 orphaned
    ingredient_product_match rows and ~9,000 orphaned price_observation rows pointing at
    products that no longer existed. Fixed with ondelete="CASCADE" on the foreign keys
    plus enabling SQLite's PRAGMA foreign_keys (off by default), so the database itself
    enforces this regardless of which deletion path application code takes."""

    def test_bulk_delete_of_product_cascades_to_price_observations(self, session, supermarket, make_product):
        product = make_product(supermarket, price=1.99)
        session.commit()

        session.query(Product).filter_by(id=product.id).delete()
        session.commit()

        assert session.query(PriceObservation).count() == 0

    def test_bulk_delete_of_product_cascades_to_ingredient_matches(self, session, supermarket, make_product):
        ingredient = Ingredient(name="test ingredient")
        session.add(ingredient)
        product = make_product(supermarket)
        session.add(IngredientProductMatch(ingredient=ingredient, product=product, confidence=90))
        session.commit()

        session.query(Product).filter_by(id=product.id).delete()
        session.commit()

        assert session.query(IngredientProductMatch).count() == 0
        # The ingredient itself is untouched - only its now-dangling match is gone.
        assert session.query(Ingredient).filter_by(id=ingredient.id).one_or_none() is not None

    def test_bulk_delete_by_supermarket_cascades_through_product_to_its_children(
        self, session, supermarket, make_product
    ):
        # The exact scenario that caused the real bug: filtering by supermarket_id and
        # bulk-deleting every one of that supermarket's products in one query.
        ingredient = Ingredient(name="test ingredient")
        session.add(ingredient)
        product = make_product(supermarket, price=1.99)
        session.add(IngredientProductMatch(ingredient=ingredient, product=product, confidence=90))
        session.commit()

        session.query(Product).filter_by(supermarket_id=supermarket.id).delete()
        session.commit()

        assert session.query(Product).count() == 0
        assert session.query(PriceObservation).count() == 0
        assert session.query(IngredientProductMatch).count() == 0

    def test_bulk_delete_of_product_cascades_to_audit_flags(self, session, supermarket, make_product):
        ingredient = Ingredient(name="test ingredient")
        session.add(ingredient)
        product = make_product(supermarket)
        session.add(IngredientProductAuditFlag(
            ingredient=ingredient, product=product, reason_primary="a", reason_secondary="b",
        ))
        session.commit()

        session.query(Product).filter_by(id=product.id).delete()
        session.commit()

        assert session.query(IngredientProductAuditFlag).count() == 0
