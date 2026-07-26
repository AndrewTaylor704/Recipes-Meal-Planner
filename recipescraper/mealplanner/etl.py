"""Loads the scraped recipes.csv / <supermarket>.csv files into the SQLite database,
parsing ingredient lines and building candidate ingredient-to-product matches.

Run from the recipescraper/ directory:
    .venv/Scripts/python.exe -m mealplanner.etl
"""

import argparse
import json
import re
import time
import unicodedata
from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine, func
from sqlalchemy.orm import Session, selectinload

from mealplanner.calorie_estimator import estimate_missing_nutrition
from mealplanner.usda_nutrition import estimate_nutrition_from_usda
from mealplanner.ingredient_parser import parse_ingredient
from mealplanner.models import (
    Base,
    Ingredient,
    IngredientProductCorrection,
    IngredientProductMatch,
    MealHistory,
    PriceObservation,
    Product,
    Recipe,
    RecipeIngredient,
    Supermarket,
)
from mealplanner.store_cupboard import classify_is_store_cupboard
from mealplanner.time_inference import infer_times_from_method

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "mealplanner.db"

_TIME_RE = re.compile(r"(\d+)\s*hr|(\d+)\s*min")


def parse_time_to_minutes(value: str | float | None) -> int | None:
    if value is None or (isinstance(value, float)) or not str(value).strip():
        return None
    total = 0
    found = False
    for hours, minutes in _TIME_RE.findall(str(value)):
        if hours:
            total += int(hours) * 60
            found = True
        if minutes:
            total += int(minutes)
            found = True
    return total if found else None


def parse_serves(value: str | float | None) -> int | None:
    if value is None:
        return None
    match = re.search(r"\d+", str(value))
    return int(match.group()) if match else None


def parse_rating(value: str | float | None) -> float | None:
    if value is None:
        return None
    match = re.search(r"([\d.]+)\s*out of\s*5", str(value))
    return float(match.group(1)) if match else None


# Kitchen equipment and section headers that some sources' JSON-LD recipeIngredient
# arrays list alongside actual ingredients - not food at all, so they can never have a
# product match and shouldn't even become an Ingredient row. Found live: "kitchen
# string", "muslin cloth", "cupcake liners", "you'll need" (a bare section-header line
# with no ingredient content), "mix-ins" (a vague section header, not itself a food).
# Found in a second round of the same stratified no-match sampling: more equipment
# items across isabeleats, vickypham, giverecipe, spanishsabores, mygreekdish,
# omnivorescookbook.
_NON_INGREDIENT_ENTRIES = {
    "kitchen string", "muslin cloth", "cupcake liners", "you'll need", "mix-ins",
    "roasting pan", "mesh bag", "kitchen twine", "a sharp knife", "wooden skewers",
    "grease proof paper", "kitchen gloves", "butcher's twine",
}


def load_recipes(
    session: Session, csv_path: Path, source: str = "bbcgoodfood", max_recipes: int | None = None
) -> None:
    try:
        df = pd.read_csv(csv_path)
    except pd.errors.EmptyDataError:
        # A spider that got fully blocked (WAF, connection reset, etc.) still writes its
        # feed file with just a header row or nothing at all - treat that as "0 recipes
        # from this source this run" rather than crashing the whole reload and leaving
        # every source after it in RECIPE_SOURCES un-loaded.
        print(f"  {csv_path.name} is empty - skipping this source for this reload")
        return

    # Captured from the full, uncapped CSV (before any max_recipes sampling below
    # narrows df) - used to prune stale recipes at the end of this function. Without
    # this, a recipe upserts by URL but is never deleted once its URL stops appearing
    # in a fresh re-scrape of this source, so a recipe a spider fix intentionally
    # excludes (verified live: archanaskitchen.py skipping ~1,241 Hindi-language
    # recipes) or one the site itself removed just lingers in the database forever,
    # along with its now-stale RecipeIngredient rows.
    urls_in_csv = set(df["recipe_url"].dropna())

    if max_recipes is not None and len(df) > max_recipes:
        # Never let random sampling silently drop a recipe the user has already engaged
        # with (favourited, disliked/"never again", rated, or actually cooked before) -
        # those are always kept regardless of the cap, since losing that history on a
        # routine re-scrape would be far worse than the DB staying a bit over the cap.
        # Only the remaining slots are filled by random sample from the rest.
        engaged_urls = {
            r.url for r in session.query(Recipe).filter(
                Recipe.url.in_(df["recipe_url"].tolist()),
                (Recipe.is_favorite == True) | (Recipe.is_disliked == True)  # noqa: E712
                | Recipe.user_rating.isnot(None) | Recipe.last_planned_at.isnot(None),
            )
        }
        protected_df = df[df["recipe_url"].isin(engaged_urls)]
        remaining_df = df[~df["recipe_url"].isin(engaged_urls)]
        remaining_cap = max_recipes - len(protected_df)
        # A fixed seed rather than a fresh random one each run - re-loading the same,
        # unchanged CSV should pick the same rows every time (stable across repeated ETL
        # runs), rather than the sampled set silently shuffling on every reload. A real
        # re-scrape naturally refreshes the pool anyway since the CSV content changes.
        if remaining_cap > 0 and len(remaining_df) > remaining_cap:
            remaining_df = remaining_df.sample(n=remaining_cap, random_state=42)
        elif remaining_cap <= 0:
            remaining_df = remaining_df.iloc[0:0]
        df = pd.concat([protected_df, remaining_df])

    # Preloaded once instead of one SELECT per row/ingredient-line - at ~11,000 recipes
    # averaging ~10 ingredient lines each, the per-row queries this replaced were on the
    # order of 100,000+ sequential round trips for a single CSV.
    recipes_by_url = {r.url: r for r in session.query(Recipe).all()}
    ingredients_by_name = {i.name: i for i in session.query(Ingredient).all()}

    for _, row in df.iterrows():
        url = row.get("recipe_url")
        if not isinstance(url, str) or not url:
            continue

        recipe = recipes_by_url.get(url)
        if recipe is None:
            recipe = Recipe(url=url, source=source)
            session.add(recipe)
            recipes_by_url[url] = recipe

        recipe.title = row.get("title")
        recipe.difficulty = row.get("difficulty")
        recipe.calories = pd.to_numeric(row.get("calories"), errors="coerce")
        recipe.protein_g = pd.to_numeric(row.get("protein_g"), errors="coerce")
        recipe.fat_g = pd.to_numeric(row.get("fat_g"), errors="coerce")
        recipe.carbs_g = pd.to_numeric(row.get("carbs_g"), errors="coerce")
        recipe.salt_g = pd.to_numeric(row.get("salt_g"), errors="coerce")
        recipe.saturates_g = pd.to_numeric(row.get("saturates_g"), errors="coerce")
        recipe.serves = parse_serves(row.get("serves"))
        recipe.rating = parse_rating(row.get("rating"))
        recipe.method = row.get("method")
        recipe.prep_time_mins = parse_time_to_minutes(row.get("prep_time")) or _to_int(row.get("prep_time"))
        recipe.cook_time_mins = parse_time_to_minutes(row.get("cook_time")) or _to_int(row.get("cook_time"))

        recipe.times_inferred = False
        if recipe.prep_time_mins is None or recipe.cook_time_mins is None:
            inferred_prep, inferred_cook = infer_times_from_method(recipe.method)
            if recipe.prep_time_mins is None and inferred_prep is not None:
                recipe.prep_time_mins = inferred_prep
                recipe.times_inferred = True
            if recipe.cook_time_mins is None and inferred_cook is not None:
                recipe.cook_time_mins = inferred_cook
                recipe.times_inferred = True

        # `is not None` throughout, not `or` - a genuinely-zero prep/cook time (e.g. a
        # no-cook recipe) is a real, known total, not "unknown". Using `or` here
        # previously conflated the two and silently excluded ~31% of recipes from any
        # cook-time-limited plan (verified against the live DB).
        if recipe.prep_time_mins is None and recipe.cook_time_mins is None:
            recipe.total_time_mins = None
        else:
            recipe.total_time_mins = (recipe.prep_time_mins or 0) + (recipe.cook_time_mins or 0)
        recipe.courses = row.get("courses") if isinstance(row.get("courses"), str) else None
        recipe.keywords = row.get("keywords") if isinstance(row.get("keywords"), str) else None
        # Some sources (the newer Indian/Thai ones) give a real per-recipe cuisine
        # directly from their own JSON-LD, unlike BBC Good Food where it only comes from
        # the separate cuisine_tags spider/CSV (load_cuisine_tags below) - set it here
        # when the CSV has it, left None otherwise rather than guessed at.
        scraped_cuisine = row.get("cuisine")
        if isinstance(scraped_cuisine, str) and scraped_cuisine.strip():
            recipe.cuisine = scraped_cuisine.strip()

        for flag in (
            "vegetarian", "vegan", "healthy", "high_protein", "low_calorie", "low_fat",
            "freezable", "low_sugar", "gluten_free", "easily_doubled", "easily_halved",
            "high_fibre", "dairy_free", "egg_free", "keto", "low_carb", "nut_free",
        ):
            setattr(recipe, flag, bool(row.get(flag)))

        if recipe.id is None:
            # Only a brand-new recipe needs this - assigns its id immediately (now that
            # its NOT NULL fields are set) so the bulk delete and RecipeIngredient
            # inserts below can reference it directly via a plain FK value.
            session.flush()

        # Bulk-delete this recipe's existing ingredient lines directly via a plain FK
        # filter, bypassing the ORM relationship collection entirely - the previous
        # recipe.ingredients.clear() required lazily loading that entire collection
        # first just to turn around and delete it, the same N+1 pattern fixed in
        # load_products' price_observations (measured there: ~84 minutes of an ~98
        # minute reload). A brand-new recipe has no existing rows, so this is a cheap
        # no-op for it.
        session.query(RecipeIngredient).filter_by(recipe_id=recipe.id).delete(synchronize_session=False)

        ingredients_raw = row.get("ingredients_json")
        if isinstance(ingredients_raw, str) and ingredients_raw:
            for entry in json.loads(ingredients_raw):
                name = (entry.get("name") or "").strip().lower()
                if not name or name in _NON_INGREDIENT_ENTRIES:
                    continue
                parsed_qty = parse_ingredient(entry.get("quantity_text", ""))

                ingredient = ingredients_by_name.get(name)
                if ingredient is None:
                    ingredient = Ingredient(name=name, is_store_cupboard=classify_is_store_cupboard(name))
                    session.add(ingredient)
                    # Assigns ingredient.id immediately, for the same reason as above -
                    # only hit for a genuinely new ingredient name, not every row.
                    session.flush()
                    ingredients_by_name[name] = ingredient

                note = entry.get("note", "")
                raw_text = f"{entry.get('quantity_text', '')} {name} {note}".strip()
                # Plain recipe_id/ingredient_id FK values, not the ingredient= / recipe=
                # relationship kwargs - assigning either of those triggers SQLAlchemy's
                # back_populates mechanism to lazily load the *other* side's entire
                # existing collection first (ingredient.recipe_uses for a staple like
                # "salt" or "onion" can run into the thousands) just to append one row
                # to it. Measured this alone accounting for most of an 8,001-row source
                # taking 197s even after the recipe.ingredients.clear() fix above.
                session.add(
                    RecipeIngredient(
                        recipe_id=recipe.id, ingredient_id=ingredient.id, raw_text=raw_text,
                        quantity=parsed_qty.quantity, unit=parsed_qty.unit,
                    )
                )

    # Prune this source's recipes that disappeared from the fresh CSV (see urls_in_csv's
    # comment above) - chunked to stay well under SQLite's bound-parameter limit on a
    # single IN (...) clause, which a source with thousands of removed recipes could
    # otherwise hit in one shot. Explicitly deletes RecipeIngredient/MealHistory rows
    # first rather than relying on the model's declared ondelete="CASCADE" - the *live*
    # mealplanner.db's on-disk schema predates that constraint being added (SQLite
    # doesn't retroactively apply a new FK clause to an already-existing table, and
    # Base.metadata.create_all only creates missing tables, not altered ones), so a bulk
    # delete relying on it raised a real FOREIGN KEY constraint error against production
    # data even though the equivalent test - against a schema freshly created from the
    # current models.py - passed.
    stale_ids = [
        r.id for r in session.query(Recipe.id, Recipe.url).filter(Recipe.source == source)
        if r.url not in urls_in_csv
    ]
    for i in range(0, len(stale_ids), 500):
        chunk = stale_ids[i:i + 500]
        session.query(RecipeIngredient).filter(RecipeIngredient.recipe_id.in_(chunk)).delete(synchronize_session=False)
        session.query(MealHistory).filter(MealHistory.recipe_id.in_(chunk)).delete(synchronize_session=False)
        session.query(Recipe).filter(Recipe.id.in_(chunk)).delete(synchronize_session=False)

    session.commit()


