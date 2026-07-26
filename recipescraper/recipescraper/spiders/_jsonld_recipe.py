"""Shared schema.org Recipe JSON-LD extraction for sites that publish structured recipe
data this way (Jamie Oliver, and the newer Indian/Thai sources) - it's a W3C/Google-
recommended standard used by most independent recipe blogs (it's what makes their recipes
eligible for Google's rich-result cards), so this is reusable well beyond any one site.

The JSON-LD is sometimes a bare Recipe object, sometimes wrapped in a top-level @graph
array alongside Article/WebPage/BreadcrumbList entries (a common Yoast SEO pattern) -
extract_recipe_jsonld() unwraps either shape the same way.
"""

import json
import re

# The project's global USER_AGENT (settings.py) spoofs a real Chrome build - needed by
# the supermarket spiders to get past Akamai/Cloudflare bot detection there. Counter-
# intuitively, several of these independent recipe blogs' WAFs do the opposite: they
# tolerate an honest, transparent "I'm Scrapy" UA just fine but 403 (or drop the
# connection outright) a UA that *claims* to be Chrome without the matching real-browser
# TLS/JS fingerprint - claiming to be something you're not seems to read as more
# suspicious than admitting you're a bot. Confirmed empirically per-site rather than
# assumed; spiders that need this import it into their own custom_settings.
from scrapy.settings.default_settings import USER_AGENT as HONEST_USER_AGENT

# Deliberately no per-spider recipe cap here - capping the crawl itself would keep
# whatever the site's sitemap/discovery order happens to surface first (often
# publish-date or category order), which silently biases the sample. Spiders scrape the
# full catalogue; mealplanner.etl.load_recipes() randomly samples down to a cap only
# once loading into the database, from the complete, unbiased population.

_DURATION_RE = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?")
_HHMMSS_DURATION_RE = re.compile(r"^(\d{1,2}):(\d{2}):(\d{2})$")
_NUMBER_RE = re.compile(r"([\d.]+)")

_DIET_ENUM_TO_FLAG = {
    "vegetariandiet": "vegetarian",
    "vegandiet": "vegan",
    "glutenfreediet": "gluten_free",
    "lowcaloriediet": "low_calorie",
    "lowfatdiet": "low_fat",
}

_NON_MEAL_KEYWORD_TO_COURSE = {
    "juice": "drinks", "mocktail": "cocktails", "cocktail": "cocktails", "milkshake": "drinks",
    "smoothie": "drinks", "beverage": "drinks", "drink": "drinks", "coffee": "drinks",
    "afternoon tea": "afternoon-tea", "high tea": "afternoon-tea",
    "dessert": "dessert", "sweet": "dessert", "halwa": "dessert", "kheer": "dessert",
    "barfi": "dessert", "ladoo": "dessert", "ice cream": "dessert", "pudding": "dessert",
    "cake": "cake", "cookie": "biscuits", "biscuit": "biscuits",
    "pickle": "condiment", "chutney": "condiment", "jam": "condiment",
    "snack": "snack", "breakfast": "breakfast",
}


def extract_recipe_jsonld(response):
    """Returns the first Recipe dict found in any application/ld+json block on the page,
    unwrapping a top-level @graph array if present, or None if none is found."""
    for raw in response.css('script[type="application/ld+json"]::text').getall():
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        items = data.get("@graph", [data]) if isinstance(data, dict) else data
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            item_type = item.get("@type")
            # greatbritishchefs.com publishes a single combined Article+Recipe object
            # ("@type": ["Article", "Recipe"]) rather than a bare "Recipe" string.
            if item_type == "Recipe" or (isinstance(item_type, list) and "Recipe" in item_type):
                return item
    return None


def duration_to_minutes(duration):
    if not duration:
        return None
    match = _DURATION_RE.match(duration)
    if match:
        hours, minutes = match.groups()
        return (int(hours or 0) * 60) + int(minutes or 0)
    # Some sites (e.g. harighotra.co.uk) publish prepTime/cookTime as a bare "HH:MM:SS"
    # clock duration instead of the ISO8601 "PTxHxM" schema.org expects.
    hhmmss = _HHMMSS_DURATION_RE.match(str(duration).strip())
    if hhmmss:
        hours, minutes, _seconds = hhmmss.groups()
        return int(hours) * 60 + int(minutes)
    return None


def nutrition_number(value):
    if not value:
        return None
    match = _NUMBER_RE.search(str(value))
    return float(match.group(1)) if match else None


