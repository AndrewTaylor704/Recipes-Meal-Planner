from mealplanner.meal_balance import classify_balance


class TestClassifyBalance:
    def test_all_three_categories_present(self):
        names = ["chicken breast", "basmati rice", "broccoli"]
        assert classify_balance(names) == {"protein", "carbs", "veg"}

    def test_protein_only(self):
        assert classify_balance(["chicken breast"]) == {"protein"}

    def test_carbs_only(self):
        assert classify_balance(["spaghetti"]) == {"carbs"}

    def test_veg_only(self):
        assert classify_balance(["broccoli", "spinach"]) == {"veg"}

    def test_none_match_returns_empty_set(self):
        assert classify_balance(["salt", "olive oil", "black pepper"]) == set()

    def test_case_insensitive(self):
        assert classify_balance(["CHICKEN BREAST", "BASMATI RICE"]) == {"protein", "carbs"}

    def test_vegetarian_protein_sources_count_as_protein(self):
        assert classify_balance(["tofu", "chickpeas", "lentils"]) == {"protein"}

    def test_substring_match_within_longer_ingredient_name(self):
        assert classify_balance(["2 skinless chicken breast fillets, diced"]) == {"protein"}

    def test_chickpeas_does_not_false_positive_on_peas(self):
        # "chickpeas" contains the substring "peas" but is not the vegetable pea - only
        # the "chickpea"/"chickpeas" protein keyword should match.
        assert classify_balance(["tin of chickpeas"]) == {"protein"}

    def test_eggplant_does_not_false_positive_on_egg(self):
        # "eggplant" starts with "egg" but isn't the protein - it's in VEG_KEYWORDS
        # under its own name instead.
        assert classify_balance(["eggplant"]) == {"veg"}

    def test_black_pepper_does_not_false_positive_as_vegetable(self):
        # The spice, not a bell/red/green pepper - no bare "pepper" keyword exists.
        assert classify_balance(["1 tsp black pepper"]) == set()

    def test_bell_pepper_is_recognised_as_vegetable(self):
        assert classify_balance(["1 red bell pepper, sliced"]) == {"veg"}
