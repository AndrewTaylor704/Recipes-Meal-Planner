import json

import scrapy

from mealplanner.ingredient_parser import parse_ingredient

from . import _jsonld_recipe as jld
from . import _sitemap

# Great British Chefs - a large UK professional-chef recipe site (~7000 recipes across
# every cuisine, not just Indian - picked for broad general coverage, unlike the other two
# new UK sources here which are Indian-specific). The site's own recipe *browsing* pages
# are a client-rendered JS app (data fetched from api.greatbritishchefs.com, nothing in the
# static HTML), but individual recipe pages still server-render full schema.org Recipe
# JSON-LD for SEO, and there's a real per-year sitemap of every recipe URL
# (sitemap-<year>-recipes.xml, 2011-present) - so recipe pages are reachable without ever
# touching their JS app or private API.
#
# recipeIngredient/recipeInstructions are a completely standard flat shape; the only site-
# specific quirk is "@type": ["Article", "Recipe"] instead of a bare "Recipe" string,
# handled generically in _jsonld_recipe.extract_recipe_jsonld().
#
# Some recipes carry a "DailyLimitApplies"/tiered membershipTier marker (a metered soft
# paywall for anonymous readers on their own site UI) but still serve the complete
# recipeIngredient/recipeInstructions in the page's own server-rendered JSON-LD regardless
# of tier - the same data Google's crawler indexes for their recipe rich-results.
SITEMAP_INDEX_URL = "https://www.greatbritishchefs.com/sitemap.xml"


class GreatBritishChefsSpider(scrapy.Spider):
    name = "greatbritishchefs"
    allowed_domains = ["greatbritishchefs.com"]
    custom_settings = {
        "FEEDS": {"greatbritishchefs.csv": {"format": "csv", "overwrite": True}},
        "CONCURRENT_REQUESTS": 8,
        "USER_AGENT": jld.HONEST_USER_AGENT,
        "DOWNLOAD_DELAY": 0.5,
    }

    async def start(self):
        yield scrapy.Request(SITEMAP_INDEX_URL, callback=self.parse_sitemap_index)

    def parse_sitemap_index(self, response):
        for loc in _sitemap.extract_locs(response.text):
            if "-recipes.xml" in loc:
                yield scrapy.Request(loc, callback=self.parse_recipe_sitemap)

    def parse_recipe_sitemap(self, response):
        for loc in _sitemap.extract_locs(response.text):
            yield scrapy.Request(loc, callback=self.parse_recipe)

    def parse_recipe(self, response):
        recipe = jld.extract_recipe_jsonld(response)
        if recipe is None:
            self.logger.warning("No Recipe JSON-LD found for %s, skipping", response.url)
            return

        ingredients = [self.parse_ingredient_line(line) for line in recipe.get("recipeIngredient", [])]
        method = jld.extract_instructions(recipe.get("recipeInstructions"))
        category_text = recipe.get("recipeCategory") or ""

        diet_flags = {
            "vegetarian": False, "vegan": False, "healthy": False, "high_protein": False,
            "low_calorie": False, "low_fat": False, "freezable": False, "low_sugar": False,
            "gluten_free": False, "easily_doubled": False, "easily_halved": False,
            "high_fibre": False, "dairy_free": False, "egg_free": False, "keto": False,
            "low_carb": False, "nut_free": False,
        }
        diet_flags.update(jld.diet_flags_from_suitable_for_diet(recipe.get("suitableForDiet")))

        yield {
            "title": recipe.get("name"),
            "difficulty": None,
            "calories": None,
            "protein_g": None,
            "fat_g": None,
            "carbs_g": None,
            "salt_g": None,
            "saturates_g": None,
            "serves": jld.parse_serves(recipe.get("recipeYield")),
            "rating": "",
            "courses": jld.guess_courses(recipe.get("name"), category_text),
            "keywords": "",
            "cuisine": jld.clean_cuisine(recipe.get("recipeCuisine")),
            **diet_flags,
            "prep_time": jld.duration_to_minutes(recipe.get("prepTime")),
            "cook_time": jld.duration_to_minutes(recipe.get("cookTime")),
            "total_time": "",
            "method": (method or "").replace(",", ""),
            "recipe_url": response.url,
            "ingredients_json": json.dumps(ingredients),
        }

    @staticmethod
    def parse_ingredient_line(raw_line):
        parsed = parse_ingredient(raw_line)
        quantity_text = f"{parsed.quantity or ''} {parsed.unit or ''}".strip()
        return {"quantity_text": quantity_text, "name": parsed.name, "note": ""}
