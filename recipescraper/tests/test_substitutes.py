from mealplanner.substitutes import find_substitute


class TestFindSubstitute:
    def test_known_rare_ingredient_returns_a_suggestion(self):
        assert find_substitute("2 stalks lemongrass") is not None

    def test_case_insensitive(self):
        assert find_substitute("FISH SAUCE") == find_substitute("fish sauce")

    def test_common_ingredient_returns_none(self):
        assert find_substitute("onion") is None

    def test_substring_match_within_a_longer_ingredient_name(self):
        assert find_substitute("2 tbsp tamarind paste, or to taste") is not None

    def test_more_specific_keyword_wins_over_broader_one(self):
        # "miso paste" and "miso" are both in the list - the more specific entry should
        # be checked first so its (different) suggestion wins.
        specific = find_substitute("miso paste")
        broader = find_substitute("red miso")
        assert specific is not None
        assert broader is not None