def _to_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# Belt-and-suspenders against non-food products (household, toiletries, baby, pet, ...)
# leaking into ingredient matching - the primary defence is simply never scraping those
# categories/search terms in the first place (see each supermarket spider's category
# list), but this catches anything that slips through: a mis-tagged product, a category
# name that changed, or a stale CSV from before a spider was fixed. Substring rather than
# exact match since recursive category crawls (Sainsbury's/Waitrose) surface subcategory
# names, not just the top-level ones excluded from the seed list.
NON_FOOD_CATEGORY_KEYWORDS = (
    "household", "health-and-beauty", "health-beauty", "toiletries", "baby", "toddler",
    "nappies", "nappy", "pet", "pet-care", "pet-shop", "pets", "home-care", "cleaning",
    "washing up liquid", "laundry", "shampoo", "toothpaste", "deodorant",
    "dog food", "cat food",
    # Found live: Waitrose/Sainsbury's category hub pages cross-link to these
    "gift", "beauty", "newsagent", "tobacconist", "toy", "lego", "candle", "diffuser",
    "stationery", "homeware", "electrical",
    # Found live via the LLM audit: an ASDA "Ultra Soft Bath Sheet ... Duck Egg" and
    # "Ultrasoft Hand Towel Duck Egg" (a genuine, correctly-labelled "towels"
    # category) matched ingredient "eggs" purely on "duck egg" being a common paint/
    # textile colour name.
    "towel", "towels", "bedding", "bathroom",
)

# Word-boundary matching, not a plain substring check - "pet" alone needs to catch
# Waitrose's actual top-level category slug (literally "pet", singular, no suffix -
# see waitrose.py's SEED_CATEGORIES comment), but a plain "pet" in category.lower()
# substring check would also wrongly flag "petit-pois"/"petit fours" (a real category
# name could plausibly contain "petit"). Regex \b doesn't work here on its own since it
# treats "_" as a word character, and Waitrose's own category slugs are underscore-
# separated ("newsagent_and_tobacconist") - "newsagent" followed by "_" would never
# hit a \b boundary. Lookarounds excluding only [a-z0-9] (not "_") from what counts as
# "the same word" as the keyword treat underscores as a separator too, alongside
# hyphens/slashes/spaces.
#
# Optional trailing "s" on every keyword rather than hand-listing every plural form -
# found live that "gift"/"diffuser" (singular) missed real category slugs "gifts"/
# "diffusers" (plural) for the exact same reason "pet" alone would've missed "pets"
# (already listed separately before this was generalised) - a strict trailing boundary
# with no plural allowance is a whack-a-mole trap for every keyword, not just one.
_NON_FOOD_CATEGORY_RE = re.compile(
    r"(?<![a-z0-9])(?:" + "|".join(re.escape(keyword) for keyword in NON_FOOD_CATEGORY_KEYWORDS)
    + r")s?(?![a-z0-9])"
)


def _is_non_food_category(category) -> bool:
    if not isinstance(category, str):
        return False
    return bool(_NON_FOOD_CATEGORY_RE.search(category.lower()))


# A second, independent check on the product's own NAME - found live: an ASDA "Essie
# Original Nail Polish" and an ASDA "Delightfully Fragrant Growing Rosemary" (a live
# potted plant, not a culinary herb) both carried a perfectly food-looking `category`
# ("pepper", "herbs" respectively - a scraping/category-assignment bug on ASDA's own
# side, not something a category-keyword check could ever catch, however complete the
# list), and were confidently matched to "apple, green" and "sprigs of rosemary"
# respectively. The category check above stays as the primary defence (cheaper, and
# category "beauty"/"pet" is a much stronger signal when it's actually correct); this
# is the belt-and-suspenders backstop for exactly the case where the category itself
# is wrong.
_NON_FOOD_PRODUCT_NAME_KEYWORDS = (
    "nail polish", "nail varnish", "mascara", "lipstick", "eyeshadow", "eye shadow",
    "shampoo", "conditioner", "shower gel", "body wash", "moisturiser", "moisturizer",
    "deodorant", "toothpaste", "mouthwash",
    "growing rosemary", "growing basil", "growing mint", "growing thyme",
    "growing chives", "growing coriander", "growing parsley", "growing herb",
    # Found live: "Silk Cut Purple" (a cigarette brand) categorised under
    # "beer-wine-spirits" - a real supermarket category that's otherwise legitimately
    # food/drink, so no category-keyword check would ever catch a tobacco product
    # bucketed alongside alcohol like this - matched to ingredient "purple or green
    # cabbage" purely on the shared colour words. Generic tobacco terms plus the
    # handful of major UK cigarette/rolling-tobacco brands, rather than an attempt at
    # an exhaustive brand list.
    "cigarette", "cigarettes", "cigar", "cigars", "tobacco", "rolling papers", "rizla",
    "e-liquid", "e-cigarette", "vape",
    "silk cut", "marlboro", "lambert & butler", "mayfair", "richmond", "sterling",
    "amber leaf", "golden virginia", "benson & hedges", "rothmans", "chesterfield",
    "pall mall", "jps",
)

_NON_FOOD_PRODUCT_NAME_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(keyword) for keyword in _NON_FOOD_PRODUCT_NAME_KEYWORDS) + r")\b",
    re.IGNORECASE,
)


def _is_non_food_product_name(name) -> bool:
    if not isinstance(name, str):
        return False
    return bool(_NON_FOOD_PRODUCT_NAME_RE.search(name))


def purge_non_food_products(session: Session) -> int:
    """Deletes any already-loaded product whose category OR name looks non-food -
    cleans up products that were loaded before the supermarket spiders/load_products
    stopped scraping/accepting those categories (or before a category-assignment bug
    on the supermarket's own side was worked around here), without needing a full
    rescrape. Cascades to that product's price observations and ingredient matches."""
    removed = 0
    for product in session.query(Product).all():
        if _is_non_food_category(product.category) or _is_non_food_product_name(product.name):
            session.delete(product)
            removed += 1
    session.commit()
    return removed


def load_products(session: Session, csv_path: Path, supermarket_slug: str, supermarket_name: str) -> None:
    supermarket = session.query(Supermarket).filter_by(slug=supermarket_slug).one_or_none()
    if supermarket is None:
        supermarket = Supermarket(slug=supermarket_slug, name=supermarket_name)
        session.add(supermarket)
        session.flush()

    # Preloaded once instead of one SELECT per row - at ~73,000 products across 7
    # supermarkets this replaced tens of thousands of sequential round trips.
    products_by_external_id = {
        p.external_id: p
        for p in session.query(Product).filter_by(supermarket_id=supermarket.id).all()
    }

    # Also preloaded once, for the same reason - after enough reloads, a product's
    # price_observations history can run to hundreds of rows (it only ever grows, one
    # log-worthy price change at a time - see the price-change check below). Touching
    # product.price_observations (even just to .append()) makes SQLAlchemy lazily load
    # that entire, ever-growing history first: measured at ~84 minutes for this one
    # stage alone on a database with ~1.3M accumulated observations, versus ~1 minute
    # with this preload plus the direct-insert below that never touches the relationship.
    latest_price_by_product_id: dict[int, float] = {}
    if products_by_external_id:
        product_ids = [p.id for p in products_by_external_id.values()]
        latest_ids = (
            session.query(func.max(PriceObservation.id))
            .filter(PriceObservation.product_id.in_(product_ids))
            .group_by(PriceObservation.product_id)
        )
        latest_price_by_product_id = {
            product_id: price
            for product_id, price in session.query(PriceObservation.product_id, PriceObservation.price)
            .filter(PriceObservation.id.in_(latest_ids))
        }

    df = pd.read_csv(csv_path)
    for _, row in df.iterrows():
        external_id = str(row.get("product_id"))
        if not external_id or external_id == "nan":
            continue
        if _is_non_food_category(row.get("category")) or _is_non_food_product_name(row.get("product_name")):
            continue

        product = products_by_external_id.get(external_id)
        is_new_product = product is None
        if product is None:
            product = Product(supermarket_id=supermarket.id, external_id=external_id)
            session.add(product)
            products_by_external_id[external_id] = product

        product.name = row.get("product_name")
        product.url = row.get("product_url")
        product.size = row.get("product_size")
        product.category = row.get("category")

        if is_new_product:
            # Only new products need this - assigns product.id immediately (now that
            # its NOT NULL fields are set) so the PriceObservation insert below can
            # reference it directly, without ever touching (and lazily loading) the
            # relationship collection.
            session.flush()

        price = pd.to_numeric(row.get("product_price"), errors="coerce")
        # A handful of premium spirits on Tesco render "Price unavailable" (age
        # verification/no online price) as a literal £0.00 rather than omitting the
        # field - recording that would make _cheapest_purchase_option() treat the
        # product as free if it ever matched an ingredient by word overlap.
        if pd.notna(price) and price > 0:
            price = float(price)
            if latest_price_by_product_id.get(product.id) != price:
                session.add(PriceObservation(product_id=product.id, price=price))
                latest_price_by_product_id[product.id] = price

    session.commit()


