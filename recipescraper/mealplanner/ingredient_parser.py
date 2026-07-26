"""Heuristic parser that turns a raw BBC Good Food ingredient line, e.g.

    "2 tbsp rapeseed oil"
    "1 onion finely chopped"
    "140g stilton or other blue cheese crumbled"

into a structured (quantity, unit, name) tuple. This is deliberately a best-effort
heuristic, not a full NLP parser - it's good enough to drive fuzzy matching against
supermarket product names, not to reconstruct exact recipe quantities.
"""

import html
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
    # Found in a live investigation: spelled-out unit words some sources use instead
    # of the abbreviation this project already recognised ("lb"/"lbs", "ml"). Single
    # words only - unit detection below checks just the first whitespace-split token,
    # so a two-word unit like "fluid ounces" can't be handled the same way.
    "pound", "pounds", "milliliter", "milliliters", "millilitre", "millilitres",
    "liter", "liters", "litre", "litres",
    # "kilo tomatoes", "2 kilos chicken" (giverecipe) - a spelled-out "kg" the
    # abbreviation-only set above didn't cover, leaving the bare word "kilo"/"kilos"
    # itself as unrecognised leading noise in the name.
    "kilo", "kilos", "kilogram", "kilograms",
}

SIZE_WORDS = {"large", "medium", "small", "big"}

TRAILING_PREP_WORDS = [
    "finely chopped", "roughly chopped", "thinly sliced", "coarsely chopped",
    "chopped", "sliced", "diced", "crushed", "crumbled", "beaten", "grated",
    "peeled", "melted", "softened", "drained", "rinsed", "trimmed", "halved",
    "quartered", "zested", "juiced", "cored", "deseeded", "seeded", "shredded",
    "toasted", "cooked", "uncooked", "raw", "fresh", "frozen", "dried",
    "to serve", "to taste", "optional", "for greasing", "for frying",
    # Added after a live investigation found these leaking into the name unstripped
    # for non-BBC-Good-Food sources - each phrased as a single trailing word there,
    # the same way "chopped"/"sliced" etc. already were.
    "cubed", "cut", "slit", "boiled", "cleaned", "chunked", "mashed",
    "julienned", "pounded", "washed",
    "for serving", "for garnish", "for garnishing", "to finish",
    # Found in a second round of the same live investigation - "leaves picked and"/
    # "peeled, stoned and"/"smashed and" left a dangling trailing clause because the
    # word right before "and" wasn't itself a recognised prep word yet.
    "picked", "stoned", "smashed", "dry",
    # Found in a third round, mostly on archanaskitchen: "methi seeds soaked in water
    # for 6-7 hours", "kaffir lime leaves ground to paste", "jaggery dissolved in
    # water", "lemon salt mixed in 2 teaspoon water", "bay leaf roughly torn" - none of
    # these prep words existed yet, so _TRAILING_PREP_CLAUSE_RE below never even got a
    # chance to trigger on the "in"/"to" clause that follows them.
    # Compound phrases ("coarsely ground", "roughly torn") listed before their own bare
    # trailing word ("ground", "torn") - _strip_trailing_prep_words tries phrases in
    # list order and stops at the first match, so the bare word would otherwise win
    # first and leave the modifier ("coarsely"/"roughly") stranded on its own.
    "coarsely ground", "roughly torn",
    "soaked", "ground", "dissolved", "mixed", "torn",
    # "drumstick leaves stems removed", "broccoli stalks removed", "dry red chillies
    # seeds removed" - the part-of-the-plant word right before "removed" needs to go
    # with it, so this is one compound phrase rather than a bare trailing "removed"
    # (which would risk stripping a legitimate food word standing right before it in
    # some other, unevidenced case).
    "stems removed", "stalks removed", "seeds removed",
    # "carrots, roughly", "spring onions, green and white parts finely" (found live on
    # greatbritishchefs) - a bare trailing adverb with the verb it modified dropped by
    # the source's own text (an editing artefact, not our own stripping), same
    # unrecoverable-fragment shape as _LEADING_DANGLING_RANGE_RE.
    "roughly", "finely", "coarsely",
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
    "cleaned", "washed",
]

