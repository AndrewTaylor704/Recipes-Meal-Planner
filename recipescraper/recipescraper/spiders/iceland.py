import re
import time

from parsel import Selector
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from ._selenium_base import SeleniumSpider

# Iceland is Akamai-protected like Tesco/Sainsbury's/Asda/Waitrose - a headless request
# gets an outright "Access Denied" (confirmed live), so this needs a real, visible
# Chrome window (see tesco.py).
#
# Unlike Waitrose/Sainsbury's, Iceland's top-level department pages (e.g. "/frozen")
# already list that department's ENTIRE catalogue via simple ?page=N pagination - no
# subcategory tree to recursively discover. Confirmed live: "/frozen" alone reports
# "Viewing 1-20 of 1646 results", covering every frozen subcategory (chips, ice cream,
# ready meals, etc.) without visiting them individually.

SEED_CATEGORIES = [
    "frozen", "fresh", "food-cupboard", "bakery", "drinks",
    "dietary-and-lifestyle", "world-foods", "treats-and-snacks",
    "vegan", "picky-bits",
]
# Deliberately excluded: home-and-household, health-and-beauty, pets, gift-cards - none
# of these are food (see mealplanner.etl.NON_FOOD_CATEGORY_KEYWORDS for the equivalent
# filter at load time). Also excluded: cross-cutting promotional pages (offers, sale,
# new, summer, 1-or-less, bigger-packs, everyday-essentials, exclusive-brands) and
# single-brand landing pages (cadbury, mars-maltesers-twix-and-more, slimming-world,
# restaurant-brands) - these re-list products already reachable through the department
# seeds above, so crawling them too would only add duplicate rows, not new products.

PAGE_SIZE = 20
_TOTAL_RE = re.compile(r"Viewing [\d,-]+ of ([\d,]+) results")
_PRODUCT_ID_RE = re.compile(r"/(\d+)\.html$")


def parse_total_results(html: str) -> int:
    """Total product count from the "Viewing X-Y of Z results" header - used to know
    when a department's pagination is exhausted."""
    match = _TOTAL_RE.search(html)
    return int(match.group(1).replace(",", "")) if match else 0


def parse_products(html: str, dept: str) -> list[dict]:
    """Extracts product rows from one rendered department-page's HTML. Pulled out as
    a pure function (rather than inlined in scrape_page) so it's testable against a
    captured HTML fixture without needing a live Selenium session."""
    sel = Selector(text=html)
    products = []
    for tile in sel.css('[data-test-selector="product-list-item"]'):
        name_link = tile.css('a[data-test-selector="product-list-item-name"]')
        name = name_link.attrib.get("aria-label")
        url = name_link.attrib.get("href")
        price_text = tile.css('[data-test-selector="product-tile-price"]::text').get()
        if not name or not url or not price_text:
            continue
        price_match = re.search(r"[\d.]+", price_text)
        if not price_match:
            continue
        product_id_match = _PRODUCT_ID_RE.search(url)
        product_id = product_id_match.group(1) if product_id_match else url

        products.append({
            "product_name": name.strip(),
            "product_price": float(price_match.group()),
            "product_url": ("https://www.iceland.co.uk" + url) if url.startswith("/") else url,
            "product_size": name.strip(),
            "product_id": product_id,
            "category": dept,
        })
    return products


class IcelandSpider(SeleniumSpider):
    name = "iceland"
    allowed_domains = ["iceland.co.uk"]
    custom_settings = {"FEEDS": {"iceland.csv": {"format": "csv", "overwrite": True}},}

    async def start(self):
        for dept in SEED_CATEGORIES:
            yield self.selenium_request(
                f"https://www.iceland.co.uk/{dept}",
                meta={"dept": dept, "page": 1},
            )

    def parse(self, response):
        yield from self.scrape_page(response.meta["dept"], response.meta["page"])

    def parse_error(self, failure):
        # Same handling as tesco.py/sainsburys.py - the dummy request's failure mode
        # doesn't matter, only the meta does.
        meta = failure.request.meta
        yield from self.scrape_page(meta["dept"], meta["page"])

    def scrape_page(self, dept, page):
        driver = self.get_driver()
        driver.get(f"https://www.iceland.co.uk/{dept}?page={page}")
        try:
            WebDriverWait(driver, 8).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, '[data-test-selector="product-list-item"]'))
            )
        except TimeoutException:
            pass  # no products on this page - nothing more to wait for
        for _ in range(2):
            driver.execute_script("window.scrollBy(0, 900);")
            time.sleep(0.4)

        html = driver.page_source
        products = parse_products(html, dept)
        for product in products:
            yield product

        self.logger.info("Iceland %s page %d: %d products", dept, page, len(products))

        total = parse_total_results(html)
        max_page = -(-total // PAGE_SIZE) if total else 0
        if products and page < max_page:
            yield self.selenium_request(
                f"https://www.iceland.co.uk/{dept}?page={page + 1}",
                meta={"dept": dept, "page": page + 1},
            )
