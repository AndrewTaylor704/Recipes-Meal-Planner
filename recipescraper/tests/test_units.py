import pytest

from mealplanner.units import Quantity, format_quantity, packs_required, parse_ingredient_quantity, parse_product_size


class TestParseProductSize:
    def test_multipack(self):
        q = parse_product_size("4x200g")
        assert q.dimension == "g"
        assert q.amount == 800

    def test_multipack_with_spaces(self):
        q = parse_product_size("2 x 500 ml")
        assert q.dimension == "ml"
        assert q.amount == 1000

    def test_single_weight(self):
        q = parse_product_size("Morrisons British Salted Butter 250g")
        assert q.dimension == "g"
        assert q.amount == 250

    def test_kg_converts_to_grams(self):
        q = parse_product_size("1.5kg")
        assert q.dimension == "g"
        assert q.amount == 1500

    def test_litres_convert_to_ml(self):
        q = parse_product_size("2l")
        assert q.dimension == "ml"
        assert q.amount == 2000

    def test_count_pack(self):
        q = parse_product_size("6 per pack")
        assert q.dimension == "count"
        assert q.amount == 6

    def test_no_recognizable_size_defaults_to_one_count(self):
        q = parse_product_size("Free Range Eggs")
        assert q.dimension == "count"
        assert q.amount == 1

    def test_none_input(self):
        q = parse_product_size(None)
        assert q.dimension == "count"
        assert q.amount == 1

    def test_empty_string_input(self):
        q = parse_product_size("")
        assert q.dimension == "count"
        assert q.amount == 1

    def test_reversed_count_notation(self):
        # Regression test: found live on Sainsbury's products where no distinct
        # `size` field was ever scraped and the product's own name (which puts the
        # count after "x", not before it) is used as a size-text fallback instead -
        # the digit-first _SIZE_COUNT_RE alone can't match this ordering at all,
        # silently defaulting to "1 count" and causing a 2x-over-buy when a plan
        # needed N of the item and bought N *packs* of what was actually a 2-pack.
        q = parse_product_size("Sainsbury's Sweet Gem Lettuce x2")
        assert q.dimension == "count"
        assert q.amount == 2

    def test_digit_first_count_still_preferred_over_reversed(self):
        # "2x" (digit before "x") should still hit the more specific _SIZE_COUNT_RE
        # rather than the reversed fallback - both would agree here, but this guards
        # against a future regex change silently flipping the priority.
        q = parse_product_size("2x 250g")
        assert q.dimension == "g"

    def test_pack_of_n_notation(self):
        q = parse_product_size("Pack of 2")
        assert q.dimension == "count"
        assert q.amount == 2

    def test_spelled_out_multipack_words(self):
        assert parse_product_size("Tesco Little Gem Lettuce Twin Pack").amount == 2
        assert parse_product_size("Double Pack").amount == 2
        assert parse_product_size("Triple Pack").amount == 3
        assert parse_product_size("Four Pack").amount == 4

    def test_each_notation(self):
        q = parse_product_size("2 Each")
        assert q.dimension == "count"
        assert q.amount == 2

    def test_hyphenated_pack_notation(self):
        q = parse_product_size("Kellogg's Breakfast Cereal Variety Pack 16-pack")
        assert q.dimension == "count"
        assert q.amount == 16

    def test_abbreviated_pack_notation_no_space(self):
        assert parse_product_size("7 Days 5pk Croissants").amount == 5
        assert parse_product_size("Oven Roasting Bags Jumbo 2pk").amount == 2


