from mealplanner.store_cupboard import classify_is_store_cupboard


class TestClassifyIsStoreCupboard:
    def test_oil_is_a_staple(self):
        assert classify_is_store_cupboard("olive oil") is True

    def test_salt_is_a_staple(self):
        assert classify_is_store_cupboard("salt") is True

    def test_dried_spice_is_a_staple(self):
        assert classify_is_store_cupboard("ground cumin") is True

    def test_stock_cube_is_a_staple(self):
        assert classify_is_store_cupboard("chicken stock cube") is True

    def test_chicken_breast_is_not_a_staple(self):
        assert classify_is_store_cupboard("chicken breast") is False

    def test_fresh_basil_is_not_a_staple(self):
        # only "dried basil" is a staple - fresh herbs are bought per-recipe
        assert classify_is_store_cupboard("fresh basil") is False
        assert classify_is_store_cupboard("basil") is False

    def test_onion_is_not_a_staple(self):
        # used constantly but still bought fresh, not kept on hand indefinitely
        assert classify_is_store_cupboard("onion") is False

    def test_case_insensitive(self):
        assert classify_is_store_cupboard("Olive Oil") is True

    def test_word_boundary_not_substring(self):
        # "salt" is a staple term, but "salted" is a different word and shouldn't match
        assert classify_is_store_cupboard("salted caramel sauce") is False
