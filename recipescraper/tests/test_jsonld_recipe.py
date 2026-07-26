from scrapy.http import HtmlResponse

from recipescraper.spiders import _jsonld_recipe as jld


class TestDurationToMinutes:
    def test_hours_and_minutes(self):
        assert jld.duration_to_minutes("PT1H30M") == 90

    def test_minutes_only(self):
        assert jld.duration_to_minutes("PT45M") == 45

    def test_hours_only(self):
        assert jld.duration_to_minutes("PT2H") == 120

    def test_none_returns_none(self):
        assert jld.duration_to_minutes(None) is None

    def test_malformed_returns_none(self):
        assert jld.duration_to_minutes("not a duration") is None

    def test_hhmmss_clock_format(self):
        # harighotra.co.uk publishes prepTime/cookTime as "HH:MM:SS" instead of ISO8601.
        assert jld.duration_to_minutes("00:30:00") == 30
        assert jld.duration_to_minutes("01:15:00") == 75

    def test_hhmmss_malformed_returns_none(self):
        assert jld.duration_to_minutes("00:30") is None


class TestNutritionNumber:
    def test_extracts_leading_number(self):
        assert jld.nutrition_number("281 kcal") == 281.0

    def test_decimal_number(self):
        assert jld.nutrition_number("9.5 g") == 9.5

    def test_none_returns_none(self):
        assert jld.nutrition_number(None) is None

    def test_empty_string_returns_none(self):
        assert jld.nutrition_number("") is None

    def test_no_number_returns_none(self):
        assert jld.nutrition_number("unknown") is None


class TestSodiumToSaltG:
    def test_converts_milligrams_to_grams_via_standard_factor(self):
        # 519mg sodium x 2.5 / 1000 = 1.2975g salt
        assert jld.sodium_to_salt_g("519 mg") == 1.3

    def test_none_returns_none(self):
        assert jld.sodium_to_salt_g(None) is None


class TestParseServes:
    def test_plain_int(self):
        assert jld.parse_serves(1) == 1

    def test_plain_string(self):
        assert jld.parse_serves("4") == 4

    def test_string_with_extra_text(self):
        assert jld.parse_serves("Serves 4") == 4

    def test_list_takes_first_element(self):
        assert jld.parse_serves(["4", "4 people"]) == 4

    def test_empty_list_returns_none(self):
        assert jld.parse_serves([]) is None

    def test_none_returns_none(self):
        assert jld.parse_serves(None) is None


class TestCleanCuisine:
    def test_bare_string(self):
        assert jld.clean_cuisine("Thai") == "Thai"

    def test_list_takes_first_element(self):
        assert jld.clean_cuisine(["North Indian", "Punjabi"]) == "North Indian"

    def test_strips_trailing_recipes_suffix(self):
        assert jld.clean_cuisine("North Indian Recipes") == "North Indian"
        assert jld.clean_cuisine("Continental Recipe") == "Continental"

    def test_none_returns_none(self):
        assert jld.clean_cuisine(None) is None

    def test_empty_list_returns_none(self):
        assert jld.clean_cuisine([]) is None


class TestExtractInstructions:
    def test_plain_string_passthrough(self):
        assert jld.extract_instructions("Do the thing.") == "Do the thing."

    def test_flat_list_of_howto_steps(self):
        instructions = [
            {"@type": "HowToStep", "text": "Step one."},
            {"@type": "HowToStep", "text": "Step two."},
        ]
        assert jld.extract_instructions(instructions) == "Step one. Step two."

    def test_nested_howto_sections(self):
        instructions = [
            {"@type": "HowToSection", "name": "Prep", "itemListElement": [
                {"@type": "HowToStep", "text": "Chop onions."},
                {"@type": "HowToStep", "text": "Mince garlic."},
            ]},
            {"@type": "HowToStep", "text": "Combine and cook."},
        ]
        assert jld.extract_instructions(instructions) == "Chop onions. Mince garlic. Combine and cook."

    def test_empty_or_none_returns_empty_string(self):
        assert jld.extract_instructions(None) == ""
        assert jld.extract_instructions([]) == ""

    def test_step_without_text_is_skipped(self):
        instructions = [{"@type": "HowToStep", "name": "no text field here"}]
        assert jld.extract_instructions(instructions) == ""


