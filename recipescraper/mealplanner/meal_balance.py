"""Heuristic detection of whether a recipe has a reasonable mix of protein, carbs, and
vegetables/salad, based on keyword matches against its ingredient names.

There's no structured "food group" data anywhere in the scraped sources, so this is a
best-effort keyword classifier (same style/limitations as mealplanner.substitutes) -
good enough to nudge meal selection toward more balanced plates, not a precise
nutritional analysis. A recipe missing one category isn't excluded by anything here,
just scored slightly lower relative to one that covers all three - see
_WeekBuilder._score() in planner.py.

Matching is whole-word/whole-phrase (regex word boundaries on both sides), not plain
substring or prefix matching - either of those would wrongly count "chickpeas" as
containing the vegetable "peas", "eggplant" as containing the protein "egg", and
"hamburger" as containing "ham". Since \\b doesn't do stemming, plurals that would
otherwise be missed are listed out explicitly rather than relying on a prefix match.
"""

import re

PROTEIN_KEYWORDS = (
    "chicken", "beef", "pork", "lamb", "turkey", "duck", "bacon", "gammon", "ham",
    "sausage", "sausages", "chorizo", "salmon", "tuna", "cod", "haddock", "mackerel",
    "anchovy", "anchovies", "sardine", "sardines", "prawn", "prawns", "shrimp",
    "shrimps", "fish", "tofu", "tempeh", "seitan", "quorn", "egg", "eggs", "lentil",
    "lentils", "chickpea", "chickpeas", "bean", "beans", "mince", "steak", "steaks",
    "paneer",
)

CARB_KEYWORDS = (
    "rice", "pasta", "noodle", "noodles", "potato", "potatoes", "bread", "tortilla",
    "tortillas", "naan", "pitta", "pittas", "pita", "couscous", "quinoa", "oat", "oats",
    "spaghetti", "penne", "macaroni", "gnocchi", "polenta", "bulgur", "orzo", "bun",
    "buns", "bagel", "bagels", "wrap", "wraps", "chapati", "chapatis", "roti", "rotis",
)

# Deliberately no bare "pepper" - it's ambiguous between the vegetable ("bell pepper",
# "red pepper") and the spice ("black pepper", "ground pepper"), so only the
# unambiguous compound vegetable forms are listed.
VEG_KEYWORDS = (
    "broccoli", "spinach", "carrot", "carrots", "bell pepper", "bell peppers",
    "red pepper", "red peppers", "green pepper", "green peppers", "yellow pepper",
    "yellow peppers", "orange pepper", "orange peppers", "tomato", "tomatoes", "onion",
    "onions", "courgette", "courgettes", "zucchini", "kale", "cabbage", "pea", "peas",
    "mushroom", "mushrooms", "cauliflower", "aubergine", "aubergines", "eggplant",
    "eggplants", "lettuce", "salad", "cucumber", "celery", "leek", "leeks", "sprout",
    "sprouts", "asparagus", "squash", "pumpkin", "beetroot", "radish", "radishes",
    "sweetcorn", "green bean", "green beans", "chard", "rocket", "watercress",
    "avocado", "avocados", "vegetable", "vegetables",
)


def _any_keyword_matches(haystack: str, keywords: tuple[str, ...]) -> bool:
    return any(re.search(rf"\b{re.escape(kw)}\b", haystack) for kw in keywords)


def classify_balance(ingredient_names: list[str]) -> set[str]:
    """Returns the subset of {"protein", "carbs", "veg"} present among the given
    ingredient names (case-insensitive, whole-word matching)."""
    haystack = " ".join(ingredient_names).lower()
    present = set()
    if _any_keyword_matches(haystack, PROTEIN_KEYWORDS):
        present.add("protein")
    if _any_keyword_matches(haystack, CARB_KEYWORDS):
        present.add("carbs")
    if _any_keyword_matches(haystack, VEG_KEYWORDS):
        present.add("veg")
    return present
