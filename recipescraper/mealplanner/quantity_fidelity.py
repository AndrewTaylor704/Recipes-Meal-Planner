"""Stratified sampling to catch quantity/packaging mismatches in the shopping-list
math - a distinct concern from ingredient-product NAME matching (mealplanner.
llm_audit, mealplanner.match_coverage): those ask "is this a sane product for this
ingredient", this asks "does the quantity we'd actually buy of it satisfy what the
week's recipes need, or over/under-buy".

Two checks, matching the two real bugs found live this way:

1. Product size-string parsing gaps (`sample_products_stratified_by_supermarket` /
   `check_product_size_parsing`): a product whose parsed size falls back to the "1
   count, unknown" default despite its raw size/name text visibly containing
   something that looks like a multipack indicator - found live: "Sainsbury's Sweet
   Gem Lettuce x2" (count after "x", not before - the original regex only recognised
   digit-first notation), "Tesco ... Twin Pack" (spelled out, no digit at all). A
   product like this makes packs_required() silently believe 1 pack is a whole 2-pack,
   halving the effective amount actually bought when a plan asks for N packs.

2. Ingredient quantity/product-size dimension mismatches
   (`sample_ingredients_by_frequency` / `check_ingredient_dimension_coverage`): a
   bare-count ingredient ("2 carrots", no unit) matched only against weight-based
   products. Before AVERAGE_ITEM_WEIGHT_G (see mealplanner.units) existed, this made
   packs_required() see incomparable dimensions and fall back to "buy exactly 1 pack,
   however many are actually needed" - found live: 84% of "carrot" RecipeIngredient
   rows have no unit at all, yet every matched carrot product at every supermarket is
   sold by weight. This surfaces which of the most-used bare-count ingredients still
   hit that fallback (candidates to add to AVERAGE_ITEM_WEIGHT_G) versus ones where a
   real count-sized product exists (no conversion needed) or where 1 pack genuinely
   is enough (a niche ingredient, not worth a table entry).

Usage:
    .venv/Scripts/python.exe -m mealplanner.quantity_fidelity
"""

import argparse
import random
import re
import sys
from collections import Counter

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from mealplanner.etl import DB_PATH
from mealplanner.models import Ingredient, IngredientProductMatch, Product, RecipeIngredient, Supermarket
from mealplanner.units import _average_weight_for, parse_product_size

# Loose net for "this text probably describes a MULTI-item pack" - deliberately
# wider than the actual parsing regexes in mealplanner.units, so it catches phrasings
# neither those NOR this net's own past version recognised yet (the whole point of
# this check is to surface gaps before they're known, not confirm known ones).
# Digit-based mentions capture the number so "1 Each"/"1 Pack" (a completely correct,
# genuinely single-item product - not a missed multipack at all) can be excluded
# rather than flagged; the word-based alternatives (multi-pack/twin/double/...) never
# mean a single item, so they don't need that same check.
_SUSPICIOUS_DIGIT_PACK_HINT_RE = re.compile(
    r"\b(\d+)\s*-?\s*(?:pack|pk|ct|count|each)\b|\bpack\s+of\s+(\d+)\b|\bx\s*(\d+)\b|\b(\d+)\s*x\b",
    re.IGNORECASE,
)
_SUSPICIOUS_WORD_PACK_HINT_RE = re.compile(
    r"\bmulti\s*-?\s*pack\b|\b(?:twin|double|triple|four|six)\s*pack\b", re.IGNORECASE
)


def _has_suspicious_multipack_hint(text: str) -> bool:
    for match in _SUSPICIOUS_DIGIT_PACK_HINT_RE.finditer(text):
        digit = next(g for g in match.groups() if g is not None)
        if int(digit) >= 2:
            return True
    return bool(_SUSPICIOUS_WORD_PACK_HINT_RE.search(text))


def sample_products_stratified_by_supermarket(
    session: Session, per_supermarket: int = 40, seed: int = 0
) -> list[Product]:
    supermarkets = session.query(Supermarket).all()
    rng = random.Random(seed)
    sample_ids: list[int] = []
    for supermarket in supermarkets:
        ids = [
            row[0] for row in session.query(Product.id)
            .filter(Product.supermarket_id == supermarket.id).all()
        ]
        sample_ids.extend(rng.sample(ids, min(per_supermarket, len(ids))))

    products = session.query(Product).filter(Product.id.in_(sample_ids)).all()
    rng.shuffle(products)
    return products