def sodium_to_salt_g(sodium_content):
    # schema.org NutritionInformation has no direct "saltContent" field, only
    # sodiumContent (in mg) - salt = sodium x 2.5 is the standard UK/EU food-labelling
    # conversion factor (accounts for salt's molecular composition, not a 1:1 mass).
    milligrams = nutrition_number(sodium_content)
    if milligrams is None:
        return None
    return round(milligrams * 2.5 / 1000, 2)


def parse_serves(value):
    """recipeYield is sometimes a bare number, sometimes a string, sometimes a list of
    both forms (e.g. ['4', '4 people']) - this picks the first element and extracts the
    leading integer from it either way."""
    if isinstance(value, list):
        value = value[0] if value else None
    if not value:
        return None
    match = re.search(r"\d+", str(value))
    return int(match.group()) if match else None


def clean_cuisine(value):
    """recipeCuisine is sometimes a single verbose string (e.g. "North Indian Recipes"),
    sometimes a list ordered broad-to-narrow or as regional siblings (e.g. ['Asian',
    'Thai'] or ['North Indian', 'Punjabi']) - picks the first entry and strips a
    trailing "recipe(s)" suffix some sites append. Ambiguous ordering means this is a
    best-effort value, not authoritative - callers for single-cuisine sites (e.g. a
    Thai-only blog) should hardcode the cuisine instead of trusting this."""
    if isinstance(value, list):
        value = value[0] if value else None
    if not value or not isinstance(value, str):
        return None
    cleaned = re.sub(r"\s*recipes?\s*$", "", value.strip(), flags=re.IGNORECASE).strip()
    return cleaned or None


def extract_instruction_steps(instructions):
    """Returns schema.org recipeInstructions as an ordered list of individual step
    strings - handles a plain string (treated as a single step), a flat list of HowToStep
    dicts, and HowToSection dicts with nested steps (all seen in the wild across
    different recipe-plugin implementations). Preserves step boundaries, unlike
    extract_instructions() below, so a caller can render a real numbered list instead of
    one run-on paragraph."""
    if isinstance(instructions, str):
        return [instructions] if instructions else []

    steps = []

    def _walk(node):
        if isinstance(node, str):
            steps.append(node)
        elif isinstance(node, dict):
            # HowToSection nests its real steps under itemListElement, as does a plugin
            # (seen on harighotra.co.uk) that wraps the whole method in a single outer
            # HowToStep with no "text" of its own, just an itemListElement of the real
            # steps - recursing on itemListElement whenever present (regardless of the
            # wrapper's own @type) handles both shapes with one rule.
            items = node.get("itemListElement")
            if items:
                for sub in items:
                    _walk(sub)
            else:
                text = node.get("text")
                if text:
                    steps.append(text)
        elif isinstance(node, list):
            for sub in node:
                _walk(sub)

    _walk(instructions or [])
    return steps


def extract_instructions(instructions):
    """Flattens schema.org recipeInstructions into a single method string - used for the
    CSV/DB-stored `method` field, where a single flat text column is what's available.
    Prefer extract_instruction_steps() for anything that can render a real step list
    (e.g. the PDF export's live-fetched recipe cards)."""
    return " ".join(extract_instruction_steps(instructions))


def guess_courses(*texts) -> str:
    """Best-effort NON_MEAL_COURSES-style tagging (see mealplanner.planner) for sources
    with no structured course field, based on keyword matches in title/category text -
    imperfect (e.g. a "chilli jam chicken" would false-positive on "jam"), but good
    enough to keep obvious drinks, desserts and snacks out of the dinner/lunch candidate
    pool. Defaults to "dinner|main-course" when nothing matches."""
    haystack = " ".join(t for t in texts if t).lower()
    tags = {course for kw, course in _NON_MEAL_KEYWORD_TO_COURSE.items() if kw in haystack}
    return "|".join(sorted(tags)) if tags else "dinner|main-course"


def diet_flags_from_suitable_for_diet(value) -> dict:
    """schema.org's suitableForDiet gives RestrictedDiet enum values (e.g.
    "https://schema.org/VegetarianDiet" or bare "VegetarianDiet") - maps the ones with a
    corresponding column to True; anything not mentioned is left for the caller's
    all-False defaults, same as a source with no diet data at all."""
    if not value:
        return {}
    values = value if isinstance(value, list) else [value]
    found = {str(v).rsplit("/", 1)[-1].lower() for v in values}
    return {
        flag: True
        for enum_name, flag in _DIET_ENUM_TO_FLAG.items()
        if enum_name in found
    }
