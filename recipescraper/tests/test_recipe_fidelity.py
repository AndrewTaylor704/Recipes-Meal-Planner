from mealplanner.recipe_fidelity import (
    _extract_live_method,
    check_recipe_fidelity,
    sample_recipes_stratified_by_source,
    similarity,
)


class TestSampleRecipesStratifiedBySource:
    def test_small_source_not_drowned_out_by_large_source(self, session, make_recipe):
        for i in range(50):
            make_recipe(source="bigsource", title=f"big {i}")
        make_recipe(source="smallsource", title="only one")
        session.commit()

        sample = sample_recipes_stratified_by_source(session, per_source=3, seed=0)

        sources = {r.source for r in sample}
        assert "smallsource" in sources
        assert "bigsource" in sources

    def test_source_with_fewer_than_per_source_yields_all_of_it(self, session, make_recipe):
        make_recipe(source="tinysource", title="only one")
        session.commit()

        sample = sample_recipes_stratified_by_source(session, per_source=5, seed=0)

        tiny = [r for r in sample if r.source == "tinysource"]
        assert len(tiny) == 1

    def test_per_source_cap_is_respected(self, session, make_recipe):
        for i in range(10):
            make_recipe(source="somesource", title=f"recipe {i}")
        session.commit()

        sample = sample_recipes_stratified_by_source(session, per_source=3, seed=0)

        assert len([r for r in sample if r.source == "somesource"]) == 3


class TestSimilarity:
    def test_identical_text_scores_one(self):
        assert similarity("Chop the onion. Fry it.", "Chop the onion. Fry it.") == 1.0

    def test_whitespace_and_case_differences_dont_matter(self):
        assert similarity("Chop the onion.  Fry it.", "chop the onion. fry it.") == 1.0

    def test_comma_stripping_barely_affects_score(self):
        # Every spider strips commas from its own stored `method` before saving -
        # never a real fidelity problem, so the score should stay comfortably above
        # the match threshold.
        assert similarity("Chop the onion finely and fry it", "Chop the onion, finely, and fry it.") > 0.9

    def test_genuinely_different_text_scores_low(self):
        assert similarity("Chop the onion. Fry it.", "Preheat the oven to 200C and roast the chicken.") < 0.5

    def test_none_handled_gracefully(self):
        assert similarity(None, None) == 1.0
        assert similarity("something", None) < 1.0


class TestExtractLiveMethod:
    def test_bbcgoodfood_uses_css_based_extraction(self):
        html = """
        <html><body>
        <div class="method-steps__list-item">
            <div class="editor-content">Chop, the onion.</div>
        </div>
        <div class="method-steps__list-item">
            <div class="editor-content">Fry it, gently.</div>
        </div>
        </body></html>
        """
        method = _extract_live_method("bbcgoodfood", html)
        assert method == "Chop the onion. Fry it gently."

    def test_generic_jsonld_source(self):
        html = """
        <html><head><script type="application/ld+json">
        {"@type": "Recipe", "name": "Test", "recipeInstructions": [
            {"@type": "HowToStep", "text": "Step one."},
            {"@type": "HowToStep", "text": "Step two."}
        ]}
        </script></head></html>
        """
        method = _extract_live_method("jamieoliver", html)
        assert method == "Step one. Step two."

    def test_harighotra_uses_lenient_extraction(self):
        # A literal newline inside the description would break a strict json.loads -
        # the lenient parser has to be used for this source specifically.
        html = (
            '<html><head><script type="application/ld+json">'
            '{"@type": "Recipe", "name": "Test", "description": "Line one\nLine two", '
            '"recipeInstructions": [{"@type": "HowToStep", "text": "Do it."}]}'
            "</script></head></html>"
        )
        method = _extract_live_method("harighotra", html)
        assert method == "Do it."

    def test_no_recipe_data_returns_none(self):
        assert _extract_live_method("jamieoliver", "<html></html>") is None


class TestCheckRecipeFidelity:
    def test_no_method_stored_short_circuits_without_fetching(self, make_recipe, monkeypatch):
        recipe = make_recipe(method=None)

        def _boom(*args, **kwargs):
            raise AssertionError("should not have tried to fetch")

        monkeypatch.setattr("mealplanner.recipe_fidelity._fetch_html", _boom)
        result = check_recipe_fidelity(recipe)
        assert result["verdict"] == "no_method_stored"

    def test_fetch_failure_reported(self, make_recipe, monkeypatch):
        recipe = make_recipe(method="Some method.")
        monkeypatch.setattr("mealplanner.recipe_fidelity._fetch_html", lambda url, source, driver=None: None)
        result = check_recipe_fidelity(recipe)
        assert result["verdict"] == "fetch_failed"

    def test_matching_live_page_reported_as_match(self, make_recipe, monkeypatch):
        recipe = make_recipe(method="Chop the onion. Fry it.")
        monkeypatch.setattr("mealplanner.recipe_fidelity._fetch_html", lambda url, source, driver=None: "<html>ok</html>")
        monkeypatch.setattr(
            "mealplanner.recipe_fidelity._extract_live_method", lambda source, html: "Chop the onion. Fry it."
        )
        result = check_recipe_fidelity(recipe)
        assert result["verdict"] == "match"
        assert result["similarity"] == 1.0

    def test_rewritten_live_method_reported_as_mismatch(self, make_recipe, monkeypatch):
        recipe = make_recipe(method="Chop the onion. Fry it.")
        monkeypatch.setattr("mealplanner.recipe_fidelity._fetch_html", lambda url, source, driver=None: "<html>ok</html>")
        monkeypatch.setattr(
            "mealplanner.recipe_fidelity._extract_live_method",
            lambda source, html: "Preheat the oven to 200C and roast the chicken for an hour.",
        )
        result = check_recipe_fidelity(recipe)
        assert result["verdict"] == "mismatch"

    def test_could_not_extract_live_reported(self, make_recipe, monkeypatch):
        recipe = make_recipe(method="Chop the onion.")
        monkeypatch.setattr("mealplanner.recipe_fidelity._fetch_html", lambda url, source, driver=None: "<html>ok</html>")
        monkeypatch.setattr("mealplanner.recipe_fidelity._extract_live_method", lambda source, html: None)
        result = check_recipe_fidelity(recipe)
        assert result["verdict"] == "could_not_extract_live"
