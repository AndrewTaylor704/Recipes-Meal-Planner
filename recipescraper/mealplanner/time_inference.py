"""Fills gaps in prep_time_mins/cook_time_mins for recipes whose source doesn't publish
structured timing data (e.g. Jamie Oliver recipes with no prepTime in their JSON-LD) by
scanning the free-text method for duration mentions - "fry for 5 minutes", "chill for at
least 2 hours" - and attributing each to prep or cook based on the verb next to it.

This is inherently approximate: a duration with no recognisable verb nearby is skipped
rather than guessed at, and multi-step recipes get their mentions summed, which can
overcount when steps run in parallel ("while the rice cooks, fry the onions"). It's only
ever used to fill a genuine gap, never to override a real scraped value.
"""

import re

_DURATION_RE = re.compile(
    r"(\d+)(?:\s*-\s*(\d+))?\s*(hours?|hrs?|minutes?|mins?)\b", re.IGNORECASE
)

# Verbs/nouns that mark a duration as active cooking time.
_COOK_KEYWORDS = (
    "bake", "roast", "fry", "saute", "sauté", "simmer", "boil", "grill", "cook",
    "poach", "steam", "sear", "braise", "microwave", "stir-fry", "stir fry", "reduce",
    "blanch", "toast", "griddle", "barbecue", "bbq",
)

# Verbs/nouns that mark a duration as prep/passive waiting time (not active cooking).
_PREP_KEYWORDS = (
    "chill", "rest", "marinate", "marinade", "prove", "rise", "freeze", "cool",
    "soak", "stand", "refrigerate", "leave", "infuse",
)

_WINDOW_CHARS = 40  # how far back to look for a classifying verb before the duration


def _minutes_from_match(match: re.Match) -> int:
    low = int(match.group(1))
    high = int(match.group(2)) if match.group(2) else low
    average = (low + high) / 2
    unit = match.group(3).lower()
    return round(average * 60) if unit.startswith("h") else round(average)


def infer_times_from_method(method: str | None) -> tuple[int | None, int | None]:
    """Returns (prep_minutes, cook_minutes), each None if no classifiable duration
    mention was found in the text for that category."""
    # A missing method column comes back from pandas as NaN (a float), not None or "" -
    # and bool(float('nan')) is True, so `not method` alone doesn't catch it.
    if not isinstance(method, str) or not method:
        return None, None

    cook_total = 0
    prep_total = 0
    found_cook = False
    found_prep = False

    for match in _DURATION_RE.finditer(method):
        minutes = _minutes_from_match(match)
        window = method[max(0, match.start() - _WINDOW_CHARS): match.start()].lower()
        if any(kw in window for kw in _COOK_KEYWORDS):
            cook_total += minutes
            found_cook = True
        elif any(kw in window for kw in _PREP_KEYWORDS):
            prep_total += minutes
            found_prep = True
        # Otherwise the mention has no nearby classifying verb (e.g. "leave to one
        # side") and is skipped - too ambiguous to attribute reliably.

    prep_minutes = prep_total if found_prep else None
    cook_minutes = cook_total if found_cook else None
    return prep_minutes, cook_minutes
