from recipescraper.spiders.archanaskitchen import _looks_non_english


class TestLooksNonEnglish:
    def test_hindi_devanagari_text_is_detected(self):
        assert _looks_non_english("कप हरा मटर बड़ा चमच्च घी और तिल का तेल")

    def test_normal_english_recipe_text_is_not_flagged(self):
        assert not _looks_non_english(
            "Green Peas Masala Recipe cup green peas, chopped onion, ginger garlic paste"
        )

    def test_a_few_accented_latin_characters_are_not_flagged(self):
        # A handful of accented characters (occasional loanwords, "crème", "café") is
        # nowhere near the same non-ASCII ratio as a genuinely different script.
        assert not _looks_non_english("Crème brûlée with a hint of café au lait")

    def test_short_text_is_never_flagged(self):
        # Below the minimum-letters threshold - not enough signal either way.
        assert not _looks_non_english("मटर")
