from mealplanner.shopping_categories import AISLE_ORDER, classify_aisle


class TestClassifyAisle:
    def test_frozen_category_wins_regardless_of_ingredient_name(self):
        # "peas" alone gives no hint this specific product is the frozen version -
        # only the product's own category tells us that.
        assert classify_aisle("peas", "frozen-food") == "Frozen"
        assert classify_aisle("peas", "frozen_food") == "Frozen"

    def test_drinks_category_recognised_across_supermarket_spellings(self):
        assert classify_aisle("cola", "soft-drinks-tea-coffee") == "Drinks"
        assert classify_aisle("red wine", "beer-wine-spirits") == "Drinks"

    def test_produce_keywords(self):
        assert classify_aisle("carrot", "fresh-food") == "Fruit & Veg"
        assert classify_aisle("red onion", None) == "Fruit & Veg"
        assert classify_aisle("spring onion", None) == "Fruit & Veg"

    def test_meat_and_fish_keywords(self):
        assert classify_aisle("chicken breast", "fresh-food") == "Meat & Fish"
        assert classify_aisle("salmon fillet", None) == "Meat & Fish"

    def test_dairy_keywords(self):
        assert classify_aisle("cheddar cheese", "chilled-food") == "Dairy, Eggs & Chilled"
        assert classify_aisle("whole eggs", None) == "Dairy, Eggs & Chilled"

    def test_bakery_keywords(self):
        assert classify_aisle("sourdough bread", "food-cupboard") == "Bakery"
        assert classify_aisle("naan bread", None) == "Bakery"

    def test_herbs_and_spices_keywords(self):
        assert classify_aisle("ground cumin", None) == "Herbs & Spices"
        assert classify_aisle("fresh coriander", None) == "Herbs & Spices"

    def test_store_cupboard_signal_wins_over_produce_word_when_tinned(self):
        # "tinned tomatoes" should land in Store Cupboard, not Fruit & Veg, even
        # though "tomato" itself is a produce keyword.
        assert classify_aisle("tinned tomatoes", None) == "Store Cupboard"
        assert classify_aisle("dried chickpeas", None) == "Store Cupboard"

    def test_plain_tomato_still_fruit_and_veg(self):
        assert classify_aisle("tomato", None) == "Fruit & Veg"

    def test_nut_butter_is_store_cupboard_not_dairy(self):
        # Regression test: "butter" alone is a Dairy keyword, but "peanut butter" is
        # a shelf-stable store-cupboard item, not dairy - found live via a real
        # generated shopping list.
        assert classify_aisle("peanut butter", None) == "Store Cupboard"
        assert classify_aisle("almond butter", None) == "Store Cupboard"

    def test_plain_butter_still_dairy(self):
        assert classify_aisle("butter", None) == "Dairy, Eggs & Chilled"

    def test_genuinely_unclassifiable_ingredient_falls_back_to_store_cupboard(self):
        assert classify_aisle("xyz unknown ingredient", None) == "Store Cupboard"

    def test_bakery_category_hint_used_when_no_ingredient_keyword_matches(self):
        assert classify_aisle("something unusual", "bakery-cakes") == "Bakery"

    def test_aisle_order_covers_every_returned_aisle(self):
        # Every aisle classify_aisle can ever return must have a defined position in
        # the shop-walk order, or a caller sorting by AISLE_ORDER would silently drop
        # or misplace that group.
        possible_aisles = {
            classify_aisle(name, cat)
            for name in ["carrot", "chicken", "cheese", "bread", "cumin", "flour", "peas", "cola", "xyz"]
            for cat in [None, "frozen-food", "drinks", "bakery"]
        }
        assert possible_aisles <= set(AISLE_ORDER)
