from mealplanner.match_coverage import coverage_by_source, sample_unmatched_stratified_by_source
from mealplanner.models import Ingredient, IngredientProductMatch, Product


class TestCoverageBySource:
    def test_reports_total_unmatched_and_rate_per_source(self, session, supermarket, make_product, make_recipe):
        matched_product = make_product(supermarket, name="Onions")
        matched_ingredient = Ingredient(name="onion")
        session.add(matched_ingredient)
        session.flush()
        session.add(IngredientProductMatch(ingredient=matched_ingredient, product=matched_product, confidence=90))

        make_recipe(
            source="testsource",
            ingredients=[("onion", 1, None), ("some unmatchable thing", 1, None)],
        )
        session.commit()

        coverage = coverage_by_source(session)

        assert coverage["testsource"]["total_used"] == 2
        assert coverage["testsource"]["unmatched"] == 1
        assert coverage["testsource"]["rate"] == 0.5

    def test_two_sources_reported_independently(self, session, supermarket, make_product, make_recipe):
        make_recipe(source="sourcea", ingredients=[("thing a", 1, None)])
        make_recipe(source="sourceb", ingredients=[("thing b", 1, None)])
        session.commit()

        coverage = coverage_by_source(session)

        assert coverage["sourcea"]["unmatched"] == 1
        assert coverage["sourceb"]["unmatched"] == 1

    def test_ingredient_used_by_multiple_recipes_counted_once(
        self, session, supermarket, make_product, make_recipe,
    ):
        make_recipe(source="testsource", ingredients=[("shared thing", 1, None)])
        make_recipe(source="testsource", ingredients=[("shared thing", 1, None)])
        session.commit()

        coverage = coverage_by_source(session)

        assert coverage["testsource"]["total_used"] == 1
        assert coverage["testsource"]["unmatched"] == 1


class TestSampleUnmatchedStratifiedBySource:
    def test_small_source_not_drowned_out_by_large_source(self, session, supermarket, make_product, make_recipe):
        make_recipe(
            source="bigsource",
            ingredients=[(f"big unmatched thing {i}", 1, None) for i in range(100)],
        )
        make_recipe(source="smallsource", ingredients=[("small unmatched thing", 1, None)])
        session.commit()

        sample = sample_unmatched_stratified_by_source(session, target_total=2, seed=0)

        sources = {source for source, _ in sample}
        assert "smallsource" in sources
        assert "bigsource" in sources

    def test_source_exhausted_before_its_share_yields_all_of_it(
        self, session, supermarket, make_product, make_recipe,
    ):
        make_recipe(
            source="bigsource",
            ingredients=[(f"big unmatched thing {i}", 1, None) for i in range(100)],
        )
        make_recipe(source="tinysource", ingredients=[("only unmatched thing", 1, None)])
        session.commit()

        sample = sample_unmatched_stratified_by_source(session, target_total=50, seed=0)

        tiny_count = sum(1 for source, _ in sample if source == "tinysource")
        assert tiny_count == 1
        assert len(sample) == 50

    def test_matched_ingredients_excluded_from_sample(self, session, supermarket, make_product, make_recipe):
        matched_product = make_product(supermarket, name="Onions")
        matched_ingredient = Ingredient(name="onion")
        session.add(matched_ingredient)
        session.flush()
        session.add(IngredientProductMatch(ingredient=matched_ingredient, product=matched_product, confidence=90))
        make_recipe(source="testsource", ingredients=[("onion", 1, None), ("unmatchable thing", 1, None)])
        session.commit()

        sample = sample_unmatched_stratified_by_source(session, target_total=10, seed=0)

        names = {name for _, name in sample}
        assert "onion" not in names
        assert "unmatchable thing" in names

    def test_no_unmatched_ingredients_returns_empty_list(self, session, supermarket, make_product, make_recipe):
        matched_product = make_product(supermarket, name="Onions")
        matched_ingredient = Ingredient(name="onion")
        session.add(matched_ingredient)
        session.flush()
        session.add(IngredientProductMatch(ingredient=matched_ingredient, product=matched_product, confidence=90))
        make_recipe(source="testsource", ingredients=[("onion", 1, None)])
        session.commit()

        sample = sample_unmatched_stratified_by_source(session, target_total=10, seed=0)

        assert sample == []
