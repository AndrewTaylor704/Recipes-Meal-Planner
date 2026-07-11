import re
import time

from parsel import Selector

from ._selenium_base import SeleniumSpider

# Same Akamai headless-Chrome block as Tesco (see tesco.py) - needs a real, visible
# Chrome window.
#
# The top-level category pages (e.g. "fruit-and-vegetables") are curated landing/hub
# pages showing only a small highlighted subset - the real catalogue lives several
# subcategory levels deeper (fruit-and-vegetables -> fresh-fruit -> apples). So this
# recursively discovers and crawls the whole /c:NNNN category tree from a handful of
# top-level seeds, rather than treating those seeds as complete listings.

SEED_CATEGORIES = [
    "bakery/c:1018859",
    "dairy-eggs-and-chilled/c:1019184",
    "dietary-and-world-foods/c:1019265",
    "food-cupboard/c:1019883",
    "frozen/c:1020001",
    "fruit-and-vegetables/c:1020082",
    "meat-and-fish/c:1020388",
    "drinks/c:1019388",
    "chilled-food/c:1019093",
]
# Deliberately excluded: baby-and-toddler, household, toiletries-and-health - none of
# these are food, so a fabric-conditioner-scented-lime never has any business matching a
# recipe's "lime" ingredient in the first place. See mealplanner.etl.NON_FOOD_CATEGORY_KEYWORDS
# for the equivalent belt-and-suspenders filter at load time.

MAX_DEPTH = 3
_CATEGORY_LINK_RE = re.compile(r'href="(/gol-ui/groceries/[a-z0-9\-/]+/c:(\d+))"')


class SainsburysSpider(SeleniumSpider):
    name = "sainsburys"
    allowed_domains = ["sainsburys.co.uk"]
    custom_settings = {"FEEDS": {"sainsburys.csv": {"format": "csv", "overwrite": True}},}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seen_category_ids: set[str] = set()

    async def start(self):
        for path in SEED_CATEGORIES:
            category_id = path.rsplit("c:", 1)[-1]
            self.seen_category_ids.add(category_id)
            yield self.selenium_request(
                f"https://www.sainsburys.co.uk/gol-ui/groceries/{path}",
                meta={"path": path, "depth_count": 0},
            )

    def parse(self, response):
        yield from self.scrape_category(response.meta["path"], response.meta["depth_count"])

    def parse_error(self, failure):
        # See tesco.py - protects against a future switch from immediate-403 to a hang.
        meta = failure.request.meta
        yield from self.scrape_category(meta["path"], meta["depth_count"])

    def scrape_category(self, path, depth_count):
        driver = self.get_driver()
        category_name = path.split("/c:")[0].split("/")[-1]

        driver.get(f"https://www.sainsburys.co.uk/gol-ui/groceries/{path}")
        time.sleep(4)
        html = driver.page_source

        sel = Selector(text=html)
        count = 0
        for article in sel.css("article"):
            test_id = article.attrib.get("data-testid", "")
            if not test_id.startswith("product-tile-"):
                continue
            product_id = test_id.removeprefix("product-tile-")

            name = article.css('[data-testid="product-tile-description"] a::text').get()
            url_ = article.css('[data-testid="product-tile-description"] a::attr(href)').get()
            price_text = article.css('[data-testid="pt-retail-price"]::text').get()
            if not name or not price_text:
                continue
            price_match = re.search(r"[\d.]+", price_text)
            if not price_match:
                continue

            count += 1
            yield {
                "product_name": name.strip(),
                "product_price": float(price_match.group()),
                "product_url": url_ or "",
                "product_size": name.strip(),
                "product_id": product_id,
                "category": category_name,
            }

        self.logger.info("Sainsbury's %s (depth %d): %d products", path, depth_count, count)

        if depth_count < MAX_DEPTH:
            for match_path, category_id in _CATEGORY_LINK_RE.findall(html):
                if category_id in self.seen_category_ids:
                    continue
                self.seen_category_ids.add(category_id)
                sub_path = match_path.removeprefix("/gol-ui/groceries/")
                yield self.selenium_request(
                    f"https://www.sainsburys.co.uk{match_path}",
                    meta={"path": sub_path, "depth_count": depth_count + 1},
                )
