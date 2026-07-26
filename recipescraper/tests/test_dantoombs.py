from recipescraper.spiders.dantoombs import _is_section_heading


class TestIsSectionHeading:
    def test_all_caps_heading_detected(self):
        assert _is_section_heading("FOR THE SAUCE") is True
        assert _is_section_heading("FOR THE FIRST MARINADE") is True

    def test_normal_ingredient_not_detected(self):
        assert _is_section_heading("700g boneless, skinless chicken breasts") is False

    def test_single_word_ingredient_not_falsely_flagged(self):
        # A bare unit-like word ("2 tbsp") or single all-caps abbreviation shouldn't be
        # a realistic recipeIngredient entry, but check the boundary anyway - the
        # implementation only cares about the *whole* stripped line being uppercase.
        assert _is_section_heading("Salt") is False

    def test_whitespace_padded_heading_still_detected(self):
        assert _is_section_heading("  FOR THE SAUCE  ") is True
