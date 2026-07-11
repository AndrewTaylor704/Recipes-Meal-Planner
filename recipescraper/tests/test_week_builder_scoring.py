import random

import pytest

from mealplanner.planner import _WeekBuilder


def _builder(target_calories=650):
    return _WeekBuilder(target_calories, random.Random(1), matchable_ingredient_ids=set())


class TestScoreRatingBias:
    def test_five_star_rating_scores_higher_than_unrated(self, make_recipe):
        rated = make_recipe(calories=650, user_rating=5, ingredients=[])
        unrated = make_recipe(calories=650, user_rating=None, ingredients=[])
        builder = _builder()
        assert builder._score(rated) > builder._score(unrated)

    def test_one_star_rating_scores_lower_than_unrated(self, make_recipe):
        rated = make_recipe(calories=650, user_rating=1, ingredients=[])
        unrated = make_recipe(calories=650, user_rating=None, ingredients=[])
        builder = _builder()
        assert builder._score(rated) < builder._score(unrated)

    def test_three_star_rating_is_neutral_like_unrated(self, make_recipe):
        # 3 stars sits at the centre of the 1-5 scale, same as "no opinion yet".
        rated = make_recipe(calories=650, user_rating=3, ingredients=[])
        unrated = make_recipe(calories=650, user_rating=None, ingredients=[])
        builder = _builder()
        assert builder._score(rated) == builder._score(unrated)

    def test_five_star_matches_favourite_bonus_magnitude(self, make_recipe):
        # Both are designed to give the same +0.3 nudge, so a 5-star non-favourite and a
        # 3-star (neutral) favourite should score identically.
        five_star = make_recipe(calories=650, user_rating=5, is_favorite=False, ingredients=[])
        favourite = make_recipe(calories=650, user_rating=3, is_favorite=True, ingredients=[])
        builder = _builder()
        assert builder._score(five_star) == builder._score(favourite)


class TestScoreFavoriteBonus:
    def test_favourite_scores_higher_than_non_favourite(self, make_recipe):
        favourite = make_recipe(calories=650, is_favorite=True, ingredients=[])
        regular = make_recipe(calories=650, is_favorite=False, ingredients=[])
        builder = _builder()
        assert builder._score(favourite) > builder._score(regular)


class TestScoreBalanceBonus:
    def test_balanced_meal_scores_higher_than_unbalanced(self, make_recipe):
        balanced = make_recipe(
            calories=650, ingredients=[("chicken breast", 200, "g"), ("rice", 100, "g"), ("broccoli", 80, "g")]
        )
        protein_only = make_recipe(calories=650, ingredients=[("chicken breast", 200, "g")])
        builder = _builder()
        assert builder._score(balanced) > builder._score(protein_only)

    def test_two_categories_scores_between_one_and_three(self, make_recipe):
        one_category = make_recipe(calories=650, ingredients=[("chicken breast", 200, "g")])
        two_categories = make_recipe(calories=650, ingredients=[("chicken breast", 200, "g"), ("rice", 100, "g")])
        three_categories = make_recipe(
            calories=650, ingredients=[("chicken breast", 200, "g"), ("rice", 100, "g"), ("broccoli", 80, "g")]
        )
        builder = _builder()
        assert builder._score(one_category) < builder._score(two_categories) < builder._score(three_categories)

    def test_no_recognised_category_is_not_penalised_below_baseline(self, make_recipe):
        # A recipe whose ingredients don't match any keyword (e.g. just seasoning) still
        # gets scored - the bonus is additive from a zero baseline, not a penalty.
        no_match = make_recipe(calories=650, ingredients=[("salt", 1, "tsp"), ("black pepper", 1, "tsp")])
        builder = _builder()
        assert builder._score(no_match) == pytest.approx(-abs(650 - builder.target_calories_per_meal) / builder.target_calories_per_meal)

    def test_balance_bonus_is_smaller_than_favourite_bonus(self, make_recipe):
        # "Slightly" prioritise, per the ask - a fully balanced but non-favourite recipe
        # shouldn't outrank a favourite that happens to be less balanced.
        favourite_unbalanced = make_recipe(calories=650, is_favorite=True, ingredients=[("chicken breast", 200, "g")])
        balanced_non_favourite = make_recipe(
            calories=650, is_favorite=False,
            ingredients=[("chicken breast", 200, "g"), ("rice", 100, "g"), ("broccoli", 80, "g")],
        )
        builder = _builder()
        assert builder._score(favourite_unbalanced) > builder._score(balanced_non_favourite)


class TestScoreBuyableSaturation:
    # Regression tests: buyable used to be scored as a raw linear fraction, meaning only
    # a recipe with literally every ingredient matchable got full credit - at a smaller-
    # catalogue supermarket (Aldi) that collapsed the pool of "good" recipes to a few
    # hundred, so the same handful kept winning every plan. buyable now saturates at
    # _WeekBuilder.BUYABLE_SATURATION_THRESHOLD (80%) instead of requiring literal 100%.
    def test_80_percent_buyable_scores_same_as_100_percent(self, make_recipe):
        five = make_recipe(calories=650, ingredients=[(f"i{i}", 1, "g") for i in range(5)])
        four = make_recipe(calories=650, ingredients=[(f"j{i}", 1, "g") for i in range(4)])
        matchable_80pct = {ri.ingredient_id for ri in five.ingredients[:4]}  # 4 of 5 = 80%
        matchable_100pct = {ri.ingredient_id for ri in four.ingredients}  # 4 of 4 = 100%
        builder_80 = _WeekBuilder(650, random.Random(1), matchable_ingredient_ids=matchable_80pct)
        builder_100 = _WeekBuilder(650, random.Random(1), matchable_ingredient_ids=matchable_100pct)
        assert builder_80._score(five) == pytest.approx(builder_100._score(four))

    def test_below_saturation_threshold_still_scores_lower(self, make_recipe):
        half = make_recipe(calories=650, ingredients=[(f"k{i}", 1, "g") for i in range(4)])
        full = make_recipe(calories=650, ingredients=[("m", 1, "g")])
        matchable_50pct = {ri.ingredient_id for ri in half.ingredients[:2]}
        matchable_100pct = {ri.ingredient_id for ri in full.ingredients}
        builder_half = _WeekBuilder(650, random.Random(1), matchable_ingredient_ids=matchable_50pct)
        builder_full = _WeekBuilder(650, random.Random(1), matchable_ingredient_ids=matchable_100pct)
        assert builder_half._score(half) < builder_full._score(full)


class TestScoreRecentlyShownPenalty:
    def test_recently_shown_recipe_scores_lower(self, make_recipe):
        # Regression test: previously only recipes actually marked as cooked were ever
        # deprioritised - one merely shown in an earlier shortlist (but not selected)
        # kept resurfacing on every "Find meal options" click within the same session.
        recipe = make_recipe(calories=650, ingredients=[])
        builder_fresh = _WeekBuilder(650, random.Random(1), matchable_ingredient_ids=set())
        builder_shown = _WeekBuilder(
            650, random.Random(1), matchable_ingredient_ids=set(), recently_shown_ids={recipe.id}
        )
        assert builder_shown._score(recipe) < builder_fresh._score(recipe)
