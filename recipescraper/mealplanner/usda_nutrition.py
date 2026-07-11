"""Per-ingredient, quantity-aware nutrition estimator built on USDA FoodData Central's
public-domain SR Legacy dataset - the primary method for filling in a recipe's missing
calories/protein_g/fat_g/carbs_g/salt_g/saturates_g. Unlike calorie_estimator.py (which
only looks at which ingredients a recipe shares with others, ignoring amounts entirely),
this deconstructs a recipe into its ingredient lines, converts each to grams, looks up
each matched ingredient's per-100g nutrient values from USDA, and sums the contributions
before dividing by servings.

Never overwrites a value the source already provided. For recipes that already have a
known value, the USDA estimate is computed anyway (but not persisted) purely to validate
the estimator's accuracy - see estimate_nutrition_from_usda's returned ValidationStats.

Requires the SR Legacy CSVs downloaded to .usda_cache/ (see USDA_CACHE_DIR) - download
from https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_sr_legacy_food_csv_2018-04.zip
(the www.usda.gov mirror of the same file is unreachable from some networks).
"""

from __future__ import annotations

import random
import re
import statistics
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
from sqlalchemy.orm import Session, selectinload

from mealplanner.models import Recipe, RecipeIngredient
from mealplanner.units import MASS_TO_G, VOLUME_TO_ML

USDA_CACHE_DIR = (
    Path(__file__).resolve().parent.parent
    / ".usda_cache" / "sr_legacy" / "FoodData_Central_sr_legacy_food_csv_2018-04"
)

# USDA nutrient_id -> our Recipe field name (confirmed against nutrient.csv).
NUTRIENT_IDS = {
    "calories": 1008,
    "protein_g": 1003,
    "fat_g": 1004,
    "carbs_g": 1005,
    "saturates_g": 1258,
}
# Salt isn't a native USDA nutrient - it's derived from sodium (mg per 100g) via the same
# UK/EU food-labelling factor (salt = sodium x 2.5) already used for sites' own nutrition
# data in _jsonld_recipe.sodium_to_salt_g.
SODIUM_NUTRIENT_ID = 1093

NUTRITION_FIELDS = ("calories", "protein_g", "fat_g", "carbs_g", "salt_g", "saturates_g")

MIN_MATCH_SCORE = 55.0
# Fraction of a recipe's ingredient lines that must convert to a known gram weight *and*
# have that particular nutrient value before we trust the total enough to write it back -
# otherwise the recipe is left for calorie_estimator's similarity-based fallback instead
# of guessing off a partial ingredient list.
MIN_FIELD_COVERAGE = 0.6
# A sanity ceiling on calories/serving - since it's the one hard filter field the planner
# relies on, a wildly-off gram conversion (e.g. a bad portion match) is worse silently
# accepted than simply left for the fallback estimator.
MAX_PLAUSIBLE_CALORIES = 2500

_WORD_RE = re.compile(r"[a-z]{3,}")
# "raw" is deliberately excluded from scoring (nearly every USDA description carries it,
# which would inflate every candidate's overlap score) but still used as a tie-break below.
_STOPWORDS = {"and", "the", "with", "raw", "in", "not", "further", "nfs", "or"}

# UK ingredient phrasing normalized to the US English USDA's SR Legacy descriptions use,
# applied before word-overlap scoring so e.g. "beef mince" can match "beef, ground, ...".
_UK_TO_US_SYNONYMS = {
    "mince": "ground", "minced": "ground", "aubergine": "eggplant", "courgette": "zucchini",
    "coriander": "cilantro", "capsicum": "pepper", "rocket": "arugula",
    "spring onion": "scallion", "spring onions": "scallions",
    "beetroot": "beet", "swede": "rutabaga", "prawn": "shrimp", "prawns": "shrimp",
    "chickpea": "garbanzo", "chickpeas": "garbanzo bean",
    "icing sugar": "powdered sugar", "caster sugar": "sugar",
    "double cream": "heavy cream", "single cream": "light cream",
    "plain flour": "flour", "self-raising flour": "flour", "wholemeal": "whole wheat",
    "streaky bacon": "bacon", "back bacon": "bacon", "cornflour": "cornstarch",
    "spring greens": "collard greens",
    "tomato puree": "tomato paste", "passata": "tomato puree", "runner bean": "green bean",
    "runner beans": "green beans", "broad bean": "fava bean", "broad beans": "fava beans",
    "mangetout": "snow pea", "mange tout": "snow pea", "sultana": "raisin", "sultanas": "raisins",
    "digestive biscuit": "graham cracker", "digestive biscuits": "graham crackers",
    "greaseproof paper": "parchment paper", "kitchen roll": "paper towel",
    "gammon": "ham", "bacon rasher": "bacon slice", "bacon rashers": "bacon slices",
    "clingfilm": "plastic wrap", "cos lettuce": "romaine lettuce",
    "chestnut mushroom": "cremini mushroom", "chestnut mushrooms": "cremini mushrooms",
    "king prawn": "jumbo shrimp", "king prawns": "jumbo shrimp",
    "soured cream": "sour cream", "granulated sugar": "sugar", "demerara sugar": "brown sugar",
    "golden syrup": "cane syrup", "black treacle": "molasses", "treacle": "molasses",
    "cornish pasty": "meat pie", "rapeseed oil": "canola oil", "groundnut oil": "peanut oil",
    "stock cube": "bouillon cube", "stock cubes": "bouillon cubes",
    "creme fraiche": "sour cream", "crème fraîche": "sour cream",
}

