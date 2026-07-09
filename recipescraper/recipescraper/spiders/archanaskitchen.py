import json

import scrapy

from mealplanner.ingredient_parser import parse_ingredient

from . import _jsonld_recipe as jld
from . import _sitemap

# Archana's Kitchen is India's largest recipe platform (world cuisines too, not just
# Indian) and publishes a single flat sitemap.xml rather than a WordPress-style sitemap
# index - every page is listed directly (~8000 under /recipe/, plus category/tag/
# collection/article pages we don't want), so this filters to the /recipe/ path instead
# of trying every URL. Structured recipe data is schema.org Recipe JSON-LD - see
# _jsonld_recipe.py.
SITEMAP_URL = "https://www.archanaskitchen.com/sitemap.xml"


class ArchanasKitchenSpider(scrapy.Spider):
    name = "archanaskitchen"
    allowed_domains = ["archanaskitchen.com"]
    custom_settings = {
        "FEEDS": {"archanaskitchen.csv": {"format": "csv", "overwrite": True}},
        "CONCURRENT_REQUESTS": 8,
        "DOWNLOAD_DELAY": 0.5,
    }

    async def start(self):
        yield scrapy.Request(SITEMAP_URL, callback=self.parse_sitemap)

    def parse_sitemap(self, response):
        for loc in _sitemap.extract_locs(response.text):
            if "/recipe/" in loc:
                yield scrapy.Request(loc, callback=self.parse_recipe)

    def parse_recipe(self, response):
        recipe = jld.extract_recipe_jsonld(response)
        if recipe is None:
            self.logger.warning("No Recipe JSON-LD found for %s, skipping", response.url)
            return

        nutrition = recipe.get("nutrition") or {}
        ingredients = [self.parse_ingredient_line(line) for line in recipe.get("recipeIngredient", [])]
        method = jld.extract_instructions(recipe.get("recipeInstructions"))
        category = recipe.get("recipeCategory")
        category_text = " ".join(category) if isinstance(category, list) else (category or "")
        keywords = [k.strip() for k in (recipe.get("keywords") or "").split(",") if k.strip()]

        # No per-recipe diet classification beyond schema.org's optional suitableForDiet
        # (present on some but not all recipes) - unmentioned flags default False rather
        # than guessed at, same convention as jamieoliver.py.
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
            "calories": jld.nutrition_number(nutrition.get("calories")),
            "protein_g": jld.nutrition_number(nutrition.get("proteinContent")),
            "fat_g": jld.nutrition_number(nutrition.get("fatContent")),
            "carbs_g": jld.nutrition_number(nutrition.get("carbohydrateContent")),
            "salt_g": jld.sodium_to_salt_g(nutrition.get("sodiumContent")),
            "saturates_g": jld.nutrition_number(nutrition.get("saturatedFatContent")),
            "serves": jld.parse_serves(recipe.get("recipeYield")),
            "rating": "",
            "courses": jld.guess_courses(recipe.get("name"), category_text),
            "keywords": "|".join(keywords),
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
