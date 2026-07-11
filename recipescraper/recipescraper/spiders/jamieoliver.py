import json
import re
import sys
from pathlib import Path

import scrapy

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from mealplanner.ingredient_parser import parse_ingredient

# This unions several distinct, stable category listing pages - all picked to be savoury
# dinner-appropriate (no cake/baking/cookies categories) - to discover recipes.
#
# Despite the visible "load more" button being JS-driven, the same content is also
# available via a plain "?page=N" query param (confirmed empirically: chicken/?page=2
# returns genuinely different recipes, only ~44% overlapping with page 1) - this was
# previously assumed uncrawlable and only page 1 of each category was ever fetched,
# missing the vast majority of each category (e.g. "chicken" alone has ~400 recipes
# across its full pagination vs the ~40-60 visible on page 1). Pagination past the real
# last page wraps back around to page 1's content rather than returning empty, so
# stopping has to compare against every href already seen for *this* category, not just
# check whether the page returned any recipe links at all.
CATEGORY_URLS = [
    "https://www.jamieoliver.com/recipes/beef/",
    "https://www.jamieoliver.com/recipes/chicken/",
    "https://www.jamieoliver.com/recipes/fish/",
    "https://www.jamieoliver.com/recipes/pasta/",
    "https://www.jamieoliver.com/recipes/vegetarian/",
    "https://www.jamieoliver.com/recipes/one-pan/",
    "https://www.jamieoliver.com/recipes/school-night-suppers/",
    "https://www.jamieoliver.com/recipes/family-favourites/",
]
MAX_PAGES_PER_CATEGORY = 40

_RECIPE_LINK_RE = re.compile(r"^/recipes/[a-z0-9-]+/[a-z0-9-]+/$")
_DURATION_RE = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?")
_NUTRITION_NUMBER_RE = re.compile(r"([\d.]+)")


class JamieOliverSpider(scrapy.Spider):
    name = "jamieoliver"
    allowed_domains = ["jamieoliver.com"]
    custom_settings = {
        "FEEDS": {"jamieoliver.csv": {"format": "csv", "overwrite": True}},
        "CONCURRENT_REQUESTS": 8,
        "DOWNLOAD_DELAY": 0.5,
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Keyed by category base URL - pagination past the real last page wraps back
        # around to page 1's recipes rather than returning empty, so "stop" means "this
        # page had zero hrefs not already seen for this category", not "zero hrefs".
        self.seen_by_category: dict[str, set[str]] = {}

    async def start(self):
        for url in CATEGORY_URLS:
            self.seen_by_category[url] = set()
            yield scrapy.Request(url, callback=self.parse, meta={"base_url": url, "page": 1})

    def parse(self, response):
        base_url = response.meta["base_url"]
        page = response.meta["page"]
        seen = self.seen_by_category[base_url]

        new_hrefs = [
            href for href in response.css("a::attr(href)").getall()
            if _RECIPE_LINK_RE.match(href) and href not in seen
        ]
        for href in new_hrefs:
            seen.add(href)
            yield scrapy.Request(response.urljoin(href), callback=self.parse_recipe)

        if new_hrefs and page < MAX_PAGES_PER_CATEGORY:
            yield scrapy.Request(
                f"{base_url}?page={page + 1}", callback=self.parse,
                meta={"base_url": base_url, "page": page + 1},
            )

    def parse_recipe(self, response):
        recipe = self.extract_recipe_jsonld(response)
        if recipe is None:
            self.logger.warning("No Recipe JSON-LD found for %s, skipping", response.url)
            return

        nutrition = recipe.get("nutrition") or {}
        ingredients = [
            self.parse_ingredient_line(line) for line in recipe.get("recipeIngredient", [])
        ]
        method = " ".join(
            step.get("text", "") for step in recipe.get("recipeInstructions", []) if isinstance(step, dict)
        )
        keywords = [k.strip() for k in (recipe.get("keywords") or "").split(",") if k.strip()]

        cook_mins = self.duration_to_minutes(recipe.get("cookTime"))
        total_mins = self.duration_to_minutes(recipe.get("totalTime"))
        prep_mins = (total_mins - cook_mins) if (total_mins and cook_mins and total_mins > cook_mins) else None

        yield {
            "title": recipe.get("name"),
            "difficulty": None,
            "calories": self.nutrition_number(nutrition.get("calories")),
            "protein_g": self.nutrition_number(nutrition.get("proteinContent")),
            "fat_g": self.nutrition_number(nutrition.get("fatContent")),
            "carbs_g": self.nutrition_number(nutrition.get("carbohydrateContent")),
            "salt_g": self.sodium_to_salt_g(nutrition.get("sodiumContent")),
            "saturates_g": self.nutrition_number(nutrition.get("saturatedFatContent")),
            "serves": self.parse_serves(recipe.get("recipeYield")),
            "rating": "",
            "courses": "dinner|main-course",
            "keywords": "|".join(keywords),
            # No per-recipe diet-type classification available from this source (unlike
            # BBC Good Food/Olive Magazine's diet_types) - all hardcoded to False rather
            # than guessed at, same as the other flags below.
            "vegetarian": False, "vegan": False, "healthy": False, "high_protein": False,
            "low_calorie": False, "low_fat": False, "freezable": False, "low_sugar": False,
            "gluten_free": False, "easily_doubled": False, "easily_halved": False,
            "high_fibre": False, "dairy_free": False, "egg_free": False, "keto": False,
            "low_carb": False, "nut_free": False,
            "prep_time": prep_mins,
            "cook_time": cook_mins or total_mins,
            "total_time": "",
            "method": method.replace(",", ""),
            "recipe_url": response.url,
            "ingredients_json": json.dumps(ingredients),
        }

    @staticmethod
    def extract_recipe_jsonld(response):
        for raw in response.css('script[type="application/ld+json"]::text').getall():
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            items = data if isinstance(data, list) else [data]
            for item in items:
                if isinstance(item, dict) and item.get("@type") == "Recipe":
                    return item
        return None

    @staticmethod
    def duration_to_minutes(duration):
        if not duration:
            return None
        match = _DURATION_RE.match(duration)
        if not match:
            return None
        hours, minutes = match.groups()
        return (int(hours or 0) * 60) + int(minutes or 0)

    @staticmethod
    def nutrition_number(value):
        if not value:
            return None
        match = _NUTRITION_NUMBER_RE.search(str(value))
        return float(match.group(1)) if match else None

    @staticmethod
    def sodium_to_salt_g(sodium_content):
        # schema.org NutritionInformation has no direct "saltContent" field, only
        # sodiumContent (in mg) - salt = sodium x 2.5 is the standard UK/EU food-labelling
        # conversion factor (accounts for salt's molecular composition, not a 1:1 mass).
        if not sodium_content:
            return None
        match = _NUTRITION_NUMBER_RE.search(str(sodium_content))
        if not match:
            return None
        return round(float(match.group(1)) * 2.5 / 1000, 2)

    @staticmethod
    def parse_serves(value):
        if not value:
            return None
        match = re.search(r"\d+", str(value))
        return int(match.group()) if match else None

    @staticmethod
    def parse_ingredient_line(raw_line):
        parsed = parse_ingredient(raw_line)
        quantity_text = f"{parsed.quantity or ''} {parsed.unit or ''}".strip()
        return {"quantity_text": quantity_text, "name": parsed.name, "note": ""}