# Free-text search phrases to look for in a USDA food_portion "modifier" string for each
# of our ingredient_parser.UNITS values that aren't a mass/volume unit (tbsp/tsp/cup and
# count-like units such as "clove" or "slice" all show up as free text there, not as a
# structured measure_unit - see food_portion.csv's mostly-"undetermined" measure_unit_id).
_UNIT_SEARCH_TERMS: dict[str, list[str]] = {
    "tbsp": ["tbsp", "tablespoon"], "tablespoon": ["tbsp", "tablespoon"], "tablespoons": ["tbsp", "tablespoon"],
    "tsp": ["tsp", "teaspoon"], "teaspoon": ["tsp", "teaspoon"], "teaspoons": ["tsp", "teaspoon"],
    "cup": ["cup"], "cups": ["cup"],
    "clove": ["clove"], "cloves": ["clove"],
    "slice": ["slice"], "slices": ["slice"],
    "stick": ["stick"], "sticks": ["stick"],
    "head": ["head"], "heads": ["head"],
    "bunch": ["bunch"], "bunches": ["bunch"],
    "can": ["can"], "cans": ["can"], "tin": ["can"], "tins": ["can"],
    "jar": ["jar"], "jars": ["jar"],
    "packet": ["packet", "pack"], "packets": ["packet", "pack"],
    "pack": ["pack", "packet"], "packs": ["pack", "packet"],
    "bag": ["bag"], "bags": ["bag"],
    "block": ["block"], "blocks": ["block"],
    "sheet": ["sheet"], "sheets": ["sheet"],
    "sprig": ["sprig"], "sprigs": ["sprig"],
    "pinch": ["pinch"], "pinches": ["pinch"],
    "handful": ["handful"], "handfuls": ["handful"],
    "knob": ["knob"], "knobs": ["knob"],
}
# A bare count ("1 onion", "2 eggs" - no unit word at all) is matched against USDA's
# generic size-adjective portions in this preference order.
_BARE_COUNT_TERMS = ["medium", "large", "small", "each", "unit"]

# A canonical Ingredient.name is sometimes a leftover quantity/prep word rather than an
# actual foodstuff (e.g. "pieces tofu skin pieces)" - a scraping artifact upstream in
# ingredient_parser.py that trailing-word stripping didn't fully clean up). If the last
# word - normally the head noun we require a match on - is one of these, there's no real
# food name to match against, so we refuse to guess rather than risk matching some
# unrelated USDA food that happens to also contain the word "pieces".
_NOISE_HEAD_WORDS = {
    "pieces", "piece", "slices", "chunks", "cubes", "strips", "bits",
    "ounces", "grams", "cups", "chopped", "sliced", "diced", "grated", "crushed",
}

# A small manual fallback for a handful of very common bare-count ingredients, used only
# when no food_portion row's modifier text matches - grams for one average whole item,
# themselves sourced from USDA's own portion data for the corresponding food.
COUNT_FALLBACK_GRAMS: dict[str, float] = {
    "egg": 50, "onion": 110, "garlic clove": 3, "clove garlic": 3, "lemon": 58,
    "lime": 44, "potato": 173, "carrot": 61, "tomato": 123, "banana": 118, "apple": 182,
}

