"""Classifies ingredients as "store cupboard" staples - things like oil, salt, and dried
spices that get reused across many recipes, are bought rarely, and a household typically
already has on hand - versus "meal-specific" ingredients bought fresh for one particular
recipe (chicken breast, fresh basil, a tin of chopped tomatoes).

This is a curated keyword list rather than a frequency-based heuristic: an ingredient
being used in many recipes (onion, garlic, chicken) doesn't mean it's a long-lasting
staple you keep on hand - it just means it's a popular ingredient. The two are different
things, and only the list captures the distinction correctly.
"""

import re

_STAPLE_TERMS = [
    # oils and fats
    "olive oil", "vegetable oil", "sunflower oil", "rapeseed oil", "sesame oil",
    "coconut oil", "groundnut oil", "cooking oil", "cooking spray", "butter", "lard",
    "ghee",
    # vinegars
    "vinegar",
    # salt, pepper, sugar, flour and other baking-cupboard basics
    "salt", "black pepper", "white pepper", "peppercorn", "sugar", "flour",
    "cornflour", "cornstarch", "baking powder", "baking soda", "bicarbonate of soda",
    "yeast", "vanilla extract", "vanilla essence", "icing sugar", "cocoa powder",
    # stock and bouillon
    "stock cube", "bouillon", "stock powder",
    # dried herbs and spices (fresh herbs are meal-specific, so this matches only
    # "dried" or bare spice-jar names, not "fresh basil" etc.)
    "dried basil", "dried oregano", "dried thyme", "dried rosemary", "dried sage",
    "dried mint", "dried parsley", "dried chilli", "dried chili", "mixed herbs",
    "mixed spice", "cumin", "coriander seed", "ground coriander", "paprika",
    "cayenne pepper", "chilli powder", "chili powder", "chilli flakes", "chili flakes",
    "turmeric", "cinnamon", "nutmeg", "cloves", "cardamom", "garam masala",
    "curry powder", "bay leaf", "bay leaves", "fennel seed", "mustard seed",
    "star anise", "saffron", "allspice", "five spice", "smoked paprika",
    # long-lasting condiments / sauces kept in the cupboard, not bought per-recipe
    "soy sauce", "worcestershire sauce", "fish sauce", "honey", "golden syrup",
    "maple syrup", "mustard", "ketchup", "mayonnaise", "tomato puree", "tomato paste",
]

_STAPLE_RE = re.compile(
    r"\b(" + "|".join(re.escape(term) for term in sorted(_STAPLE_TERMS, key=len, reverse=True)) + r")\b"
)


def classify_is_store_cupboard(name: str) -> bool:
    return bool(_STAPLE_RE.search(name.lower()))
