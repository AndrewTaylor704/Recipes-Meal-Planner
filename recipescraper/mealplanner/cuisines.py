"""Canonical cuisine taxonomy grouped by region.

The scraped `Recipe.cuisine` field is extremely noisy: 100+ distinct raw values across
sources, including casing differences ("british" vs "British"), Indian regional
sub-cuisines that never mention "Indian" at all ("Andhra", "Punjabi", "Gujarati", ...),
compound strings ("Italian/Mediterranean"), a stray BOM artifact from an upstream site,
and non-cuisine junk tags ("Baking", "Dessert", "Instant Pot"). Presenting all of that
directly in the UI is unusable, and picking "Indian" wouldn't even match most Indian
recipes (they're tagged with a regional name instead).

This maps a small set of canonical, user-facing cuisine names to the raw-value keywords
that should count as a match - substring, case-insensitive, same semantics as the
original planner._matches_cuisine - grouped under a region for the UI.
"""

CUISINE_TAXONOMY: dict[str, dict[str, object]] = {
    "Indian": {"region": "South Asian", "keywords": [
        "indian", "andhra", "assamese", "awadhi", "bengali", "bihari", "chettinad",
        "goan", "gujarati", "haryana", "himachal", "hyderabadi", "karnataka",
        "kashmiri", "kerala", "kolhapuri", "konkan", "maharashtrian", "malabar",
        "mangalorean", "mughlai", "north east india", "oriya", "parsi", "punjabi",
        "rajasthani", "sindhi", "tamil nadu", "udupi",
    ]},
    "Pakistani": {"region": "South Asian", "keywords": ["pakistani"]},
    "Sri Lankan": {"region": "South Asian", "keywords": ["sri lankan"]},
    "Chinese": {"region": "East Asian", "keywords": ["chinese", "cantonese", "shandong", "taiwanese", "indo chinese"]},
    "Japanese": {"region": "East Asian", "keywords": ["japanese"]},
    "Korean": {"region": "East Asian", "keywords": ["korean"]},
    "Thai": {"region": "Southeast Asian", "keywords": ["thai"]},
    "Vietnamese": {"region": "Southeast Asian", "keywords": ["vietnamese"]},
    "Malaysian & Singaporean": {"region": "Southeast Asian", "keywords": ["malaysian", "nyonya", "singapore"]},
    "Indonesian": {"region": "Southeast Asian", "keywords": ["indonesian"]},
    "Filipino": {"region": "Southeast Asian", "keywords": ["filipino"]},
    "Middle Eastern": {"region": "Middle Eastern & North African", "keywords": [
        "middle eastern", "middle-eastern", "lebanese", "jordanian", "persian",
    ]},
    "Turkish": {"region": "Middle Eastern & North African", "keywords": ["turkish"]},
    "Moroccan": {"region": "Middle Eastern & North African", "keywords": ["moroccan"]},
    "Tunisian": {"region": "Middle Eastern & North African", "keywords": ["tunisian"]},
    "Egyptian": {"region": "Middle Eastern & North African", "keywords": ["egyptian"]},
    "British": {"region": "European", "keywords": ["british"]},
    "Italian": {"region": "European", "keywords": ["italian"]},
    "French": {"region": "European", "keywords": ["french"]},
    "Spanish": {"region": "European", "keywords": ["spanish"]},
    "Greek": {"region": "European", "keywords": ["greek"]},
    "Mediterranean": {"region": "European", "keywords": ["mediterranean", "meditrranean"]},
    "German": {"region": "European", "keywords": ["german"]},
    "Russian": {"region": "European", "keywords": ["russian"]},
    "Bulgarian": {"region": "European", "keywords": ["bulgarian"]},
    "Croatian": {"region": "European", "keywords": ["croatian"]},
    "Portuguese": {"region": "European", "keywords": ["portuguese"]},
    "Armenian": {"region": "European", "keywords": ["armenian"]},
    "American": {"region": "Americas", "keywords": ["american"]},
    "Mexican": {"region": "Americas", "keywords": ["mexican"]},
    "Caribbean": {"region": "Americas", "keywords": ["caribbean"]},
    "Cajun & Creole": {"region": "Americas", "keywords": ["cajun-creole", "cajun", "creole"]},
    "African": {"region": "African", "keywords": ["african"]},
}


def expand_cuisine_keywords(name: str) -> list[str]:
    """Canonical cuisine name (e.g. "Indian") -> its full list of raw-value keywords.
    Falls back to treating name itself as the sole keyword when it isn't a known
    canonical entry, so an ad-hoc/CLI caller passing an arbitrary string still works
    exactly as it did before this taxonomy existed."""
    entry = CUISINE_TAXONOMY.get(name)
    return entry["keywords"] if entry else [name]


def cuisine_options_by_region(available_raw_values: set[str]) -> dict[str, list[str]]:
    """Canonical cuisine names grouped by region, restricted to ones with at least one
    matching raw value actually present in available_raw_values - so the UI never offers
    a cuisine with zero matching recipes in the current database."""
    lowered = [v.lower() for v in available_raw_values if v]
    grouped: dict[str, list[str]] = {}
    for name, entry in CUISINE_TAXONOMY.items():
        keywords = entry["keywords"]
        if any(kw in v for kw in keywords for v in lowered):
            grouped.setdefault(entry["region"], []).append(name)
    for names in grouped.values():
        names.sort()
    return grouped
