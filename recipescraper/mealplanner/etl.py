"""Loads the scraped recipes.csv / <supermarket>.csv files into the SQLite database,
parsing ingredient lines and building candidate ingredient-to-product matches.

Run from the recipescraper/ directory:
    .venv/Scripts/python.exe -m mealplanner.etl
"""

import argparse
import json
import re
import time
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
                if not name:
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
    "nappies", "nappy", "pet-care", "pet-shop", "pets", "home-care", "cleaning",
    "washing up liquid", "laundry", "shampoo", "toothpaste", "deodorant",
    "dog food", "cat food",
)


def _is_non_food_category(category) -> bool:
    if not isinstance(category, str):
        return False
    lowered = category.lower()
    return any(keyword in lowered for keyword in NON_FOOD_CATEGORY_KEYWORDS)


def purge_non_food_products(session: Session) -> int:
    """Deletes any already-loaded product whose category matches NON_FOOD_CATEGORY_KEYWORDS -
    cleans up products that were loaded before the supermarket spiders/load_products stopped
    scraping/accepting those categories, without needing a full rescrape. Cascades to that
    product's price observations and ingredient matches."""
    removed = 0
    for product in session.query(Product).all():
        if _is_non_food_category(product.category):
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
        if _is_non_food_category(row.get("category")):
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


def _words(text: str) -> set[str]:
    return {_singularize(w) for w in _WORD_RE.findall(text.lower())} - _STOPWORDS


def _word_list(text: str) -> list[str]:
    return [w for w in (_singularize(t) for t in _WORD_RE.findall(text.lower())) if w not in _STOPWORDS]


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


def _has_negation_or_packing_framing(ingredient_word_list: list[str], product_name: str) -> bool:
    # ingredient_word_list is already singularized ("sugar"), but the product name text
    # searched below is raw/unsingularized ("Sugars") - each word gets an optional
    # trailing "s" so the phrase still matches its own plural form in the raw text.
    phrase = r"\s+".join(re.escape(w) + "s?" for w in ingredient_word_list)
    name_lower = product_name.lower()
    return any(re.search(pattern.format(phrase=phrase), name_lower) for pattern in _NEGATION_OR_PACKING_PATTERNS)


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
    return not trailing or trailing[0] not in known_food_head_words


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
    }

    for ingredient in all_ingredients:
        ingredient_word_list = _word_list(ingredient.name or "")
        if not ingredient_word_list:
            continue
        ingredient_words = set(ingredient_word_list)
        candidate_idx = sorted(set().union(*(word_index.get(w, []) for w in ingredient_words)))
        if not candidate_idx:
            continue

        scored_by_supermarket: dict[int, list[tuple[float, int]]] = {}
        for idx in candidate_idx:
            if (ingredient.id, products[idx].id) in rejected_pairs:
                continue
            shared = ingredient_words & product_words[idx]
            score = 100 * len(shared) / len(ingredient_words)
            if score < min_score:
                continue
            if not _is_confident_product_match(
                ingredient_word_list, ingredient_words, product_word_lists[idx], products[idx].name,
                known_food_head_words,
            ):
                continue
            scored_by_supermarket.setdefault(products[idx].supermarket_id, []).append((score, idx))

        existing = {m.product_id for m in ingredient.product_matches}
        for scored in scored_by_supermarket.values():
            scored.sort(key=lambda x: x[0], reverse=True)
            for score, idx in scored[:top_n]:
                product = products[idx]
                if product.id in existing:
                    continue
                session.add(
                    IngredientProductMatch(ingredient=ingredient, product=product, confidence=score)
                )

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