_QUANTITY_RE = re.compile(
    # "\s+to\s+" (a spelled-out range - "3 to 5 shiitake") alongside the existing
    # "-"/"–"/"/" separators - found live: without this, only the leading "3" was
    # recognised as the quantity, leaving "to 5 shiitake" as the dangling remainder
    # of the name, since nothing else in the pipeline expects a bare "to N" fragment.
    #
    # "\d+[-–]\d+/\d+" (a hyphen- or en-dash-joined mixed number - "1-1/2 cup Basmati
    # rice" / "1–1/2 cup honey" meaning one and a half) has to be tried before the
    # general single-separator alternative below, since that one only ever consumes ONE
    # separator ("1-1" from "1-1/2"), leaving a dangling "/2 cup Basmati rice" as the
    # "ingredient name" - found live on archanaskitchen (hyphen) and
    # themediterraneandish (en-dash), both throughout.
    #
    # "\d+/\d+\s*[-–]\s*\d+/\d+" (a range between two bare fractions - "1/4–1/2 cup
    # honey" meaning between a quarter and a half) also has to come first, for the same
    # reason: the general alternative below treats "/" itself as a range separator, so
    # it greedily matches just the first fraction ("1/4") and leaves "–1/2 cup honey"
    # dangling - found live on themediterraneandish.
    r"^\s*(?P<qty>\d+/\d+\s*[-–]\s*\d+/\d+|\d+\s*[-–]\s*\d+/\d+"
    r"|\d+(?:\.\d+)?(?:\s*[-–/]\s*\d+(?:\.\d+)?|\s+to\s+\d+(?:\.\d+)?)?"
    r"|½|¼|¾|⅓|⅔|⅛|⅜|⅝|⅞|⅕|⅖|⅗|⅘|⅙|⅚)\s*"
)

_UNICODE_FRACTIONS = {
    "½": 0.5, "¼": 0.25, "¾": 0.75, "⅓": 1 / 3, "⅔": 2 / 3,
    "⅕": 0.2, "⅖": 0.4, "⅗": 0.6, "⅘": 0.8, "⅙": 1 / 6, "⅚": 5 / 6,
    "⅛": 0.125, "⅜": 0.375, "⅝": 0.625, "⅞": 0.875,
}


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
    mixed_number = re.match(r"^(\d+)\s*[-–]\s*(\d+)/(\d+)$", qty_str)
    if mixed_number:
        whole, numerator, denominator = mixed_number.groups()
        try:
            return float(whole) + float(numerator) / float(denominator)
        except (ValueError, ZeroDivisionError):
            return None
    fraction_range = re.match(r"^(\d+)/(\d+)\s*[-–]\s*(\d+)/(\d+)$", qty_str)
    if fraction_range:
        num1, den1, num2, den2 = fraction_range.groups()
        try:
            return (float(num1) / float(den1) + float(num2) / float(den2)) / 2
        except (ValueError, ZeroDivisionError):
            return None
    if "/" in qty_str:
        num, _, den = qty_str.partition("/")
        try:
            return float(num) / float(den)
        except (ValueError, ZeroDivisionError):
            return None
    if "-" in qty_str or "–" in qty_str or re.search(r"\bto\b", qty_str):
        parts = re.split(r"[-–]|\bto\b", qty_str)
        try:
            values = [float(p.strip()) for p in parts if p.strip()]
            return sum(values) / len(values) if values else None
        except ValueError:
            return None
    try:
        return float(qty_str)
    except ValueError:
        return None


