import json
import re

import scrapy

from . import _immediate_media as im

# Olive Magazine is published by the same company as BBC Good Food (Immediate Media) and
# uses the exact same site template (see _immediate_media.py). The only real difference
# is discovery: there's no dinner-filtered search endpoint here, so this breadth-first
# crawls category hub and "collection" pages, treating any page as a recipe if it has the
# JSON blob and otherwise just following its links further (collections link to more
# collections and to individual recipes, at varying depth).

SEED_URLS = [
    "https://www.olivemagazine.com/recipes/meat-and-poultry/",
    "https://www.olivemagazine.com/recipes/fish-and-seafood/",
    "https://www.olivemagazine.com/recipes/vegetarian/",
    "https://www.olivemagazine.com/recipes/vegan/",
    "https://www.olivemagazine.com/recipes/family/",
    "https://www.olivemagazine.com/recipes/global-cuisines/",
    "https://www.olivemagazine.com/recipes/healthy/",
    "https://www.olivemagazine.com/recipes/entertain/",
]

MAX_DEPTH = 3
_RECIPE_LINK_RE = re.compile(r'href="(https://www\.olivemagazine\.com/recipes/[a-z0-9-]+/[a-z0-9-]+/)"')
_PAGE_LINK_RE = re.compile(r'href="(https://www\.olivemagazine\.com/recipes/[a-z0-9-]+/page/\d+/)"')


class OliveMagazineSpider(scrapy.Spider):
    name = "olivemagazine"
    allowed_domains = ["olivemagazine.com"]
    custom_settings = {
        "FEEDS": {"olivemagazine.csv": {"format": "csv", "overwrite": True}},
        "CONCURRENT_REQUESTS": 8,
        "DOWNLOAD_DELAY": 0.5,
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seen_urls: set[str] = set(SEED_URLS)

    async def start(self):
        for url in SEED_URLS:
            yield scrapy.Request(url, callback=self.parse, meta={"depth_count": 0})

    def parse(self, response):
        depth_count = response.meta["depth_count"]
        recipe_data = im.extract_recipe_json(response)

        if recipe_data is not None:
            yield self.build_item(response, recipe_data)

        if depth_count >= MAX_DEPTH:
            return

        html = response.text
        for pattern in (_RECIPE_LINK_RE, _PAGE_LINK_RE):
            for url in pattern.findall(html):
                if url in self.seen_urls:
                    continue
                self.seen_urls.add(url)
                yield scrapy.Request(url, callback=self.parse, meta={"depth_count": depth_count + 1})

    def build_item(self, response, recipe):
        nutrition = im.parse_nutrition(recipe.get("nutrition_info", []))
        courses = recipe.get("courses", []) or []
        keywords = recipe.get("keywords", []) or []

        rating_text = response.css('[data-testid="rating"] .sr-only::text').get()
        ingredients = im.extract_ingredients(response)
        method = im.extract_method(response)

        cook_mins = im.seconds_to_minutes(recipe.get("cooking_time"))
        prep_mins = im.seconds_to_minutes(recipe.get("prep_time"))
        total_mins = (prep_mins or 0) + (cook_mins or 0)

        return {
            "title": (response.css(".heading-1::text").get() or "").replace(",", ""),
            "difficulty": recipe.get("skill_level"),
            "calories": nutrition.get("kcal"),
            "protein_g": nutrition.get("protein"),
            "fat_g": nutrition.get("fat"),
            "carbs_g": nutrition.get("carbs"),
            "salt_g": nutrition.get("salt"),
            "saturates_g": nutrition.get("saturates"),
            "serves": recipe.get("serves"),
            "rating": rating_text or "",
            "courses": "|".join(courses),
            "keywords": "|".join(keywords),
            **im.diet_flags(recipe),
            "prep_time": prep_mins,
            "cook_time": cook_mins,
            "total_time": total_mins or "",
            "method": method,
            "recipe_url": response.url,
            "ingredients_json": json.dumps(ingredients),
        }