# Approximate density (g/ml), for converting a volume unit (tbsp/tsp/cup/ml/l) to grams
# more accurately than the water-like 1ml=1g default - keyed by substring match against
# the ingredient's own name, checked in order (more specific phrases listed first, so
# e.g. "melted butter" matches before the plainer "butter" entry). Deliberately limited
# to ingredients whose density is far enough from water's to matter for a calorie
# estimate (fats/oils/sugars are much more calorie-dense per ml) - stock, milk, and
# juice are all close enough to 1.0 that a specific entry isn't worth the upkeep.
INGREDIENT_DENSITY_G_PER_ML: dict[str, float] = {
    "melted butter": 0.91, "butter": 0.91, "margarine": 0.94,
    "olive oil": 0.92, "vegetable oil": 0.92, "sunflower oil": 0.92,
    "rapeseed oil": 0.92, "sesame oil": 0.92, "coconut oil": 0.92, "oil": 0.92,
    "honey": 1.42, "golden syrup": 1.40, "maple syrup": 1.33, "syrup": 1.33,
    "treacle": 1.40, "molasses": 1.40,
    "double cream": 1.01, "single cream": 1.01, "whipping cream": 1.01, "cream": 1.01,
    "granulated sugar": 0.85, "caster sugar": 0.85, "icing sugar": 0.56, "sugar": 0.85,
}


def _singularize(word: str) -> str:
    # USDA descriptions are frequently plural ("Onions, raw", "Lentils, raw") while a
    # canonical Ingredient.name may be either - without this, "onion" (ingredient) simply
    # never shares a token with "onions" (description) and every such food goes unmatched.
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("ses", "xes", "ches", "shes")) and len(word) > 4:
        return word[:-2]
    if word.endswith("oes") and len(word) > 4:
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def _word_list(text: str) -> list[str]:
    return [_singularize(w) for w in _WORD_RE.findall(text.lower()) if w not in _STOPWORDS]


def _words(text: str) -> set[str]:
    return set(_word_list(text))


def _americanize(name: str) -> str:
    name = name.lower()
    for uk, us in _UK_TO_US_SYNONYMS.items():
        name = re.sub(rf"\b{re.escape(uk)}\b", us, name)
    return name


@dataclass
class UsdaLookup:
    foods: dict[int, str]
    word_index: dict[str, list[int]]
    food_words: dict[int, set[str]]
    nutrients: dict[int, dict[str, float]]
    portions: dict[int, list[tuple[str, float]]]


# Fraction of known-value recipes held back purely to *report* accuracy - the
# calibration factor itself is fit on the other 80%, so the reported error is never
# measured on the same recipes it was tuned against.
CALIBRATION_HOLDOUT_FRACTION = 0.2
CALIBRATION_SEED = 42


@dataclass
class ValidationStats:
    n: int
    mean_abs_error: float
    mean_pct_error: float
    calibration_factor: float = 1.0


def load_usda_lookup(cache_dir: Path = USDA_CACHE_DIR) -> UsdaLookup:
    food_df = pd.read_csv(cache_dir / "food.csv", usecols=["fdc_id", "description"])
    foods = {int(fdc_id): desc for fdc_id, desc in zip(food_df.fdc_id, food_df.description)}

    nutrient_df = pd.read_csv(cache_dir / "food_nutrient.csv", usecols=["fdc_id", "nutrient_id", "amount"])
    wanted_ids = set(NUTRIENT_IDS.values()) | {SODIUM_NUTRIENT_ID}
    nutrient_df = nutrient_df[nutrient_df.nutrient_id.isin(wanted_ids) & nutrient_df.amount.notna()]
    id_to_field = {v: k for k, v in NUTRIENT_IDS.items()}
    nutrients: dict[int, dict[str, float]] = {}
    for fdc_id, nutrient_id, amount in nutrient_df.itertuples(index=False):
        entry = nutrients.setdefault(int(fdc_id), {})
        if nutrient_id == SODIUM_NUTRIENT_ID:
            entry["salt_g"] = round(float(amount) * 2.5 / 1000, 4)
        else:
            entry[id_to_field[nutrient_id]] = float(amount)

    portion_df = pd.read_csv(cache_dir / "food_portion.csv", usecols=["fdc_id", "seq_num", "modifier", "gram_weight"])
    portion_df = portion_df.dropna(subset=["gram_weight"]).sort_values(["fdc_id", "seq_num"])
    portions: dict[int, list[tuple[str, float]]] = {}
    for fdc_id, modifier, gram_weight in zip(portion_df.fdc_id, portion_df.modifier, portion_df.gram_weight):
        text = str(modifier).lower() if pd.notna(modifier) else ""
        portions.setdefault(int(fdc_id), []).append((text, float(gram_weight)))

    word_index: dict[str, list[int]] = {}
    food_words: dict[int, set[str]] = {}
    for fdc_id, desc in foods.items():
        words = _words(desc)
        food_words[fdc_id] = words
        for word in words:
            word_index.setdefault(word, []).append(fdc_id)

    return UsdaLookup(foods=foods, word_index=word_index, food_words=food_words, nutrients=nutrients, portions=portions)


