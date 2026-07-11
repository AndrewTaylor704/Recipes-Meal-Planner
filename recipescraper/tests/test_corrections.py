from mealplanner.corrections import record_correction
from mealplanner.models import Ingredient, IngredientProductCorrection, IngredientProductMatch


class TestRecordCorrection:
    def test_deletes_the_bad_match_immediately(self, session, supermarket, make_product):
        ingredient = Ingredient(name="sugar")
        session.add(ingredient)
        product = make_product(supermarket, name="Actileaf No Sugars Oat Drink")
        session.add(IngredientProductMatch(ingredient=ingredient, product=product, confidence=90.0))
        session.commit()

        record_correction(session, ingredient.id, product.id)

        assert ingredient.product_matches == []

    def test_records_a_correction_row(self, session, supermarket, make_product):
        ingredient = Ingredient(name="sugar")
        session.add(ingredient)
        product = make_product(supermarket, name="Actileaf No Sugars Oat Drink")
        session.commit()

        record_correction(session, ingredient.id, product.id)

        correction = session.query(IngredientProductCorrection).one()
        assert correction.ingredient_id == ingredient.id
        assert correction.product_id == product.id
        assert correction.suggested_ingredient_id is None

    def test_flagging_without_a_suggestion_does_not_create_a_new_match(self, session, supermarket, make_product):
        ingredient = Ingredient(name="sugar")
        session.add(ingredient)
        product = make_product(supermarket, name="Actileaf No Sugars Oat Drink")
        session.commit()

        record_correction(session, ingredient.id, product.id, suggested_ingredient_name=None)

        assert session.query(IngredientProductMatch).count() == 0

    def test_suggested_ingredient_gets_an_immediate_confidence_100_match(self, session, supermarket, make_product):
        ingredient = Ingredient(name="sugar")
        session.add(ingredient)
        product = make_product(supermarket, name="Actileaf No Sugars Oat Drink")
        session.commit()

        record_correction(session, ingredient.id, product.id, suggested_ingredient_name="oat drink")

        match = session.query(IngredientProductMatch).one()
        assert match.ingredient.name == "oat drink"
        assert match.product_id == product.id
        assert match.confidence == 100.0

    def test_suggested_ingredient_reuses_an_existing_ingredient_by_name(self, session, supermarket, make_product):
        ingredient = Ingredient(name="sugar")
        existing_oat_drink = Ingredient(name="oat drink")
        session.add_all([ingredient, existing_oat_drink])
        product = make_product(supermarket, name="Actileaf No Sugars Oat Drink")
        session.commit()

        record_correction(session, ingredient.id, product.id, suggested_ingredient_name="Oat Drink")

        match = session.query(IngredientProductMatch).one()
        assert match.ingredient_id == existing_oat_drink.id
        assert session.query(Ingredient).filter_by(name="oat drink").count() == 1

    def test_re_flagging_the_same_pair_updates_rather_than_duplicates(self, session, supermarket, make_product):
        ingredient = Ingredient(name="sugar")
        session.add(ingredient)
        product = make_product(supermarket, name="Actileaf No Sugars Oat Drink")
        session.commit()

        record_correction(session, ingredient.id, product.id, suggested_ingredient_name="oat")
        record_correction(session, ingredient.id, product.id, suggested_ingredient_name="oat drink")

        assert session.query(IngredientProductCorrection).count() == 1
        correction = session.query(IngredientProductCorrection).one()
        assert correction.suggested_ingredient.name == "oat drink"
