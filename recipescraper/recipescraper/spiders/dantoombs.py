import json

import scrapy

from mealplanner.ingredient_parser import parse_ingredient

from . import _jsonld_recipe as jld

# Dan Toombs (ex-"The Curry Guy" - that domain is now dead/parked) blogs at dantoombs.com,
# "For Those About To Cook" - a small family recipe blog covering all sorts of food, not
# just Indian, so unlike the other UK-Indian sources here this one is deliberately scoped
# to just the "bir" (British Indian Restaurant) category via the WP REST API rather than
# the whole site - his specialism and the reason this source is worth having at all.
# Standard WordPress/Yoast + a recipe-card plugin (MediaVine Create) publishing normal
# ISO8601-duration Recipe JSON-LD, so no quirks to work around here.
POSTS_API_URL = "https://dantoombs.com/wp-json/wp/v2/posts?categories=2415&per_page=100&_fields=link"


def _is_section_heading(raw_ingredient_line):
    """A recipe-card plugin quirk on this site: sub-headings like "FOR THE SAUCE" are
    published as bare, all-caps recipeIngredient entries rather than real HowToSection
    labels - detected and filtered out rather than mis-parsed as an ingredient."""
    return raw_ingredient_line.strip().isupper()


class DanToombsSpider(scrapy.Spider):
    name = "dantoombs"
    allowed_domains = ["dantoombs.com"]
    custom_settings = {
        "FEEDS": {"dantoombs.csv": {"format": "csv", "overwrite": True}},
        "CONCURRENT_REQUESTS": 4,
        "USER_AGENT": jld.HONEST_USER_AGENT,
        "DOWNLOAD_DELAY": 0.5,
    }

    async def start(self):
        yield scrapy.Request(POSTS_API_URL, callback=self.parse_posts_api)

    def parse_posts_api(self, response):
        for post in json.loads(response.text):
            yield scrapy.Request(post["link"], callback=self.parse_recipe)

    def parse_recipe(self, response):
        recipe = jld.extract_recipe_jsonld(response)
        if recipe is None:
            self.logger.warning("No Recipe JSON-LD found for %s, skipping", response.url)
            return

        raw_ingredient_lines = [
            line for line in recipe.get("recipeIngredient", []) if not _is_section_heading(line)
        ]
        ingredients = [self.parse_ingredient_line(line) for line in raw_ingredient_lines]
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
            "cuisine": jld.clean_cuisine(recipe.get("recipeCuisine")) or "Indian",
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