_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html_tags(text: str) -> str:
    # harighotra.co.uk's own recipeIngredient JSON-LD occasionally embeds raw markup
    # from its editor ("<span>20g quinoa </span>") rather than plain text - stripped
    # unconditionally, since no real ingredient name legitimately contains "<...>".
    return _HTML_TAG_RE.sub("", text)


def _strip_parenthetical(text: str) -> str:
    text = re.sub(r"\([^)]*\)", "", text).strip()
    # A lone, unmatched "(" or ")" left behind (e.g. a source's ingredient list cut off
    # mid-note, or a nested-parenthetical edge case the regex above can't balance) is
    # never meaningful on its own - drop it rather than let it survive into the name.
    return text.replace("(", "").replace(")", "").strip()


# A prep word isn't always the very last word - a source often continues with "and
# <more prep>" or "into/to <shape>" ("leek cleaned and", "carrot cut into long
# stripes"). _strip_trailing_prep_words above only strips a bare trailing word, so a
# whole leftover clause like this survives untouched - found live across many non-BBC-
# Good-Food sources. Reuses the same TRAILING_PREP_WORDS list, just also consuming
# everything from "and"/"into"/"to" through the end of the string once one of those
# words is found immediately after a prep word.
_TRAILING_PREP_CLAUSE_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(w) for w in TRAILING_PREP_WORDS) + r")\b"
    # "&" alongside the word "and" - "amla deseeded &", "mango skin peeled &" (a
    # source's own list markup abbreviating "and" as an ampersand). "or" too -
    # "grapes, whole or", "cucumber sliced or" - a dangling incomplete alternative,
    # the same shape as a dangling "and", not a real "X or Y" choice (those never have
    # a recognised prep word immediately before the "or"). "in\b"/"for\b" added for
    # "soaked in water for 6-7 hours", "bhindi cut in 1 inch length", "potato chopped
    # in cubes", "white urad dal soaked for 4-5 hours". "with\b" added for "barley
    # soaked with 2 teaspoon sugar for 2 hours". "on\b" added for "carrot, finely
    # sliced on a mandoline" (greatbritishchefs).
    r"\s+(?:and\b|&|or\b|into\b|to\b|in\b|for\b|with\b|on\b).*$"
    # "cabbage diced small" - a bare size word straight after the prep word, no
    # and/into/to connector at all. "overnight" added for "green moong dal soaked
    # overnight" - same shape, just a time word instead of a size word.
    r"|\b(?:" + "|".join(re.escape(w) for w in TRAILING_PREP_WORDS) + r")\b"
    r"\s+(?:small|medium|large|big|overnight)\s*$",
    re.IGNORECASE,
)

# "coriander leaves finely chopped, as required", "butter as required for greasing the
# breads", "water if required" - a purpose/availability note, never part of the food's
# own name.
_TRAILING_AS_REQUIRED_RE = re.compile(r"\b(?:as|if)\s+(?:required|needed)\b.*$", re.IGNORECASE)

# "oil for making the rotis", "ghee for tempering", "oil for cooking the dosa" - a
# purpose clause ending in a gerund, generalising the existing "for greasing"/
# "for frying" entries in TRAILING_PREP_WORDS (which only cover two specific ones)
# to any "for <word>ing ..." construction.
_TRAILING_FOR_GERUND_RE = re.compile(r"\bfor\s+(?:\S+\s+)*?\S+ing\b.*$", re.IGNORECASE)

# "ghee to cook the parathas", "water ... to knead the dough", "oil to grease the
# mould" - a purpose clause phrased as a plain infinitive ("to <verb> the <noun>")
# rather than a gerund, so _TRAILING_FOR_GERUND_RE above doesn't catch it - none of
# these have any TRAILING_PREP_WORDS word before the "to" either, so
# _TRAILING_PREP_CLAUSE_RE doesn't catch it - the food's own name is always what's
# left before "to", never inside the clause itself.
_TRAILING_TO_INFINITIVE_PURPOSE_RE = re.compile(r"\bto\s+\S+\s+the\b.*$", re.IGNORECASE)