_WORD_RE = re.compile(r"[a-z]{3,}")

# Connective/filler words that show up in both recipe prose ("...from a jar", "...and
# extra for drizzling") and product marketing copy purely by chance, not because the
# two are about the same food - excluding them stops spurious word-overlap matches.
_STOPWORDS = {
    "and", "the", "for", "with", "from", "into", "onto", "your", "some", "this",
    "that", "have", "been", "each", "plus", "extra", "about", "over", "under",
    "add", "using", "used", "made", "make", "cut", "per", "pack",
}

# Anatomical/form descriptor words that a recipe's ingredient line often spells out
# ("fennel bulb", "chicken legs, skin on, bone-in") but that a product listing for the
# plain/default form of that food routinely omits ("Morrisons Fresh Fennel", "Morrisons
# British Chicken Legs" - no store says "bulb" or "skin"/"bone" at all). Unlike
# _STOPWORDS, these aren't dropped from ingredient_words entirely - they still
# participate in _is_confident_product_match's proximity/trailing checks so a real
# competing product (a "Fennel Seed" jar) is still correctly rejected - only the score
# denominator ignores them, so their mere absence from a product name no longer drags
# an otherwise-perfect match below min_score.
#
# "soya" belongs here for a different reason: per explicit user instruction, a recipe
# asking for a dairy-free product ("unsweetened soya yogurt") should just match regular
# dairy yogurt when no soya-specific product is stocked - the dairy-free distinction
# isn't one the user cares about for shopping purposes. Found live: "unsweetened soya
# yogurt" only had matches against soya *drink* cartons (no soya yogurt in the catalog
# at all), leaving it effectively unmatched for its actual intended use. "unsweetened"
# joins it for the same reason bulb/skin/bone are here in the first place - it's the
# plain/default state a product listing routinely doesn't bother spelling out ("Morrisons
# Natural Yogurt" is unsweetened by default) - without also relieving this word, requiring
# BOTH "unsweetened" and "yogurt" left plain yogurt scoring only 50% containment, still
# under min_score.
#
# "dal" is the generic Hindi/Urdu term for a lentil/pulse - some branded products do
# spell it out ("Laila Chana Dal"), but a plain "Indus Red Lentils" (the real stock a
# synonym-mapped "masoor dal" needs to reach, see _WORD_SYNONYMS) never will, and
# shouldn't be blocked just for omitting a word it's already implicitly equivalent to.
#
# "kosher" (as in "kosher salt", a US recipe staple) is a different case again -
# verified live, every one of the 10 "kosher" hits in the catalog is a kosher-certified
# meat/cheese product, not a coarse "kosher salt" product at all (the UK doesn't stock
# one), so the word was never going to be confirmed by a real product either way - it
# only ever cost a match against plain salt, a perfectly good substitute for shopping.
_OPTIONAL_DESCRIPTOR_WORDS = {
    "bulb", "skin", "bone", "stalk", "sprig", "soya", "unsweetened", "dal", "kosher",
}

# "skinless"/"boneless" belong in spirit with _OPTIONAL_DESCRIPTOR_WORDS above -
# supermarket chicken fillets are overwhelmingly sold skinless and boneless by default
# without ever saying so on the label ("ASHFIELDS Chicken Breast Fillets" is skinless
# and boneless despite neither word appearing) - but they're kept separate and only
# conditionally optional (see the scoring loop below) because dropping them
# unconditionally proved unsafe: for a bare ingredient like "skinless chicken" with no
# cut specified, the only word left once "skinless" is dropped is "chicken" alone,
# which scores 100% against essentially any product mentioning chicken at all -
# verified live this pollutes matches with chicken nuggets/dippers/katsu/ready meals
# and even a vegan "chicken" substitute, none of which a recipe asking for skinless
# chicken meat actually wants. Safe only when the ingredient ALSO names a specific cut
# (_MEAT_CUT_WORDS) - "boneless chicken thighs"/"skinless boneless chicken breasts" -
# since then a real cut word is still required in scoring_words even after dropping
# these, keeping the match anywhere near as specific as the ingredient actually is.
_SKINLESS_BONELESS_WORDS = {"skinless", "boneless"}
_MEAT_CUT_WORDS = {"breast", "thigh", "leg", "wing", "drumstick", "fillet"}

# "whole eggs" belongs in the same conditionally-optional spirit, but for the opposite
# reason "skinless"/"boneless" are scoped to a specific cut - here "whole" is only ever
# safe to drop for a SPECIFIC anchor food (egg), never in general. Found live: "whole
# eggs" only ever matched a liquid-egg product sharing both words, never a real egg
# carton (those are just named "... Free Range Eggs", no site bothers writing "whole")
# - a plain "eggs" ingredient already matches these cartons fine, "whole eggs" just
# couldn't reach the same match without also requiring "whole" verbatim. Unlike
# skinless/boneless, "whole" is NOT safe to drop unconditionally or even alongside just
# any anchor word - "whole chicken" dropping to bare "chicken" would wrongly match
# chicken breast fillets/nuggets/ready meals, a genuinely different product a recipe
# asking for a whole bird doesn't want. Scoped to "egg" specifically since a shell egg
# IS the default, only retail form (unlike chicken, which is routinely sold in cuts).
_WHOLE_DEFAULT_FORM_WORDS = {"whole"}
_WHOLE_DEFAULT_FORM_ANCHORS = {"egg"}

# "dried pappardelle" belongs in the same conditionally-optional spirit as "whole eggs"
# above, scoped to pasta/noodle shapes specifically - found live, none of the real
# pappardelle products in the catalog ("Morrisons Best Mushroom Pappardelle", "No.1
# Italian Egg Pappardelle") say "dried" anywhere, since dried is the overwhelmingly
# default form for packet pasta and a listing doesn't bother stating it (fresh pasta,
# the exception, is what actually gets called out on a label). NOT safe to drop
# unconditionally - "dried apricots"/"dried chillies"/"dried mushrooms" are genuinely
# different (rehydration, flavour, shelf life) from their fresh form, so this only
# applies when a pasta/noodle shape word is also present, the same way "whole" is only
# safe to drop for its specific anchor (egg), never in general.
_DRIED_DEFAULT_FORM_WORDS = {"dried"}
_DRIED_DEFAULT_FORM_ANCHORS = {
    "pasta", "noodle", "noodles", "spaghetti", "pappardelle", "tagliatelle", "linguine",
    "fettuccine", "penne", "fusilli", "rigatoni", "macaroni", "vermicelli", "orzo",
    "lasagne", "farfalle", "conchiglie", "rotini", "ramen", "udon", "soba",
}

# Unlike a plain absence (handled by _OPTIONAL_DESCRIPTOR_WORDS above), a product that
# explicitly states the OPPOSITE prep state is a genuine contradiction, not a harmless
# omission - "Chicken Legs, Skin-on & Bone-in" isn't "skinless chicken" even though
# both share the word "chicken". Phrasing is a small closed set in practice (this is
# how supermarkets almost always word it when they do specify), so hand-listed the
# same way _NEGATION_OR_PACKING_PATTERNS is.
_CONTRADICTING_PREP_STATES = {
    "skinless": (r"\bskin[\s-]on\b",),
    "boneless": (r"\bbone[\s-]in\b",),
    # A recipe asking for a fresh "sprig" (sprig is itself in _OPTIONAL_DESCRIPTOR_WORDS,
    # so its mere absence from a product name is fine) still shouldn't accept a product
    # explicitly labelled "Dried" - verified live: "thyme sprig"/"rosemary sprig" both
    # matched dried thyme/sage products, a different, shelf-stable form the recipe
    # didn't ask for.
    "sprig": (r"\bdried\b",),
    "sprigs": (r"\bdried\b",),
}

# A product qualified by one of these prefixes immediately before the shared word is a
# genuinely different vegetable variety, not a pack/form descriptor - "spring onion" and
# "sweet potato" are their own distinct foods, not just "onion"/"potato" with an
# incidental adjective. Verified live: a bare "onion"/"onions" ingredient matched Spring
# Onions, and "potatoes" matched Sweet Potatoes, in both directions across several
# supermarkets. Checked the opposite way from _CONTRADICTING_PREP_STATES (product-side
# prefix word, not an ingredient-side state word), since here it's the *ingredient*
# that's the bare/unqualified form and the *product* that adds the disqualifying
# variety word.
_CONTRADICTING_VARIETIES = {
    "onion": ("spring",),
    "onions": ("spring",),
    "potato": ("sweet",),
    "potatoes": ("sweet",),
}