def check_product_size_parsing(product: Product) -> dict | None:
    """None if the parse looks fine (a real quantity was found, or the raw text
    genuinely gives no hint of a pack count at all) - otherwise a record flagging it
    for review."""
    text = product.size or product.name
    parsed = parse_product_size(product.size)
    if parsed.dimension == "count" and parsed.amount == 1 and _has_suspicious_multipack_hint(text or ""):
        return {"product_id": product.id, "product_name": product.name, "size_text": product.size}
    return None


def sample_ingredients_by_frequency(session: Session, top_n: int = 60) -> list[Ingredient]:
    """The top_n ingredients by how many RecipeIngredient rows use them with no unit
    at all (a bare count) - not a random sample, since the ingredients that matter
    most for this check are the ones with the most real-world usage, where a
    dimension-mismatch bug has the largest impact on actual shopping lists."""
    rows = (
        session.query(RecipeIngredient.ingredient_id)
        .filter(RecipeIngredient.unit.is_(None))
        .all()
    )
    counts = Counter(row[0] for row in rows)
    top_ids = [ingredient_id for ingredient_id, _ in counts.most_common(top_n)]
    ingredients = session.query(Ingredient).filter(Ingredient.id.in_(top_ids)).all()
    by_id = {i.id: i for i in ingredients}
    return [by_id[i] for i in top_ids if i in by_id]


def check_ingredient_dimension_coverage(session: Session, ingredient: Ingredient) -> dict:
    """For a bare-count ingredient, checks whether it already has an
    AVERAGE_ITEM_WEIGHT_G entry, and if not, whether its matched products are all
    weight/volume-based (meaning it WOULD hit the old "buy exactly 1 pack" fallback -
    a real candidate to add to that table) versus count-based (no conversion needed
    at all, a real per-item product already exists)."""
    has_average_weight = _average_weight_for(ingredient.name) is not None
    dimensions = {
        parse_product_size(m.product.size).dimension
        for m in session.query(IngredientProductMatch)
        .filter(IngredientProductMatch.ingredient_id == ingredient.id)
        .all()
    }
    all_weight_or_volume = bool(dimensions) and dimensions <= {"g", "ml"}
    needs_average_weight_entry = all_weight_or_volume and not has_average_weight
    return {
        "ingredient_id": ingredient.id,
        "ingredient_name": ingredient.name,
        "has_average_weight_entry": has_average_weight,
        "product_dimensions": sorted(dimensions),
        "needs_average_weight_entry": needs_average_weight_entry,
    }


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser()
    parser.add_argument("--per-supermarket", type=int, default=40)
    parser.add_argument("--top-ingredients", type=int, default=60)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()

    engine = create_engine(f"sqlite:///{DB_PATH}")
    with Session(engine) as session:
        products = sample_products_stratified_by_supermarket(
            session, per_supermarket=args.per_supermarket, seed=args.seed
        )
        size_flags = [f for f in (check_product_size_parsing(p) for p in products) if f]

        ingredients = sample_ingredients_by_frequency(session, top_n=args.top_ingredients)
        dimension_reports = [check_ingredient_dimension_coverage(session, i) for i in ingredients]

    print(f"Sampled {len(products)} products across supermarkets - {len(size_flags)} flagged for size-parsing review:")
    for flag in size_flags:
        print(f"  {flag['product_name']!r} (size={flag['size_text']!r})")

    needs_entry = [r for r in dimension_reports if r["needs_average_weight_entry"]]
    print(
        f"\nTop {len(dimension_reports)} bare-count ingredients by usage - "
        f"{len(needs_entry)} need an AVERAGE_ITEM_WEIGHT_G entry (weight/volume-only products, no entry yet):"
    )
    for r in needs_entry:
        print(f"  {r['ingredient_name']!r} (products are: {', '.join(r['product_dimensions'])})")


if __name__ == "__main__":
    main()
