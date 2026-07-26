"""Shared recipe-JSON extraction for Immediate Media sites (BBC Good Food, Olive
Magazine) - both are published by the same company and use the exact same site
template: same __NEXT_DATA__ / permutiveModel.recipe blob, same ingredients-list__*
and method-steps__* markup. Extracting from that JSON is far more robust than fragile
CSS index-selectors, which is why both spiders parse it the same way.
"""

import json
import re

from mealplanner.ingredient_parser import clean_name


def extract_recipe_json(response):
    raw = response.css('script#__NEXT_DATA__::text').get()
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return data['props']['pageProps']['permutiveModel']['recipe']
    except (json.JSONDecodeError, KeyError, TypeError):
        return None


def seconds_to_minutes(seconds):
    if seconds is None:
        return None
    try:
        return int(seconds) // 60
    except (TypeError, ValueError):
        return None


def parse_nutrition(nutrition_info):
    """nutrition_info looks like ["kcal 340", "fat 21g", "low in sugars 5g", ...] -
    the nutrient name is whatever precedes the trailing number, so we match on
    known nutrient keywords rather than assuming a fixed position."""
    keys = {
        'kcal': 'kcal', 'energy': 'kcal', 'fat': 'fat', 'saturates': 'saturates',
        'carbs': 'carbs', 'sugars': 'sugars', 'fibre': 'fibre', 'fiber': 'fibre',
        'protein': 'protein', 'salt': 'salt',
    }
    result = {}
    for entry in nutrition_info or []:
        match = re.search(r'([\d.]+)\s*g?$', entry.strip())
        if not match:
            continue
        value = float(match.group(1))
        entry_lower = entry.lower()
        for keyword, field in keys.items():
            if keyword in entry_lower:
                result[field] = value
                break
    return result


def extract_ingredients(response):
    ingredients = []
    for item in response.css('.ingredients-list__item'):
        quantity = item.css('.ingredients-list__item-quantity::text').get()
        name = item.css('.ingredients-list__item-ingredient::text').get()
        note = item.css('.ingredients-list__item-note::text').get()
        if not name:
            continue
        ingredients.append({
            'quantity_text': (quantity or '').strip(),
            # Unlike jamieoliver.py/archanaskitchen.py (which parse a single combined
            # line via parse_ingredient), this site's own markup already separates
            # quantity from name - but never cleans the name field itself, so "large
            # sage"/"handful coriander"/"medium onions" survived unstripped. clean_name
            # applies the same leading size-word/quantity-phrase and trailing prep-
            # word/clause stripping parse_ingredient uses, just on a standalone name.
            'name': clean_name(name.strip()),
            'note': (note or '').strip(),
        })
    return ingredients


def extract_method(response):
    steps = []
    for item in response.css('.method-steps__list-item'):
        text = ' '.join(t.strip() for t in item.css('.editor-content ::text').getall() if t.strip())
        if text:
            steps.append(text)
    return ' '.join(steps).replace(',', '')


def diet_flags(recipe_data):
    """Maps a recipe JSON's diet_types/keywords into the flat boolean columns both
    spiders' CSV output shares."""
    diet_types = {d.lower() for d in (recipe_data.get('diet_types', []) or [])}
    keywords = recipe_data.get('keywords', []) or []
    return {
        'vegetarian': 'vegetarian' in diet_types,
        'vegan': 'vegan' in diet_types,
        'healthy': 'healthy' in diet_types,
        'high_protein': 'high-protein' in diet_types,
        'low_calorie': 'low-calorie' in diet_types,
        'low_fat': 'low-fat' in diet_types,
        'freezable': 'freezable' in diet_types or any('freezable' in k for k in keywords),
        'low_sugar': 'low-sugar' in diet_types,
        'gluten_free': 'gluten-free' in diet_types,
        'easily_doubled': any('easily-doubled' in k for k in keywords),
        'easily_halved': any('easily-halved' in k for k in keywords),
        'high_fibre': 'high-fibre' in diet_types,
        'dairy_free': 'dairy-free' in diet_types,
        'egg_free': 'egg-free' in diet_types,
        'keto': 'keto' in diet_types,
        'low_carb': 'low-carb' in diet_types,
        'nut_free': 'nut-free' in diet_types,
    }
