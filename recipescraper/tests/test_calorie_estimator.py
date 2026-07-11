from mealplanner.calorie_estimator import estimate_missing_nutrition


class TestEstimateMissingNutrition:
    def test_fills_missing_calories_from_weighted_similar_neighbours(self, session, make_recipe):
        # Missing recipe is 1/3 a(100g) + 1/3 b(100g) + 1/3 c(100g) by mass. Cosine
        # similarity of uniform-mass proportion vectors reduces to
        # |shared ingredients| / sqrt(|A| * |B|):
        #   known1 {a,b,c} (identical composition)      -> cos = 3/sqrt(3*3) = 1.0
        #   known2 {a,b}                                -> cos = 2/sqrt(3*2) = 0.8165
        #   known3 {a}                                  -> cos = 1/sqrt(3*1) = 0.5774
        # weighted average = (1.0*300 + 0.8165*600 + 0.5774*900) / (1.0+0.8165+0.5774)
        #                   = 547.0
        make_recipe(calories=300, ingredients=[("a", 100, "g"), ("b", 100, "g"), ("c", 100, "g")])
        make_recipe(calories=600, ingredients=[("a", 100, "g"), ("b", 100, "g")])
        make_recipe(calories=900, ingredients=[("a", 100, "g")])
        missing = make_recipe(calories=None, ingredients=[("a", 100, "g"), ("b", 100, "g"), ("c", 100, "g")])

        filled = estimate_missing_nutrition(session)

        assert filled["calories"] == 1
        assert missing.calories == 547.0
        assert missing.nutrition_estimated is True

    def test_does_not_estimate_with_fewer_than_min_neighbours(self, session, make_recipe):
        # Only 2 qualifying neighbours (MIN_NEIGHBOURS is 3).
        make_recipe(calories=300, ingredients=[("a", 100, "g"), ("b", 100, "g"), ("c", 100, "g")])
        make_recipe(calories=600, ingredients=[("a", 100, "g"), ("b", 100, "g")])
        missing = make_recipe(calories=None, ingredients=[("a", 100, "g"), ("b", 100, "g"), ("c", 100, "g")])

        estimate_missing_nutrition(session)

        assert missing.calories is None
        assert missing.nutrition_estimated is False

    def test_does_not_estimate_below_min_similarity(self, session, make_recipe):
        # Each "neighbour" shares only 1 ingredient out of many by mass - well under
        # MIN_SIMILARITY (cosine of a 1-shared-ingredient overlap among 21 total each
        # is ~1/21, nowhere near the 0.5 threshold).
        padding = [(f"filler{i}", 100, "g") for i in range(20)]
        for _ in range(3):
            make_recipe(calories=500, ingredients=[("a", 100, "g")] + padding)
        missing = make_recipe(
            calories=None, ingredients=[("a", 100, "g")] + [(f"other{i}", 100, "g") for i in range(20)]
        )

        estimate_missing_nutrition(session)

        assert missing.calories is None

    def test_does_not_overwrite_existing_value(self, session, make_recipe):
        make_recipe(calories=300, ingredients=[("a", 100, "g"), ("b", 100, "g"), ("c", 100, "g")])
        make_recipe(calories=600, ingredients=[("a", 100, "g"), ("b", 100, "g")])
        make_recipe(calories=900, ingredients=[("a", 100, "g")])
        already_known = make_recipe(
            calories=650, ingredients=[("a", 100, "g"), ("b", 100, "g"), ("c", 100, "g")]
        )

        estimate_missing_nutrition(session)

        assert already_known.calories == 650
        assert already_known.nutrition_estimated is False

    def test_estimates_available_fields_independently(self, session, make_recipe):
        # Neighbours have calories known but protein_g unset - calories should fill in,
        # protein_g should be left alone rather than estimated from zero real neighbours.
        make_recipe(calories=300, protein_g=None, ingredients=[("a", 100, "g"), ("b", 100, "g"), ("c", 100, "g")])
        make_recipe(calories=600, protein_g=None, ingredients=[("a", 100, "g"), ("b", 100, "g")])
        make_recipe(calories=900, protein_g=None, ingredients=[("a", 100, "g")])
        missing = make_recipe(
            calories=None, protein_g=None, ingredients=[("a", 100, "g"), ("b", 100, "g"), ("c", 100, "g")]
        )

        filled = estimate_missing_nutrition(session)

        assert missing.calories == 547.0
        assert missing.protein_g is None
        assert filled["calories"] == 1
        assert filled["protein_g"] == 0

    def test_mutually_missing_recipes_do_not_estimate_each_other(self, session, make_recipe):
        # Two recipes share ingredients with each other but neither has a real,
        # source-provided calorie value - estimates must only ever be grounded in
        # genuine data, so neither should end up with a fabricated value borrowed from
        # the other.
        a = make_recipe(calories=None, ingredients=[("x", 100, "g"), ("y", 100, "g")])
        b = make_recipe(calories=None, ingredients=[("x", 100, "g"), ("y", 100, "g")])

        estimate_missing_nutrition(session)

        assert a.calories is None
        assert b.calories is None

    def test_recipe_with_no_ingredients_is_skipped_without_error(self, session, make_recipe):
        make_recipe(calories=300, ingredients=[("a", 100, "g"), ("b", 100, "g"), ("c", 100, "g")])
        no_ingredients = make_recipe(calories=None, ingredients=[])

        estimate_missing_nutrition(session)  # should not raise

        assert no_ingredients.calories is None

    def test_no_recipes_missing_anything_is_a_noop(self, session, make_recipe):
        make_recipe(calories=650, ingredients=[("a", 100, "g")])

        filled = estimate_missing_nutrition(session)

        assert all(count == 0 for count in filled.values())

    def test_recipe_with_only_zero_quantity_ingredients_is_skipped_without_error(self, session, make_recipe):
        # A mass vector normalizes by total grams - a recipe whose every ingredient
        # quantity is unparsed/zero has nothing to build a vector from at all.
        no_mass = make_recipe(calories=None, ingredients=[("a", 0, "g")])

        estimate_missing_nutrition(session)  # should not raise

        assert no_mass.calories is None

    def test_finds_candidates_via_shared_ingredient_despite_many_unique_ones(self, session, make_recipe):
        # Regression test: candidate generation blocks on a recipe's rarest ingredients
        # only (for performance - see BLOCKING_INGREDIENTS_PER_RECIPE = 6), but an
        # ingredient unique to just one recipe (common with messy scraped names, e.g. a
        # one-off artifact) is *maximally* rare while being completely useless for
        # finding candidates - with more than 6 of them, naively blocking on "rarest
        # first" would fill every slot with these before ever considering "b", the one
        # ingredient actually shared with other recipes, leaving zero real candidates.
        # Each unique ingredient is given a trivial 1g mass so it can't be the dominant
        # driver of the *similarity score* either - this test is specifically about
        # candidate generation, not scoring.
        unique_padding = [(f"onlyhere{i}", 1, "g") for i in range(10)]
        for _ in range(3):
            make_recipe(calories=400, ingredients=[("b", 1000, "g")])
        missing = make_recipe(calories=None, ingredients=[("b", 1000, "g")] + unique_padding)

        estimate_missing_nutrition(session)

        assert missing.calories is not None

    def test_similar_proportions_score_higher_than_different_proportions(self, session, make_recipe):
        # Both neighbours use the same two ingredients as the target, but "same_ratio"
        # matches the target's roughly-equal split while "different_ratio" is
        # overwhelmingly dominated by "b" - similarity should favour the former even
        # though both share the identical *set* of ingredients (a plain Jaccard-over-sets
        # comparison, the previous design, couldn't distinguish these two at all).
        make_recipe(calories=100, ingredients=[("a", 500, "g"), ("b", 10, "g")])
        make_recipe(calories=100, ingredients=[("a", 500, "g"), ("b", 10, "g")])
        make_recipe(calories=100, ingredients=[("a", 500, "g"), ("b", 10, "g")])
        make_recipe(calories=900, ingredients=[("a", 10, "g"), ("b", 500, "g")])
        make_recipe(calories=900, ingredients=[("a", 10, "g"), ("b", 500, "g")])
        make_recipe(calories=900, ingredients=[("a", 10, "g"), ("b", 500, "g")])
        missing = make_recipe(calories=None, ingredients=[("a", 480, "g"), ("b", 20, "g")])

        estimate_missing_nutrition(session)

        # Heavily weighted toward the 100-calorie, similar-proportion group rather than
        # landing near the midpoint (500) a proportion-blind method would produce.
        assert missing.calories < 300
