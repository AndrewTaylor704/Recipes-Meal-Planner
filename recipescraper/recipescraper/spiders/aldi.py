import re

import scrapy
import scrapy.signals
from parsel import Selector
from selenium.common.exceptions import WebDriverException

from ._virtualized_grid import make_headless_driver

# Aldi's category pages need a real browser (client-side rendered) but not a *visible*
# one - like Morrisons/Ocado, headless Chrome isn't blocked here.
#
# This spider was previously written against a much older version of Aldi's site: a
# server-rendered page with a `data-context` JSON blob and a separate authenticated
# /api/product/calculatePrices call needed to get real prices, driven through
# scrapy_selenium.SeleniumRequest. That third-party middleware needs an explicit
# chromedriver executable path (SELENIUM_DRIVER_EXECUTABLE_PATH) rather than Selenium
# 4's own built-in driver auto-management - with no chromedriver on this machine's PATH,
# it silently disabled itself and fell through to Scrapy's native downloader, which
# Aldi's WAF blocks outright (403).
#
# The site itself has also been completely rebuilt since: a Vue-style frontend with
# `data-test="product-tile"` cards (old category slugs like /en-GB/vegan-range now
# redirect to a canonical /products/<slug>/k/<id> URL), and - conveniently - the real,
# final price is embedded directly in each tile's own HTML, so the old separate
# same-origin price-lookup call isn't needed at all any more.
#
# Like Sainsbury's/Waitrose, each of these top-level category pages is a curated
# *preview* hub, not the full catalogue - e.g. "fresh-food" only shows meat and fruit
# tiles, entirely omitting its own "vegetables" subcategory (found by inspecting the
# live nav: /products/fresh-food/vegetables/k/...). So this discovers and crawls each
# top-level category's listed subcategories too, not just the hub page itself.
CATEGORIES = ['vegan-range', 'bakery', 'fresh-food', 'drinks', 'food-cupboard', 'frozen', 'chilled-food']
# Deliberately excluded: baby-toddler, health-beauty, household, pet-care - none of
# these are food, and scraping them was how non-food items (e.g. a scented fabric
# conditioner) ended up matched against recipe ingredients like "lime".

_PRICE_RE = re.compile(r"[\d.]+")
_TRAILING_DIGITS_RE = re.compile(r"(\d+)$")
# Matches a one-level-deep subcategory link (e.g. /products/fresh-food/vegetables/k/123)
# under a *specific* top-level slug, filled in per-category below - every page carries
# the site's entire global nav menu (every top-level category's own subcategories, not
# just the current one's), so matching without pinning the slug would pull in every
# other category's subcategories too, including the ones deliberately excluded (baby,
# health-beauty, pets, household).
_SUBCATEGORY_LINK_TEMPLATE = r'href="(/products/{slug}/[a-z0-9-]+/k/\d+)"'
_CANONICAL_SLUG_RE = re.compile(r"/products/([a-z0-9-]+)/")


