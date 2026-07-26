"""A small hand-curated map of substitutes for less common ingredients that scraped
recipes call for but a typical home cook (and this project's supermarket product
matching) may not have easy access to. Deliberately not exhaustive or algorithmically
derived - just enough to turn "couldn't find a product match for X" into an actionable
suggestion instead of a dead end.

Below the curated list, find_substitute() also tries a generalised fallback: many
unmatched ingredients aren't a genuinely different food at all, just a qualified
version of one ("fennel bulb", "wholewheat couscous") - if stripping known qualifier
words leaves a plainer ingredient name that already has a product match *at this same
supermarket*, that's suggested instead of leaving the curated list to enumerate every
such pair by hand.
"""

from sqlalchemy.orm import Session

from mealplanner.models import Ingredient, IngredientProductMatch, Product

# Keys are substring keywords matched case-insensitively against an ingredient's name
# (same matching style as mealplanner.planner._matches_cuisine). Order matters where a
# more specific term would also be matched by a broader one later in the list.
SUBSTITUTES: list[tuple[str, str]] = [
    ("kaffir lime leaves", "lime zest (use double the amount)"),
    ("kaffir lime", "regular lime zest and juice"),
    ("lemongrass", "lemon zest (use about half the amount)"),
    ("galangal", "fresh ginger (slightly different flavour, but the standard swap)"),
    ("curry leaves", "bay leaves (different flavour, but a common swap for aroma)"),
    ("tamarind paste", "lime juice with a pinch of brown sugar"),
    ("tamarind", "lime juice with a pinch of brown sugar"),
    ("fish sauce", "soy sauce with a squeeze of lime juice"),
    ("shrimp paste", "extra fish sauce, or soy sauce with a mashed anchovy"),
    ("gochujang", "sriracha mixed with a little brown sugar and miso"),
    ("gochugaru", "regular chilli flakes (use a bit less, it's milder)"),
    ("doubanjiang", "chilli bean paste, or sriracha mixed with a little miso"),
    ("miso paste", "soy sauce with a little tahini"),
    ("miso", "soy sauce with a little tahini"),
    ("mirin", "rice vinegar with a pinch of sugar"),
    ("sake", "dry sherry or rice vinegar"),
    ("dashi", "light vegetable or chicken stock"),
    ("rice wine vinegar", "apple cider vinegar"),
    ("rice vinegar", "apple cider vinegar"),
    ("worcestershire sauce", "soy sauce with a dash of vinegar"),
    ("panko", "regular dried breadcrumbs"),
    ("buttermilk", "milk with a squeeze of lemon juice or vinegar, left 5 minutes"),
    ("creme fraiche", "sour cream, or Greek yoghurt"),
    ("crème fraîche", "sour cream, or Greek yoghurt"),
    ("shallot", "a small onion (milder, so use a bit less)"),
    # Kept as a curated entry rather than left to the generic qualifier-stripping
    # fallback below: bare "fennel" itself has no product match at every supermarket
    # either (verified live - Aldi stocks no fennel in any form), so the fallback
    # would find nothing to suggest here even though a real substitute exists.
    ("fennel bulb", "celery (similar crunch, milder flavour) - add a pinch of fennel seeds for the aniseed note"),
    ("star anise", "a pinch of Chinese five-spice"),
    ("five spice", "a pinch each of cinnamon, cloves and fennel seed"),
    ("saffron", "a pinch of turmeric (for colour - the flavour will differ)"),
    ("harissa", "chilli paste mixed with a little cumin and paprika"),
    ("sumac", "lemon zest"),
    ("pomegranate molasses", "balsamic vinegar reduced with a little lemon juice"),
    ("black garlic", "roasted regular garlic"),
    ("yuzu", "an equal mix of lemon and lime juice"),
    ("tahini", "smooth peanut butter (different flavour, similar texture)"),
    ("nori", "any dried seaweed, or omit"),
    # South Asian and Filipino ingredients verified live against the product catalog
    # (mealplanner.etl._WORD_SYNONYMS handles the ones with real stock under a
    # different name - hing, masoor dal - this covers the ones with none at all).
    ("toor dal", "red lentils (similar cooking time and colour once cooked)"),
    ("amchoor", "a squeeze of lime or lemon juice (for the same tang)"),
    ("mango powder", "a squeeze of lime or lemon juice (for the same tang)"),
    ("kokum", "a squeeze of lime juice, or a splash of tamarind paste (same sour note)"),
    ("panch phoron", "equal parts cumin, fennel, fenugreek, mustard and nigella seeds"),
    ("kasuri methi", "a pinch of dried thyme (different flavour, but the common stand-in)"),
    ("calamansi", "an equal mix of lime and lemon juice"),
    ("patis", "regular fish sauce (same style of product, different regional name)"),
    ("bagoong", "shrimp paste, or anchovy paste"),
    ("malunggay", "spinach (closest fresh-veg swap; different flavour)"),
    # Found in a second stratified non-match sample - verified zero real stock for
    # either before adding.
    ("douchi", "dark soy sauce with a pinch of five-spice (different texture, similar savoury note)"),
    ("gukganjang", "regular light soy sauce (a saltier Korean soup-specific version, not stocked here)"),
]


