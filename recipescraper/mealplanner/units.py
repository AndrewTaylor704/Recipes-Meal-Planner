"""Best-effort unit normalization so a recipe's ingredient quantity (e.g. "2" of
unit "tbsp") and a supermarket product's size string (e.g. "4x200g") can be compared
on common ground when working out how many packs of a product a week's meals require.

Only three dimensions are modelled: mass (grams), volume (millilitres) and count
(discrete items - "1 onion", "4 per pack"). Ingredients/products that don't reduce to
one of these are left as an unknown-dimension count of 1, which callers should treat
as "buy one pack" rather than a precise conversion.
"""

import re
from dataclasses import dataclass

MASS_TO_G = {
    "g": 1, "kg": 1000, "mg": 0.001, "oz": 28.3495, "lb": 453.592, "lbs": 453.592,
    # Spelled-out unit words mealplanner.ingredient_parser.UNITS already recognises
    # (kept out of the ingredient's own name) but this dict never learned to convert -
    # each silently fell back to a bare "count of 1" instead of a real weight.
    "gram": 1, "grams": 1, "kilo": 1000, "kilos": 1000, "kilogram": 1000, "kilograms": 1000,
    "pound": 453.592, "pounds": 453.592,
}
VOLUME_TO_ML = {
    "ml": 1, "l": 1000, "cl": 10, "pint": 568.261, "pints": 568.261,
    "liter": 1000, "liters": 1000, "litre": 1000, "litres": 1000,
    "milliliter": 1, "milliliters": 1, "millilitre": 1, "millilitres": 1,
}

_SIZE_MULTIPACK_RE = re.compile(r"(\d+)\s*x\s*(\d+(?:\.\d+)?)\s*(kg|g|ml|l|cl)\b", re.IGNORECASE)
_SIZE_SINGLE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(kg|g|ml|l|cl)\b", re.IGNORECASE)
_SIZE_COUNT_RE = re.compile(r"(\d+)\s*-?\s*(?:per\s*pack|pack|pk|ct|count|x|each)\b", re.IGNORECASE)

# "Sainsbury's Sweet Gem Lettuce x2" - many products (mostly where a proper `size`
# field was never scraped and the product's own name is used as a size-text fallback)
# write the multipack count AFTER the "x" instead of before it, which the digit-first
# _SIZE_COUNT_RE above can't match at all - checked only once that's failed, so a
# genuine "2x" ("2" before "x") still matches _SIZE_COUNT_RE first.
_SIZE_COUNT_REVERSED_RE = re.compile(r"\bx\s*(\d+)\b", re.IGNORECASE)

# "Tesco Little Gem Lettuce Twin Pack" - a spelled-out multipack word instead of a
# digit at all.
_SIZE_WORD_PACK_RE = re.compile(r"\b(twin|double|triple|four)\s*pack\b", re.IGNORECASE)
_WORD_PACK_COUNTS = {"twin": 2, "double": 2, "triple": 3, "four": 4}

# "Pack of 2" - the existing _SIZE_COUNT_RE only recognises "2 pack"/"2 per pack"
# (digit immediately before the word "pack"), not this equally common ordering.
_SIZE_PACK_OF_RE = re.compile(r"\bpack\s+of\s+(\d+)\b", re.IGNORECASE)


@dataclass
class Quantity:
    amount: float
    dimension: str  # "g", "ml", or "count"


def _normalize_mass_or_volume(amount: float, unit: str) -> Quantity:
    unit = unit.lower()
    if unit in MASS_TO_G:
        return Quantity(amount * MASS_TO_G[unit], "g")
    return Quantity(amount * VOLUME_TO_ML[unit], "ml")


def parse_product_size(size_text: str | None) -> Quantity:
    if not size_text:
        return Quantity(1, "count")

    multipack = _SIZE_MULTIPACK_RE.search(size_text)
    if multipack:
        count, amount, unit = multipack.groups()
        return _normalize_mass_or_volume(int(count) * float(amount), unit)

    single = _SIZE_SINGLE_RE.search(size_text)
    if single:
        amount, unit = single.groups()
        return _normalize_mass_or_volume(float(amount), unit)

    count = _SIZE_COUNT_RE.search(size_text)
    if count:
        return Quantity(float(count.group(1)), "count")

    pack_of = _SIZE_PACK_OF_RE.search(size_text)
    if pack_of:
        return Quantity(float(pack_of.group(1)), "count")

    word_pack = _SIZE_WORD_PACK_RE.search(size_text)
    if word_pack:
        return Quantity(float(_WORD_PACK_COUNTS[word_pack.group(1).lower()]), "count")

    reversed_count = _SIZE_COUNT_REVERSED_RE.search(size_text)
    if reversed_count:
        return Quantity(float(reversed_count.group(1)), "count")

    return Quantity(1, "count")


