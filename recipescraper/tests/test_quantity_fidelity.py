from mealplanner.models import IngredientProductMatch
from mealplanner.quantity_fidelity import (
    check_ingredient_dimension_coverage,
    check_product_size_parsing,
    sample_ingredients_by_frequency,
    sample_products_stratified_by_supermarket,
)


class TestCheckProductSizeParsing:
    def test_still_unrecognised_multipack_phrasing_flagged(self, session, supermarket, make_product):
        # "multipack of 6" isn't recognised by any of parse_product_size's current
        # patterns - exactly the kind of still-unknown gap this check exists to
        # surface, distinct from confirming already-fixed cases (those belong in
        # test_units.py, not here).
        product = make_product(supermarket, name="Yogurt multipack of 6", size="multipack of 6")
        flag = check_product_size_parsing(product)
        assert flag is not None
        assert flag["product_name"] == product.name

    def test_single_item_size_not_flagged(self, session, supermarket, make_product):
        # "1 Each"/"1 Pack" is a genuinely correct single-item product, not a missed
        # multipack - flagging it would just be noise.
        product = make_product(supermarket, name="Free Range Egg", size="1 Each")
        assert check_product_size_parsing(product) is None

    def test_already_recognised_multipack_notation_not_flagged(self, session, supermarket, make_product):
        # "x2" IS recognised (see mealplanner.units' reversed-count regex) - this
        # guards against a future regression there silently going unnoticed by this
        # check (it would start flagging cases it shouldn't).
        product = make_product(supermarket, name="Sainsbury's Sweet Gem Lettuce x2", size="Sainsbury's Sweet Gem Lettuce x2")
        assert check_product_size_parsing(product) is None

    def test_genuinely_unclear_size_not_flagged(self, session, supermarket, make_product):
        # No digit or pack-like word at all - genuinely nothing to suggest this is a
        # multipack, so not worth flagging for review.
        product = make_product(supermarket, name="Free Range Eggs", size=None)
        assert check_product_size_parsing(product) is None

    def test_properly_parsed_weight_not_flagged(self, session, supermarket, make_product):
        product = make_product(supermarket, name="Carrots 500g", size="500g")
        assert check_product_size_parsing(product) is None


class TestSampleProductsStratifiedBySupermarket:
    def test_every_supermarket_represented(self, session, make_product):
        from mealplanner.models import Supermarket

        sm_a = Supermarket(slug="a", name="A")
        sm_b = Supermarket(slug="b", name="B")
        session.add_all([sm_a, sm_b])
        session.flush()
        for i in range(20):
            make_product(sm_a, name=f"a product {i}")
        make_product(sm_b, name="only b product")
        session.commit()

        sample = sample_products_stratified_by_supermarket(session, per_supermarket=3, seed=0)

        supermarket_ids = {p.supermarket_id for p in sample}
        assert sm_a.id in supermarket_ids
        assert sm_b.id in supermarket_ids


class TestSampleIngredientsByFrequency:
    def test_ranks_by_bare_count_usage(self, session, make_recipe):
        make_recipe(ingredients=[("carrot", 2, None)])
        make_recipe(ingredients=[("carrot", 3, None)])
        make_recipe(ingredients=[("saffron", 1, None)])
        session.commit()

        top = sample_ingredients_by_frequency(session, top_n=10)

        names = [i.name for i in top]
        assert names.index("carrot") < names.index("saffron")

    def test_ingredients_only_used_with_a_unit_excluded(self, session, make_recipe):
        make_recipe(ingredients=[("flour", 200, "g")])
        session.commit()

        top = sample_ingredients_by_frequency(session, top_n=10)

        assert "flour" not in [i.name for i in top]


class TestCheckIngredientDimensionCoverage:
    def test_flags_ingredient_needing_average_weight_entry(self, session, supermarket, make_recipe, make_product):
        recipe = make_recipe(ingredients=[("turnip", 2, None)])
        ingredient = recipe.ingredients[0].ingredient
        product = make_product(supermarket, name="Turnips 500g", size="500g")
        session.add(IngredientProductMatch(ingredient=ingredient, product=product, confidence=90))
        session.commit()

        report = check_ingredient_dimension_coverage(session, ingredient)

        assert report["needs_average_weight_entry"] is True
        assert report["product_dimensions"] == ["g"]

    def test_ingredient_already_in_average_weight_table_not_flagged(self, session, supermarket, make_recipe, make_product):
        recipe = make_recipe(ingredients=[("carrot", 2, None)])
        ingredient = recipe.ingredients[0].ingredient
        product = make_product(supermarket, name="Carrots 500g", size="500g")
        session.add(IngredientProductMatch(ingredient=ingredient, product=product, confidence=90))
        session.commit()

        report = check_ingredient_dimension_coverage(session, ingredient)

        assert report["has_average_weight_entry"] is True
        assert report["needs_average_weight_entry"] is False

    def test_count_based_products_not_flagged(self, session, supermarket, make_recipe, make_product):
        recipe = make_recipe(ingredients=[("gem lettuce", 2, None)])
        ingredient = recipe.ingredients[0].ingredient
        product = make_product(supermarket, name="Gem Lettuce 2 Pack", size="2 per pack")
        session.add(IngredientProductMatch(ingredient=ingredient, product=product, confidence=90))
        session.commit()

        report = check_ingredient_dimension_coverage(session, ingredient)

        assert report["needs_average_weight_entry"] is False
        assert report["product_dimensions"] == ["count"]

    def test_no_matches_at_all_not_flagged(self, session, make_recipe):
        recipe = make_recipe(ingredients=[("unicorn tears", 2, None)])
        ingredient = recipe.ingredients[0].ingredient
        session.commit()

        report = check_ingredient_dimension_coverage(session, ingredient)

        assert report["needs_average_weight_entry"] is False
        assert report["product_dimensions"] == []