# "for topping: diced avocados, ...", "optional toppings: shredded cheese, ..." - a
# short section-style label ending in a colon, never part of any single ingredient's
# own name (no real food name contains a colon) - capped at a short leading span so a
# genuine ingredient that happens to contain "e.g." or a stray colon deep in a long
# line isn't mistaken for a label.
_LEADING_COLON_LABEL_RE = re.compile(r"^[a-z][a-z ]{0,25}:\s*", re.IGNORECASE)

# "to 5 fresh shiitake", "to medium cleaned calamari", "to medium-sized garlic cloves" -
# the recipe's own source text already dropped its own leading number ("3 to 5 ...")
# before we ever see it, leaving a dangling "to N"/"to <size>" range-fragment with
# nothing before it to combine with - unrecoverable, but stripping it still leaves a
# far cleaner name than keeping it. "-sized" is optional on each size word - found live
# ("medium-sized" alone didn't match since the plain "medium" alternative requires
# whitespace immediately after it, not a hyphen).
# "to ½ cup tamarind chutney", "to 1/3 cup half and half" - a fraction (ASCII or
# Unicode), not just a bare integer, following the dangling "to" - found live on
# vegrecipesofindia/themediterraneandish.
_LEADING_DANGLING_RANGE_RE = re.compile(
    r"^\s*to\s+(?:\d+(?:\.\d+)?(?:/\d+)?|(?:small|medium|large|big)(?:-sized| size)?"
    r"|½|¼|¾|⅓|⅔|⅛|⅜|⅝|⅞|⅕|⅖|⅗|⅘|⅙|⅚)\s+",
    re.IGNORECASE,
)

# "Optional: 75g cheddar cheese" - the existing bare "optional" entry in
# TRAILING_PREP_WORDS only catches it as a trailing word ("cheddar cheese, optional"),
# not this equally common leading-with-colon phrasing.
_LEADING_OPTIONAL_RE = re.compile(r"^\s*optional\s*:\s*", re.IGNORECASE)

# "Quality white chocolate, plus extra 75g for curling" / "1/2 tsp allspice, divided" -
# the recipe's own note about using some now and reserving the rest, never part of the
# foodstuff's own name.
_TRAILING_PLUS_EXTRA_RE = re.compile(r",?\s*(?:plus\s+(?:extra|more)\b.*|divided)\s*$", re.IGNORECASE)

# "2 x 400g tin of tomatoes" - _QUANTITY_RE only ever captures the leading "2", leaving
# a dangling "x 400g tin of tomatoes" (jamieoliver.py's own "count x each-size"
# multi-pack notation). Stripping the "x" connector lets quantity/unit detection run a
# second effective pass and pick up "400g" as if it were the only quantity - good
# enough for matching purposes (this module was never trying to reconstruct "2 cans
# of 400g" as an exact figure, see the module docstring).
_LEADING_MULTIPLIER_RE = re.compile(r"^\s*[x×]\s+(?=\d)", re.IGNORECASE)

# "300 g / ⅔ lb ground beef", "100 g / ½ cup rice" (giverecipe: metric quantity/unit
# first, then a "/ <alternate quantity> <alternate unit>" imperial annotation) - the
# main quantity/unit extraction above only ever consumes the first ("300 g"), leaving
# the whole "/ ⅔ lb" alternate-unit annotation dangling right in front of the food's
# own name.
_LEADING_ALT_UNIT_RE = re.compile(
    r"^/\s*(?:\d+(?:\.\d+)?(?:/\d+)?|½|¼|¾|⅓|⅔|⅛|⅜|⅝|⅞|⅕|⅖|⅗|⅘|⅙|⅚)\s*[a-z]+\s+",
    re.IGNORECASE,
)