# A product naming a DIFFERENT protein than the ingredient is a genuinely different
# food, not a pack/form descriptor - but the usual trailing/leading different-food-word
# checks can miss it when a shared pack/form word ("fillet", "piece") inflates the
# score enough to pass min_score while the product's own protein word sits in a leading
# position with no conjunction. Verified live: "400g piece beef fillet" matched "Crisp
# Up Love Me Tenders Chicken Breast Fillet Pieces 330g" - shared words are just
# "fillet"/"piece" (both tolerated pack/form words), "beef" and "chicken" never
# overlap at all. Checked for mere co-occurrence anywhere in the product name, not a
# prefix-adjacency relationship like _CONTRADICTING_VARIETIES, since two different
# explicitly-named animal proteins together is essentially always a different meat/
# fish than what the ingredient asked for.
_PROTEIN_TYPE_WORDS = {
    "chicken", "beef", "pork", "lamb", "turkey", "duck", "venison", "mutton", "veal",
    "salmon", "tuna", "cod", "haddock", "trout", "prawn", "prawns",
}


def _has_contradicting_protein_type(ingredient_word_list: list[str], product_word_list: list[str]) -> bool:
    ingredient_proteins = _PROTEIN_TYPE_WORDS & set(ingredient_word_list)
    if not ingredient_proteins:
        return False
    product_proteins = _PROTEIN_TYPE_WORDS & set(product_word_list)
    return bool(product_proteins - ingredient_proteins)


# Colour words are usually a harmless incidental descriptor ("red onion"/"red pepper"
# are still basically the same food as any other colour), which is why they're never
# treated as a contradiction in general - but for a colour-defined product like food
# colouring/dye, the colour word IS the entire identity of the product, not a variant
# of it. Found live: "red food colouring" (3 words after stopwords: red/food/colouring)
# matched "Tesco Blue Food Colouring" at 66.7% containment - "food"+"colouring" alone
# clears min_score, and nothing was checking the one word that actually distinguishes
# a genuinely unusable product from the right one.
_COLOUR_WORDS = {"red", "blue", "green", "yellow", "pink", "black", "purple", "orange", "brown"}
_COLOUR_DEFINED_PRODUCT_WORDS = {"colouring", "coloring", "dye", "dyes"}


def _has_contradicting_colour(ingredient_word_list: list[str], product_word_list: list[str]) -> bool:
    ingredient_words = set(ingredient_word_list)
    if not (_COLOUR_DEFINED_PRODUCT_WORDS & ingredient_words):
        return False
    ingredient_colours = _COLOUR_WORDS & ingredient_words
    if not ingredient_colours:
        return False
    product_colours = _COLOUR_WORDS & set(product_word_list)
    return bool(product_colours - ingredient_colours)


def _has_contradicting_variety(ingredient_word_list: list[str], product_word_list: list[str]) -> bool:
    for i, word in enumerate(product_word_list):
        prefixes = _CONTRADICTING_VARIETIES.get(word)
        if not prefixes:
            continue
        if word not in ingredient_word_list:
            continue
        # Only a contradiction if the ingredient itself doesn't already ask for that
        # variety ("spring onion" as the ingredient should still match "Spring Onions").
        if i > 0 and product_word_list[i - 1] in prefixes and product_word_list[i - 1] not in ingredient_word_list:
            return True
    return False


def _has_contradicting_prep_state(ingredient_word_list: list[str], product_name: str) -> bool:
    name_lower = product_name.lower()
    return any(
        re.search(pattern, name_lower)
        for word, patterns in _CONTRADICTING_PREP_STATES.items()
        if word in ingredient_word_list
        for pattern in patterns
    )


def _singularize(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("ses", "xes", "ches", "shes")) and len(word) > 4:
        return word[:-2]
    # "-oes" -> "-o": tomatoes/potatoes/heroes/echoes - common enough in ingredient
    # names (tomato, potato) that missing this rule left plural ingredients unable to
    # match a singular product name ("tomatoes" wrongly stemmed to "tomatoe" instead of
    # "tomato", which never equals the unstemmed "tomato" from a product's name).
    if word.endswith("oes") and len(word) > 4:
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


# _WORD_RE only matches [a-z]{3,} - an accented word ("purée", "crème fraîche",
# "pâté", "jalapeño") loses everything past its first non-ASCII character, splitting
# it into fragments too short to ever match anything (verified live: "purée" ->
# ['pur'], "crème fraîche" -> ['fra', 'che'], neither anywhere near "tomato puree" or
# "creme fraiche"). NFKD-normalizing and dropping combining marks first turns these
# into their plain-ASCII equivalents before tokenizing, so an ingredient/product
# spelled either way (scraped sites are inconsistent about this) matches the same set
# of words regardless of which spelling either side happens to use.
def _strip_accents(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


# "powdered"/"powder" and "ground" describe the same prep state with different words -
# a recipe saying "powdered fenugreek" and a product labelled "Ground Fenugreek" (the
# far more common phrasing on UK shelves) mean the same thing, so treated as one
# canonical word rather than left to accidentally never overlap.
#
# The entries below are naming/spelling variants found live in the no-match
# investigation (a real ingredient with a UK-stocked equivalent, just never spelled the
# way UK supermarket product names spell it) rather than a prep-state difference -
# "brinjal"/"aubergine", "cilantro"/"coriander" etc. are the same food under different
# regional names. Deliberately single-word only (matches how this dict is applied, one
# tokenized word at a time) - "confectioner" (from "confectioners sugar" once
# singularized) maps to "icing" for exactly this reason.
_WORD_SYNONYMS = {
    "powder": "ground", "powdered": "ground",
    "brinjal": "aubergine", "eggplant": "aubergine",
    "houmou": "hummus",  # "houmous" singularizes to "houmou" (trailing "s" stripped) before this lookup
    "cilantro": "coriander",
    "arugula": "rocket",
    "garbanzo": "chickpea",
    "confectioner": "icing",
    "sooji": "semolina",
    "jowar": "sorghum",
    # Verified against the live product catalog before adding (a spelling/naming
    # variant is only worth mapping if the target spelling actually has real stock) -
    # "urad": 5 products vs "urid": 20; "besan": 5 vs "gram flour": 11; "moong": 3 vs
    # "mung": 18; "asafetida"/"asaofetida" (common scrape typos, sourced text error
    # rather than a real regional spelling) had zero hits at all under either
    # misspelling, vs 4 for the correct "asafoetida".
    "urad": "urid",
    "besan": "gram flour",
    "moong": "mung",
    "asafetida": "asafoetida",
    "asaofetida": "asafoetida",
    # "hing" is asafoetida's Hindi name, not a typo of it - real stock is small (2
    # products) but genuinely exists under this exact name ("Zest & Zing Asafoetida
    # Hing"), so worth mapping directly rather than leaving it to substitutes.py.
    "hing": "asafoetida",
    # "masoor dal" (split red lentils) has zero real stock under that name, but
    # "red lentil" has 38 - verified live before adding. Expands into two words (see
    # _normalize_word below) so "dal" alone still contributes to the match too.
    "masoor": "red lentil",
    # US-spelling recipes ("chili", "chili powder") vs UK shelf spelling - "chili": 40
    # word-boundary hits (mostly the unrelated "chili crisp"/"chili oil" import
    # products) vs "chilli": 1737 - verified live, found in a second stratified
    # non-match sample dominated by US recipe blogs (isabeleats, hungrythailand,
    # omnivorescookbook).
    "chili": "chilli",
    # US "phyllo" vs UK "filo" - zero real stock under "phyllo" at all, 16 under "filo".
    "phyllo": "filo",
    # Scrape-source typo (found live in harighotra's own ingredient text), not a
    # regional spelling - "jaggary" had zero hits, "jaggery" (the correct spelling) 2.
    "jaggary": "jaggery",
    # Bajra is the Hindi name for pearl millet - "bajra" itself has zero stock, plain
    # "millet" has 11 real products.
    "bajra": "millet",
    # US "cornstarch" vs UK "cornflour" - zero real stock under "cornstarch", 14 under
    # "cornflour" - found live in a stratified non-match sample.
    "cornstarch": "cornflour",
    # "grainy mustard" is the same product a UK shelf calls "wholegrain mustard" -
    # zero real stock under "grainy mustard"/"grainy" alone, 19 under "wholegrain
    # mustard" - found live in the same sample.
    "grainy": "wholegrain",
}


def _normalize_word(word: str) -> tuple[str, ...]:
    # Returns a tuple, not a bare string, so a synonym mapping to a multi-word
    # replacement ("besan" -> "gram flour") expands into two real, separately-
    # matchable words instead of one token with an embedded space that would never
    # equal either "gram" or "flour" in a product's own tokenized word list.
    return tuple(_WORD_SYNONYMS.get(word, word).split())


# Brand names found live prefixing an otherwise perfectly generic, matchable
# ingredient - "reynolds wrap® heavy duty foil" is just aluminium foil, "jet-puffed
# marshmallows" is just marshmallows, "knorr chicken cubes" is just chicken stock
# cubes. Any equivalent product is a fine substitute for meal planning, so the brand
# is noise to strip on BOTH sides of a match (ingredient text and product-name text
# share this same normalization function), never a signal worth requiring an exact
# match on - stripping it from both sides equally can only ever gain a match, never
# lose one, since it never distinguishes a real competing product from the right one
# here. Includes brands genuinely sold in the UK too (Knorr, Maggi, Philadelphia,
# Oreo, Del Monte, Kraft) - even then, the user doesn't care which brand's version of
# the same generic product a supermarket happens to carry.
_BRAND_NOISE_PHRASES = [
    "reynolds wrap", "jet-puffed", "jet puffed", "becel", "simply nature",
    "pete and gerry's", "pete & gerry's", "lady's choice",
    "knorr", "maggi", "philadelphia", "oreo", "del monte", "kraft", "dole", "provamel",
    "kc masterpiece", "morton", "jiffy",
    "v&v supremo", "bush's", "carnation", "best foods", "hellman's", "hellmann's",
    "topo chico", "cdo", "pine brand", "athenos", "red boat",
]

_BRAND_NOISE_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(p) for p in _BRAND_NOISE_PHRASES) + r")\b", re.IGNORECASE
)


def _strip_brand_noise(text: str) -> str:
    """Falls back to the un-stripped text if removing brand noise would wipe out
    every word - found live: an ingredient that's JUST a bare brand name with no
    other descriptor at all ("tabasco", no "sauce"/"hot sauce" alongside it) would
    otherwise end up with nothing left to match on whatsoever, making it permanently
    unmatchable even against a real, correctly-branded product - worse than the
    noise this stripping exists to remove in the first place."""
    stripped = _BRAND_NOISE_RE.sub("", text)
    return stripped if _WORD_RE.search(stripped.lower()) else text