class TestExtractInstructionSteps:
    def test_plain_string_becomes_single_step(self):
        assert jld.extract_instruction_steps("Do the thing.") == ["Do the thing."]

    def test_preserves_step_boundaries_unlike_extract_instructions(self):
        # The whole point of this function: callers that want a real numbered list (the
        # PDF export) need the steps kept separate, not flattened into one paragraph.
        instructions = [
            {"@type": "HowToStep", "text": "Step one."},
            {"@type": "HowToStep", "text": "Step two."},
        ]
        assert jld.extract_instruction_steps(instructions) == ["Step one.", "Step two."]

    def test_nested_howto_sections_flatten_to_a_flat_step_list(self):
        instructions = [
            {"@type": "HowToSection", "name": "Prep", "itemListElement": [
                {"@type": "HowToStep", "text": "Chop onions."},
                {"@type": "HowToStep", "text": "Mince garlic."},
            ]},
            {"@type": "HowToStep", "text": "Combine and cook."},
        ]
        assert jld.extract_instruction_steps(instructions) == [
            "Chop onions.", "Mince garlic.", "Combine and cook.",
        ]

    def test_empty_or_none_returns_empty_list(self):
        assert jld.extract_instruction_steps(None) == []
        assert jld.extract_instruction_steps([]) == []

    def test_empty_string_returns_empty_list(self):
        assert jld.extract_instruction_steps("") == []

    def test_outer_howtostep_wrapping_itemlistelement_flattens(self):
        # harighotra.co.uk wraps its whole method in a single outer HowToStep (not a
        # HowToSection) that has no "text" of its own, just an itemListElement of the
        # real steps - the wrapper's own @type shouldn't matter, only whether it carries
        # itemListElement.
        instructions = [{
            "@type": "HowToStep", "name": "method",
            "itemListElement": [
                {"@type": "HowToStep", "position": 1, "text": "Soak the chickpeas."},
                {"@type": "HowToStep", "position": 2, "text": "Drain and simmer."},
            ],
        }]
        assert jld.extract_instruction_steps(instructions) == ["Soak the chickpeas.", "Drain and simmer."]


class TestExtractRecipeJsonld:
    def _response(self, ld_json_body):
        html = f'<html><head><script type="application/ld+json">{ld_json_body}</script></head></html>'
        return HtmlResponse(url="https://example.com/recipe", body=html, encoding="utf-8")

    def test_bare_recipe_type_string(self):
        recipe = self._response('{"@type": "Recipe", "name": "Test"}')
        assert jld.extract_recipe_jsonld(recipe) == {"@type": "Recipe", "name": "Test"}

    def test_type_as_list_containing_recipe(self):
        # greatbritishchefs.com publishes a combined Article+Recipe object:
        # "@type": ["Article", "Recipe"].
        recipe = self._response('{"@type": ["Article", "Recipe"], "name": "Test"}')
        assert recipe is not None
        result = jld.extract_recipe_jsonld(recipe)
        assert result["name"] == "Test"

    def test_type_as_list_without_recipe_returns_none(self):
        recipe = self._response('{"@type": ["Article", "WebPage"], "name": "Test"}')
        assert jld.extract_recipe_jsonld(recipe) is None

    def test_no_ld_json_returns_none(self):
        response = HtmlResponse(url="https://example.com/recipe", body="<html></html>", encoding="utf-8")
        assert jld.extract_recipe_jsonld(response) is None


class TestDietFlagsFromSuitableForDiet:
    def test_bare_enum_name(self):
        assert jld.diet_flags_from_suitable_for_diet("VegetarianDiet") == {"vegetarian": True}

    def test_full_schema_org_url(self):
        assert jld.diet_flags_from_suitable_for_diet("https://schema.org/VeganDiet") == {"vegan": True}

    def test_list_of_multiple_diets(self):
        result = jld.diet_flags_from_suitable_for_diet(["VegetarianDiet", "GlutenFreeDiet"])
        assert result == {"vegetarian": True, "gluten_free": True}

    def test_unrecognised_enum_maps_to_nothing(self):
        assert jld.diet_flags_from_suitable_for_diet("HalalDiet") == {}

    def test_none_returns_empty_dict(self):
        assert jld.diet_flags_from_suitable_for_diet(None) == {}


class TestGuessCourses:
    def test_drink_keyword_detected(self):
        assert jld.guess_courses("Mango Juice", "") == "drinks"

    def test_dessert_keyword_detected(self):
        assert jld.guess_courses("Chocolate Barfi", "Dessert") == "dessert"

    def test_no_keyword_match_defaults_to_dinner(self):
        assert jld.guess_courses("Chicken Curry", "Main Course") == "dinner|main-course"

    def test_snack_category_detected(self):
        assert jld.guess_courses("Paneer Tikka", "Snacks") == "snack"

    def test_multiple_matches_are_combined(self):
        result = jld.guess_courses("Chocolate Cake with Coffee", "")
        assert "cake" in result
        assert "drinks" in result