class TestParseIngredientQuantity:
    def test_mass_unit(self):
        q = parse_ingredient_quantity(140.0, "g")
        assert q.dimension == "g"
        assert q.amount == 140

    def test_volume_unit(self):
        q = parse_ingredient_quantity(1.0, "l")
        assert q.dimension == "ml"
        assert q.amount == 1000

    def test_no_unit_is_treated_as_count(self):
        q = parse_ingredient_quantity(2.0, None)
        assert q.dimension == "count"
        assert q.amount == 2

    def test_unconvertible_unit_like_tbsp_is_treated_as_count(self):
        q = parse_ingredient_quantity(2.0, "tbsp")
        assert q.dimension == "count"
        assert q.amount == 2

    def test_spelled_out_mass_units_convert(self):
        # Regression test: mealplanner.ingredient_parser.UNITS already recognised these
        # spelled-out words (kept them out of the ingredient's own name), but this
        # dict never learned to convert them, so they silently fell back to a bare
        # "count of 1" instead of a real weight.
        assert parse_ingredient_quantity(500.0, "gram").amount == 500
        assert parse_ingredient_quantity(1.0, "kilo").amount == 1000
        assert parse_ingredient_quantity(2.0, "kilograms").amount == 2000

    def test_spelled_out_volume_units_convert(self):
        q = parse_ingredient_quantity(1.0, "litre")
        assert q.dimension == "ml"
        assert q.amount == 1000

    def test_missing_quantity_defaults_to_one(self):
        q = parse_ingredient_quantity(None, None)
        assert q.amount == 1
        assert q.dimension == "count"

    def test_known_bare_count_produce_converts_to_average_weight(self):
        # Regression test: 84% of "carrot" RecipeIngredient rows have no unit at all
        # ("2 carrots"), but every matched carrot product at every supermarket is
        # sold by weight - without this conversion, packs_required() sees a
        # dimension mismatch and silently buys exactly 1 pack regardless of how many
        # are actually needed, discarding the real aggregate demand entirely.
        q = parse_ingredient_quantity(10, None, "carrot")
        assert q.dimension == "g"
        assert q.amount == 600

    def test_unknown_bare_count_ingredient_still_falls_back_to_count(self):
        q = parse_ingredient_quantity(2.0, None, "saffron")
        assert q.dimension == "count"
        assert q.amount == 2

    def test_ingredient_name_is_case_insensitive(self):
        q = parse_ingredient_quantity(2, None, "Carrot")
        assert q.dimension == "g"

    def test_explicit_unit_takes_priority_over_average_weight_lookup(self):
        # "500g carrots" should use the real 500g, not 2 x average-weight - the
        # average-weight conversion only ever applies when there's no unit at all.
        q = parse_ingredient_quantity(500, "g", "carrot")
        assert q.dimension == "g"
        assert q.amount == 500

    def test_average_weight_lookup_matches_by_word_subset_not_exact_string(self):
        # Regression test: an ingredient name varies a lot in the wild ("garlic
        # cloves" plural, "garlic cloves, minced" with a prep note, "red chilli" with
        # a colour prefix) while still clearly being the same food a table entry
        # covers - an exact-string lookup missed all of these.
        assert parse_ingredient_quantity(3, None, "garlic cloves").amount == 15
        assert parse_ingredient_quantity(2, None, "garlic cloves, minced").amount == 10
        assert parse_ingredient_quantity(2, None, "red chilli").amount == 20

    def test_more_specific_multi_word_key_preferred_over_generic_single_word_key(self):
        # "green onion" (2 words, ~15g each) must win over the generic "onion" entry
        # (1 word, ~110g each) for the same ingredient name - these are genuinely
        # different weights, not just spelling variants of the same food.
        q = parse_ingredient_quantity(4, None, "green onions")
        assert q.amount == 60  # 4 x 15g, not 4 x 110g

    def test_oes_plural_singularizes_correctly_for_lookup(self):
        # Regression test: naive "-s" stripping turns "tomatoes" into "tomatoe" (not
        # "tomato"), silently missing the table's "tomato" entry entirely and falling
        # back to bare count - the same "-oes" plural mealplanner.etl's own
        # _singularize already specifically handles for scoring, replicated here.
        q = parse_ingredient_quantity(3, None, "ripe tomatoes")
        assert q.dimension == "g"
        assert q.amount == 369  # 3 x 123g

    def test_bare_cardamom_and_herb_bunch_entries(self):
        assert parse_ingredient_quantity(4, None, "green cardamoms").amount == pytest.approx(0.8)
        assert parse_ingredient_quantity(1, None, "fresh coriander").amount == 30


class TestPacksRequired:
    def test_exact_multiple_needs_no_leftover(self):
        packs, leftover = packs_required(Quantity(500, "g"), Quantity(250, "g"))
        assert packs == 2
        assert leftover == 0

    def test_rounds_up_to_next_whole_pack(self):
        packs, leftover = packs_required(Quantity(600, "g"), Quantity(250, "g"))
        assert packs == 3
        assert leftover == pytest.approx(150)

    def test_needing_less_than_one_pack_still_buys_one(self):
        packs, leftover = packs_required(Quantity(50, "g"), Quantity(250, "g"))
        assert packs == 1
        assert leftover == pytest.approx(200)

    def test_mismatched_dimensions_falls_back_to_one_pack_unknown_waste(self):
        packs, leftover = packs_required(Quantity(3, "count"), Quantity(250, "g"))
        assert packs == 1
        assert leftover is None

    def test_zero_or_negative_pack_size_falls_back_to_one_pack(self):
        packs, leftover = packs_required(Quantity(500, "g"), Quantity(0, "g"))
        assert packs == 1
        assert leftover is None


class TestFormatQuantity:
    def test_grams_below_1kg_shown_as_is(self):
        assert format_quantity(600, "g") == "600g"

    def test_grams_at_or_above_1kg_switch_to_kg(self):
        assert format_quantity(1500, "g") == "1.5kg"
        assert format_quantity(1000, "g") == "1kg"

    def test_ml_below_1l_shown_as_is(self):
        assert format_quantity(250, "ml") == "250ml"

    def test_ml_at_or_above_1l_switch_to_l(self):
        assert format_quantity(2000, "ml") == "2l"

    def test_count_shown_as_plain_number(self):
        assert format_quantity(10, "count") == "10"
        assert format_quantity(2.5, "count") == "2.5"
