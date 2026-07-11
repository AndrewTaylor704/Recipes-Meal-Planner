from mealplanner.usda_nutrition import (
    UsdaLookup,
    _grams_for_ingredient,
    _words,
    estimate_nutrition_from_usda,
    match_ingredient,
)

# A tiny two-food fixture standing in for the real ~7800-row SR Legacy dataset - onion is
# 100 kcal/100g with a "medium" bare-count portion of 110g, chicken breast is 200
# kcal/100g with a "tbsp, chopped" portion of 15g (per-food gram weight, standing in for
# how e.g. an onion's cup/tbsp/each conversions differ from any other food's).
FDC_ONION = 1
FDC_CHICKEN = 2
FDC_CHICKEN_COOKED = 3


def make_lookup() -> UsdaLookup:
    foods = {
        FDC_ONION: "Onions, raw",
        FDC_CHICKEN: "Chicken, breast, raw",
        FDC_CHICKEN_COOKED: "Chicken, breast, cooked, roasted",
    }
    food_words = {fdc_id: _words(desc) for fdc_id, desc in foods.items()}
    word_index: dict[str, list[int]] = {}
    for fdc_id, words in food_words.items():
        for word in words:
            word_index.setdefault(word, []).append(fdc_id)
    nutrients = {
        FDC_ONION: {"calories": 100.0, "protein_g": 1.0, "fat_g": 0.1, "carbs_g": 9.0, "salt_g": 0.0},
        FDC_CHICKEN: {"calories": 200.0, "protein_g": 20.0, "fat_g": 5.0, "carbs_g": 0.0, "salt_g": 0.1},
        FDC_CHICKEN_COOKED: {"calories": 165.0, "protein_g": 31.0, "fat_g": 3.6, "carbs_g": 0.0, "salt_g": 0.2},
    }
    portions = {
        FDC_ONION: [("medium (2-1/2 dia)", 110.0)],
        FDC_CHICKEN: [("tbsp, chopped", 15.0)],
        FDC_CHICKEN_COOKED: [("tbsp, chopped", 15.0)],
    }
    return UsdaLookup(foods=foods, word_index=word_index, food_words=food_words, nutrients=nutrients, portions=portions)


class TestMatchIngredient:
    def test_matches_exact_head_word(self):
        lookup = make_lookup()
        assert match_ingredient("onion", lookup) == FDC_ONION
        assert match_ingredient("chicken breast", lookup) == FDC_CHICKEN

    def test_no_match_returns_none(self):
        lookup = make_lookup()
        assert match_ingredient("aubergine", lookup) is None

    def test_head_word_must_be_in_description_not_just_overlap(self):
        # Shares the non-head word "chicken" with the chicken breast food, but its own
        # head noun "lentils" (the actual foodstuff) never appears there - must not
        # fall back to a partial match just because one word overlapped.
        lookup = make_lookup()
        assert match_ingredient("chicken lentils", lookup) is None

    def test_noise_head_word_refuses_to_match(self):
        # A leftover scraping artifact ("... onion pieces)") ending in a generic word
        # that isn't itself a foodstuff - must not guess just because "onion" is present.
        lookup = make_lookup()
        assert match_ingredient("chopped onion pieces", lookup) is None

    def test_prefers_raw_by_default(self):
        lookup = make_lookup()
        assert match_ingredient("chicken breast", lookup) == FDC_CHICKEN

    def test_prefers_cooked_when_ingredient_says_cooked(self):
        # "cooked chicken breast" (a common phrasing for leftovers/pre-cooked meat) -
        # matching this against raw chicken's nutrient data would be wrong on both
        # weight (cooking loses water mass) and nutrient density.
        lookup = make_lookup()
        assert match_ingredient("cooked chicken breast", lookup) == FDC_CHICKEN_COOKED


