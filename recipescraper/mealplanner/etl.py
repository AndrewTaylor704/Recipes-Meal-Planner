"""Loads the scraped recipes.csv / <supermarket>.csv files into the SQLite database,
parsing ingredient lines and building candidate ingredient-to-product matches.

Run from the recipescraper/ directory:
    .venv/Scripts/python.exe -m mealplanner.etl
"""

import argparse
import json
import re
from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, selectinload

from mealplanner.ingredient_parser import parse_ingredient
from mealplanner.models import (
    Base,
    Ingredient,
    IngredientProductMatch,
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

        recipe.ingredients.clear()
        ingredients_raw = row.get("ingredients_json")
        if isinstance(ingredients_raw, str) and ingredients_raw:
            for entry in json.loads(ingredients_raw):
                name = (entry.get("name") or "").strip().lower()
                if not name:
                    continue
                parsed_qty = parse_ingredient(entry.get("quantity_text", ""))

                ingredient = ingredients_by_name.get(name)
                if ingredient is None:
                    ingredient = Ingredient(name=name, is_store_cupboard=classify_is_store_cupboard(name))
                    session.add(ingredient)
                    ingredients_by_name[name] = ingredient

                note = entry.get("note", "")
                raw_text = f"{entry.get('quantity_text', '')} {name} {note}".strip()
                recipe.ingredients.append(
                    RecipeIngredient(
                        ingredient=ingredient,
                        raw_text=raw_text,
                        quantity=parsed_qty.quantity,
                        unit=parsed_qty.unit,
                    )
                )
    session.commit()


def _to_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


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

    df = pd.read_csv(csv_path)
    for _, row in df.iterrows():
        external_id = str(row.get("product_id"))
        if not external_id or external_id == "nan":
            continue

        product = products_by_external_id.get(external_id)
        if product is None:
            product = Product(supermarket_id=supermarket.id, external_id=external_id)
            session.add(product)
            products_by_external_id[external_id] = product

        product.name = row.get("product_name")
        product.url = row.get("product_url")
        product.size = row.get("product_size")
        product.category = row.get("category")

        price = pd.to_numeric(row.get("product_price"), errors="coerce")
        if pd.notna(price):
            session.flush()
            product.price_observations.append(PriceObservation(price=float(price)))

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


def _singularize(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("ses", "xes", "ches", "shes")) and len(word) > 4:
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def _words(text: str) -> set[str]:
    return {_singularize(w) for w in _WORD_RE.findall(text.lower())} - _STOPWORDS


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
    """
    products = session.query(Product).all()
    if not products:
        return

    word_index: dict[str, list[int]] = {}
    product_words: list[set[str]] = []
    for idx, product in enumerate(products):
        words = _words(product.name or "")
        product_words.append(words)
        for word in words:
            word_index.setdefault(word, []).append(idx)

    for ingredient in session.query(Ingredient).options(selectinload(Ingredient.product_matches)).all():
        ingredient_words = _words(ingredient.name or "")
        if not ingredient_words:
            continue
        candidate_idx = sorted(set().union(*(word_index.get(w, []) for w in ingredient_words)))
        if not candidate_idx:
            continue

        scored = []
        for idx in candidate_idx:
            shared = ingredient_words & product_words[idx]
            score = 100 * len(shared) / len(ingredient_words)
            scored.append((score, idx))
        scored.sort(key=lambda x: x[0], reverse=True)

        existing = {m.product_id for m in ingredient.product_matches}
        for score, idx in scored[:top_n]:
            if score < min_score:
                continue
            product = products[idx]
            if product.id in existing:
                continue
            session.add(
                IngredientProductMatch(ingredient=ingredient, product=product, confidence=score)
            )
    session.commit()


SUPERMARKETS = {
    "aldi": "Aldi",
    "morrisons": "Morrisons",
    "ocado": "Ocado",
    "sainsburys": "Sainsbury's",
    "tesco": "Tesco",
    "asda": "Asda",
    "waitrose": "Waitrose",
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
}

# jamieoliver/olivemagazine sit alongside recipes.csv (BBC Good Food) as core general
# sources and are loaded in full. Everything else in RECIPE_SOURCES is a single-cuisine
# specialist blog added purely for variety, not depth - some (e.g. Archana's Kitchen)
# have ~8000 recipes, far more than any one cuisine needs given avoid_recent_days
# cooldowns are weeks, not years - so those get randomly sampled down to a cap at load
# time (see load_recipes' max_recipes), never capped at crawl time (crawl order tends to
# follow publish date or category, which would bias a "first N" sample).
UNCAPPED_RECIPE_SOURCES = {"jamieoliver", "olivemagazine"}
DEFAULT_RECIPE_CAP = 500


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
        ],
    }
    with engine.connect() as conn:
        for table, columns in additions.items():
            existing = {row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table})")}
            for name, ddl_type in columns:
                if name not in existing:
                    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl_type}")
        conn.commit()


def main() -> None:
    parser = argparse.ArgumentParser(description="Load scraped CSVs into the meal planner database.")
    parser.add_argument("--recipes-csv", default=str(BASE_DIR / "recipes.csv"))
    parser.add_argument("--skip-matching", action="store_true", help="Skip fuzzy ingredient-product matching")
    args = parser.parse_args()

    engine = create_engine(f"sqlite:///{DB_PATH}")
    Base.metadata.create_all(engine)
    _ensure_columns_exist(engine)

    with Session(engine) as session:
        recipes_path = Path(args.recipes_csv)
        if recipes_path.exists():
            print(f"Loading recipes from {recipes_path} ...")
            load_recipes(session, recipes_path, source="bbcgoodfood")
            print(f"  {session.query(Recipe).count()} recipes in database")

        for source, filename in RECIPE_SOURCES.items():
            csv_path = BASE_DIR / filename
            if csv_path.exists():
                cap = None if source in UNCAPPED_RECIPE_SOURCES else DEFAULT_RECIPE_CAP
                print(f"Loading {source} recipes from {csv_path} ..." + (f" (capped at {cap}, random sample)" if cap else ""))
                load_recipes(session, csv_path, source=source, max_recipes=cap)
                print(f"  {session.query(Recipe).count()} recipes in database")

        print("Classifying store-cupboard ingredients ...")
        updated = reclassify_store_cupboard(session)
        print(f"  {updated} ingredients (re)classified")

        cuisine_tags_path = BASE_DIR / "cuisine_tags.csv"
        if cuisine_tags_path.exists():
            print(f"Applying cuisine tags from {cuisine_tags_path} ...")
            updated = load_cuisine_tags(session, cuisine_tags_path)
            print(f"  {updated} recipes tagged with a cuisine")

        for slug, name in SUPERMARKETS.items():
            csv_path = BASE_DIR / f"{slug}.csv"
            if csv_path.exists():
                print(f"Loading {name} products from {csv_path} ...")
                load_products(session, csv_path, slug, name)
        print(f"  {session.query(Product).count()} products in database")

        if not args.skip_matching:
            print("Building ingredient-to-product matches ...")
            build_ingredient_product_matches(session)
            print(f"  {session.query(IngredientProductMatch).count()} candidate matches")

    print(f"Done. Database at {DB_PATH}")


if __name__ == "__main__":
    main()