# Average weight (grams) of one typical item, for the common fresh-produce
# ingredients a recipe almost always describes by bare count ("2 carrots", "1 onion")
# rather than weight - found live: 84% of "carrot" RecipeIngredient rows have no unit
# at all, yet every matched carrot product at every supermarket is sold by weight
# (500g, 1kg bags, never "per item"). Without this, packs_required() sees a
# dimension mismatch (needed is "count", every product is "g") and falls back to
# "buy exactly 1 pack, no matter how many are actually needed" - silently discarding
# the real aggregate demand rather than just failing to convert it precisely. These
# are deliberately rough (a "medium" item), matching this module's own stated
# "best-effort, not exact" scope - good enough to get the right number of packs in
# the common case, not to reconstruct an exact weight.
AVERAGE_ITEM_WEIGHT_G = {
    "carrot": 60, "onion": 110, "potato": 173, "tomato": 123, "garlic clove": 5,
    "lemon": 100, "lime": 70, "apple": 180, "banana": 120, "courgette": 200,
    "cucumber": 300, "pepper": 120, "aubergine": 300, "avocado": 170,
    "celery stick": 40, "spring onion": 15, "green onion": 15, "chilli": 10,
    "shallot": 40, "cardamom pod": 0.2, "cardamom": 0.2,
    "coriander": 30, "parsley": 30, "mint": 20,
}

_WORD_RE = re.compile(r"[a-z]+")


def _singularize_word(word: str) -> str:
    # A small, local singularization (not mealplanner.etl's, to keep this module
    # dependency-free) - just enough to make "garlic cloves"/"cardamom pods" match
    # their singular table keys ("garlic clove"/"cardamom pod") without needing a
    # separate entry for every plural/singular variant an ingredient name happens to
    # use. "-oes" -> "-o" has to be checked before the bare "-s" rule below - found
    # live: "tomatoes" naively stripped to "tomatoe" (missing the table's "tomato"
    # key entirely) rather than the correct "tomato".
    if word.endswith("oes") and len(word) > 4:
        return word[:-2]
    if word.endswith("s") and len(word) > 3:
        return word[:-1]
    return word


def _tokenize(text: str) -> set[str]:
    return {_singularize_word(w) for w in _WORD_RE.findall(text.lower())}


def _average_weight_for(ingredient_name: str) -> float | None:
    """Matches by word-subset rather than exact string equality - an ingredient name
    varies a lot in the wild ("garlic cloves", "garlic cloves, minced", "red chilli")
    while still clearly being the same food a table entry covers. Prefers the most
    specific (most-words) matching key, so "green onion" (2 words) is checked before
    a generic "onion" ever could be for the same ingredient - which matters here since
    they're genuinely different weights, not just spelling variants of each other."""
    name_words = _tokenize(ingredient_name)
    best_weight, best_specificity = None, -1
    for key, weight in AVERAGE_ITEM_WEIGHT_G.items():
        key_words = _tokenize(key)
        if key_words <= name_words and len(key_words) > best_specificity:
            best_weight, best_specificity = weight, len(key_words)
    return best_weight


def parse_ingredient_quantity(
    quantity: float | None, unit: str | None, ingredient_name: str | None = None
) -> Quantity:
    amount = quantity if quantity is not None else 1.0
    if unit is None:
        average_weight = _average_weight_for(ingredient_name or "")
        if average_weight is not None:
            return Quantity(amount * average_weight, "g")
        return Quantity(amount, "count")
    unit = unit.lower()
    if unit in MASS_TO_G:
        return Quantity(amount * MASS_TO_G[unit], "g")
    if unit in VOLUME_TO_ML:
        return Quantity(amount * VOLUME_TO_ML[unit], "ml")
    # tbsp/tsp/cup/clove/etc: no reliable weight conversion, treat each as one "item"
    return Quantity(amount, "count")


def packs_required(needed: Quantity, pack_size: Quantity) -> tuple[int, float | None]:
    """Returns (packs to buy, leftover amount after using what's needed - or None if
    the two quantities aren't in comparable dimensions, in which case we fall back to
    assuming a single pack covers it and waste is unknown rather than guessed at."""
    import math

    if needed.dimension != pack_size.dimension or pack_size.amount <= 0:
        return 1, None

    packs = max(1, math.ceil(needed.amount / pack_size.amount))
    leftover = packs * pack_size.amount - needed.amount
    return packs, leftover


def format_quantity(amount: float, dimension: str) -> str:
    """Human-readable rendering of a Quantity's raw fields, for the "total needed"
    shopping-list column - grams/millilitres switch to kg/l above 1000 (matching how
    a shopper actually thinks about a large amount), a plain count just shows the
    number rounded to something sane (recipes rarely need a fractional item in
    reality, even though the underlying maths - e.g. scaling for family size - can
    produce one)."""
    if dimension == "g":
        return f"{amount / 1000:.2g}kg" if amount >= 1000 else f"{amount:.0f}g"
    if dimension == "ml":
        return f"{amount / 1000:.2g}l" if amount >= 1000 else f"{amount:.0f}ml"
    return f"{amount:g}"