def match_ingredient(name: str, lookup: UsdaLookup) -> int | None:
    """Matches a canonical ingredient name to a USDA fdc_id by asymmetric word-overlap
    containment (same pattern as etl.build_ingredient_product_matches), preferring a
    "raw" description and a shorter (more generic, less heavily-modified) one on ties -
    unless the ingredient's own name says "cooked" (e.g. "cooked chicken breast", a
    common phrasing for leftovers/pre-cooked ingredients - ingredient_parser.py
    deliberately keeps "cooked" rather than stripping it, since it changes the
    nutritional identity, not just the cut), in which case a cooked/non-raw description
    is preferred instead - a raw-chicken-breast match for an already-cooked ingredient
    would be wrong on both weight (cooking loses water mass) and nutrient density.

    The ingredient name's last word (its head noun - "lentils" in "black or green
    lentils") must appear in the candidate's description. Scoring on the full word set
    alone let unrelated foods that merely share a colour/prep adjective (e.g. "black",
    "green") outscore the threshold with the actual foodstuff never mentioned."""
    word_list = _word_list(_americanize(name))
    if not word_list:
        return None
    ingredient_words = set(word_list)
    head_word = word_list[-1]
    if head_word in _NOISE_HEAD_WORDS:
        return None
    prefers_cooked = "cooked" in ingredient_words

    candidates: set[int] = set()
    for word in ingredient_words:
        candidates.update(lookup.word_index.get(word, []))
    if not candidates:
        return None

    scored = []
    for fdc_id in candidates:
        food_words = lookup.food_words[fdc_id]
        if head_word not in food_words:
            continue
        shared = ingredient_words & food_words
        score = 100 * len(shared) / len(ingredient_words)
        if score < MIN_MATCH_SCORE:
            continue
        desc = lookup.foods[fdc_id].lower()
        is_raw = ", raw" in desc or desc.endswith("raw")
        prefers_this = (not is_raw) if prefers_cooked else is_raw
        tie_break = (0 if prefers_this else 1, len(desc))
        scored.append((score, tie_break, fdc_id))
    if not scored:
        return None
    scored.sort(key=lambda x: (-x[0], x[1]))
    return scored[0][2]


def _density_g_per_ml(ingredient_name: str) -> float:
    name_lower = ingredient_name.lower()
    for phrase, density in INGREDIENT_DENSITY_G_PER_ML.items():
        if phrase in name_lower:
            return density
    return 1.0


def _grams_for_ingredient(
    quantity: float | None, unit: str | None, fdc_id: int, ingredient_name: str, lookup: UsdaLookup
) -> float | None:
    amount = quantity if quantity is not None else 1.0
    if unit:
        unit = unit.lower()
        if unit in MASS_TO_G:
            return amount * MASS_TO_G[unit]
        if unit in VOLUME_TO_ML:
            # Water-like (1ml = 1g) is a poor approximation for genuinely fat/sugar-dense
            # liquids like oil (~0.92g/ml) or honey (~1.42g/ml) - INGREDIENT_DENSITY_G_PER_ML
            # covers the common ones by keyword match, falling back to 1.0 for anything
            # else (stock, milk, juice, water are all close enough that a specific entry
            # isn't worth it).
            return amount * VOLUME_TO_ML[unit] * _density_g_per_ml(ingredient_name)

    search_terms = _UNIT_SEARCH_TERMS.get(unit, _BARE_COUNT_TERMS if not unit else [unit])
    for modifier, gram_weight in lookup.portions.get(fdc_id, []):
        if any(term in modifier for term in search_terms):
            return amount * gram_weight

    if not unit:
        # Only a bare count ("1 onion", no unit word at all) falls back to the manual
        # whole-item table below - it's calibrated for "one average whole item" weights,
        # not other unit types (a "clove" of something isn't a clove-of-onion-sized 110g).
        name_lower = ingredient_name.lower()
        for phrase, grams in COUNT_FALLBACK_GRAMS.items():
            if phrase in name_lower:
                return amount * grams

    return None


