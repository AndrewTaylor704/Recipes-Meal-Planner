import re
import time

from parsel import Selector

from ._selenium_base import SeleniumSpider

# Same Akamai headless-Chrome block as Tesco/Sainsbury's/Asda (see tesco.py) - needs a
# real, visible Chrome window.
#
# Like Sainsbury's, the top-level category pages (e.g. "fresh_and_chilled") are curated
# hubs with only a slice of the real catalogue - the full range lives in subcategories
# (fresh_and_chilled -> fresh_fruit -> berries). This recursively discovers and crawls
# the whole /browse/groceries/... tree from a handful of top-level seeds.

SEED_CATEGORIES = [
    "fresh_and_chilled", "food_cupboard", "frozen", "bakery", "beer_wine_and_spirits",
    "tea_coffee_and_soft_drinks", "dietary_and_lifestyle",
]
# Deliberately excluded: household, pet - neither is food. See
# mealplanner.etl.NON_FOOD_CATEGORY_KEYWORDS for the equivalent filter at load time.

MAX_DEPTH = 3
_CATEGORY_LINK_RE = re.compile(r'href="(/ecom/shop/browse/groceries/[a-z_]+(?:/[a-z_]+){1,3})"')


class WaitroseSpider(SeleniumSpider):
    name = "waitrose"
    allowed_domains = ["waitrose.com"]
    custom_settings = {"FEEDS": {"waitrose.csv": {"format": "csv", "overwrite": True}},}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seen_paths: set[str] = set(SEED_CATEGORIES)

    async def start(self):
        for path in SEED_CATEGORIES:
            yield self.selenium_request(
                f"https://www.waitrose.com/ecom/shop/browse/groceries/{path}",
                meta={"path": path, "depth_count": 0},
            )

    def parse(self, response):
        yield from self.scrape_category(response.meta["path"], response.meta["depth_count"])

    def parse_error(self, failure):
        # Waitrose doesn't reject with a quick 403 like Tesco/Sainsbury's/Asda - the plain
        # (non-Selenium) request just hangs, so this fires on the download_timeout instead.
        # Either way the response body is never used; only the path matters.
        meta = failure.request.meta
        yield from self.scrape_category(meta["path"], meta["depth_count"])

    def scrape_category(self, path, depth_count):
        driver = self.get_driver()
        driver.get(f"https://www.waitrose.com/ecom/shop/browse/groceries/{path}")
        time.sleep(5)
        for _ in range(4):
            driver.execute_script("window.scrollBy(0, 900);")
            time.sleep(0.6)

        html = driver.page_source
        sel = Selector(text=html)
        category_name = path.split("/")[-1]
        count = 0
        for article in sel.css('article[data-testid="product-pod"]'):
            product_id = article.attrib.get("data-product-id")
            name = article.attrib.get("data-product-name")
            price_text = article.css('[data-testid="price"]::text').get()
            url = article.css("a::attr(href)").get()
            if not product_id or not name or not price_text:
                continue
            price_match = re.search(r"[\d.]+", price_text)
            if not price_match:
                continue

            count += 1
            yield {
                "product_name": name.strip(),
                "product_price": float(price_match.group()),
                "product_url": ("https://www.waitrose.com" + url) if url and url.startswith("/") else (url or ""),
                "product_size": name.strip(),
                "product_id": product_id,
                "category": category_name,
            }

        self.logger.info("Waitrose %s (depth %d): %d products", path, depth_count, count)

        if depth_count < MAX_DEPTH:
            for match_path in _CATEGORY_LINK_RE.findall(html):
                sub_path = match_path.removeprefix("/ecom/shop/browse/groceries/")
                if sub_path in self.seen_paths:
                    continue
                self.seen_paths.add(sub_path)
                yield self.selenium_request(
                    f"https://www.waitrose.com{match_path}",
                    meta={"path": sub_path, "depth_count": depth_count + 1},
                )
