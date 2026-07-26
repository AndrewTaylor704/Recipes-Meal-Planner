from scrapy.http import HtmlResponse

from recipescraper.spiders.harighotra import _extract_recipe_lenient


def _response(ld_json_body):
    html = f'<html><head><script type="application/ld+json">{ld_json_body}</script></head></html>'
    return HtmlResponse(url="https://www.harighotra.co.uk/test-recipe", body=html, encoding="utf-8")


class TestExtractRecipeLenient:
    def test_well_formed_json_still_works(self):
        recipe = _extract_recipe_lenient(_response('{"@type": "Recipe", "name": "Test"}'))
        assert recipe == {"@type": "Recipe", "name": "Test"}

    def test_tolerates_literal_newline_inside_string_value(self):
        # harighotra.co.uk's descriptions contain real linebreaks instead of escaped \n,
        # which a strict json.loads() rejects with "Invalid control character".
        body = '{"@type": "Recipe", "name": "Test", "description": "Line one\nLine two"}'
        recipe = _extract_recipe_lenient(_response(body))
        assert recipe["description"] == "Line one\nLine two"

    def test_tolerates_stray_trailing_character_after_closing_brace(self):
        # Some pages append a stray character (e.g. a colon) right after the JSON object,
        # apparently a templating artifact - the balanced-brace scan should stop at the
        # real closing brace and ignore anything after it.
        body = '{"@type": "Recipe", "name": "Test"}:\n'
        recipe = _extract_recipe_lenient(_response(body))
        assert recipe == {"@type": "Recipe", "name": "Test"}

    def test_non_recipe_type_returns_none(self):
        recipe = _extract_recipe_lenient(_response('{"@type": "WebPage", "name": "Test"}'))
        assert recipe is None

    def test_no_ld_json_returns_none(self):
        response = HtmlResponse(url="https://www.harighotra.co.uk/test-recipe", body="<html></html>", encoding="utf-8")
        assert _extract_recipe_lenient(response) is None

    def test_unrecoverably_broken_json_returns_none(self):
        recipe = _extract_recipe_lenient(_response('{"@type": "Recipe", "name": }'))
        assert recipe is None
