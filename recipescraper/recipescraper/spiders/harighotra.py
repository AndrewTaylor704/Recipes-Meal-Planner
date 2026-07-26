import json
import re

import scrapy

from mealplanner.ingredient_parser import parse_ingredient

from . import _jsonld_recipe as jld

# Hari Ghotra - UK-based Indian chef, home-style and restaurant-style curries, always in
# English (picked as a UK-based alternative to archanaskitchen.com, whose ~35-40% of
# unmatched ingredients turned out to be Hindi-language JSON-LD).
#
# Joomla site with a stale (2017) sitemap.xml that only lists category listing pages, not
# individual recipe URLs, and several current categories (e.g. curry-recipes) are missing
# from it entirely - so the category list here is hand-collected from the live site nav
# instead of trusted from the sitemap. Each category's "/view-all" page lists every recipe
# in that category on one page (no further pagination to follow); recipe URLs are simply
# every top-level link ending in the singular "-recipe" (category/listing pages are always
# plural "-recipes").
BASE_URL = "https://www.harighotra.co.uk"
CATEGORY_SLUGS = [
    "curry-recipes", "dhal-recipes", "gluten-free-indian-recipes", "healthy-indian-recipes",
    "homemade-indian-recipes", "indian-breakfast-recipes", "indian-drink-recipes",
    "indian-recipes-beef", "indian-recipes-chicken", "indian-recipes-chickpeas",
    "indian-recipes-fish", "indian-recipes-kids", "indian-recipes-lamb",
    "indian-recipes-lentils", "indian-recipes-pork", "indian-recipes-prawns",
    "indian-recipes-rice", "indian-recipes-vegetables", "indian-rice-recipes",
    "indian-salad-recipes", "indian-snack-recipes", "indian-soup-recipes",
    "indian-street-food-recipes", "vegan-indian-recipes", "vegetarian-indian-recipes",
]


def _extract_recipe_lenient(response):
    """harighotra.co.uk's JSON-LD is malformed in two ways a strict json.loads() can't
    tolerate: literal, unescaped newlines inside string values (its long-form recipe
    descriptions are stored with real linebreaks, not \\n), and - on some pages - a stray
    trailing character (commonly a colon) appended right after the closing brace, which
    looks like a templating artifact on the site's own end. json.loads(strict=False)
    forgives the first; walking the text to find the balanced closing brace (tracking
    quote/escape state so braces inside string values don't confuse the count) and parsing
    only up to there forgives the second."""
    for raw in response.css('script[type="application/ld+json"]::text').getall():
        text = raw.strip()
        if not text.startswith("{"):
            continue
        depth = 0
        in_string = False
        escape = False
        for i, ch in enumerate(text):
            if in_string:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        data = json.loads(text[: i + 1], strict=False)
                    except json.JSONDecodeError:
                        data = None
                    break
        else:
            data = None
        if isinstance(data, dict) and data.get("@type") == "Recipe":
            return data
    return None


class HariGhotraSpider(scrapy.Spider):
    name = "harighotra"
    allowed_domains = ["harighotra.co.uk"]
    custom_settings = {
        "FEEDS": {"harighotra.csv": {"format": "csv", "overwrite": True}},
        "CONCURRENT_REQUESTS": 8,
        "USER_AGENT": jld.HONEST_USER_AGENT,
        "DOWNLOAD_DELAY": 0.5,
    }

    async def start(self):
        # A handful of categories 404 on "/view-all" (dhal-recipes, indian-recipes-beef -
        # confirmed live) even though most support it; requesting the bare category page
        # too costs little (heavy cross-category dedup means most recipes are reachable
        # from several categories anyway) and means those categories aren't silently
        # skipped entirely.
        for slug in CATEGORY_SLUGS:
            yield scrapy.Request(
                f"{BASE_URL}/{slug}/view-all", callback=self.parse_category,
                errback=self.parse_category_fallback, meta={"slug": slug},
            )

    def parse_category_fallback(self, failure):
        slug = failure.request.meta["slug"]
        yield scrapy.Request(f"{BASE_URL}/{slug}", callback=self.parse_category)

    def parse_category(self, response):
        for href in response.css("a::attr(href)").getall():
            if re.match(r"^/[a-z0-9-]+-recipe$", href):
                yield response.follow(href, callback=self.parse_recipe)

    def parse_recipe(self, response):
        recipe = _extract_recipe_lenient(response)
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

        yield {
            "title": recipe.get("name"),
            "difficulty": None,
            "calories": None,
            "protein_g": None,
            "fat_g": None,
            "carbs_g": None,
            "salt_g": None,
            "saturates_g": None,
            "serves": jld.parse_serves(recipe.get("nutrition", {}).get("servingSize") if isinstance(recipe.get("nutrition"), dict) else None),
            "rating": "",
            "courses": jld.guess_courses(recipe.get("name"), category_text),
            "keywords": "",
            "cuisine": "Indian",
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
