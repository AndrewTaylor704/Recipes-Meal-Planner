"""Shared scroll-and-harvest scraper for supermarket sites that virtualize their product
grid: only tiles near the viewport exist in the DOM at any moment, the rest sit as
skeleton placeholders, so a single page load/scroll-to-bottom only ever captures a
fraction of a category's products. Morrisons and Ocado run on the same commerce platform
(identical "fop-*" data-test attributes) and both need this; unlike
Tesco/Sainsbury's/Asda/Waitrose, headless Chrome isn't blocked here, so no visible
browser window is required.
"""

import re
import time

from selenium import webdriver
from selenium.webdriver.chrome.options import Options

EXTRACT_TILES_JS = """
return Array.from(document.querySelectorAll('[data-test^="fop-wrapper"]')).map(el => {
    const title = el.querySelector('[data-test="fop-title"]');
    const price = el.querySelector('[data-test="fop-price"]');
    const size = el.querySelector('[data-test="fop-size"]');
    const link = el.querySelector('[data-test="fop-product-link"]');
    return {
        title: title ? title.textContent : null,
        price: price ? price.textContent : null,
        size: size ? size.textContent : null,
        href: link ? link.getAttribute('href') : null,
    };
}).filter(p => p.title && p.href);
"""


def make_headless_driver() -> webdriver.Chrome:
    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--window-size=1400,2000")
    return webdriver.Chrome(options=options)


def parse_price(raw):
    if not raw:
        return None
    match = re.search(r"\d+\.\d+", raw.replace(",", ""))
    return float(match.group()) if match else None


def parse_size(raw):
    if not raw:
        return None
    return raw.split("Ordinarily")[0].strip() or None


def scroll_and_harvest(driver, url, max_scrolls=2500, stable_limit=5):
    """Loads url, then repeatedly scrolls and re-reads the virtualized grid, accumulating
    every tile seen along the way (keyed by href) until no new tile has appeared for
    `stable_limit` consecutive rounds - a single scroll-to-bottom only ever captures
    whatever's on screen at that instant, dropping everything scrolled past earlier.

    max_scrolls is a runaway guard, not the expected stopping mechanism - categories
    should end via the stable_limit check when the grid stops yielding new tiles.
    The old cap of 400 was silently truncating every large category at ~2,750 products
    (Ocado's six biggest categories all "ended" within 13 items of each other - real
    category sizes don't cluster like that), while small categories were never
    affected since they hit stable_limit long before the cap. 2500 scrolls covers
    ~17,000+ products per category before the guard kicks in."""
    driver.get(url)
    time.sleep(3)

    collected = {}
    last_count = -1
    stable_rounds = 0

    for _ in range(max_scrolls):
        for tile in driver.execute_script(EXTRACT_TILES_JS):
            collected[tile["href"]] = tile
        driver.execute_script("window.scrollBy(0, 600);")
        time.sleep(0.4)

        if len(collected) == last_count:
            stable_rounds += 1
            if stable_rounds > stable_limit:
                break
        else:
            stable_rounds = 0
        last_count = len(collected)

    return collected


def tile_to_item(tile, category, base_url):
    price = parse_price(tile["price"])
    if price is None or not tile["href"]:
        return None
    product_id = tile["href"].rstrip("/").rsplit("/", 1)[-1]
    return {
        "product_name": tile["title"].strip(),
        "product_price": price,
        "product_url": base_url + tile["href"],
        "product_size": parse_size(tile["size"]),
        "product_id": product_id,
        "category": category,
    }