def _words(text: str) -> set[str]:
    result: set[str] = set()
    for w in _WORD_RE.findall(_strip_accents(_strip_brand_noise(text).lower())):
        result.update(_normalize_word(_singularize(w)))
    return result - _STOPWORDS


def _word_list(text: str) -> list[str]:
    result: list[str] = []
    for t in _WORD_RE.findall(_strip_accents(_strip_brand_noise(text).lower())):
        result.extend(_normalize_word(_singularize(t)))
    return [w for w in result if w not in _STOPWORDS]


# Phrases that mean the product only *mentions* the ingredient rather than *being* it -
# word-overlap scoring alone can't tell "No Sugars" or "Sugar Free" (a negation) or
# "Anchovies in Olive Oil" (a packing/serving medium, not a bottle of oil) from a
# product that's genuinely that ingredient. {phrase} is the ingredient's own words
# joined by whitespace, so this only fires right around an actual occurrence of the
# ingredient, not any "no"/"in"/"with" elsewhere in a long product name. "in"/"with"
# allow up to 3 intervening tokens ("in Extra Virgin Olive Oil", "with Chilli, Garlic &
# Paprika") since a packing/seasoning medium is nearly always further qualified like
# that - \S+ rather than \w+ so punctuation-attached tokens ("Chilli,", "&") still
# count as one intervening token instead of breaking the match. The negation phrases
# below are never separated from the ingredient by extra words in practice, so they
# stay adjacent-only.
_NEGATION_OR_PACKING_PATTERNS = [
    r"\bno\s+added\s+{phrase}\b",
    r"\bno\s+{phrase}\b",
    r"\bzero\s+{phrase}\b",
    r"\breduced\s+{phrase}\b",
    r"\b{phrase}\s+reduced\b",
    r"\blow\s+{phrase}\b",
    r"\bless\s+{phrase}\b",
    r"\b{phrase}\s+less\b",
    r"\bwithout\s+{phrase}\b",
    r"\b{phrase}[\s-]free\b",
    r"\bin\s+(?:\S+\s+){{0,3}}{phrase}\b",
    r"\bwith\s+(?:\S+\s+){{0,3}}{phrase}\b",
]


def _framing_phrase(ingredient_word_list: list[str]) -> str:
    # Built from the ingredient's *required* words only (dropping optional descriptors
    # like "bulb" - see _OPTIONAL_DESCRIPTOR_WORDS) - a product framing phrase never
    # spells out an optional descriptor either ("with ... Fennel", not "with ... Fennel
    # Bulb"), so requiring the full phrase here would silently blind these checks to
    # exactly the candidates the scoring relief newly lets through.
    required = [w for w in ingredient_word_list if w not in _OPTIONAL_DESCRIPTOR_WORDS] or ingredient_word_list
    # ingredient words are already singularized ("sugar"), but the product name text
    # searched below is raw/unsingularized ("Sugars") - each word gets an optional
    # trailing "s" so the phrase still matches its own plural form in the raw text.
    return r"\s+".join(re.escape(w) + "s?" for w in required)


def _has_negation_or_packing_framing(ingredient_word_list: list[str], product_name: str) -> bool:
    phrase = _framing_phrase(ingredient_word_list)
    name_lower = product_name.lower()
    return any(re.search(pattern.format(phrase=phrase), name_lower) for pattern in _NEGATION_OR_PACKING_PATTERNS)


def _has_leading_coordinated_food(
    ingredient_word_list: list[str], product_name: str, known_food_head_words: set[str],
) -> bool:
    """Mirrors the existing trailing check ("Paprika and Garlic" isn't paprika) for the
    reversed word order - "Eat Real Hummus Chips Caramelised Onion and Balsamic Vinegar"
    isn't a bottle of balsamic vinegar, "onion" is a real, different food coordinated
    with it via "and"/"&". Deliberately narrower than a general leading-word check: only
    fires when an explicit coordinating conjunction sits directly between the candidate
    word and the ingredient phrase, so it doesn't reject legitimate "<food> <generic
    ingredient>" varietal names with no conjunction at all ("Vegetable Oil", "Coconut
    Milk", "Chicken Stock") where the leading word is just as often a known food."""
    phrase = _framing_phrase(ingredient_word_list)
    name_lower = product_name.lower()
    match = re.search(r"\b([a-z]+)\s+(?:and|&)\s+" + phrase + r"\b", name_lower)
    if not match:
        return False
    return _singularize(match.group(1)) in known_food_head_words


def _has_alternative_to_framing(ingredient_word_list: list[str], product_name: str) -> bool:
    """"Elmlea Double Alternative To Cream" isn't cream, it's a plant-based substitute
    explicitly branded as standing in for it - verified live. Checked against just the
    ingredient's own head/last word rather than the full multi-word framing phrase,
    since a real product's qualifier ("Double") sits BEFORE "Alternative To", not
    between "Alternative To" and the base food it's actually naming."""
    match = re.search(r"\balternative\s+to\s+", product_name.lower())
    if not match:
        return False
    head_word = re.escape(ingredient_word_list[-1])
    return bool(re.search(r"\b" + head_word + r"s?\b", product_name.lower()[match.end():match.end() + 40]))


# Abstract "wellness shot"/branding nouns that show up as a trailing product-line name
# after an ingredient word ("Turmeric Defence", "Turmeric Recovery", "Turmeric Vitality")
# - genuinely a different (non-food) product identity, but not catchable via
# known_food_head_words the way "Scones" or "Croutons" are, since these words are never
# themselves the head word of any *food* ingredient. Kept intentionally small/closed,
# the same way _NEGATION_OR_PACKING_PATTERNS hand-lists a closed set of framing phrases.
_WELLNESS_BRANDING_WORDS = {
    "defence", "defense", "recovery", "vitality", "boost", "wellness", "detox",
    "immunity", "energise", "energize", "cleanse", "renew", "revive",
}

# Same trailing-word idea as _WELLNESS_BRANDING_WORDS, for a novelty/non-food product
# whose scraped category doesn't map to any _CATEGORY_SUPERGROUP_KEYWORDS bucket (so the
# supergroup-mismatch guard below never fires either) - verified live: "large tomatoes"
# matched a scented candle, "a bunch of fresh mint" matched mouthwash, "small glass
# white wine" matched a pack of wine glasses.
_NON_FOOD_NOVELTY_WORDS = {"candle", "candles", "glass", "glasses", "mouthwash"}

# Same idea again, for a dessert/confectionery item that only shares its incidental
# fruit/spice name with a plain raw ingredient - verified live: "lemon" matched Lemon
# Fool, "lime" matched Chocolate Limes, "cinnamon" matched Cinnamon Swirls/Flapjack,
# "eggs" matched Kinder Surprise Milk Chocolate egg / "Kinder Surprise Egg 3 X 20G" /
# "Character Surprise Egg 10G" (all confectionery/toy-egg novelties, not a real egg,
# each ending in the word "egg" - the usual trailing-known-food-head-word check can't
# catch any of these at all, since "egg" IS the ingredient's own word here, not a
# different one).
_DESSERT_FORM_WORDS = {"fool", "flapjack", "swirl", "swirls", "chocolate", "kinder", "surprise"}

# Same idea again, for a prepared-meal dish name that only shares its raw protein with
# the ingredient - verified live: "haddock" matched Haddock Mornay, "chicken" matched
# Chicken Alfredo, "lamb" matched Lamb Moussaka, "eggs" matched Scotch Eggs / "Mini
# Savoury Eggs" (both a savoury snack - sausage-wrapped, breaded and fried - not a
# real egg, again ending in the ingredient's own shared word rather than a different
# trailing one). Necessarily an open-ended, hand-listed set (same tradeoff already
# accepted for _WELLNESS_BRANDING_WORDS) - covers every concrete instance found so
# far, not a general "is this a ready meal" detector.
_PREPARED_DISH_WORDS = {
    "mornay", "alfredo", "moussaka", "hotpot", "goujons", "dippers", "bake", "scotch",
    "savoury",
}

# known_food_head_words (built from every ingredient's own last word) is meant to catch
# a trailing word that's a genuinely different FOOD ("scones", "croutons") - but three
# things leak into it that aren't that: (1) generic pack/container words ("jar", "tin",
# "tub") that end up as an ingredient's last word purely from leftover recipe-prose
# parsing ("roasted red peppers from a jar" -> "jar", after "from"/"a" are stripped as
# stopwords), not because "jar" is itself a food; (2) "fillet"/"fillets", which is
# exactly the kind of pack/form descriptor _is_confident_product_match's own docstring
# calls out as something that should be TOLERATED, not rejected; (3) meat-cut words
# ("breast", "thigh", "leg", "wing", "drumstick") - a generic ingredient like "chicken"/
# "skinless chicken" should still match a specific-cut product ("Skinless Chicken
# Breast Fillets"), the same way it should match "fillet". (2) and (3) only end up in
# known_food_head_words because plenty of ingredients are themselves canonically named
# "chicken fillets"/"chicken breast" etc. All three leaks silently rejected common,
# correct matches ("Schwartz Fennel Seed Jar" for "fennel seeds", "Boneless Chicken
# Thigh Fillets" for "chicken thighs", "Skinless Chicken Breast Fillets" for "skinless
# chicken") - subtracted out here rather than fixed at the parsing layer, since new
# parsing artifacts of the same shape are always possible and this is the one place
# these leaks actually cause harm.
_PACK_FORM_WORDS_TO_EXCLUDE = {
    "jar", "jars", "tin", "tins", "tub", "tubs", "packet", "packets", "fillet", "fillets",
    "breast", "breasts", "thigh", "thighs", "leg", "legs", "wing", "wings",
    "drumstick", "drumsticks",
}


# A product explicitly labelled "Baby Food" is a specific commercial category (jars/
# pouches for feeding human infants) - a genuine word collision with ingredient names
# like "baby spinach"/"baby carrots"/"baby corn" (where "baby" just means small/young),
# not a match on what the recipe means. Verified live: 128 matches across dozens of
# HiPP/Heinz/Cow & Gate/Ella's Kitchen products, none a recipe-usable ingredient - no
# recipe means the literal commercial product when it says "baby spinach".
_BABY_FOOD_RE = re.compile(r"\bbaby\s+food\b")

