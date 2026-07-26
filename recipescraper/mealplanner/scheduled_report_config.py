"""Config for the automated (scheduled_report) meal-plan email - deliberately its own
file rather than reusing mealplanner.preferences' user_preferences.json, since that
file reflects whatever's currently loaded in the interactive Streamlit sidebar (which
the user may tweak freely while exploring the app) and shouldn't silently change what
an unattended scheduled run emails.

The SMTP app password is NOT stored here - it's read from the MEALPLANNER_SMTP_
PASSWORD environment variable (set once via `setx`, see SCHEDULING.md), so a copy of
this config file never carries a live credential.

"schedule" is descriptive only - the actual trigger is a Windows Scheduled Task (see
setup_schedule.py); this field just lets that script read back what's currently
configured without re-parsing `schtasks` output, and lets a human see the intended
cadence at a glance.
"""

from __future__ import annotations

import json

from mealplanner.etl import BASE_DIR

CONFIG_PATH = BASE_DIR / "scheduled_report_config.json"

DEFAULTS = {
    "family_size": 4,
    "num_meals": 7,
    "calories_per_person_per_meal": 650,
    "dietary_filters": {},
    "excluded_ingredients": [],
    "cuisine_requests": {},
    "supermarkets": None,
    "recipient_email": "",
    "sender_email": "",
    "smtp_host": "smtp.gmail.com",
    "smtp_port": 465,
    "schedule": {"frequency": "weekly", "day_of_week": "SUN", "time": "07:00"},
}


def load_scheduled_report_config() -> dict:
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        data = {}
    return {**DEFAULTS, **data}


def save_scheduled_report_config(config: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(config, indent=2), encoding="utf-8")
