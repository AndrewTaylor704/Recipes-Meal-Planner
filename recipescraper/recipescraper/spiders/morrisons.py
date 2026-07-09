import scrapy
import scrapy.signals

from ._virtualized_grid import make_headless_driver, scroll_and_harvest, tile_to_item

# Morrisons renders its product grid as a virtualized list: only the tiles
# currently in (or near) the viewport exist in the DOM, the rest sit as
# skeleton placeholders. See _virtualized_grid.py for the scroll-and-harvest
# approach this (and ocado.py) uses to get the full category.

CATEGORIES = {
    "fruit-veg": "https://groceries.morrisons.com/categories/fruit-veg/176738?sortBy=favorite",
    "meat-fish": "https://groceries.morrisons.com/categories/meat-fish/179549?sortBy=favorite",
    "fresh-foods": "https://groceries.morrisons.com/categories/fresh-foods/176739?sortBy=favorite",
    "bakery-cakes": "https://groceries.morrisons.com/categories/bakery-cakes/102210?sortBy=favorite",
    "frozen-food": "https://groceries.morrisons.com/categories/frozen-food/180331?sortBy=favorite",
    "food-cupboard": "https://groceries.morrisons.com/categories/food-cupboard/102705?sortBy=favorite",
    "treats-snacks": "https://groceries.morrisons.com/categories/treats-snacks/193648?sortBy=favorite",
    "dietary-lifestyle-foods": "https://groceries.morrisons.com/categories/dietary-lifestyle-foods/192319?sortBy=favorite",
    "world-foods": "https://groceries.morrisons.com/categories/world-foods/182137?sortBy=favorite",
    "drinks": "https://groceries.morrisons.com/categories/drinks/103644?sortBy=favorite",
    "baby-toddler": "https://groceries.morrisons.com/categories/baby-toddler/177598?sortBy=favorite",
    "household": "https://groceries.morrisons.com/categories/household/102063?sortBy=favorite",
    "pet-shop": "https://groceries.morrisons.com/categories/pet-shop/102207?sortBy=favorite",
}

BASE_URL = "https://groceries.morrisons.com"


class MorrisonsSpider(scrapy.Spider):
    name = "morrisons"
    allowed_domains = ["groceries.morrisons.com"]
    custom_settings = {"FEEDS": {"morrisons.csv": {"format": "csv", "overwrite": True}},}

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
        # Scrapy's normal downloader fetches each category URL (and its response
        # is discarded) purely to get a Request/parse callback into the engine;
        # the real page is loaded separately through the selenium driver in
        # parse(), since that's what lets us scroll and harvest incrementally.
        for category, url in self.categories.items():
            yield scrapy.Request(url, callback=self.parse, meta={"category": category}, dont_filter=True)

    def parse(self, response):
        if self.driver is None:
            self.driver = make_headless_driver()

        category = response.meta["category"]
        self.logger.info("Scraping Morrisons category: %s", category)
        tiles = scroll_and_harvest(self.driver, response.url)
        self.logger.info("Collected %d products in category %s", len(tiles), category)
        for tile in tiles.values():
            item = tile_to_item(tile, category, BASE_URL)
            if item is not None:
                yield item

    def spider_closed(self, spider):
        if self.driver is not None:
            self.driver.quit()
