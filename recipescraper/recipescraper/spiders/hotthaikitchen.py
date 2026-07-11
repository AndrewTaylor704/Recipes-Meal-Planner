import json

import scrapy
import scrapy.signals
from parsel import Selector

from mealplanner.ingredient_parser import parse_ingredient

from . import _jsonld_recipe as jld
from . import _sitemap
from ._selenium_pool import DriverPool, fetch
from scrapy.utils.defer import deferred_to_future

# Hot Thai Kitchen (Pailin's Kitchen) - a well-regarded, Bon Appetit-recognized authentic
# Thai recipe blog. Standard WordPress/Yoast sitemap index. Cuisine is hardcoded "Thai"
# rather than trusted from recipeCuisine (inconsistently present/ordered across recipes
# on this source) since the entire site is Thai food by definition.
#
# Recipe pages return a bare 403 to Scrapy's native HTTP client (WAF fingerprinting the
# connection layer, not headers - see vegrecipesofindia.py for the full story) but load
# fine through headless Selenium, which is what drives every request here.
SITEMAP_URL = "https://hot-thai-kitchen.com/sitemap_index.xml"

# How many headless Chrome instances fetch pages concurrently - see _selenium_pool.py.
# Kept modest (not just "as many as CPU allows"): running all 4 of these WAF-protected
# spiders at once (see run_full_refresh.py) multiplies this by 4, and a POOL_SIZE of 4
# each (16 total Chrome instances) measurably starved system memory in practice - each
# instance is a real browser process (~150-300MB, more with multiple renderer/GPU child
# processes), not a lightweight thread.
POOL_SIZE = 2


class HotThaiKitchenSpider(scrapy.Spider):
    name = "hotthaikitchen"
    allowed_domains = ["hot-thai-kitchen.com"]
    custom_settings = {
        "FEEDS": {"hotthaikitchen.csv": {"format": "csv", "overwrite": True}},
        "CONCURRENT_REQUESTS": POOL_SIZE,
        "REACTOR_THREADPOOL_MAXSIZE": POOL_SIZE + 2,
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.pool = DriverPool(POOL_SIZE)

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = super().from_crawler(crawler, *args, **kwargs)
        crawler.signals.connect(spider.spider_closed, signal=scrapy.signals.spider_closed)
        return spider

    def spider_closed(self, spider):
        self.pool.quit_all()

    async def start(self):
        yield self._selenium_request(SITEMAP_URL, "sitemap")

    async def parse(self, response):
        return await self._handle(response.meta["url"], response.meta["kind"])

    async def parse_error(self, failure):
        return await self._handle(failure.request.meta["url"], failure.request.meta["kind"])

    def _selenium_request(self, url, kind):
        return scrapy.Request(
            url, callback=self.parse, errback=self.parse_error,
            meta={"url": url, "kind": kind, "handle_httpstatus_list": [403],
                  "download_timeout": 8, "dont_retry": True},
            dont_filter=True,
        )

    async def _handle(self, url, kind):
        # Awaited rather than returned as a bare Deferred (Scrapy warns that's
        # deprecated) - this is what lets several of these run concurrently: the
        # blocking browser navigation happens on Twisted's thread pool
        # (_selenium_pool.fetch), not the reactor thread. See vegrecipesofindia.py.
        html = await deferred_to_future(fetch(self.pool, url))
        return self._process_page(html, url, kind)

    def _process_page(self, html, url, kind):
        sel = Selector(text=html)
        results = []
        if kind == "sitemap":
            locs = _sitemap.extract_locs(html)
            next_kind = "sitemap" if _sitemap.is_sitemap_index(html) else "recipe"
            results.extend(self._selenium_request(loc, next_kind) for loc in locs)
        else:
            item = self._build_item(sel, url)
            if item is not None:
                results.append(item)
        return results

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
            "vegetarian": False, "vegan": False, "healthy": False, "high_protein": False,
            "low_calorie": False, "low_fat": False, "freezable": False, "low_sugar": False,
            "gluten_free": False, "easily_doubled": False, "easily_halved": False,
            "high_fibre": False, "dairy_free": False, "egg_free": False, "keto": False,
            "low_carb": False, "nut_free": False,
        }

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
            "cuisine": "Thai",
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
