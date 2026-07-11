import re
import time

from parsel import Selector
from selenium.webdriver.common.by import By

from ._selenium_base import SeleniumSpider

# Same Akamai/Cloudflare headless-Chrome block as Tesco/Sainsbury's (see tesco.py) - needs
# a real, visible Chrome window.
#
# Asda's /groceries/{category} pages are curated landing pages with no aisle/category
# browse mechanism found (no sitemap, no taxonomy in page data, no subcategory links) -
# but /groceries/search/{term} does paginate properly via a "Next" button click (a direct
# ?page=N navigation silently fails; it only works through client-side route changes). So
# rather than category browsing, this enumerates a broad set of common grocery search
# terms and pages through each one, deduping by product id - not a true exhaustive
# catalogue, but far broader than the handful of curated per-category items available
# any other way found in the time available.

SEARCH_TERMS = [
    "milk", "bread", "cheese", "chicken", "beef", "pork", "lamb", "fish", "salmon",
    "prawns", "eggs", "butter", "yogurt", "pasta", "rice", "potatoes", "onions",
    "tomatoes", "apples", "bananas", "oranges", "carrots", "broccoli", "spinach",
    "lettuce", "cucumber", "peppers", "mushrooms", "garlic", "ginger", "lemon", "lime",
    "flour", "sugar", "salt", "pepper", "olive oil", "vegetable oil", "vinegar",
    "soy sauce", "ketchup", "mayonnaise", "mustard", "honey", "jam", "peanut butter",
    "cereal", "porridge", "coffee", "tea", "orange juice", "water", "beer", "wine",
    "crisps", "chocolate", "biscuits", "cake", "ice cream", "frozen peas",
    "frozen chips", "pizza", "burgers", "sausages", "bacon", "ham", "turkey", "tuna",
    "soup", "baked beans", "tinned tomatoes", "curry sauce", "stock cubes", "herbs",
    "spices", "nuts", "dried fruit",
]
# Deliberately excluded: baby food, nappies, toilet roll, washing up liquid, laundry
# detergent, shampoo, toothpaste, deodorant, dog food, cat food - none of these are
# human food, and searching for them was how non-food items (e.g. a scented fabric
# conditioner) ended up matched against recipe ingredients like "lime". See
# mealplanner.etl.NON_FOOD_CATEGORY_KEYWORDS for the equivalent filter at load time.

MAX_PAGES_PER_TERM = 5


class AsdaSpider(SeleniumSpider):
    name = "asda"
    allowed_domains = ["asda.com"]
    custom_settings = {"FEEDS": {"asda.csv": {"format": "csv", "overwrite": True}},}

    def __init__(self, terms=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.terms = terms.split(",") if terms else SEARCH_TERMS

    async def start(self):
        for term in self.terms:
            yield self.selenium_request(
                f"https://www.asda.com/groceries/search/{term.replace(' ', '%20')}",
                meta={"term": term},
            )

    def parse(self, response):
        yield from self.scrape_term(response.meta["term"])

    def parse_error(self, failure):
        # See tesco.py - protects against a future switch from immediate-403 to a hang.
        yield from self.scrape_term(failure.request.meta["term"])

    def scrape_term(self, term):
        # A fresh driver per term - reusing one across navigations silently broke price
        # lookup on every category after the first when this was tried for the old
        # category-hub approach (stale client-side router/hydration state, most likely).
        driver = self.fresh_driver()
        driver.get(f"https://www.asda.com/groceries/search/{term.replace(' ', '%20')}")
        time.sleep(5)

        seen_ids: set[str] = set()
        total = 0
        for page_num in range(1, MAX_PAGES_PER_TERM + 1):
            for _ in range(3):
                driver.execute_script("window.scrollBy(0, 900);")
                time.sleep(0.4)

            sel = Selector(text=driver.page_source)
            for item in self.extract_items(sel, term):
                if item["product_id"] in seen_ids:
                    continue
                seen_ids.add(item["product_id"])
                total += 1
                yield item

            if page_num == MAX_PAGES_PER_TERM:
                break
            try:
                next_btn = driver.find_element(
                    By.XPATH, "//button[normalize-space()='Next'] | //a[normalize-space()='Next']"
                )
                driver.execute_script("arguments[0].scrollIntoView();", next_btn)
                time.sleep(0.3)
                driver.execute_script("arguments[0].click();", next_btn)
                time.sleep(2.5)
            except Exception:
                break

        self.logger.info("Asda search '%s': %d products", term, total)

    @staticmethod
    def extract_items(sel, term):
        for link in sel.css('a[data-testid^="product-name-btn-"]'):
            test_id = link.attrib.get("data-testid", "")
            product_id = test_id.removeprefix("product-name-btn-")
            name = "".join(link.css("::text").getall()).strip()
            href = link.attrib.get("href", "")
            if not name:
                continue

            card = link.xpath("ancestor::*[.//*[@data-locator='txt-product-price']][1]")
            if not card:
                continue
            price_text = " ".join(card.css('[data-locator="txt-product-price"] ::text').getall())
            price_match = re.search(r"[\d.]+", price_text.replace("actual price", ""))
            if not price_match:
                continue

            yield {
                "product_name": name,
                "product_price": float(price_match.group()),
                "product_url": ("https://www.asda.com" + href) if href.startswith("/") else href,
                "product_size": name,
                "product_id": product_id,
                "category": term,
            }