# "1 4-inch Ceylon cinnamon stick", "1 8-ounce can chickpeas" - a hyphen-glued size
# descriptor for the item being counted (not a quantity/unit of the food itself, so
# there's nowhere in ParsedIngredient to put it) that UNITS' space-separated unit
# check can never recognise since it's glued directly onto its own number with no
# space. Dropped rather than left as leading noise on the name.
_LEADING_HYPHENATED_SIZE_RE = re.compile(
    r"^\d+(?:\.\d+)?-(?:inch|in|ounce|oz|cm|mm|foot|ft)\b\s*", re.IGNORECASE
)

# "packed cups baby spinach", "scant cups bomba rice", "heaped tablespoons greek
# yoghurt", "good handful chopped coriander" - a vague-quantity adjective in front of
# the real unit/size word, which the tokenizer below only ever checks as the very
# first token, so it never even reaches the real unit word underneath. None of these
# words are ever themselves a food's own name when leading, so unconditionally safe to
# strip regardless of what follows.
_LEADING_VAGUE_QUANTITY_RE = re.compile(
    r"^\s*(?:good|generous|heaped|heaping|scant|packed)\s+", re.IGNORECASE
)

# "and 1/2 cup water", "+ 1 tablespoon water", "+1/3 cups sugar" (archanaskitchen: no
# space at all between the "+" and the digit), "or 2 bunches scallions", "or 1/2
# korean cucumber", "or 3 tbsp galangal" (an alternative-quantity phrasing, not the
# same shape as a real "X or Y" alternative-ingredient choice, which never starts the
# whole line with "or") - a source's own ingredient line occasionally starts mid-
# sentence like this (the true start lost upstream, the same unrecoverable-fragment
# shape as _LEADING_DANGLING_RANGE_RE above) - only stripped when immediately followed
# by a digit, so a legitimate ingredient that genuinely starts with the word "and"/"or"
# (vanishingly rare, but not worth risking) is untouched. "and"/"or" still require a
# following space (no real source glues them directly onto a digit), only "+" allows
# zero-width.
_LEADING_DANGLING_CONNECTOR_RE = re.compile(r"^\s*(?:and\s+|or\s+|\+\s*)(?=\d)", re.IGNORECASE)

# "or unripe papaya", "the blended cashews", "the blended onions", "of cup dry white
# wine" - the same unrecoverable-fragment shape as the digit-only connector above, but
# with the rest of a real recipe sentence (not a number) surviving on the other side -
# a source's line started mid-sentence with a leftover conjunction/article/preposition
# from whatever the true start actually was. Unlike the digit-only version above, these
# are stripped regardless of what follows - being the very first word of an
# ingredient's own name, "the"/"of" never legitimately belong there at all, and a
# genuine ingredient name starting with "or"/"and" is just as vanishingly rare here as
# it was for the digit-following case.
_LEADING_DANGLING_WORD_CONNECTOR_RE = re.compile(r"^\s*(?:and|or|the|of)\s+", re.IGNORECASE)

# "sized potatoes" - the "-sized"/" size" suffix this project already strips as
# optional on _LEADING_DANGLING_RANGE_RE's size words left the bare word "sized" behind
# when the size adjective itself was already gone before we ever saw the text (the same
# upstream-truncation shape as everything else in this section). "inch tamarind" - a
# length-descriptor "N-inch" whose leading number was similarly already gone, leaving
# just the loose unit word (the hyphen-glued form is handled by
# _LEADING_HYPHENATED_SIZE_RE below, this is the same thing without the hyphen or the
# number).
_LEADING_ORPHAN_SIZE_WORD_RE = re.compile(r"^\s*(?:sized|inch|inches)\s+", re.IGNORECASE)

# "-1/2 teaspoons finely grated ginger", "-½ quarts water" - a bare leading "-"
# immediately followed by a fraction with no whole number before it at all (found
# live on koreanbapsang/vickypham) - the same unrecoverable-fragment shape as the
# connectors above, just a dash instead of a word/plus. Only stripped when
# immediately followed by a recognisable fraction token, so a genuine negative-looking
# but unrelated leading "-" is never touched.
_LEADING_DANGLING_HYPHEN_FRACTION_RE = re.compile(
    r"^-\s*(?=\d+/\d+|½|¼|¾|⅓|⅔|⅛|⅜|⅝|⅞|⅕|⅖|⅗|⅘|⅙|⅚)", re.IGNORECASE
)