# Most real baby-food products never actually say "baby food" on the label ("Hipp
# Organic Sweet Potato 190g") - only identifiable by brand. Verified live: "small sweet
# potato"/"sweet potatoes" both matched Hipp jars, which _BABY_FOOD_RE's literal-phrase
# check doesn't catch since the phrase itself never appears.
_BABY_FOOD_BRANDS = {"hipp", "cow & gate", "ella's kitchen", "aptamil", "heinz baby"}


def _is_baby_food_brand(product_name: str) -> bool:
    name_lower = product_name.lower()
    return any(brand in name_lower for brand in _BABY_FOOD_BRANDS)


# A product for feeding animals, not humans - verified live in a large stratified
# audit sample: 18 of 19 flagged pet-food matches literally say "Wet Cat Food"/"Dry Dog
# Food" in the product name itself (e.g. "chicken gravy" matched "Gourmet Gold Chunks
# in Gravy Salmon and Chicken Wet Cat Food"), the 19th said "for Dogs" instead. The
# existing non-food category purge doesn't reliably catch these - same root cause as
# the candle/glass gap (_NON_FOOD_NOVELTY_WORDS): the scraped category string isn't
# always a keyword _category_supergroup recognises.
_PET_FOOD_RE = re.compile(r"\b(?:cat|dog)\s+food\b|\bfor\s+(?:cats|dogs)\b")


# A product explicitly branded as a meat-free/plant-based substitute only shares its
# incidental word ("fish", "sausages", "egg") with the real ingredient, not the food
# itself - verified live: "white fish fillets" matched PLANT MENU's No-Fish Fillets,
# "sausages" matched PLANT MENU's vegetarian sausages, "egg" matched Quorn Vegetarian
# Picnic Eggs. Only rejected when the ingredient itself isn't already asking for a
# vegetarian/vegan/plant-based version.
_MEAT_FREE_BRANDING_WORDS = {
    "plant menu", "quorn", "meat free", "meatless", "plant-based", "plant based",
    "redefine meat", "veggie", "vegan",
}


def _is_unwanted_meat_free_substitute(ingredient_word_list: list[str], product_name: str) -> bool:
    name_lower = product_name.lower()
    if not any(word in name_lower for word in _MEAT_FREE_BRANDING_WORDS):
        return False
    ingredient_words = set(ingredient_word_list)
    return not ({"vegan", "veggie", "vegetarian", "meatless"} & ingredient_words)


def _is_confident_product_match(
    ingredient_word_list: list[str],
    ingredient_words: set[str],
    product_word_list: list[str],
    product_name: str,
    known_food_head_words: set[str],
) -> bool:
    """Beyond the word-overlap score, checks that the product is plausibly *that
    ingredient* rather than something else that merely mentions it - "All Butter
    Scones" and "Mexican Recipe Mix Paprika and Garlic" both score 100% containment for
    "butter"/"paprika" on word overlap alone, since every one of the ingredient's own
    words that IS present does appear in the product name; what's missing is that
    "scones" and "garlic" are themselves real, different foods the product is actually
    about, not an incidental trailing word the way "fillets" is in "Chicken Breast
    Fillets" (matched against ingredient "chicken breast fillets" at only 2/3 overlap,
    since "fillets" isn't in that particular product name - a partial match like this is
    still meant to pass). known_food_head_words - every canonical ingredient's own head
    word - is the data-driven way to tell a real different food from an incidental
    pack/form descriptor (fillet, block, spread, thigh, ...) without hand-maintaining a
    list of the latter for every possible ingredient.

    Also requires a multi-word ingredient's shared words to appear reasonably close
    together, not scattered across an unrelated compound product name - "sticky rice"
    scores 100% containment against "Korean Style Sticky Chicken & Jasmine Rice" since
    both "sticky" and "rice" appear somewhere in it, even though they describe two
    different components (the chicken and, separately, the rice) of a ready meal, not
    one adjacent "sticky rice" phrase."""
    if _has_negation_or_packing_framing(ingredient_word_list, product_name):
        return False
    if _has_leading_coordinated_food(ingredient_word_list, product_name, known_food_head_words):
        return False
    if _has_alternative_to_framing(ingredient_word_list, product_name):
        return False
    if _has_contradicting_prep_state(ingredient_word_list, product_name):
        return False
    if _has_contradicting_variety(ingredient_word_list, product_word_list):
        return False
    if _has_contradicting_protein_type(ingredient_word_list, product_word_list):
        return False
    if _has_contradicting_colour(ingredient_word_list, product_word_list):
        return False
    if _BABY_FOOD_RE.search(product_name.lower()) or _is_baby_food_brand(product_name):
        return False
    if _PET_FOOD_RE.search(product_name.lower()):
        return False
    if _is_unwanted_meat_free_substitute(ingredient_word_list, product_name):
        return False
    shared_positions = [i for i, word in enumerate(product_word_list) if word in ingredient_words]
    if not shared_positions:
        return False  # not expected to happen for a candidate that scored > 0
    # Allows a modest number of intervening/reordered words (brand names, "extra
    # virgin", ...) without requiring the ingredient's words to be perfectly adjacent
    # and in the same order, while still rejecting words scattered across unrelated
    # parts of a long compound product name.
    span = shared_positions[-1] - shared_positions[0] + 1
    if span > len(ingredient_word_list) + 1:
        return False
    last_shared_idx = shared_positions[-1]
    trailing = product_word_list[last_shared_idx + 1:]
    # Checks every trailing word, not just the one immediately after the match - a
    # different-food head noun is often further along a descriptive trailing phrase
    # ("Olive Oil & Sea Salt Croutons": immediately-trailing "sea" is harmless, but
    # "crouton" two words later is the real, different food the product actually is).
    if any(word in known_food_head_words | _WELLNESS_BRANDING_WORDS for word in trailing):
        return False
    # _NON_FOOD_NOVELTY_WORDS/_DESSERT_FORM_WORDS/_PREPARED_DISH_WORDS checked anywhere
    # in the product name, not just trailing - unlike known_food_head_words (deliberately
    # trailing-only, since a leading known-food word is often a legitimate varietal name
    # with no conjunction at all: "Vegetable Oil", "Coconut Milk", see
    # _has_leading_coordinated_food's docstring), these three sets are small, hand-
    # curated, and specific enough that no such false-positive risk exists - "fool"/
    # "mornay"/"candle" is never itself a legitimate leading qualifier. Also needed
    # because the different-food word can end up sandwiched BETWEEN two shared words
    # rather than strictly trailing - verified live: "frozen smoked haddock" shares both
    # "haddock" and "frozen" with "M&S Haddock Mornay Frozen", so "mornay" (sitting
    # between them) was never checked by the trailing-only scan at all.
    #
    # _DESSERT_FORM_WORDS/_PREPARED_DISH_WORDS skip a word that's also one of the
    # ingredient's own words, so a genuine compound ingredient name isn't rejected for
    # containing it - but _NON_FOOD_NOVELTY_WORDS deliberately does NOT get that
    # exception: verified live, "a glass of red wine" (ingredient text uses "glass" as
    # a serving-quantity unit) still matched "Villeroy & Boch White Wine Glasses" -
    # unlike "fool"/"mornay", a word like "glass"/"candle"/"mouthwash" appearing in an
    # ingredient's own words is never actually asking for that non-food object, so
    # exempting it there only reopens the exact bug this set exists to close.
    if any(word in _NON_FOOD_NOVELTY_WORDS for word in product_word_list):
        return False
    small_closed_set = _DESSERT_FORM_WORDS | _PREPARED_DISH_WORDS
    return not any(
        word in small_closed_set and word not in ingredient_words for word in product_word_list
    )


# Coarse buckets that scraped product categories get normalised into - each
# supermarket scrapes its own category taxonomy (Tesco's "spices" vs. a differently-
# worded equivalent elsewhere), so this maps on keywords within the category string
# rather than requiring exact cross-store agreement. Deliberately coarse: the goal
# isn't a precise aisle match, only catching a product that lives somewhere flatly
# incompatible with the ingredient's own usual home (a spice ingredient matched into
# "juice-shots"/"drinks", not the fine distinction between two pantry sub-aisles).
_CATEGORY_SUPERGROUP_KEYWORDS: dict[str, set[str]] = {
    "drinks": {
        "drink", "drinks", "juice", "juices", "tea", "coffee", "soda", "squash",
        "cordial", "smoothie", "smoothies", "shot", "shots", "kombucha", "beer",
        "wine", "spirits", "spirit", "cider", "cocktail", "cocktails",
    },
    "chilled_dairy_fresh": {
        "fresh", "chilled", "dairy", "yogurt", "yoghurt", "cheese", "milk", "cream",
    },
    "meat_fish": {"meat", "fish", "poultry", "bacon", "sausage", "sausages", "seafood"},
    "bakery": {"bakery", "bread", "cake", "cakes", "pastry"},
    "frozen": {"frozen"},
    "snacks_confectionery": {
        "snack", "snacks", "crisp", "crisps", "confectionery", "chocolate", "sweet",
        "sweets", "treat", "treats", "biscuit", "biscuits",
    },
    "pantry": {
        "cupboard", "world", "tin", "tinned", "dried", "spice", "spices", "herb",
        "herbs", "seasoning", "seasonings",
    },
    "produce": {"fruit", "fruits", "veg", "vegetable", "vegetables", "salad", "salads"},
    "non_food": {
        "health", "beauty", "baby", "pet", "household", "cleaning", "hygiene",
        "haircare", "skincare", "battery", "batteries",
    },
}


def _category_supergroup(category: str | None) -> str | None:
    if not category:
        return None
    tokens = set(re.split(r"[\s\-_]+", category.lower()))
    for supergroup, keywords in _CATEGORY_SUPERGROUP_KEYWORDS.items():
        if tokens & keywords:
            return supergroup
    return None


def _dominant_supergroup(supergroup_counts: dict[str | None, int], min_candidates: int = 4, majority: float = 0.7) -> str | None:
    """An ingredient's "home" supergroup, from the categories of its own scored
    candidates (before any content-based filtering) - only trusted when there's both
    a decent sample size and a clear majority, so a thinly-matched or genuinely
    cross-category ingredient (a sauce sold in both "world-foods" and "bbq" aisles,
    say) never gets forced into a single bucket on flimsy evidence."""
    resolved = {sg: n for sg, n in supergroup_counts.items() if sg is not None}
    total = sum(resolved.values())
    if total < min_candidates:
        return None
    supergroup, count = max(resolved.items(), key=lambda kv: kv[1])
    return supergroup if count / total >= majority else None


