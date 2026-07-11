"""Heuristic parser that turns a raw BBC Good Food ingredient line, e.g.

    "2 tbsp rapeseed oil"
    "1 onion finely chopped"
    "140g stilton or other blue cheese crumbled"

into a structured (quantity, unit, name) tuple. This is deliberately a best-effort
heuristic, not a full NLP parser - it's good enough to drive fuzzy matching against
supermarket product names, not to reconstruct exact recipe quantities.
"""

import re
from dataclasses import dataclass

UNITS = {
    "g", "kg", "mg", "ml", "l", "cl",
    "tbsp", "tsp", "tablespoon", "tablespoons", "teaspoon", "teaspoons",
    "cup", "cups", "oz", "ounce", "ounces", "lb", "lbs", "pint", "pints",
    "gram", "grams", "clove", "cloves", "slice", "slices", "piece", "pieces", "pinch", "pinches",
    "handful", "handfuls", "sprig", "sprigs", "tin", "tins", "can", "cans",
    "pack", "packs", "packet", "packets",
    "stick", "sticks", "knob", "knobs", "head", "heads", "bunch", "bunches",
    "bag", "bags", "block", "blocks", "sheet", "sheets", "jar", "jars",
}

SIZE_WORDS = {"large", "medium", "small", "big"}

TRAILING_PREP_WORDS = [
    "finely chopped", "roughly chopped", "thinly sliced", "coarsely chopped",
    "chopped", "sliced", "diced", "crushed", "crumbled", "beaten", "grated",
    "peeled", "melted", "softened", "drained", "rinsed", "trimmed", "halved",
    "quartered", "zested", "juiced", "cored", "deseeded", "seeded", "shredded",
    "toasted", "cooked", "uncooked", "raw", "fresh", "frozen", "dried",
    "to serve", "to taste", "optional", "for greasing", "for frying",
]

# Unlike TRAILING_PREP_WORDS above ("onion, finely chopped"), these show up *before* the
# actual foodstuff instead ("shredded chicken breast") - common in non-BBC-Good-Food
# sources' ingredient phrasing. Deliberately limited to pure cut/texture prep words that
# never change the ingredient's nutritional identity - "chopped chicken" and "chicken"
# are the same foodstuff for matching purposes, but "dried apricots" vs "apricots" (or
# "ground cumin" vs whole cumin seeds, or "smoked paprika" vs paprika) are genuinely
# different products with different USDA entries, so words like "dried"/"fresh"/
# "frozen"/"ground"/"smoked"/"cooked"/"canned" are deliberately NOT included here even
# though they can also appear leading - stripping them would risk matching the wrong food.
LEADING_PREP_WORDS = [
    "finely chopped", "roughly chopped", "thinly sliced", "coarsely chopped",
    "chopped", "sliced", "diced", "cubed", "crushed", "crumbled", "grated",
    "shredded", "peeled", "cored", "seeded", "deseeded", "zested",
]

_QUANTITY_RE = re.compile(
    r"^\s*(?P<qty>\d+(?:\.\d+)?(?:\s*[-–/]\s*\d+(?:\.\d+)?)?|½|¼|¾|⅓|⅔)\s*"
)

_UNICODE_FRACTIONS = {"½": 0.5, "¼": 0.25, "¾": 0.75, "⅓": 1 / 3, "⅔": 2 / 3}


@dataclass
class ParsedIngredient:
    raw: str
    quantity: float | None
    unit: str | None
    name: str


def _parse_quantity(qty_str: str) -> float | None:
    qty_str = qty_str.strip()
    if qty_str in _UNICODE_FRACTIONS:
        return _UNICODE_FRACTIONS[qty_str]
    if "/" in qty_str:
        num, _, den = qty_str.partition("/")
        try:
            return float(num) / float(den)
        except (ValueError, ZeroDivisionError):
            return None
    if "-" in qty_str or "–" in qty_str:
        parts = re.split(r"[-–]", qty_str)
        try:
            values = [float(p.strip()) for p in parts if p.strip()]
            return sum(values) / len(values) if values else None
        except ValueError:
            return None
    try:
        return float(qty_str)
    except ValueError:
        return None


def _strip_parenthetical(text: str) -> str:
    text = re.sub(r"\([^)]*\)", "", text).strip()
    # A lone, unmatched "(" or ")" left behind (e.g. a source's ingredient list cut off
    # mid-note, or a nested-parenthetical edge case the regex above can't balance) is
    # never meaningful on its own - drop it rather than let it survive into the name.
    return text.replace("(", "").replace(")", "").strip()


def _strip_trailing_prep_words(text: str) -> str:
    changed = True
    while changed:
        changed = False
        stripped = text.strip()
        for phrase in TRAILING_PREP_WORDS:
            pattern = re.compile(rf"\b{re.escape(phrase)}\b\s*$", re.IGNORECASE)
            new_text = pattern.sub("", stripped).strip()
            if new_text != stripped:
                text = new_text
                changed = True
                break
    return text.strip()


def _strip_leading_prep_words(text: str) -> str:
    changed = True
    while changed:
        changed = False
        stripped = text.strip()
        for phrase in LEADING_PREP_WORDS:
            pattern = re.compile(rf"^{re.escape(phrase)}\b\s*", re.IGNORECASE)
            new_text = pattern.sub("", stripped).strip()
            if new_text != stripped:
                text = new_text
                changed = True
                break
    return text.strip()


def _strip_stray_punctuation(text: str) -> str:
    # Leftover from a source's mid-sentence ingredient line (a dangling comma, a quote
    # mark from a quoted brand name, a trailing period) - meaningless once separated
    # from the rest of the sentence, and left untouched by the whitespace-only collapse
    # that used to be the last step here.
    return text.strip(" ,.;:\"'").strip()


def parse_ingredient(raw: str) -> ParsedIngredient:
    text = _strip_parenthetical(raw.strip())

    quantity = None
    match = _QUANTITY_RE.match(text)
    if match:
        quantity = _parse_quantity(match.group("qty"))
        text = text[match.end():].strip()

    unit = None
    tokens = text.split(" ", 1)
    if tokens and tokens[0].lower() in SIZE_WORDS:
        text = tokens[1] if len(tokens) > 1 else ""
        tokens = text.split(" ", 1)
    if tokens and tokens[0].lower().rstrip(".") in UNITS:
        unit = tokens[0].lower().rstrip(".")
        text = tokens[1] if len(tokens) > 1 else ""
        # "1 piece of potato" - the connective "of" only ever shows up directly after a
        # unit word like this, never as part of the foodstuff's own name.
        text = re.sub(r"^of\b\s*", "", text, flags=re.IGNORECASE)

    name = _strip_trailing_prep_words(text)
    name = _strip_leading_prep_words(name)
    name = re.sub(r"\s+", " ", name).strip().lower()
    name = _strip_stray_punctuation(name)

    fallback = _strip_stray_punctuation(re.sub(r"\s+", " ", text.strip().lower()))
    return ParsedIngredient(raw=raw, quantity=quantity, unit=unit, name=name or fallback)