NOMINAL_COUNT_GRAMS = 100.0


def _approx_line_grams(quantity: float | None, unit: str | None) -> float:
    """A rough per-line gram estimate that doesn't require a matched USDA food - used
    only to weight MIN_FIELD_COVERAGE by mass rather than by simple ingredient-line
    count, so a recipe isn't considered "covered" just because it matched several minor
    seasoning lines while missing the one dominant-mass ingredient (the meat/rice/pasta
    that actually drives the calorie count). A bare count with no matched food to get a
    real portion weight from falls back to a flat nominal weight - imprecise, but only
    used as a coverage-weighting denominator, never as part of the actual nutrient sum."""
    amount = quantity if quantity is not None else 1.0
    if unit:
        unit = unit.lower()
        if unit in MASS_TO_G:
            return amount * MASS_TO_G[unit]
        if unit in VOLUME_TO_ML:
            return amount * VOLUME_TO_ML[unit]
    return amount * NOMINAL_COUNT_GRAMS


def _raw_estimate_for_recipe(
    recipe: Recipe, lookup: UsdaLookup, matched_fdc
) -> dict[str, float] | None:
    """Returns this recipe's raw (uncalibrated) per-serving estimate for every
    NUTRITION_FIELD that clears MIN_FIELD_COVERAGE, or None if the recipe has no
    ingredients/servings to work from at all."""
    if not recipe.ingredients or not recipe.serves:
        return None

    field_totals = {field: 0.0 for field in NUTRITION_FIELDS}
    matched_grams = {field: 0.0 for field in NUTRITION_FIELDS}
    total_grams = 0.0

    for ri in recipe.ingredients:
        total_grams += _approx_line_grams(ri.quantity, ri.unit)

        fdc_id = matched_fdc(ri.ingredient.name)
        if fdc_id is None:
            continue
        grams = _grams_for_ingredient(ri.quantity, ri.unit, fdc_id, ri.ingredient.name, lookup)
        if grams is None:
            continue
        nutrient_values = lookup.nutrients.get(fdc_id, {})
        for field in NUTRITION_FIELDS:
            per_100g = nutrient_values.get(field)
            if per_100g is None:
                continue
            field_totals[field] += grams / 100 * per_100g
            matched_grams[field] += grams

    if total_grams <= 0:
        return None

    estimates = {}
    for field in NUTRITION_FIELDS:
        if matched_grams[field] / total_grams < MIN_FIELD_COVERAGE:
            continue
        estimates[field] = field_totals[field] / recipe.serves
    return estimates


# Recipes bucketed for calibration purposes - baked goods/desserts concentrate sugar/fat
# during baking (losing water, becoming MORE calorie-dense per gram) while savory mains/
# soups/stews are often water-heavy and dilutive. Blurring both into one global
# calibration factor understates how different their systematic bias actually is.
BAKING_COURSE_KEYWORDS = ("dessert", "cake", "baking", "pudding", "biscuit", "pastry")
# A bucket with fewer than this many known-value recipes doesn't have enough data to fit
# its own reliable factor - it borrows whichever other bucket does instead of getting a
# noisily-fit or uncalibrated (1.0) one.
MIN_BUCKET_SAMPLE = 20


def _calibration_bucket(recipe: Recipe) -> str:
    courses = (recipe.courses or "").lower()
    if any(keyword in courses for keyword in BAKING_COURSE_KEYWORDS):
        return "baking"
    return "savory"


