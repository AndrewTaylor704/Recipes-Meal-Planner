from recipescraper.spiders.sainsburys import is_seeded_category


class TestIsSeededCategory:
    def test_genuine_subcategory_of_a_seeded_root_is_accepted(self):
        assert is_seeded_category("fruit-and-vegetables/fresh-fruit/c:54321")
        assert is_seeded_category("bakery/bread/c:11111")

    def test_food_relevant_section_outside_the_original_seeds_is_still_accepted(self):
        # Same reasoning as waitrose.py's equivalent test - a strict "must descend
        # from SEED_CATEGORIES" rule would also exclude genuinely food-relevant
        # sections a curated hub links to that were never in the original seed list.
        assert is_seeded_category("meal-deals/lunch-on-the-go/c:98765")

    def test_non_food_section_is_rejected(self):
        # Regression test - same bug class as waitrose.py: a curated food hub page
        # cross-links to unrelated, non-food top-level sections (gifts, beauty,
        # newsagent) that a bare URL-shape regex can't distinguish from a genuine
        # subcategory.
        assert not is_seeded_category("gifts/lego/c:99999")
        assert not is_seeded_category("beauty/hair-and-skincare/c:88888")
        assert not is_seeded_category("baby-and-toddler/nappies/c:77777")
        assert not is_seeded_category("household/c:66666")
        assert not is_seeded_category("toiletries-and-health/c:55555")
