"""Spot-checks that a sample of already-scraped recipes' stored `method` text still
faithfully matches what the *original source webpage* actually says right now - a
distinct concern from mealplanner.llm_audit (ingredient-product match quality) and
mealplanner.match_coverage (match rate). This is the only tool that re-checks against
the live page rather than trusting whatever's already in the database: a site can
rewrite a recipe's method after we scraped it, or redesign its markup so a spider
quietly stops extracting anything useful, and neither would ever show up in a DB-only
audit.

Usage:
    .venv/Scripts/python.exe -m mealplanner.recipe_fidelity --per-source 5
"""

import argparse
import difflib
import random
import re
import sys

import requests
from parsel import Selector
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from mealplanner.etl import DB_PATH
from mealplanner.models import Recipe
from mealplanner.recipe_enrichment import SELENIUM_SOURCES
from recipescraper.spiders import _immediate_media as im
from recipescraper.spiders import _jsonld_recipe as jld
from recipescraper.spiders._virtualized_grid import make_headless_driver
from recipescraper.spiders.harighotra import _extract_recipe_lenient

REQUEST_TIMEOUT = 15

# A stored `method` this different from the freshly re-fetched live text is a real
# discrepancy worth a human's attention, not just scrape-time noise (every spider
# already strips commas from its own stored `method` before saving it, and whitespace
# collapses during normalization here - neither of those ever drags the ratio down
# anywhere close to this threshold on their own).
MATCH_THRESHOLD = 0.8


def sample_recipes_stratified_by_source(session: Session, per_source: int = 5, seed: int = 0) -> list[Recipe]:
    """Every recipe source contributes up to `per_source` recipes (fewer if it has
    less than that many) rather than plain random sampling across the whole table,
    so a single huge source (archanaskitchen, bbcgoodfood) can't crowd out a small
    or newly-added one (dantoombs, harighotra) that deserves checking just as much."""
    rows = session.query(Recipe.id, Recipe.source).all()
    ids_by_source: dict[str, list[int]] = {}
    for recipe_id, source in rows:
        ids_by_source.setdefault(source, []).append(recipe_id)

    rng = random.Random(seed)
    sample_ids: list[int] = []
    for source in sorted(ids_by_source):
        sample_ids.extend(rng.sample(ids_by_source[source], min(per_source, len(ids_by_source[source]))))

    recipes = session.query(Recipe).filter(Recipe.id.in_(sample_ids)).all()
    rng.shuffle(recipes)
    return recipes


def _fetch_html(url: str, source: str, driver=None) -> str | None:
    if source in SELENIUM_SOURCES:
        if driver is None:
            return None
        try:
            driver.get(url)
            return driver.page_source
        except Exception:
            return None
    try:
        response = requests.get(url, headers={"User-Agent": jld.HONEST_USER_AGENT}, timeout=REQUEST_TIMEOUT)
        if response.ok:
            # requests falls back to guessing an encoding from HTTP headers (often
            # ISO-8859-1) when a site's response doesn't declare a charset clearly -
            # wrong for these UTF-8 pages, and silently mangles any non-ASCII character
            # ("ºC" becomes "ÂºC") without ever raising an error. apparent_encoding runs
            # chardet against the actual bytes instead, which gets it right.
            response.encoding = response.apparent_encoding
            return response.text
    except requests.RequestException:
        pass
    return None


def _extract_live_method(source: str, html: str) -> str | None:
    """Dispatches to the same extraction logic that source's own spider uses at scrape
    time, so a mismatch here means the *live page* changed since scraping, not that
    this checker disagrees with the spider about how to read the same markup."""
    selector = Selector(text=html)
    if source in ("bbcgoodfood", "olivemagazine"):
        method = im.extract_method(selector)
        return method or None
    if source == "harighotra":
        recipe = _extract_recipe_lenient(selector)
    else:
        recipe = jld.extract_recipe_jsonld(selector)
    if recipe is None:
        return None
    return jld.extract_instructions(recipe.get("recipeInstructions")) or None


_WHITESPACE_RE = re.compile(r"\s+")


def _normalize(text: str | None) -> str:
    # Every spider strips commas from its own stored `method` before saving it (to keep
    # the scraped CSV parseable) - the live re-extraction here doesn't do that, so
    # without stripping commas here too, EVERY recipe with a comma in its method would
    # register as a partial mismatch purely from this known, deliberate transformation,
    # not any real drift from the source.
    text = (text or "").replace(",", "")
    return _WHITESPACE_RE.sub(" ", text).strip().lower()


def similarity(stored_method: str | None, live_method: str | None) -> float:
    """A character-level ratio (difflib's SequenceMatcher), not exact equality -
    normalizes away the whitespace/comma-stripping differences that are expected
    between our own stored `method` and a freshly re-fetched live page, without
    masking a genuinely rewritten or truncated method (which drops the ratio far
    more than that kind of noise ever does)."""
    return difflib.SequenceMatcher(None, _normalize(stored_method), _normalize(live_method)).ratio()


def check_recipe_fidelity(recipe: Recipe, driver=None) -> dict:
    result = {
        "id": recipe.id, "source": recipe.source, "url": recipe.url,
        "verdict": None, "similarity": None,
        "stored_method": recipe.method, "live_method": None,
    }
    if not recipe.method:
        result["verdict"] = "no_method_stored"
        return result

    html = _fetch_html(recipe.url, recipe.source, driver=driver)
    if html is None:
        result["verdict"] = "fetch_failed"
        return result

    live_method = _extract_live_method(recipe.source, html)
    result["live_method"] = live_method
    if not live_method:
        result["verdict"] = "could_not_extract_live"
        return result

    score = similarity(recipe.method, live_method)
    result["similarity"] = score
    result["verdict"] = "match" if score >= MATCH_THRESHOLD else "mismatch"
    return result


def run_fidelity_sample(per_source: int = 5, seed: int = 0) -> list[dict]:
    engine = create_engine(f"sqlite:///{DB_PATH}")
    with Session(engine) as session:
        recipes = sample_recipes_stratified_by_source(session, per_source=per_source, seed=seed)

    driver = None
    results = []
    try:
        for recipe in recipes:
            if recipe.source in SELENIUM_SOURCES and driver is None:
                driver = make_headless_driver()
            results.append(check_recipe_fidelity(recipe, driver=driver))
    finally:
        if driver is not None:
            driver.quit()
    return results


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser()
    parser.add_argument("--per-source", type=int, default=5)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()

    results = run_fidelity_sample(per_source=args.per_source, seed=args.seed)

    by_source: dict[str, list[dict]] = {}
    for r in results:
        by_source.setdefault(r["source"], []).append(r)

    verdicts = ["match", "mismatch", "no_method_stored", "fetch_failed", "could_not_extract_live"]
    print(f"{'source':25s} {'sampled':>8s}" + "".join(f" {v:>16s}" for v in verdicts))
    for source, rows in sorted(by_source.items()):
        counts = {v: 0 for v in verdicts}
        for r in rows:
            counts[r["verdict"]] += 1
        print(f"{source:25s} {len(rows):>8d}" + "".join(f" {counts[v]:>16d}" for v in verdicts))

    mismatches = [r for r in results if r["verdict"] == "mismatch"]
    if mismatches:
        print("\nMismatches for review:")
        for r in mismatches:
            print(f"\n[{r['source']}] {r['url']} (similarity={r['similarity']:.2f})")
            print(f"  stored: {(r['stored_method'] or '')[:200]}")
            print(f"  live:   {(r['live_method'] or '')[:200]}")


if __name__ == "__main__":
    main()
