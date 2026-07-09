import pytest

from mealplanner.units import Quantity, packs_required, parse_ingredient_quantity, parse_product_size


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

    def test_missing_quantity_defaults_to_one(self):
        q = parse_ingredient_quantity(None, None)
        assert q.amount == 1
        assert q.dimension == "count"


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
