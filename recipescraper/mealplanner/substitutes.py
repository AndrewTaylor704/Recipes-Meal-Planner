"""A small hand-curated map of substitutes for less common ingredients that scraped
recipes call for but a typical home cook (and this project's supermarket product
matching) may not have easy access to. Deliberately not exhaustive or algorithmically
derived - just enough to turn "couldn't find a product match for X" into an actionable
suggestion instead of a dead end.
"""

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
]


def find_substitute(ingredient_name: str) -> str | None:
    """Returns a suggested substitute for a rarer ingredient, or None if this project
    doesn't have a suggestion for it - callers should treat None as "nothing to
    suggest", not as an error."""
    lowered = ingredient_name.lower()
    for keyword, suggestion in SUBSTITUTES:
        if keyword in lowered:
            return suggestion
    return None