class TestGramsForIngredient:
    def test_mass_unit_converts_directly(self):
        lookup = make_lookup()
        assert _grams_for_ingredient(200, "g", FDC_ONION, "onion", lookup) == 200

    def test_bare_count_uses_matching_portion(self):
        lookup = make_lookup()
        assert _grams_for_ingredient(2, None, FDC_ONION, "onion", lookup) == 220.0

    def test_named_unit_uses_matching_portion(self):
        lookup = make_lookup()
        assert _grams_for_ingredient(3, "tbsp", FDC_CHICKEN, "chicken breast", lookup) == 45.0

    def test_no_matching_portion_and_no_fallback_returns_none(self):
        lookup = make_lookup()
        assert _grams_for_ingredient(1, "clove", FDC_ONION, "onion", lookup) is None

    def test_count_fallback_table_used_when_no_portion_matches(self):
        lookup = make_lookup()
        lookup.portions[FDC_ONION] = []
        assert _grams_for_ingredient(1, None, FDC_ONION, "onion", lookup) == 110

    def test_volume_unit_uses_water_density_by_default(self):
        lookup = make_lookup()
        assert _grams_for_ingredient(100, "ml", FDC_ONION, "onion", lookup) == 100.0

    def test_volume_unit_uses_ingredient_specific_density_when_known(self):
        # Olive oil (~0.92g/ml) is meaningfully less dense than water - a flat 1ml=1g
        # conversion would overstate its mass, and therefore its calorie contribution.
        lookup = make_lookup()
        assert _grams_for_ingredient(100, "ml", FDC_ONION, "olive oil", lookup) == 92.0


