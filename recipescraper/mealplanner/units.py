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

MASS_TO_G = {"g": 1, "kg": 1000, "mg": 0.001, "oz": 28.3495, "lb": 453.592, "lbs": 453.592}
VOLUME_TO_ML = {"ml": 1, "l": 1000, "cl": 10, "pint": 568.261, "pints": 568.261}

_SIZE_MULTIPACK_RE = re.compile(r"(\d+)\s*x\s*(\d+(?:\.\d+)?)\s*(kg|g|ml|l|cl)\b", re.IGNORECASE)
_SIZE_SINGLE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(kg|g|ml|l|cl)\b", re.IGNORECASE)
_SIZE_COUNT_RE = re.compile(r"(\d+)\s*(?:per\s*pack|pack|x)\b", re.IGNORECASE)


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

    return Quantity(1, "count")


def parse_ingredient_quantity(quantity: float | None, unit: str | None) -> Quantity:
    amount = quantity if quantity is not None else 1.0
    if unit is None:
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
