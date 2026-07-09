import json

import scrapy
import scrapy.signals
from parsel import Selector

from mealplanner.ingredient_parser import parse_ingredient

from ._virtualized_grid import make_headless_driver
from . import _jsonld_recipe as jld
from . import _sitemap

# Dassana's Veg Recipes of India - 1500+ vegetarian/vegan Indian recipes, standard
# WordPress/Yoast sitemap index (post-sitemap1.xml through post-sitemap8.xml). Since the
# entire site is vegetarian by definition, "vegetarian" is hardcoded True rather than
# relying on suitableForDiet being present on every single recipe.
#
# Both the sitemap and individual recipe pages return a real 200 to a plain browser or
# to Python's own urllib, but get a bare 403 from Scrapy's native (Twisted-based) HTTP
# client specifically - a WAF fingerprinting the TLS/connection layer rather than
# headers, since adding realistic Accept/Accept-Language headers didn't help. Headless
# Selenium passes fine (confirmed), so - unlike archanaskitchen.py - every request here
# is driven through a real Chrome instance instead of Scrapy's downloader.
SITEMAP_URL = "https://www.vegrecipesofindia.com/sitemap_index.xml"


class VegRecipesOfIndiaSpider(scrapy.Spider):
    name = "vegrecipesofindia"
    allowed_domains = ["vegrecipesofindia.com"]
    custom_settings = {
        "FEEDS": {"vegrecipesofindia.csv": {"format": "csv", "overwrite": True}},
        "CONCURRENT_REQUESTS": 4,
        "DOWNLOAD_DELAY": 0.5,
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.driver = None

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = super().from_crawler(crawler, *args, **kwargs)
        crawler.signals.connect(spider.spider_closed, signal=scrapy.signals.spider_closed)
        return spider

    def spider_closed(self, spider):
        if self.driver is not None:
            self.driver.quit()

    async def start(self):
        yield self._selenium_request(SITEMAP_URL, "sitemap")

    def parse(self, response):
        yield from self._handle(response.meta["url"], response.meta["kind"])

    def parse_error(self, failure):
        yield from self._handle(failure.request.meta["url"], failure.request.meta["kind"])

    def _selenium_request(self, url, kind):
        # The dummy request's own response is never used (see module docstring) - only
        # its meta and the fact that it reaches a callback either way (403 or timeout).
        return scrapy.Request(
            url, callback=self.parse, errback=self.parse_error,
            meta={"url": url, "kind": kind, "handle_httpstatus_list": [403],
                  "download_timeout": 8, "dont_retry": True},
            dont_filter=True,
        )

    def _handle(self, url, kind):
        if self.driver is None:
            self.driver = make_headless_driver()
        self.driver.get(url)
        html = self.driver.page_source
        sel = Selector(text=html)

        if kind == "sitemap":
            locs = _sitemap.extract_locs(html)
            next_kind = "sitemap" if _sitemap.is_sitemap_index(html) else "recipe"
            for loc in locs:
                yield self._selenium_request(loc, next_kind)
        else:
            item = self._build_item(sel, url)
            if item is not None:
                yield item

    def _build_item(self, sel, url):
        recipe = jld.extract_recipe_jsonld(sel)
        if recipe is None:
            self.logger.warning("No Recipe JSON-LD found for %s, skipping", url)
            return None

        nutrition = recipe.get("nutrition") or {}
        ingredients = [self.parse_ingredient_line(line) for line in recipe.get("recipeIngredient", [])]
        method = jld.extract_instructions(recipe.get("recipeInstructions"))
        category = recipe.get("recipeCategory")
        category_text = " ".join(category) if isinstance(category, list) else (category or "")
        keywords = [k.strip() for k in (recipe.get("keywords") or "").split(",") if k.strip()]

        diet_flags = {
            "vegetarian": True, "vegan": False, "healthy": False, "high_protein": False,
            "low_calorie": False, "low_fat": False, "freezable": False, "low_sugar": False,
            "gluten_free": False, "easily_doubled": False, "easily_halved": False,
            "high_fibre": False, "dairy_free": False, "egg_free": False, "keto": False,
            "low_carb": False, "nut_free": False,
        }
        diet_flags.update(jld.diet_flags_from_suitable_for_diet(recipe.get("suitableForDiet")))

        return {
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
            "recipe_url": url,
            "ingredients_json": json.dumps(ingredients),
        }

    @staticmethod
    def parse_ingredient_line(raw_line):
        parsed = parse_ingredient(raw_line)
        quantity_text = f"{parsed.quantity or ''} {parsed.unit or ''}".strip()
        return {"quantity_text": quantity_text, "name": parsed.name, "note": ""}
