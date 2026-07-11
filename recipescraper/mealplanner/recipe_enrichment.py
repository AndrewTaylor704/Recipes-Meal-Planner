"""Fetches the live recipe page (via the stored Recipe.url) at plan/PDF-generation time
to pull the original, unflattened method text and a hero photo - richer than what's
stored in the DB (several spiders strip commas from `method` to keep the scraped CSV
parseable, and none of them store an image at all).

Deliberately not stored in the DB or bulk re-scraped - this is a best-effort, on-demand
enrichment for whatever recipes are actually in the current plan, with a small on-disk
cache so regenerating a PDF for the same recipes doesn't re-fetch every time. A failed
fetch/parse for any given recipe just means falling back to what's already in the DB
(recipe.method, no photo) - never fatal to the export.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

import requests
from parsel import Selector

from recipescraper.spiders import _jsonld_recipe as jld
from recipescraper.spiders._virtualized_grid import make_headless_driver

CACHE_DIR = Path(__file__).resolve().parent.parent / ".recipe_cache"
REQUEST_TIMEOUT = 8

# These sources' WAF blocks a plain HTTP client (requests/urllib gets a 403 regardless
# of headers - confirmed empirically when building these spiders, see
# vegrecipesofindia.py) - a live re-fetch needs a real headless browser instead.
SELENIUM_SOURCES = {"vegrecipesofindia", "hotthaikitchen", "hungryinthailand", "panlasangpinoy"}


@dataclass
class RecipeEnrichment:
    # Ordered list of individual method steps, preserved as separate entries (not
    # flattened into one paragraph like the DB-stored Recipe.method) so a real numbered
    # list can be rendered instead of a wall of text.
    steps: list[str] | None = None
    image_bytes: bytes | None = None


def _cache_paths(url: str) -> tuple[Path, Path]:
    key = hashlib.sha256(url.encode()).hexdigest()
    return CACHE_DIR / f"{key}.json", CACHE_DIR / f"{key}.img"


def _load_cache(url: str) -> RecipeEnrichment | None:
    meta_path, img_path = _cache_paths(url)
    if not meta_path.exists():
        return None
    data = json.loads(meta_path.read_text(encoding="utf-8"))
    image_bytes = img_path.read_bytes() if img_path.exists() else None
    return RecipeEnrichment(steps=data.get("steps") or None, image_bytes=image_bytes)


def _save_cache(url: str, enrichment: RecipeEnrichment) -> None:
    CACHE_DIR.mkdir(exist_ok=True)
    meta_path, img_path = _cache_paths(url)
    meta_path.write_text(json.dumps({"steps": enrichment.steps}), encoding="utf-8")
    if enrichment.image_bytes:
        img_path.write_bytes(enrichment.image_bytes)


def _extract_image_url(recipe_jsonld: dict) -> str | None:
    # schema.org's `image` is sometimes a bare URL string, sometimes a list of them,
    # sometimes an ImageObject (or list of ImageObjects) with the URL under "url" -
    # picks the first usable one across any of those shapes.
    image = recipe_jsonld.get("image")
    if isinstance(image, list):
        image = image[0] if image else None
    if isinstance(image, dict):
        image = image.get("url")
    return image if isinstance(image, str) else None


def _download_image(image_url: str) -> bytes | None:
    try:
        resp = requests.get(image_url, headers={"User-Agent": jld.HONEST_USER_AGENT}, timeout=REQUEST_TIMEOUT)
        if resp.ok:
            return resp.content
    except requests.RequestException:
        pass
    return None


def _parse_page(html: str) -> RecipeEnrichment:
    sel = Selector(text=html)
    recipe_jsonld = jld.extract_recipe_jsonld(sel)
    if recipe_jsonld is None:
        return RecipeEnrichment()
    steps = jld.extract_instruction_steps(recipe_jsonld.get("recipeInstructions")) or None
    image_url = _extract_image_url(recipe_jsonld)
    image_bytes = _download_image(image_url) if image_url else None
    return RecipeEnrichment(steps=steps, image_bytes=image_bytes)


def _fetch_via_requests(url: str) -> str | None:
    try:
        resp = requests.get(url, headers={"User-Agent": jld.HONEST_USER_AGENT}, timeout=REQUEST_TIMEOUT)
        if resp.ok:
            return resp.text
    except requests.RequestException:
        pass
    return None


def enrich_recipes(recipes: list) -> dict[int, RecipeEnrichment]:
    """Best-effort live enrichment for a batch of recipes (typically one plan's worth),
    keyed by recipe.id. A recipe missing from the result just means the live fetch
    didn't produce anything better than what's already stored - callers should always
    fall back to recipe.method / no image rather than treat an absence as an error.
    Shares a single headless driver across every Selenium-only source in the batch
    (rather than one per recipe) so enriching a plan with several such recipes doesn't
    launch a fresh browser for each one."""
    results: dict[int, RecipeEnrichment] = {}
    driver = None
    try:
        for recipe in recipes:
            if not recipe.url:
                continue
            cached = _load_cache(recipe.url)
            if cached is not None:
                results[recipe.id] = cached
                continue

            if recipe.source in SELENIUM_SOURCES:
                if driver is None:
                    driver = make_headless_driver()
                driver.get(recipe.url)
                html = driver.page_source
            else:
                html = _fetch_via_requests(recipe.url)

            if not html:
                continue
            enrichment = _parse_page(html)
            if enrichment.steps or enrichment.image_bytes:
                _save_cache(recipe.url, enrichment)
                results[recipe.id] = enrichment
    finally:
        if driver is not None:
            driver.quit()
    return results