# Words that describe a variety/form/prep-state rather than changing what the food
# fundamentally is - the same spirit as mealplanner.etl._OPTIONAL_DESCRIPTOR_WORDS and
# mealplanner.ingredient_parser.SIZE_WORDS (stale data notwithstanding, a *newly*
# unmatched ingredient can still carry one of these), plus a few substitution-specific
# ones for staple carbs (wholewheat/wholemeal/brown/white) where the plainer grain is
# almost always an adequate swap.
_GENERIC_QUALIFIER_WORDS = {
    "bulb", "skin", "bone", "stalk", "sprig", "skinless", "boneless",
    "large", "medium", "small", "big",
    "wholewheat", "wholemeal", "whole", "brown", "white",
    "fresh", "frozen", "dried", "ground", "organic",
}


def _strip_qualifier_words(name: str) -> str | None:
    words = name.split()
    stripped = [w for w in words if w not in _GENERIC_QUALIFIER_WORDS]
    if not stripped or len(stripped) == len(words):
        return None  # nothing to strip - the generic fallback has nothing to offer
    return " ".join(stripped)


def find_substitute(
    ingredient_name: str, session: Session | None = None, supermarket_id: int | None = None,
) -> str | None:
    """Returns a suggested substitute for a rarer ingredient, or None if this project
    doesn't have a suggestion for it - callers should treat None as "nothing to
    suggest", not as an error.

    Checks the hand-curated SUBSTITUTES list first (a genuinely different food may
    need specific knowledge, not just word-stripping - see "fennel bulb" above). If
    that has nothing and a session is given, falls back to the generalised qualifier-
    stripping check: strips known variety/form/prep-state words and looks for a
    plainer ingredient by that name that already has a confident product match -
    scoped to supermarket_id specifically (given here, not re-derived) since a plainer
    ingredient having matches *somewhere* is no help if this particular store doesn't
    stock it in any form ("fennel" bare has matches system-wide but zero at Aldi -
    every fennel form, not just the "bulb" qualifier, is missing there)."""
    lowered = ingredient_name.lower()
    for keyword, suggestion in SUBSTITUTES:
        if keyword in lowered:
            return suggestion

    if session is None:
        return None
    stripped_name = _strip_qualifier_words(lowered.strip())
    if not stripped_name:
        return None

    candidate = session.query(Ingredient).filter(Ingredient.name == stripped_name).first()
    if candidate is None:
        return None
    matches = session.query(IngredientProductMatch).filter_by(ingredient_id=candidate.id)
    if supermarket_id is not None:
        matches = matches.join(Product).filter(Product.supermarket_id == supermarket_id)
    if matches.first() is None:
        return None
    return f"plain {stripped_name} (the more specific version isn't stocked here)"