# "A few sprigs of thyme", "a small handful of parsley", "a bunch of basil" - a
# quantity phrase the number/unit tokenizer below never recognises (it only expects a
# bare unit word directly after a plain number), so it survives whole into the name.
# The leading "a" and any size modifier are both optional - BBC Good Food/Olive
# Magazine's own site markup (see _immediate_media.py) writes these bare just as often
# ("handful coriander", "big handfuls spinach", "large handful kale"), without an
# article at all.
_LEADING_QUANTITY_PHRASE_RE = re.compile(
    r"^\s*(?:a\s+)?(?:few\s+|small\s+|bigger\s+|big\s+|large\s+)?"
    r"(?:sprigs?|handfuls?|bunch(?:es)?|pinch(?:es)?)\s+(?:of\s+)?",
    re.IGNORECASE,
)


def _strip_trailing_prep_words(text: str) -> str:
    changed = True
    while changed:
        changed = False
        # A trailing comma between a prep word and the true end of the string
        # ("avocado, peeled," after "stoned and" was already stripped off) otherwise
        # blocks the \s*$ anchor below from ever matching - stripped up front each
        # pass so a newly-exposed prep word after this iteration's removal isn't
        # blocked by the same problem on the next one.
        stripped = _strip_stray_punctuation(text.strip())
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


def _strip_leading_quantity_noise(text: str) -> str:
    text = _LEADING_COLON_LABEL_RE.sub("", text)
    text = _LEADING_OPTIONAL_RE.sub("", text)
    text = _LEADING_DANGLING_RANGE_RE.sub("", text)
    text = _LEADING_DANGLING_CONNECTOR_RE.sub("", text)
    text = _LEADING_DANGLING_WORD_CONNECTOR_RE.sub("", text)
    text = _LEADING_DANGLING_HYPHEN_FRACTION_RE.sub("", text)
    text = _LEADING_VAGUE_QUANTITY_RE.sub("", text)
    text = _LEADING_QUANTITY_PHRASE_RE.sub("", text)
    text = _LEADING_ORPHAN_SIZE_WORD_RE.sub("", text)
    return text


def _clean_name_tail(text: str) -> str:
    text = _TRAILING_PLUS_EXTRA_RE.sub("", text)
    text = _TRAILING_AS_REQUIRED_RE.sub("", text)
    text = _TRAILING_FOR_GERUND_RE.sub("", text)
    text = _TRAILING_TO_INFINITIVE_PURPOSE_RE.sub("", text)
    text = _TRAILING_PREP_CLAUSE_RE.sub("", text)
    name = _strip_trailing_prep_words(text)
    name = _strip_leading_prep_words(name)
    # "grapes, whole or" - a bare dangling "and"/"or"/"&" at the very end is never
    # meaningful regardless of what word precedes it (unlike _TRAILING_PREP_CLAUSE_RE
    # above, which only fires right after a *recognised* prep word - "whole" isn't
    # one, so that check alone misses this).
    name = re.sub(r"[,\s]+(?:and|or|&)\s*$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\s+", " ", name).strip().lower()
    return _strip_stray_punctuation(name)


def _strip_leading_bare_unit(text: str) -> str:
    # "bag radishes", "pack ready-cooked polenta" - BBC Good Food/Olive Magazine's name
    # field (unlike parse_ingredient's combined line) never gets its own unit-word
    # stripped/extracted anywhere else, since this module normally only recognises a
    # UNITS word directly after a plain number (parse_ingredient's own quantity/unit
    # step, which clean_name's caller has no equivalent of - its quantity is already
    # a separate field). Discarded here, not returned as a unit, since clean_name has
    # nowhere to put one.
    tokens = text.split(" ", 1)
    if tokens and tokens[0].lower().rstrip(".") in UNITS:
        text = tokens[1] if len(tokens) > 1 else ""
        text = re.sub(r"^of\b\s*", "", text, flags=re.IGNORECASE)
    return text


