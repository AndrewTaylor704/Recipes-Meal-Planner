import json

import pytest

from mealplanner import recipe_enrichment as enrich_mod
from mealplanner.recipe_enrichment import (
    RecipeEnrichment,
    _extract_image_url,
    _load_cache,
    _parse_page,
    _save_cache,
    enrich_recipes,
)


class _FakeRecipe:
    def __init__(self, id, url, source="bbcgoodfood"):
        self.id = id
        self.url = url
        self.source = source


@pytest.fixture(autouse=True)
def isolated_cache_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(enrich_mod, "CACHE_DIR", tmp_path / ".recipe_cache")


class TestExtractImageUrl:
    def test_bare_string(self):
        assert _extract_image_url({"image": "https://example.com/a.jpg"}) == "https://example.com/a.jpg"

    def test_list_of_strings_picks_first(self):
        assert _extract_image_url({"image": ["https://example.com/a.jpg", "https://example.com/b.jpg"]}) == \
            "https://example.com/a.jpg"

    def test_image_object_dict(self):
        assert _extract_image_url({"image": {"@type": "ImageObject", "url": "https://example.com/a.jpg"}}) == \
            "https://example.com/a.jpg"

    def test_missing_image_returns_none(self):
        assert _extract_image_url({}) is None

    def test_empty_list_returns_none(self):
        assert _extract_image_url({"image": []}) is None


class TestParsePage:
    def test_extracts_steps_and_image(self, monkeypatch):
        monkeypatch.setattr(enrich_mod, "_download_image", lambda url: b"fake-image-bytes")
        html = """
        <html><body><script type="application/ld+json">
        {"@type": "Recipe", "name": "Test", "image": "https://example.com/a.jpg",
         "recipeInstructions": [{"@type": "HowToStep", "text": "Step one."},
                                 {"@type": "HowToStep", "text": "Step two."}]}
        </script></body></html>
        """
        result = _parse_page(html)
        assert result.steps == ["Step one.", "Step two."]
        assert result.image_bytes == b"fake-image-bytes"

    def test_no_jsonld_returns_empty_enrichment(self):
        result = _parse_page("<html><body>no recipe here</body></html>")
        assert result.steps is None
        assert result.image_bytes is None

    def test_no_image_field_skips_download(self, monkeypatch):
        called = []
        monkeypatch.setattr(enrich_mod, "_download_image", lambda url: called.append(url))
        html = """
        <script type="application/ld+json">
        {"@type": "Recipe", "name": "Test", "recipeInstructions": "Just do it."}
        </script>
        """
        result = _parse_page(html)
        assert result.steps == ["Just do it."]
        assert result.image_bytes is None
        assert called == []


class TestCacheRoundTrip:
    def test_save_then_load_returns_equivalent_enrichment(self):
        enrichment = RecipeEnrichment(steps=["a", "b"], image_bytes=b"bytes-here")
        _save_cache("https://example.com/recipe", enrichment)
        loaded = _load_cache("https://example.com/recipe")
        assert loaded.steps == ["a", "b"]
        assert loaded.image_bytes == b"bytes-here"

    def test_load_returns_none_when_never_cached(self):
        assert _load_cache("https://example.com/never-seen") is None

    def test_save_without_image_leaves_image_bytes_none_on_load(self):
        _save_cache("https://example.com/recipe", RecipeEnrichment(steps=["a"], image_bytes=None))
        loaded = _load_cache("https://example.com/recipe")
        assert loaded.steps == ["a"]
        assert loaded.image_bytes is None


class TestEnrichRecipes:
    def test_uses_cache_on_second_call_without_refetching(self, monkeypatch):
        fetch_calls = []
        monkeypatch.setattr(enrich_mod, "_fetch_via_requests", lambda url: fetch_calls.append(url) or "<html></html>")
        monkeypatch.setattr(enrich_mod, "_parse_page", lambda html: RecipeEnrichment(steps=["one step"]))

        recipe = _FakeRecipe(id=1, url="https://example.com/r1")
        enrich_recipes([recipe])
        enrich_recipes([recipe])

        assert len(fetch_calls) == 1

    def test_recipe_without_url_is_skipped(self):
        recipe = _FakeRecipe(id=1, url=None)
        assert enrich_recipes([recipe]) == {}

    def test_failed_fetch_produces_no_entry(self, monkeypatch):
        monkeypatch.setattr(enrich_mod, "_fetch_via_requests", lambda url: None)
        recipe = _FakeRecipe(id=1, url="https://example.com/r1")
        assert enrich_recipes([recipe]) == {}

    def test_selenium_source_uses_shared_driver_not_requests(self, monkeypatch):
        driver_calls = []

        class _FakeDriver:
            def get(self, url):
                driver_calls.append(url)

            page_source = "<html></html>"

            def quit(self):
                pass

        made_drivers = []

        def _make_driver():
            d = _FakeDriver()
            made_drivers.append(d)
            return d

        monkeypatch.setattr(enrich_mod, "make_headless_driver", _make_driver)
        monkeypatch.setattr(enrich_mod, "_parse_page", lambda html: RecipeEnrichment(steps=["step"]))
        requests_called = []
        monkeypatch.setattr(enrich_mod, "_fetch_via_requests", lambda url: requests_called.append(url))

        recipes = [
            _FakeRecipe(id=1, url="https://vegrecipesofindia.com/r1", source="vegrecipesofindia"),
            _FakeRecipe(id=2, url="https://vegrecipesofindia.com/r2", source="vegrecipesofindia"),
        ]
        results = enrich_recipes(recipes)

        assert len(made_drivers) == 1  # one shared driver, not one per recipe
        assert driver_calls == ["https://vegrecipesofindia.com/r1", "https://vegrecipesofindia.com/r2"]
        assert requests_called == []
        assert set(results) == {1, 2}
