from recipescraper.spiders.waitrose import is_seeded_category


class TestIsSeededCategory:
    def test_seeded_top_level_category_is_accepted(self):
        assert is_seeded_category("food_cupboard")

    def test_genuine_subcategory_of_a_seeded_root_is_accepted(self):
        assert is_seeded_category("fresh_and_chilled/fresh_fruit")
        assert is_seeded_category("food_cupboard/tea_coffee/tea_bags")

    def test_food_relevant_section_outside_the_original_seeds_is_still_accepted(self):
        # Regression test for a second bug found while fixing the first one: an
        # earlier version of this check required descending from SEED_CATEGORIES,
        # which would have also excluded genuinely food-relevant sections a curated
        # hub links to that were never in the original seed list -
        # "shop_by_occasion/work_from_home_lunch/soup_and_baguettes" is real food
        # (soup, baguettes, sandwiches), found live in the same crawl that also turned
        # up "shop_by_occasion/gifts/lego". The two live under the same top-level
        # section, so a strict top-level allowlist can't tell them apart - only a
        # keyword-based non-food check (shared with mealplanner.etl) can.
        assert is_seeded_category("shop_by_occasion/work_from_home_lunch/soup_and_baguettes")

    def test_unseeded_non_food_section_is_rejected(self):
        # Verified live during a real crawl, which followed links into these.
        assert not is_seeded_category("shop_by_occasion/gifts/lego")
        assert not is_seeded_category("organic_shop/beauty/hair_and_skincare")
        assert not is_seeded_category("organic_shop/baby/baby_food_and_drink")
        assert not is_seeded_category("home/newsagent_and_tobacconist/newspapers")
        assert not is_seeded_category("household")
        assert not is_seeded_category("pet")