def clean_name(text: str) -> str:
    """Cleans a standalone ingredient-name string whose quantity/unit has already been
    split out separately by the caller's own source data - BBC Good Food/Olive
    Magazine's site markup (_immediate_media.py) provides quantity and name as two
    separate fields itself, but never cleans the name field the way this module
    cleans a combined "2 tbsp X" line, so "large sage"/"handful coriander"/"medium
    onions" survived unstripped for those two sources specifically. Applies the same
    leading size-word/quantity-phrase and trailing prep-word/clause stripping
    parse_ingredient uses, just without needing to also extract a quantity/unit from
    the same string."""
    text = _strip_html_tags(text)
    # Some sources (mygreekdish) double-encode entities ("&amp;#8220;" instead of
    # "&#8220;") - a single unescape only recovers the still-literal "&#8220;", so
    # this runs twice; a no-op on already-clean text since unescaping plain text with
    # no entities in it just returns the same text unchanged.
    text = html.unescape(html.unescape(text.strip()))
    text = _strip_parenthetical(text)
    text = _strip_leading_quantity_noise(text)

    tokens = text.split(" ", 1)
    if tokens and tokens[0].lower() in SIZE_WORDS:
        text = tokens[1] if len(tokens) > 1 else ""

    text = _strip_leading_bare_unit(text)
    name = _clean_name_tail(text)
    fallback = _strip_stray_punctuation(re.sub(r"\s+", " ", text.strip().lower()))
    return name or fallback


def parse_ingredient(raw: str) -> ParsedIngredient:
    # A source occasionally writes an HTML entity straight into the ingredient text
    # instead of the real character ("&#8220;me gala&#8221;" instead of curly quotes) -
    # decoded up front so it doesn't survive as literal "&#8220;" noise in the name.
    text = _strip_html_tags(raw.strip())
    text = html.unescape(html.unescape(text))
    text = _strip_parenthetical(text)
    text = _strip_leading_quantity_noise(text)

    quantity = None
    match = _QUANTITY_RE.match(text)
    if match:
        quantity = _parse_quantity(match.group("qty"))
        text = text[match.end():].strip()

    # "2 x 400g tin of tomatoes" - the "2" above was the only thing _QUANTITY_RE could
    # find, leaving a dangling "x 400g tin..." - strip the "x" connector and re-attempt
    # quantity extraction so "400g" (the size that actually matters for matching) gets
    # picked up as the unit/quantity too, instead of surviving as noise in the name.
    #
    # Only re-attempted when the multiplier regex actually matched something (text
    # genuinely changed) - found live: "1 4-inch Ceylon cinnamon stick" has no "x" at
    # all, so text was unchanged, but this used to unconditionally re-run
    # _QUANTITY_RE anyway, which then matched the bare "4" in "4-inch" as if it were a
    # second/replacement quantity, silently discarding the real "1" and leaving
    # "-inch Ceylon cinnamon stick" as the dangling "ingredient name".
    text_after_multiplier_strip = _LEADING_MULTIPLIER_RE.sub("", text)
    if text_after_multiplier_strip != text:
        text = text_after_multiplier_strip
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

    text = _LEADING_ALT_UNIT_RE.sub("", text)
    text = _LEADING_HYPHENATED_SIZE_RE.sub("", text)

    name = _clean_name_tail(text)
    fallback = _strip_stray_punctuation(re.sub(r"\s+", " ", text.strip().lower()))
    return ParsedIngredient(raw=raw, quantity=quantity, unit=unit, name=name or fallback)