def _calibrate_and_validate(
    raw_entries: dict[str, list[tuple[Recipe, float, float | None, str]]],
) -> tuple[dict[tuple[str, str], float], dict[str, ValidationStats]]:
    """Fits a per-(field, calibration bucket) multiplicative bias-correction factor (the
    median actual/raw-estimate ratio) from recipes where the real value is already known
    - the USDA per-ingredient method has no cooking-yield/water-loss adjustment, so it's
    expected to be systematically biased, and this corrects for that systematic bias
    rather than the per-recipe noise around it. Fit and reported accuracy are kept on
    disjoint subsets (80/20 split) so the reported error is never measured on the same
    recipes the factor was tuned against."""
    rng = random.Random(CALIBRATION_SEED)
    calibration_factors: dict[tuple[str, str], float] = {}
    validation: dict[str, ValidationStats] = {}

    for field, entries in raw_entries.items():
        known_by_bucket: dict[str, list[tuple[float, float]]] = {}
        for _, estimate, actual, bucket in entries:
            if actual is None or estimate <= 0:
                continue
            known_by_bucket.setdefault(bucket, []).append((estimate, actual))

        if not known_by_bucket:
            calibration_factors[(field, "savory")] = 1.0
            calibration_factors[(field, "baking")] = 1.0
            continue

        fitted: dict[str, float] = {}
        all_holdout_abs: list[float] = []
        all_holdout_pct: list[float] = []

        for bucket, known in known_by_bucket.items():
            if len(known) < MIN_BUCKET_SAMPLE:
                continue  # not enough of its own data - resolved via fallback below
            shuffled = known[:]
            rng.shuffle(shuffled)
            split = max(1, int(len(shuffled) * (1 - CALIBRATION_HOLDOUT_FRACTION)))
            fit_set, holdout_set = shuffled[:split], shuffled[split:]

            factor = statistics.median(actual / estimate for estimate, actual in fit_set)
            fitted[bucket] = factor
            for estimate, actual in holdout_set:
                all_holdout_abs.append(abs(actual - estimate * factor))
                if actual:
                    all_holdout_pct.append(abs(actual - estimate * factor) / actual)

        # "savory" is the larger, far more common bucket - preferred as the fallback for
        # a bucket ("baking") that didn't have enough of its own data to fit reliably.
        fallback_factor = fitted.get("savory") or next(iter(fitted.values()), 1.0)
        for bucket in ("savory", "baking"):
            calibration_factors[(field, bucket)] = fitted.get(bucket, fallback_factor)

        if all_holdout_abs:
            validation[field] = ValidationStats(
                n=len(all_holdout_abs),
                mean_abs_error=round(sum(all_holdout_abs) / len(all_holdout_abs), 2),
                mean_pct_error=(
                    round(100 * sum(all_holdout_pct) / len(all_holdout_pct), 1) if all_holdout_pct else 0.0
                ),
                # The "savory" factor is shown as the single headline number (it's the
                # far more common bucket) - calibration_factors holds both, and that's
                # what actually gets applied per-recipe below.
                calibration_factor=round(calibration_factors[(field, "savory")], 3),
            )

    return calibration_factors, validation


def estimate_nutrition_from_usda(
    session: Session, lookup: UsdaLookup | None = None
) -> tuple[dict[str, int], dict[str, ValidationStats]]:
    """Fills missing NUTRITION_FIELDS from USDA per-ingredient data. Never overwrites an
    existing value - for recipes that already have one, the USDA estimate is computed
    anyway (not persisted) purely to calibrate a per-field bias-correction factor and
    validate the estimator's accuracy - see estimate_nutrition_from_usda's returned
    ValidationStats and _calibrate_and_validate above. The correction factor is applied to
    every estimate actually written for a recipe with a missing value."""
    lookup = lookup or load_usda_lookup()
    recipes = (
        session.query(Recipe)
        .options(selectinload(Recipe.ingredients).selectinload(RecipeIngredient.ingredient))
        .all()
    )

    match_cache: dict[str, int | None] = {}

    def matched_fdc(name: str) -> int | None:
        if name not in match_cache:
            match_cache[name] = match_ingredient(name, lookup)
        return match_cache[name]

    # First pass: compute every recipe's raw, uncalibrated estimate without writing
    # anything - the calibration factor (derived below from the known-value recipes
    # found here) has to exist before any missing-value recipe can be filled in.
    raw_entries: dict[str, list[tuple[Recipe, float, float | None, str]]] = {field: [] for field in NUTRITION_FIELDS}
    for recipe in recipes:
        estimates = _raw_estimate_for_recipe(recipe, lookup, matched_fdc)
        if not estimates:
            continue
        bucket = _calibration_bucket(recipe)
        for field, raw_estimate in estimates.items():
            raw_entries[field].append((recipe, raw_estimate, getattr(recipe, field), bucket))

    calibration_factors, validation = _calibrate_and_validate(raw_entries)

    filled = {field: 0 for field in NUTRITION_FIELDS}
    for field, entries in raw_entries.items():
        for recipe, raw_estimate, actual, bucket in entries:
            if actual is not None:
                continue
            factor = calibration_factors[(field, bucket)]
            calibrated = round(raw_estimate * factor, 1)
            if field == "calories" and calibrated > MAX_PLAUSIBLE_CALORIES:
                continue
            setattr(recipe, field, calibrated)
            recipe.nutrition_estimated = True
            filled[field] += 1

    session.commit()
    return filled, validation
