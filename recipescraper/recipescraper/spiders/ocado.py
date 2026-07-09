import scrapy
import scrapy.signals

from ._virtualized_grid import make_headless_driver, scroll_and_harvest, tile_to_item

# Ocado's grocery site runs on the same commerce platform as Morrisons (identical
# "fop-*" data-test attributes) and virtualizes its product grid the same way. See
# _virtualized_grid.py for the scroll-and-harvest approach this (and morrisons.py) uses.

CATEGORIES = {
    "fresh-chilled-food": "https://www.ocado.com/categories/fresh-chilled-food/01f3d930-813f-4038-983b-51bfcc7cb44e?sortBy=favorite",
    "food-cupboard": "https://www.ocado.com/categories/food-cupboard/e67ba77e-b886-4d6d-a42e-7aa75cc0d52d?sortBy=favorite",
    "treats-snacks": "https://www.ocado.com/categories/treats-snacks/687cb6b6-203d-40dd-8d15-f1ad53698e26?sortBy=favorite",
    "bakery": "https://www.ocado.com/categories/bakery/320fc9ae-1f2e-4f8c-95b0-a8b8ffe17460?sortBy=favorite",
    "frozen-food": "https://www.ocado.com/categories/frozen-food/7fda9543-48ee-42f8-9efc-24fa959889c9?sortBy=favorite",
    "dietary-lifestyle-world-foods": "https://www.ocado.com/categories/dietary-lifestyle-world-foods/a25378f9-1b03-4d44-8bd0-5fbb8d891139?sortBy=favorite",
    "soft-drinks-tea-coffee": "https://www.ocado.com/categories/soft-drinks-tea-coffee/513db630-94bc-4ed0-9b62-fe038f108bb7?sortBy=favorite",
    "beer-wine-spirits": "https://www.ocado.com/categories/beer-wine-spirits/6e54f4dd-e9b2-4e0c-9bb9-34eaac450d8c?sortBy=favorite",
    "baby-toddler": "https://www.ocado.com/categories/baby-toddler/01aa7e5e-081f-4103-82c0-7d881d648ed4?sortBy=favorite",
    "home-care-cleaning": "https://www.ocado.com/categories/home-care-cleaning/6c5da1ea-f879-42f0-88a1-178377aa85cb?sortBy=favorite",
    "pets": "https://www.ocado.com/categories/pets/be5be7ac-8540-40d0-bea8-f1dd85605b2d?sortBy=favorite",
}

BASE_URL = "https://www.ocado.com"


class OcadoSpider(scrapy.Spider):
    name = "ocado"
    allowed_domains = ["ocado.com"]
    custom_settings = {"FEEDS": {"ocado.csv": {"format": "csv", "overwrite": True}},}

    def __init__(self, categories=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if categories:
            requested = set(categories.split(","))
            self.categories = {k: v for k, v in CATEGORIES.items() if k in requested}
        else:
            self.categories = CATEGORIES
        self.driver = None

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = super().from_crawler(crawler, *args, **kwargs)
        crawler.signals.connect(spider.spider_closed, signal=scrapy.signals.spider_closed)
        return spider

    async def start(self):
        for category, url in self.categories.items():
            yield scrapy.Request(url, callback=self.parse, meta={"category": category}, dont_filter=True)

    def parse(self, response):
        if self.driver is None:
            self.driver = make_headless_driver()

        category = response.meta["category"]
        self.logger.info("Scraping Ocado category: %s", category)
        tiles = scroll_and_harvest(self.driver, response.url)
        self.logger.info("Collected %d products in category %s", len(tiles), category)
        for tile in tiles.values():
            item = tile_to_item(tile, category, BASE_URL)
            if item is not None:
                yield item

    def spider_closed(self, spider):
        if self.driver is not None:
            self.driver.quit()
