from datetime import datetime, timedelta, timezone

from mealplanner.planner import (
    MAX_MEAL_CALORIES,
    MIN_MEAL_CALORIES,
    _matches_cuisine,
    _matches_cuisine_request,
    _passes_filters,
)


class TestPassesFilters:
    def test_baseline_recipe_passes(self, make_recipe):
        recipe = make_recipe()
        assert _passes_filters(recipe, None, {}) is True

    def test_disliked_recipe_excluded(self, make_recipe):
        recipe = make_recipe(is_disliked=True)
        assert _passes_filters(recipe, None, {}) is False

    def test_missing_calories_excluded(self, make_recipe):
        recipe = make_recipe(calories=None)
        assert _passes_filters(recipe, None, {}) is False

    def test_missing_serves_excluded(self, make_recipe):
        recipe = make_recipe(serves=None)
        assert _passes_filters(recipe, None, {}) is False

    def test_zero_serves_excluded(self, make_recipe):
        recipe = make_recipe(serves=0)
        assert _passes_filters(recipe, None, {}) is False

    def test_calories_below_floor_excluded(self, make_recipe):
        recipe = make_recipe(calories=MIN_MEAL_CALORIES - 1)
        assert _passes_filters(recipe, None, {}) is False

    def test_calories_at_floor_included(self, make_recipe):
        recipe = make_recipe(calories=MIN_MEAL_CALORIES)
        assert _passes_filters(recipe, None, {}) is True

    def test_calories_above_ceiling_excluded(self, make_recipe):
        recipe = make_recipe(calories=MAX_MEAL_CALORIES + 1)
        assert _passes_filters(recipe, None, {}) is False

    def test_dessert_course_excluded(self, make_recipe):
        recipe = make_recipe(courses="dinner|dessert")
        assert _passes_filters(recipe, None, {}) is False

    def test_main_course_included(self, make_recipe):
        recipe = make_recipe(courses="dinner|main-course")
        assert _passes_filters(recipe, None, {}) is True

    def test_no_courses_data_does_not_exclude(self, make_recipe):
        # A recipe with no course data at all shouldn't be penalized for missing data.
        recipe = make_recipe(courses=None)
        assert _passes_filters(recipe, None, {}) is True

    def test_within_max_total_time_included(self, make_recipe):
        recipe = make_recipe(total_time_mins=30)
        assert _passes_filters(recipe, 45, {}) is True

    def test_over_max_total_time_excluded(self, make_recipe):
        recipe = make_recipe(total_time_mins=60)
        assert _passes_filters(recipe, 45, {}) is False

    def test_missing_time_excluded_when_time_limit_set(self, make_recipe):
        recipe = make_recipe(total_time_mins=None, prep_time_mins=None, cook_time_mins=None)
        assert _passes_filters(recipe, 45, {}) is False

    def test_prep_plus_cook_used_when_total_missing(self, make_recipe):
        recipe = make_recipe(total_time_mins=None, prep_time_mins=10, cook_time_mins=20)
        assert _passes_filters(recipe, 45, {}) is True
        assert _passes_filters(recipe, 20, {}) is False

    def test_required_dietary_flag_enforced(self, make_recipe):
        veggie = make_recipe(vegetarian=True)
        meaty = make_recipe(vegetarian=False)
        assert _passes_filters(veggie, None, {"vegetarian": True}) is True
        assert _passes_filters(meaty, None, {"vegetarian": True}) is False

    def test_unset_dietary_flag_does_not_filter(self, make_recipe):
        recipe = make_recipe(vegetarian=False)
        assert _passes_filters(recipe, None, {"vegetarian": False}) is True

    def test_high_fibre_flag_enforced(self, make_recipe):
        fibrous = make_recipe(high_fibre=True)
        not_fibrous = make_recipe(high_fibre=False)
        assert _passes_filters(fibrous, None, {"high_fibre": True}) is True
        assert _passes_filters(not_fibrous, None, {"high_fibre": True}) is False

    def test_low_salt_flag_enforced_via_computed_property(self, make_recipe):
        # low_salt isn't a stored column - it's a computed property on Recipe (see
        # models.py), so this also verifies _passes_filters' generic getattr-based flag
        # check works against a property, not just a mapped column.
        low_salt_recipe = make_recipe(salt_g=1.0)
        salty_recipe = make_recipe(salt_g=4.0)
        unknown_salt_recipe = make_recipe(salt_g=None)
        assert _passes_filters(low_salt_recipe, None, {"low_salt": True}) is True
        assert _passes_filters(salty_recipe, None, {"low_salt": True}) is False
        assert _passes_filters(unknown_salt_recipe, None, {"low_salt": True}) is False

    def test_nut_free_flag_enforced(self, make_recipe):
        nut_free_recipe = make_recipe(nut_free=True)
        contains_nuts = make_recipe(nut_free=False)
        assert _passes_filters(nut_free_recipe, None, {"nut_free": True}) is True
        assert _passes_filters(contains_nuts, None, {"nut_free": True}) is False

    def test_low_saturated_fat_flag_enforced_via_computed_property(self, make_recipe):
        lean_recipe = make_recipe(saturates_g=2.0)
        rich_recipe = make_recipe(saturates_g=15.0)
        unknown_recipe = make_recipe(saturates_g=None)
        assert _passes_filters(lean_recipe, None, {"low_saturated_fat": True}) is True
        assert _passes_filters(rich_recipe, None, {"low_saturated_fat": True}) is False
        assert _passes_filters(unknown_recipe, None, {"low_saturated_fat": True}) is False

    def test_excluded_ingredient_filters_recipe(self, make_recipe):
        recipe = make_recipe(ingredients=[("lamb", 500, "g")])
        assert _passes_filters(recipe, None, {}, excluded_ingredients=["lamb"]) is False

    def test_excluded_ingredient_not_present_does_not_filter(self, make_recipe):
        recipe = make_recipe(ingredients=[("chicken", 500, "g")])
        assert _passes_filters(recipe, None, {}, excluded_ingredients=["lamb"]) is True

    def test_recently_planned_recipe_excluded_within_cooldown(self, make_recipe):
        recipe = make_recipe(last_planned_at=datetime.now(timezone.utc) - timedelta(days=5))
        assert _passes_filters(recipe, None, {}, avoid_recent_days=21) is False

    def test_recipe_planned_outside_cooldown_window_included(self, make_recipe):
        recipe = make_recipe(last_planned_at=datetime.now(timezone.utc) - timedelta(days=30))
        assert _passes_filters(recipe, None, {}, avoid_recent_days=21) is True

    def test_favourite_exempt_from_cooldown(self, make_recipe):
        recipe = make_recipe(
            last_planned_at=datetime.now(timezone.utc) - timedelta(days=1),
            is_favorite=True,
        )
        assert _passes_filters(recipe, None, {}, avoid_recent_days=21) is True

    def test_naive_last_planned_at_is_handled(self, make_recipe):
        # last_planned_at read back from SQLite via SQLAlchemy comes back timezone-naive
        # even though mark_plan_cooked() stores an aware UTC datetime - _passes_filters
        # must normalize rather than crash on the naive/aware comparison.
        naive_now = datetime.now(timezone.utc).replace(tzinfo=None)
        recipe = make_recipe(last_planned_at=naive_now - timedelta(days=5))
        assert _passes_filters(recipe, None, {}, avoid_recent_days=21) is False

    def test_avoid_recent_days_none_disables_cooldown(self, make_recipe):
        recipe = make_recipe(last_planned_at=datetime.now(timezone.utc))
        assert _passes_filters(recipe, None, {}, avoid_recent_days=None) is True

    def test_included_cuisines_hard_filter(self, make_recipe):
        indian = make_recipe(cuisine="indian")
        italian = make_recipe(cuisine="italian")
        assert _passes_filters(indian, None, {}, included_cuisines=["indian", "thai"]) is True
        assert _passes_filters(italian, None, {}, included_cuisines=["indian", "thai"]) is False

    def test_excluded_cuisines_hard_filter(self, make_recipe):
        korean = make_recipe(cuisine="korean")
        italian = make_recipe(cuisine="italian")
        assert _passes_filters(korean, None, {}, excluded_cuisines=["korean"]) is False
        assert _passes_filters(italian, None, {}, excluded_cuisines=["korean"]) is True

    def test_included_cuisines_matches_regional_variant(self, make_recipe):
        recipe = make_recipe(cuisine="North Indian")
        assert _passes_filters(recipe, None, {}, included_cuisines=["indian"]) is True

    def test_no_cuisine_filter_set_does_not_filter(self, make_recipe):
        recipe = make_recipe(cuisine="korean")
        assert _passes_filters(recipe, None, {}) is True

    def test_excluded_dietary_flags_hard_filter(self, make_recipe):
        veggie = make_recipe(vegetarian=True)
        meaty = make_recipe(vegetarian=False)
        assert _passes_filters(veggie, None, {}, excluded_dietary_flags=["vegetarian"]) is False
        assert _passes_filters(meaty, None, {}, excluded_dietary_flags=["vegetarian"]) is True

    def test_excluded_dietary_flags_checks_any_of_multiple(self, make_recipe):
        vegan = make_recipe(vegetarian=True, vegan=True)
        assert _passes_filters(vegan, None, {}, excluded_dietary_flags=["vegetarian", "vegan"]) is False

    def test_no_excluded_dietary_flags_does_not_filter(self, make_recipe):
        recipe = make_recipe(vegetarian=True)
        assert _passes_filters(recipe, None, {}) is True