def build_ingredient_product_matches(session: Session, min_score: float = 60.0, top_n: int = 3) -> None:
    """Matches ingredients to products by word overlap.

    Scoring every ingredient against every product directly (~500M+ comparisons at this
    dataset's size) is too slow, so we first "block" on shared whole words - e.g. only
    compare 'olive oil' against products whose name contains 'olive' or 'oil'. That
    candidate set is then scored by what fraction of the *ingredient's* words (an
    asymmetric containment score, since a product name is expected to carry extra brand/
    marketing words the ingredient never mentions) show up in the product name. Plain
    rapidfuzz string scorers (token_set_ratio, WRatio) were tried first but misbehave at
    both ends here: token_set_ratio undervalues an exact single-word match buried in a
    long branded product name, while WRatio over-rewards partial character overlap
    between otherwise-unrelated long ingredient/product strings.

    top_n applies per supermarket, not globally across every store's products combined -
    the latter let one large-catalogue supermarket monopolise all top_n slots for a common
    ingredient (verified live: Morrisons occupied every one of the 3 global slots for
    "onion"/"garlic"/"rice"/etc, leaving Tesco - a comparably sized catalogue with plenty
    of its own matching products - with zero recorded matches for those ingredients and no
    way for the planner to ever find them there).

    Also honours every IngredientProductCorrection on file (see mealplanner.corrections)
    - a user-flagged bad (ingredient, product) pairing is never re-added here even if it
    would otherwise score well, and a user-suggested replacement pairing is always
    present at confidence=100 regardless of top_n, so a correction survives a full
    rebuild (e.g. after a re-scrape) instead of only fixing the one match it was
    recorded against.
    """
    products = session.query(Product).all()
    if not products:
        return

    corrections = session.query(IngredientProductCorrection).all()
    rejected_pairs = {(c.ingredient_id, c.product_id) for c in corrections}
    suggested_pairs = {
        (c.suggested_ingredient_id, c.product_id) for c in corrections if c.suggested_ingredient_id is not None
    }

    word_index: dict[str, list[int]] = {}
    product_words: list[set[str]] = []
    product_word_lists: list[list[str]] = []
    for idx, product in enumerate(products):
        word_list = _word_list(product.name or "")
        product_word_lists.append(word_list)
        words = set(word_list)
        product_words.append(words)
        for word in words:
            word_index.setdefault(word, []).append(idx)

    all_ingredients = session.query(Ingredient).options(selectinload(Ingredient.product_matches)).all()
    # See _is_confident_product_match's docstring - every canonical ingredient's own
    # head word, used to recognise when a trailing word after a match is itself a real,
    # different food (rejecting the match) rather than an incidental pack/form
    # descriptor (fillet, block, spread, ...) that doesn't need its own entry here.
    known_food_head_words = {
        words[-1] for ing in all_ingredients if (words := _word_list(ing.name or ""))
    } - _PACK_FORM_WORDS_TO_EXCLUDE

    product_supergroups = [_category_supergroup(p.category) for p in products]

    for ingredient in all_ingredients:
        # "pecans or walnuts", "calamari or squid" - a recipe that genuinely accepts
        # EITHER, not one product naming both. Verified live: scoring the whole phrase
        # as one unit requires a single product to contain every alternative's words,
        # so a product naming only one alternative scores well under min_score and no
        # match ever gets recorded for either. Each alternative is scored independently
        # below and their candidates merged - a match against either one is enough.
        # The planner's own existing cheapest-price selection
        # (_cheapest_purchase_option in mealplanner.planner) then picks the best
        # option among whichever alternative(s) actually matched, so nothing extra is
        # needed here beyond making sure those candidates exist to choose from.
        name = ingredient.name or ""
        if re.search(r"\bor\b", name, re.IGNORECASE):
            alternatives = [a.strip() for a in re.split(r"\bor\b", name, flags=re.IGNORECASE) if a.strip()]
        else:
            alternatives = [name]

        merged_scored_by_supermarket: dict[int, list[tuple[float, int]]] = {}
        any_words = False
        for alt_name in alternatives:
            alt_word_list = _word_list(alt_name)
            if not alt_word_list:
                continue
            any_words = True
            alt_words = set(alt_word_list)
            scoring_words = alt_words - _OPTIONAL_DESCRIPTOR_WORDS or alt_words
            # See _SKINLESS_BONELESS_WORDS' comment - only drop these two from scoring
            # when a specific cut word means doing so won't leave scoring_words down to
            # just the bare protein name.
            prep_state_words = scoring_words & _SKINLESS_BONELESS_WORDS
            if prep_state_words and (scoring_words - prep_state_words) & _MEAT_CUT_WORDS:
                scoring_words = scoring_words - prep_state_words
            # See _WHOLE_DEFAULT_FORM_WORDS' comment - only safe for its specific
            # anchor food, never in general.
            default_form_words = scoring_words & _WHOLE_DEFAULT_FORM_WORDS
            if default_form_words and (scoring_words - default_form_words) & _WHOLE_DEFAULT_FORM_ANCHORS:
                scoring_words = scoring_words - default_form_words
            # See _DRIED_DEFAULT_FORM_WORDS' comment - only safe for pasta/noodle
            # shapes, never in general ("dried apricots"/"dried chillies" are genuinely
            # different from fresh).
            dried_words = scoring_words & _DRIED_DEFAULT_FORM_WORDS
            if dried_words and (scoring_words - dried_words) & _DRIED_DEFAULT_FORM_ANCHORS:
                scoring_words = scoring_words - dried_words
            candidate_idx = sorted(set().union(*(word_index.get(w, []) for w in alt_words)))
            if not candidate_idx:
                continue

            # Score every candidate first, before any content-based filtering, so this
            # alternative's "home" category supergroup (below) is judged on the full
            # word-overlap candidate pool rather than one already narrowed by the very
            # checks it's meant to complement.
            scored_candidates: list[tuple[float, int]] = []
            for idx in candidate_idx:
                if (ingredient.id, products[idx].id) in rejected_pairs:
                    continue
                shared = alt_words & product_words[idx]
                score = 100 * len(shared & scoring_words) / len(scoring_words)
                if score >= min_score:
                    scored_candidates.append((score, idx))

            supergroup_counts: dict[str | None, int] = {}
            for _, idx in scored_candidates:
                sg = product_supergroups[idx]
                supergroup_counts[sg] = supergroup_counts.get(sg, 0) + 1
            home_supergroup = _dominant_supergroup(supergroup_counts)

            for score, idx in scored_candidates:
                if not _is_confident_product_match(
                    alt_word_list, alt_words, product_word_lists[idx], products[idx].name,
                    known_food_head_words,
                ):
                    continue
                candidate_supergroup = product_supergroups[idx]
                if home_supergroup and candidate_supergroup and candidate_supergroup != home_supergroup:
                    continue
                merged_scored_by_supermarket.setdefault(products[idx].supermarket_id, []).append((score, idx))

        if not any_words:
            continue

        existing = {m.product_id for m in ingredient.product_matches}
        for scored in merged_scored_by_supermarket.values():
            scored.sort(key=lambda x: x[0], reverse=True)
            # Both alternatives can independently match the same product (e.g. a
            # product whose name happens to contain both "pecans" and "walnuts") -
            # only recorded once.
            seen_idx: set[int] = set()
            added = 0
            for score, idx in scored:
                if added >= top_n:
                    break
                if idx in seen_idx:
                    continue
                seen_idx.add(idx)
                product = products[idx]
                if product.id in existing:
                    continue
                session.add(
                    IngredientProductMatch(ingredient=ingredient, product=product, confidence=score)
                )
                added += 1

    # Re-validate every ingredient's ALREADY-recorded matches against the current
    # scoring/rejection logic too, not just new candidates - the loop above only ever
    # ADDS a new match (skipping a product already in `existing`), so a match that a
    # later fix to _is_confident_product_match/the supergroup check would now reject
    # stayed in the table forever once recorded, surviving indefinitely across
    # reloads (products/matches upsert by external_id, never wiped). Verified live:
    # fixing the Scotch Egg/Kinder Surprise false-positive for "eggs" did nothing to
    # the already-recorded bad match until this pass existed. Never prunes a
    # user-verified correction (suggested_pairs) regardless of what re-scoring says.
    for ingredient in all_ingredients:
        name = ingredient.name or ""
        alternatives = (
            [a.strip() for a in re.split(r"\bor\b", name, flags=re.IGNORECASE) if a.strip()]
            if re.search(r"\bor\b", name, re.IGNORECASE)
            else [name]
        )
        alt_word_lists = [_word_list(a) for a in alternatives if a]
        if not alt_word_lists:
            continue
        for match in ingredient.product_matches:
            if (match.ingredient_id, match.product_id) in suggested_pairs:
                continue
            product = match.product
            product_word_list = _word_list(product.name or "")
            still_confident = any(
                _is_confident_product_match(
                    alt_word_list, set(alt_word_list), product_word_list, product.name, known_food_head_words
                )
                for alt_word_list in alt_word_lists
            )
            if not still_confident:
                session.delete(match)

    if suggested_pairs:
        # Always present at confidence=100 regardless of top_n or how the ingredient's
        # own word-overlap score would otherwise rank it - a user-verified correction
        # shouldn't be capacity-limited out by a handful of higher-scoring fuzzy matches.
        suggested_ingredient_ids = {ingredient_id for ingredient_id, _ in suggested_pairs}
        existing_matches = {
            (m.ingredient_id, m.product_id): m
            for m in session.query(IngredientProductMatch).filter(
                IngredientProductMatch.ingredient_id.in_(suggested_ingredient_ids)
            )
        }
        for ingredient_id, product_id in suggested_pairs:
            match = existing_matches.get((ingredient_id, product_id))
            if match is None:
                session.add(
                    IngredientProductMatch(ingredient_id=ingredient_id, product_id=product_id, confidence=100.0)
                )
            elif match.confidence < 100.0:
                match.confidence = 100.0

    session.commit()


SUPERMARKETS = {
    "aldi": "Aldi",
    "morrisons": "Morrisons",
    "ocado": "Ocado",
    "sainsburys": "Sainsbury's",
    "tesco": "Tesco",
    "asda": "Asda",
    "waitrose": "Waitrose",
    "iceland": "Iceland",
}