class TestEstimateNutritionFromUsda:
    def test_fills_missing_calories_from_ingredient_breakdown(self, session, make_recipe):
        # 200g onion (100 kcal/100g = 200 kcal) + 100g chicken breast (200 kcal/100g =
        # 200 kcal) = 400 kcal total, over 2 servings = 200 kcal/serving.
        recipe = make_recipe(
            calories=None, protein_g=None, fat_g=None, carbs_g=None, salt_g=None, saturates_g=None,
            serves=2,
            ingredients=[("onion", 200, "g"), ("chicken breast", 100, "g")],
        )

        lookup = make_lookup()
        filled, validation = estimate_nutrition_from_usda(session, lookup)

        assert recipe.calories == 200.0
        assert recipe.protein_g == 11.0  # (200*0.01 + 100*0.20) / 2
        assert recipe.nutrition_estimated is True
        assert filled["calories"] == 1
        assert validation == {}

    def test_never_overwrites_existing_value(self, session, make_recipe):
        recipe = make_recipe(
            calories=999,  # deliberately different from what USDA would compute (200)
            serves=2,
            ingredients=[("onion", 200, "g"), ("chicken breast", 100, "g")],
        )

        lookup = make_lookup()
        filled, _ = estimate_nutrition_from_usda(session, lookup)

        assert recipe.calories == 999
        assert filled["calories"] == 0

    def test_calibrates_from_known_recipes_and_validates_on_holdout(self, session, make_recipe):
        # 25 "known" recipes (comfortably over MIN_BUCKET_SAMPLE, so a bucket-specific
        # factor actually gets fit rather than falling back to an uncalibrated 1.0)
        # whose real calories are all exactly double the raw ingredient-based estimate
        # (400) - simulating the estimator's expected systematic under-estimate (no
        # cooking-yield adjustment). The calibration factor fit from these should land
        # on ~2.0, and a 26th, missing-calorie recipe with the same ingredients should
        # get filled with the *calibrated* value (800), not the raw one.
        for _ in range(25):
            make_recipe(calories=800, serves=1, ingredients=[("onion", 200, "g"), ("chicken breast", 100, "g")])
        missing = make_recipe(calories=None, serves=1, ingredients=[("onion", 200, "g"), ("chicken breast", 100, "g")])

        lookup = make_lookup()
        filled, validation = estimate_nutrition_from_usda(session, lookup)

        assert filled["calories"] == 1
        assert missing.calories == 800.0
        assert validation["calories"].calibration_factor == 2.0
        # Every known recipe has the exact same ratio, so even a held-out one is a
        # perfect calibration - mean_abs_error should be ~0, not the ~400 it would be
        # if the raw, uncalibrated estimate were compared against the real value.
        assert validation["calories"].mean_abs_error == 0.0

    def test_skips_recipe_below_min_field_coverage(self, session, make_recipe):
        # Only 1 of 3 ingredient lines matches - well under MIN_FIELD_COVERAGE.
        recipe = make_recipe(
            calories=None, serves=2,
            ingredients=[("onion", 200, "g"), ("unmatched thing", 1, None), ("also unmatched", 1, None)],
        )

        lookup = make_lookup()
        filled, _ = estimate_nutrition_from_usda(session, lookup)

        assert recipe.calories is None
        assert filled["calories"] == 0

    def test_coverage_is_weighted_by_mass_not_line_count(self, session, make_recipe):
        # Regression test: coverage used to be a plain fraction of ingredient *lines*
        # matched. Here only 1 of 2 lines matches (50%, below the old line-count-based
        # gate), but that one line (500g onion) is by far the dominant ingredient by
        # mass - a mass-weighted gate correctly recognises this recipe as well-covered
        # (500 of 510 total grams, ~98%) rather than rejecting a good candidate purely
        # because of an unmatched, near-negligible 10g garnish line.
        recipe = make_recipe(
            calories=None, serves=1,
            ingredients=[("onion", 500, "g"), ("unmatched garnish", 10, "g")],
        )

        lookup = make_lookup()
        filled, _ = estimate_nutrition_from_usda(session, lookup)

        assert recipe.calories is not None
        assert filled["calories"] == 1

    def test_coverage_rejects_when_matched_line_is_the_negligible_one(self, session, make_recipe):
        # The inverse of the above: the matched line (10g onion) is negligible next to
        # the unmatched, dominant 500g ingredient - mass-weighted coverage correctly
        # rejects this even though the same 1-of-2 lines matched.
        recipe = make_recipe(
            calories=None, serves=1,
            ingredients=[("onion", 10, "g"), ("unmatched main ingredient", 500, "g")],
        )

        lookup = make_lookup()
        filled, _ = estimate_nutrition_from_usda(session, lookup)

        assert recipe.calories is None
        assert filled["calories"] == 0

    def test_baking_and_savory_recipes_calibrate_independently(self, session, make_recipe):
        # 25 savory-course recipes biased 2x low, 25 dessert-course recipes biased 3x
        # low - if calibration were a single global factor, it would land somewhere
        # between 2x and 3x and be wrong for *both* groups. Bucketed calibration should
        # apply ~2x to a missing savory recipe and ~3x to a missing dessert recipe.
        for _ in range(25):
            make_recipe(
                calories=800, serves=1, courses="dinner|main-course",
                ingredients=[("onion", 200, "g"), ("chicken breast", 100, "g")],
            )
        for _ in range(25):
            make_recipe(
                calories=1200, serves=1, courses="dessert",
                ingredients=[("onion", 200, "g"), ("chicken breast", 100, "g")],
            )
        missing_savory = make_recipe(
            calories=None, serves=1, courses="dinner|main-course",
            ingredients=[("onion", 200, "g"), ("chicken breast", 100, "g")],
        )
        missing_dessert = make_recipe(
            calories=None, serves=1, courses="dessert",
            ingredients=[("onion", 200, "g"), ("chicken breast", 100, "g")],
        )

        lookup = make_lookup()
        estimate_nutrition_from_usda(session, lookup)

        assert missing_savory.calories == 800.0
        assert missing_dessert.calories == 1200.0

    def test_skips_recipe_with_no_serves(self, session, make_recipe):
        recipe = make_recipe(calories=None, serves=None, ingredients=[("onion", 200, "g")])

        lookup = make_lookup()
        estimate_nutrition_from_usda(session, lookup)

        assert recipe.calories is None