class AldiSpider(scrapy.Spider):
    name = "aldi"
    allowed_domains = ["aldi.co.uk"]
    custom_settings = {"FEEDS": {"aldi.csv": {"format": "csv", "overwrite": True}}}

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
        for category in CATEGORIES:
            url = f"https://groceries.aldi.co.uk/en-GB/{category}?&page=1"
            yield self._selenium_request(url, category, "discover")

    def parse(self, response):
        yield from self._handle(response.meta["url"], response.meta["category"], response.meta["kind"])

    def parse_error(self, failure):
        meta = failure.request.meta
        yield from self._handle(meta["url"], meta["category"], meta["kind"])

    def _selenium_request(self, url, category, kind):
        # The dummy request's own response is never used - only its meta and the fact
        # that it reaches a callback either way (403 or timeout), same pattern as
        # vegrecipesofindia.py and the other headless-Selenium spiders here.
        return scrapy.Request(
            url, callback=self.parse, errback=self.parse_error,
            meta={"url": url, "category": category, "kind": kind, "handle_httpstatus_list": [403],
                  "download_timeout": 8, "dont_retry": True},
            dont_filter=True,
        )

    def _handle(self, url, category, kind):
        if self.driver is None:
            self.driver = make_headless_driver()
        try:
            self.driver.get(url)
        except WebDriverException:
            # Headless Chrome tabs occasionally crash under sustained use over a long
            # crawl (unrelated to this site specifically - seen on the recipe-blog
            # spiders too, see _selenium_pool.py) - one retry with a fresh driver rather
            # than losing the rest of the crawl to an unhandled exception.
            self.driver.quit()
            self.driver = make_headless_driver()
            self.driver.get(url)
        html = self.driver.page_source
        sel = Selector(text=html)

        for item in self.parse_tiles(sel, category):
            yield item

        if kind == "discover":
            # The hub page's own content is scraped above; this additionally follows
            # every subcategory *of this same top-level category* it links to, since
            # that's where the real catalogue lives. The canonical slug is read from the
            # post-redirect URL (e.g. our "vegan-range" resolves to the site's own
            # "vegetarian-plant-based") rather than assumed from our CATEGORIES entry,
            # since the two don't always match.
            slug_match = _CANONICAL_SLUG_RE.search(self.driver.current_url)
            if slug_match:
                subcategory_re = re.compile(_SUBCATEGORY_LINK_TEMPLATE.format(slug=re.escape(slug_match.group(1))))
                for href in sorted(set(subcategory_re.findall(html))):
                    yield self._selenium_request(f"https://www.aldi.co.uk{href}?page=1", category, "listing")

        next_href = sel.css('a[data-test="next-page"]::attr(href)').get()
        if next_href:
            next_url = next_href if next_href.startswith("http") else f"https://www.aldi.co.uk{next_href}"
            # The hub page is itself paginated - without downgrading "discover" to
            # "listing" here, its page 2, 3, ... would each re-trigger subcategory
            # discovery from scratch, re-queueing (and re-crawling) the same ~13
            # subcategories once per hub page. This is exactly what caused the same
            # product to be scraped 37 times in one real run (88% duplicate rows
            # overall) - discovery must fire exactly once per top-level category, on
            # its first page only.
            next_kind = "listing" if kind == "discover" else kind
            yield self._selenium_request(next_url, category, next_kind)

    def parse_tiles(self, sel: Selector, category: str):
        for tile in sel.css('[data-test="product-tile"]'):
            href = tile.css("a::attr(href)").get()
            if not href:
                continue

            brand = self._clean_label(tile.css('[data-test="product-tile__brandname"] p::attr(aria-label)').get())
            name = self._clean_label(tile.css('[data-test="product-tile__name"] p::attr(aria-label)').get())
            if not name:
                continue
            full_name = f"{brand} {name}".strip() if brand else name

            price_text = tile.css('[data-test="product-tile__price"] .base-price__regular span::text').get()
            price_match = _PRICE_RE.search(price_text or "")
            if not price_match:
                # No usable price (e.g. "out of stock" tiles show no price at all) -
                # skip rather than yield a priceless product.
                continue

            size = tile.css('[data-test="product-tile__unit-of-measurement"] p::text').get()
            id_match = _TRAILING_DIGITS_RE.search(href)
            product_id = id_match.group(1) if id_match else href

            yield {
                "product_name": full_name,
                "product_price": float(price_match.group()),
                "product_url": href if href.startswith("http") else f"https://www.aldi.co.uk{href}",
                "product_size": (size or "").strip() or None,
                "product_id": product_id,
                "category": category,
            }

    @staticmethod
    def _clean_label(value):
        # aria-labels here come with a trailing comma (e.g. "UHT Unsweetened Almond
        # Drink,") - a quirk of how the frontend joins screen-reader text fragments.
        return (value or "").rstrip(",").strip() or None
