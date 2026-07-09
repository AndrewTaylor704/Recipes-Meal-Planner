import random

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
