"""Groups a generated shopping list into supermarket aisles so it's actually usable
while walking around a store - "buy all the veg together" - rather than a flat,
price-sorted list with no relation to where anything physically is.

Two signals, checked in priority order:

1. The matched product's own scraped `category` slug - only trusted for a few
   departments that are unambiguous and fairly consistent across supermarkets even
   though the literal slug text differs ("frozen-food", "frozen_food", "frozen" all
   mean the same thing) - frozen and drinks, specifically. This has to come first for
   frozen: an ingredient named "peas" gives no hint that a *specific matched product*
   happens to be the frozen version, but the product's own category says so directly.

2. A keyword match against the ingredient's own name, for everything else - most
   supermarkets lump fresh produce, meat, dairy, and ready-meals into one giant
   "fresh food"/"chilled food" category slug that says nothing about which of those
   it actually is, so the product's category can't help here at all.

Falls back to "Store Cupboard" (a reasonable default for a shop's ambient grocery
aisles) if genuinely nothing matches, rather than a bare "Other" that tells a shopper
nothing about where to even start looking.
"""

import re

# A natural walk-the-store order (produce/bakery near the entrance, frozen and
# drinks last so frozen items spend the least time out of the freezer) - the order
# callers should render aisle groups in, not just an alphabetical list.
AISLE_ORDER = [
    "Fruit & Veg", "Bakery", "Meat & Fish", "Dairy, Eggs & Chilled",
    "Herbs & Spices", "Store Cupboard", "Frozen", "Drinks", "Other",
]

_CATEGORY_FROZEN_RE = re.compile(r"frozen", re.IGNORECASE)
_CATEGORY_DRINKS_RE = re.compile(r"drink|wine|beer|spirit|soft-drink|tea-coffee", re.IGNORECASE)
_CATEGORY_BAKERY_RE = re.compile(r"bakery", re.IGNORECASE)

# Checked in this order - a category assigned earlier in this list wins if an
# ingredient name happens to contain words from more than one (e.g. "tinned tomatoes"
# shouldn't win Fruit & Veg just because it contains "tomato" - Store Cupboard's
# "tinned"/"canned" check comes first and catches it).
# Checked in this order (see the module docstring / _keyword_pattern) - "Store
# Cupboard" deliberately comes before "Dairy, Eggs & Chilled" here: its "tinned"/
# "dried"/"canned" modifier words need to win over a Fruit & Veg produce word in the
# same ingredient name ("tinned tomatoes"), AND its own compound entries like "peanut
# butter" need to win over Dairy's bare "butter" keyword (a peanut butter jar is a
# store-cupboard item, not dairy, even though its name ends in "butter").
_AISLE_KEYWORDS: dict[str, set[str]] = {
    "Store Cupboard": {
        "tinned", "tin of", "canned", "dried", "flour", "rice", "pasta", "noodle",
        "sugar", "oil", "vinegar", "sauce", "stock", "lentil", "chickpea", "spaghetti",
        "cereal", "oat", "honey", "jam", "salt", "ketchup", "mustard", "mayonnaise",
        "stock cube", "gravy", "cornflour", "yeast", "baking powder", "bicarbonate",
        "chocolate", "cocoa", "breadcrumb", "tortilla wrap", "peanut butter",
        "almond butter", "cashew butter", "nut butter",
    },
    "Dairy, Eggs & Chilled": {
        "milk", "cheese", "yoghurt", "yogurt", "butter", "cream", "egg", "margarine",
        "creme fraiche", "mascarpone", "mozzarella", "cheddar", "feta", "paneer",
        "quark", "custard", "buttermilk", "ricotta", "halloumi",
    },
    "Meat & Fish": {
        "chicken", "beef", "pork", "lamb", "turkey", "bacon", "sausage", "mince",
        "steak", "duck", "venison", "salmon", "cod", "tuna", "prawn", "shrimp",
        "fish", "haddock", "mackerel", "seafood", "crab", "mussel", "squid",
        "anchovy", "sardine", "chorizo", "ham", "gammon", "mutton",
    },
    "Bakery": {
        "bread", "roll", "bun", "baguette", "croissant", "pitta", "pita", "naan",
        "tortilla", "wrap", "bagel", "muffin", "brioche", "sourdough", "crumpet",
    },
    "Herbs & Spices": {
        "basil", "coriander", "parsley", "thyme", "rosemary", "oregano", "mint",
        "sage", "dill", "tarragon", "cumin", "paprika", "turmeric", "cinnamon",
        "nutmeg", "cardamom", "cayenne", "spice", "herb", "clove", "bay leaf",
        "saffron", "fenugreek", "asafoetida", "garam masala", "curry powder",
        "chilli flake", "chilli powder", "mustard seed", "coriander seed",
    },
    "Fruit & Veg": {
        "carrot", "onion", "potato", "tomato", "garlic", "lemon", "lime", "apple",
        "banana", "courgette", "cucumber", "pepper", "aubergine", "avocado", "celery",
        "shallot", "lettuce", "spinach", "kale", "broccoli", "cauliflower", "cabbage",
        "mushroom", "leek", "sweetcorn", "squash", "pumpkin", "beetroot", "radish",
        "spring onion", "chilli", "ginger", "sprout", "pea", "bean", "fruit",
        "vegetable", "salad", "grape", "berry", "melon", "orange", "pear", "mango",
        "pineapple", "peach", "plum", "aubergine",
    },
}

def _keyword_pattern(keyword: str) -> str:
    # A bare single word ("egg", "carrot") gets an optional trailing "s" so a plural
    # ingredient name ("eggs", "carrots" - the far more common form recipes actually
    # use) still matches, without needing a separate plural entry for every keyword.
    # Multi-word phrases ("spring onion", "bay leaf") are matched exactly as written
    # instead - pluralising just the last word covers the realistic cases here.
    escaped = re.escape(keyword)
    return escaped + "s?" if " " not in keyword else escaped


_KEYWORD_RES = {
    aisle: re.compile(
        r"\b(?:" + "|".join(_keyword_pattern(k) for k in sorted(keywords, key=len, reverse=True)) + r")\b",
        re.IGNORECASE,
    )
    for aisle, keywords in _AISLE_KEYWORDS.items()
}


def classify_aisle(ingredient_name: str, product_category: str | None) -> str:
    if product_category and _CATEGORY_FROZEN_RE.search(product_category):
        return "Frozen"
    if product_category and _CATEGORY_DRINKS_RE.search(product_category):
        return "Drinks"

    for aisle, pattern in _KEYWORD_RES.items():
        if pattern.search(ingredient_name):
            return aisle

    if product_category and _CATEGORY_BAKERY_RE.search(product_category):
        return "Bakery"

    return "Store Cupboard"
