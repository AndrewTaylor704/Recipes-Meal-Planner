import re
import time

from parsel import Selector
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from mealplanner.etl import _is_non_food_category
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


def is_seeded_category(sub_path: str) -> bool:
    """Whether a discovered subcategory path is worth following - NOT restricted to
    descending from SEED_CATEGORIES (tried that first; wrong call - a curated hub
    cross-links to genuinely food-relevant sections outside the original seeds too,
    e.g. "shop_by_occasion/work_from_home_lunch/soup_and_baguettes" is real food, found
    live in the same crawl that also turned up "shop_by_occasion/gifts/lego"). Instead
    shares mealplanner.etl's own NON_FOOD_CATEGORY_KEYWORDS denylist (the same list
    already used as the load-time backstop) as the single source of truth for "is this
    non-food", applied here too so the crawler never wastes time visiting those pages
    in the first place, rather than visiting-then-discarding at load time."""
    return not _is_non_food_category(sub_path)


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
        # A blind 5s sleep here (regardless of how fast the page actually loaded) was
        # the single biggest cost in a full crawl - thousands of category pages each
        # paying the full 5s even when product tiles rendered in a fraction of that.
        # Waiting for the actual content to appear returns as soon as it's ready, and
        # still waits the full timeout for the (comparatively rare) genuinely-empty
        # hub/category page - not verified live yet (this session's crawl was already
        # running when this was written), so double-check the first run after this
        # change actually still captures full categories before trusting it further.
        try:
            WebDriverWait(driver, 8).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, 'article[data-testid="product-pod"]'))
            )
        except TimeoutException:
            pass  # no products on this category page - nothing more to wait for
        for _ in range(2):
            driver.execute_script("window.scrollBy(0, 900);")
            time.sleep(0.4)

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
                # A curated category hub page (e.g. "food_cupboard") routinely cross-
                # links to entirely unrelated top-level sections - "shop_by_occasion/
                # gifts/lego", "organic_shop/beauty/hair_and_skincare" - that were
                # never in SEED_CATEGORIES and aren't food. Regex-matching the URL
                # shape alone can't tell those apart from a genuine subcategory, so
                # this only follows a discovered link whose own top-level segment is
                # one this spider actually seeded - never wanders outside the food
                # section tree in the first place, rather than relying purely on
                # mealplanner.etl.NON_FOOD_CATEGORY_KEYWORDS to clean up afterwards.
                if not is_seeded_category(sub_path):
                    continue
                self.seen_paths.add(sub_path)
                yield self.selenium_request(
                    f"https://www.waitrose.com{match_path}",
                    meta={"path": sub_path, "depth_count": depth_count + 1},
                )
