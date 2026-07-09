from mealplanner.time_inference import infer_times_from_method


class TestInferTimesFromMethod:
    def test_none_method_returns_none_none(self):
        assert infer_times_from_method(None) == (None, None)

    def test_empty_method_returns_none_none(self):
        assert infer_times_from_method("") == (None, None)

    def test_nan_float_method_returns_none_none(self):
        # A missing "method" cell comes back from pandas as NaN (a float), not None -
        # and bool(float('nan')) is True, so this must be checked explicitly rather
        # than relying on `not method` alone (regression: crashed with TypeError on a
        # real jamieoliver.csv row missing its method text).
        assert infer_times_from_method(float("nan")) == (None, None)

    def test_cook_verb_duration_is_attributed_to_cook(self):
        prep, cook = infer_times_from_method("Fry the onions for 5 minutes until soft.")
        assert cook == 5
        assert prep is None

    def test_prep_verb_duration_is_attributed_to_prep(self):
        prep, cook = infer_times_from_method("Chill the dough for 2 hours before rolling.")
        assert prep == 120
        assert cook is None

    def test_range_duration_is_averaged(self):
        prep, cook = infer_times_from_method("Roast for 20-30 minutes until golden.")
        assert cook == 25

    def test_hours_converted_to_minutes(self):
        prep, cook = infer_times_from_method("Marinate for 1 hour in the fridge.")
        assert prep == 60

    def test_multiple_cook_mentions_are_summed(self):
        method = "Fry the onions for 5 minutes. Then simmer for 20 minutes until thick."
        prep, cook = infer_times_from_method(method)
        assert cook == 25

    def test_mixed_prep_and_cook_mentions(self):
        method = "Chill the pastry for 30 minutes. Bake for 45 minutes until golden."
        prep, cook = infer_times_from_method(method)
        assert prep == 30
        assert cook == 45

    def test_duration_with_no_nearby_verb_is_ignored(self):
        # No cook/prep verb anywhere near "10 minutes", so it shouldn't be attributed to
        # either bucket at all.
        prep, cook = infer_times_from_method("Serve within 10 minutes of plating.")
        assert prep is None
        assert cook is None

    def test_no_duration_mentions_returns_none_none(self):
        prep, cook = infer_times_from_method("Season with salt and pepper to taste.")
        assert prep is None
        assert cook is None