class TestMatchesCuisine:
    def test_exact_cuisine_field_match(self, make_recipe):
        recipe = make_recipe(cuisine="italian")
        assert _matches_cuisine(recipe, "italian") is True

    def test_cuisine_field_is_case_insensitive(self, make_recipe):
        recipe = make_recipe(cuisine="Italian")
        assert _matches_cuisine(recipe, "italian") is True

    def test_cuisine_field_mismatch(self, make_recipe):
        recipe = make_recipe(cuisine="indian")
        assert _matches_cuisine(recipe, "italian") is False

    def test_falls_back_to_keyword_match_when_cuisine_unset(self, make_recipe):
        recipe = make_recipe(cuisine=None, title="Easy Thai green curry")
        assert _matches_cuisine(recipe, "thai") is True

    def test_keyword_fallback_checks_keywords_field_too(self, make_recipe):
        recipe = make_recipe(cuisine=None, title="Chicken traybake", keywords="thai-recipes|dinner")
        assert _matches_cuisine(recipe, "thai") is True

    def test_no_match_in_title_or_keywords(self, make_recipe):
        recipe = make_recipe(cuisine=None, title="Chicken traybake", keywords="dinner")
        assert _matches_cuisine(recipe, "thai") is False

    def test_cuisine_field_takes_priority_over_keyword_text(self, make_recipe):
        # Even if the title happens to mention a different cuisine word, a set
        # Recipe.cuisine should be authoritative rather than falling through to text match.
        recipe = make_recipe(cuisine="italian", title="Thai-inspired Italian fusion pasta")
        assert _matches_cuisine(recipe, "thai") is False

    def test_substring_match_catches_richer_regional_cuisine_strings(self, make_recipe):
        # Some scraped sources give regional strings ("North Indian") rather than the
        # bare single-word values our own cuisine_tags spider stores ("indian") - a
        # coarse "indian" keyword should still catch those.
        recipe = make_recipe(cuisine="North Indian")
        assert _matches_cuisine(recipe, "indian") is True


class TestMatchesCuisineRequest:
    def test_canonical_name_expands_to_regional_keywords(self, make_recipe):
        # The whole point of the taxonomy: a recipe tagged with a bare regional name
        # ("Punjabi") that never mentions "Indian" at all should still match when the
        # user asks for the canonical "Indian" cuisine.
        recipe = make_recipe(cuisine="Punjabi")
        assert _matches_cuisine_request(recipe, "Indian") is True

    def test_unrelated_canonical_name_does_not_match(self, make_recipe):
        recipe = make_recipe(cuisine="Punjabi")
        assert _matches_cuisine_request(recipe, "Thai") is False

    def test_non_canonical_name_falls_back_to_literal_keyword(self, make_recipe):
        # A free-form string that isn't in the taxonomy (e.g. from the CLI) should behave
        # exactly like the old single-keyword _matches_cuisine.
        recipe = make_recipe(cuisine="Fusion")
        assert _matches_cuisine_request(recipe, "fusion") is True
