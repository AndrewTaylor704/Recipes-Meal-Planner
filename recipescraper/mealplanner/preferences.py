"""Persists the meal planner UI's sidebar selections between sessions - a plain JSON
file next to the SQLite DB, not a DB table, since this is purely local UI state (not
data anyone would ever want to query/join) for a single-user app.

A corrupt or missing file is never fatal - callers get an empty dict back and the UI
just falls back to its normal hardcoded defaults, same as if this feature didn't exist.
"""

from __future__ import annotations

import json

from mealplanner.etl import BASE_DIR

PREFERENCES_PATH = BASE_DIR / "user_preferences.json"


def load_preferences() -> dict:
    try:
        return json.loads(PREFERENCES_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_preferences(prefs: dict) -> None:
    PREFERENCES_PATH.write_text(json.dumps(prefs, indent=2), encoding="utf-8")