RECIPE_SOURCES = {
    "jamieoliver": "jamieoliver.csv",
    "olivemagazine": "olivemagazine.csv",
    "archanaskitchen": "archanaskitchen.csv",
    "vegrecipesofindia": "vegrecipesofindia.csv",
    "hotthaikitchen": "hotthaikitchen.csv",
    "hungryinthailand": "hungryinthailand.csv",
    "omnivorescookbook": "omnivorescookbook.csv",
    "rasamalaysia": "rasamalaysia.csv",
    "giverecipe": "giverecipe.csv",
    "spanishsabores": "spanishsabores.csv",
    "koreanbapsang": "koreanbapsang.csv",
    "vickypham": "vickypham.csv",
    "panlasangpinoy": "panlasangpinoy.csv",
    "mygreekdish": "mygreekdish.csv",
    "sudachirecipes": "sudachirecipes.csv",
    "themediterraneandish": "themediterraneandish.csv",
    "isabeleats": "isabeleats.csv",
    "harighotra": "harighotra.csv",
    "dantoombs": "dantoombs.csv",
    "greatbritishchefs": "greatbritishchefs.csv",
}

# jamieoliver/olivemagazine sit alongside recipes.csv (BBC Good Food) as core general
# sources; everything else in RECIPE_SOURCES is a single-cuisine specialist blog added
# for variety. All loaded in full now that recipe selection is biased toward the UK
# sources elsewhere (see _WeekBuilder's cuisine/favourite weighting in planner.py) - a
# random-sampling cap here was only ever needed to keep one huge specialist source (e.g.
# Archana's Kitchen at ~8000 recipes) from dominating the pool by sheer count.


def reclassify_store_cupboard(session: Session) -> int:
    """Re-applies classify_is_store_cupboard to every existing ingredient, not just newly
    inserted ones - so editing the curated staple list in store_cupboard.py and re-running
    the ETL updates ingredients that were loaded under an older version of the list,
    rather than leaving their classification stuck at whatever it was on first insert."""
    updated = 0
    for ingredient in session.query(Ingredient).all():
        classified = classify_is_store_cupboard(ingredient.name)
        if ingredient.is_store_cupboard != classified:
            ingredient.is_store_cupboard = classified
            updated += 1
    session.commit()
    return updated


def load_cuisine_tags(session: Session, csv_path: Path) -> int:
    """Applies Recipe.cuisine from a cuisine_tags.csv (url, cuisine) produced by the
    cuisine_tags spider - a recipe not present there simply keeps cuisine=None rather
    than getting a guessed value."""
    df = pd.read_csv(csv_path)
    updated = 0
    for _, row in df.iterrows():
        url, cuisine = row.get("recipe_url"), row.get("cuisine")
        if not isinstance(url, str) or not isinstance(cuisine, str):
            continue
        recipe = session.query(Recipe).filter_by(url=url).one_or_none()
        if recipe is not None and not recipe.cuisine:
            recipe.cuisine = cuisine
            updated += 1
    session.commit()
    return updated


def _ensure_columns_exist(engine) -> None:
    """create_all() only creates missing tables, not missing columns on tables that
    already exist - so a database created before a given column existed needs it
    backfilled via ALTER TABLE, or every read of that column would fail outright."""
    additions = {
        "ingredient": [("is_store_cupboard", "BOOLEAN DEFAULT 0")],
        "recipe": [
            ("times_inferred", "BOOLEAN DEFAULT 0"),
            ("salt_g", "FLOAT"),
            ("saturates_g", "FLOAT"),
            ("nut_free", "BOOLEAN DEFAULT 0"),
            ("user_rating", "INTEGER"),
            ("nutrition_estimated", "BOOLEAN DEFAULT 0"),
        ],
    }
    with engine.connect() as conn:
        for table, columns in additions.items():
            existing = {row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table})")}
            for name, ddl_type in columns:
                if name not in existing:
                    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl_type}")
        conn.commit()


def _ensure_indexes_exist(engine) -> None:
    """create_all() only creates indexes on brand-new tables - a table that already
    existed before an index=True was added to its model needs the index created
    separately, or every FK-filtered query against it (recipe_ingredient.recipe_id,
    price_observation.product_id, ...) stays a full table scan. Confirmed via EXPLAIN
    QUERY PLAN: clearing/rebuilding a single recipe's ingredient lines was scanning the
    entire (~300,000+ row) recipe_ingredient table, accounting for most of an ETL
    reload's recipe-loading time."""
    indexes = [
        ("ix_recipe_ingredient_recipe_id", "recipe_ingredient", "recipe_id"),
        ("ix_recipe_ingredient_ingredient_id", "recipe_ingredient", "ingredient_id"),
        ("ix_price_observation_product_id", "price_observation", "product_id"),
        ("ix_meal_history_recipe_id", "meal_history", "recipe_id"),
        ("ix_ingredient_product_match_product_id", "ingredient_product_match", "product_id"),
    ]
    with engine.connect() as conn:
        for index_name, table, column in indexes:
            conn.exec_driver_sql(f"CREATE INDEX IF NOT EXISTS {index_name} ON {table} ({column})")
        conn.commit()


def reload_database(recipes_csv: Path | None = None, skip_matching: bool = False) -> list[str]:
    """Reloads every already-scraped CSV on disk into the database - the same logic
    main() (the CLI entry point) runs, extracted so callers that aren't a command-line
    invocation (the Streamlit app's "reload from latest scrapes" button) can call it
    directly without going through argparse/sys.argv. Returns a log of human-readable
    progress lines instead of printing them, so a caller can display them however it
    likes (the CLI just prints them; Streamlit renders them in the UI)."""
    recipes_path = recipes_csv or (BASE_DIR / "recipes.csv")
    log: list[str] = []
    stage_timings: list[tuple[str, float]] = []

    def _timed_stage(name: str, start: float) -> None:
        # Every major stage's wall-clock cost, appended to the log at the end - added
        # after a full reload was found to take ~82 minutes with no visibility into
        # which stage actually accounted for it; without this, tuning is just guessing.
        stage_timings.append((name, time.time() - start))

    engine = create_engine(f"sqlite:///{DB_PATH}")
    Base.metadata.create_all(engine)
    _ensure_columns_exist(engine)
    _ensure_indexes_exist(engine)

    with Session(engine) as session:
        t0 = time.time()
        if recipes_path.exists():
            log.append(f"Loading recipes from {recipes_path} ...")
            load_recipes(session, recipes_path, source="bbcgoodfood")
            log.append(f"  {session.query(Recipe).count()} recipes in database")

        for source, filename in RECIPE_SOURCES.items():
            csv_path = BASE_DIR / filename
            if csv_path.exists():
                log.append(f"Loading {source} recipes from {csv_path} ...")
                load_recipes(session, csv_path, source=source)
                log.append(f"  {session.query(Recipe).count()} recipes in database")
        _timed_stage("Loading recipe CSVs", t0)

        t0 = time.time()
        log.append("Classifying store-cupboard ingredients ...")
        updated = reclassify_store_cupboard(session)
        log.append(f"  {updated} ingredients (re)classified")
        _timed_stage("Classifying store-cupboard ingredients", t0)

        t0 = time.time()
        cuisine_tags_path = BASE_DIR / "cuisine_tags.csv"
        if cuisine_tags_path.exists():
            log.append(f"Applying cuisine tags from {cuisine_tags_path} ...")
            updated = load_cuisine_tags(session, cuisine_tags_path)
            log.append(f"  {updated} recipes tagged with a cuisine")
        _timed_stage("Applying cuisine tags", t0)

        t0 = time.time()
        log.append("Estimating missing nutrition values from USDA FoodData Central (per-ingredient, quantity-aware) ...")
        usda_filled, usda_validation = estimate_nutrition_from_usda(session)
        usda_bits = ", ".join(f"{field}={count}" for field, count in usda_filled.items() if count)
        log.append(f"  filled: {usda_bits}" if usda_bits else "  nothing matched confidently enough to fill")
        for field, stats in usda_validation.items():
            log.append(
                f"  validation ({field}, n={stats.n} held-out recipes, calibration factor "
                f"{stats.calibration_factor}x): mean abs error {stats.mean_abs_error}, "
                f"mean % error {stats.mean_pct_error}%"
            )
        _timed_stage("USDA nutrition estimation", t0)

        t0 = time.time()
        log.append("Estimating any still-missing nutrition values from similar recipes (fallback) ...")
        filled = estimate_missing_nutrition(session)
        filled_bits = ", ".join(f"{field}={count}" for field, count in filled.items() if count)
        log.append(f"  filled: {filled_bits}" if filled_bits else "  nothing needed filling in")
        _timed_stage("Mass-similarity fallback nutrition estimation", t0)

        t0 = time.time()
        for slug, name in SUPERMARKETS.items():
            csv_path = BASE_DIR / f"{slug}.csv"
            if csv_path.exists():
                log.append(f"Loading {name} products from {csv_path} ...")
                load_products(session, csv_path, slug, name)
        log.append(f"  {session.query(Product).count()} products in database")
        _timed_stage("Loading supermarket product CSVs", t0)

        t0 = time.time()
        removed = purge_non_food_products(session)
        if removed:
            log.append(f"  Purged {removed} already-loaded non-food products (household/toiletries/baby/pet/...)")
        _timed_stage("Purging non-food products", t0)

        if not skip_matching:
            t0 = time.time()
            log.append("Building ingredient-to-product matches ...")
            build_ingredient_product_matches(session)
            log.append(f"  {session.query(IngredientProductMatch).count()} candidate matches")
            _timed_stage("Building ingredient-to-product matches", t0)

    log.append("Stage timings:")
    for name, seconds in stage_timings:
        log.append(f"  {name}: {seconds:.1f}s")
    log.append(f"Done. Database at {DB_PATH}")
    return log


def main() -> None:
    parser = argparse.ArgumentParser(description="Load scraped CSVs into the meal planner database.")
    parser.add_argument("--recipes-csv", default=str(BASE_DIR / "recipes.csv"))
    parser.add_argument("--skip-matching", action="store_true", help="Skip fuzzy ingredient-product matching")
    args = parser.parse_args()

    for line in reload_database(Path(args.recipes_csv), skip_matching=args.skip_matching):
        print(line)


if __name__ == "__main__":
    main()
