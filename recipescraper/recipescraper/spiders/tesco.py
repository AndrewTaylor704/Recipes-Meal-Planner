import re
import time

from parsel import Selector

from ._selenium_base import SeleniumSpider

# Tesco (like Sainsbury's/Asda) is blocked by Akamai/Cloudflare bot detection when driven
# by *headless* Chrome specifically - a real (headed) browser window passes fine, even
# with the same automation flags. So this spider, unlike Morrisons/Ocado, must run with a
# visible Chrome window; there's no way to run it invisibly in the background.
#
# Unlike Morrisons/Ocado's virtualized infinite-scroll grid, Tesco's category pages use
# ordinary numbered pagination (?page=N&count=24), discovered from the page's own
# pagination links, so no scroll-and-harvest trick is needed here.

CATEGORIES = [
    "fresh-food", "bakery", "frozen-food", "treats-and-snacks", "food-cupboard",
    "drinks",
]
# Deliberately excluded: baby-and-toddler, health-and-beauty, pets, household - none of
# these are food. See mealplanner.etl.NON_FOOD_CATEGORY_KEYWORDS for the equivalent
# filter at load time.

# Tesco's pagination hrefs HTML-escape their ampersands ("...&amp;page=417&amp;..."),
# so a bare "[?&]" immediately before "page=" never matches - the character right
# before "page=" is the ";" that ends "&amp;", not "&" itself. This silently found zero
# page links on every category, making last_page_number() default to 1 and truncating
# every category to its first page. "page=" alone (no lookbehind) catches both the
# escaped and unescaped forms.
_PAGE_NUM_RE = re.compile(r"page=(\d+)")


class TescoSpider(SeleniumSpider):
    name = "tesco"
    allowed_domains = ["tesco.com"]
    custom_settings = {"FEEDS": {"tesco.csv": {"format": "csv", "overwrite": True}},}

    def __init__(self, categories=None, max_pages=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.categories = categories.split(",") if categories else CATEGORIES
        self.max_pages = int(max_pages) if max_pages else None

    async def start(self):
        for category in self.categories:
            yield self.selenium_request(
                f"https://www.tesco.com/groceries/en-GB/shop/{category}/all",
                meta={"category": category},
            )

    def parse(self, response):
        yield from self.scrape_category(response.meta["category"])

    def parse_error(self, failure):
        # Akamai currently rejects the dummy request with an immediate 403, so this path
        # isn't normally hit - but if that ever changes to a hang (as it already does on
        # Waitrose), the download_timeout in selenium_request() still gets us here.
        yield from self.scrape_category(failure.request.meta["category"])

    def scrape_category(self, category):
        driver = self.get_driver()
        base_url = f"https://www.tesco.com/groceries/en-GB/shop/{category}/all"

        driver.get(f"{base_url}?sortBy=relevance&page=1&count=24")
        time.sleep(4)
        last_page = self.last_page_number(driver.page_source)
        if self.max_pages:
            last_page = min(last_page, self.max_pages)
        self.logger.info("Tesco category %s: %d pages", category, last_page)

        yield from self.parse_tiles(driver.page_source, category)

        for page in range(2, last_page + 1):
            driver.get(f"{base_url}?sortBy=relevance&page={page}&count=24")
            time.sleep(1.5)
            yield from self.parse_tiles(driver.page_source, category)

    @staticmethod
    def last_page_number(html):
        pages = [int(n) for n in _PAGE_NUM_RE.findall(html)]
        return max(pages) if pages else 1

    def parse_tiles(self, html, category):
        sel = Selector(text=html)
        for li in sel.css("li"):
            product_id = li.attrib.get("data-testid", "")
            if not product_id.isdigit():
                continue

            name = li.css(".online-components-product-tile-product-heading__heading a::text").get()
            url = li.css("a.online-components-product-tile-product-link__link::attr(href)").get()
            price_text = li.css(".online-components-product-tile-price__text::text").get()
            if not name or not price_text:
                continue

            price_match = re.search(r"[\d.]+", price_text)
            if not price_match:
                continue

            yield {
                "product_name": name.strip(),
                "product_price": float(price_match.group()),
                "product_url": url or "",
                "product_size": name.strip(),  # size is usually embedded in the name text
                "product_id": product_id,
                "category": category,
            }
