"""Persists the recipe selection behind an automated (scheduled_report) plan so a
"Reject & get alternative" link clicked from an email - potentially hours or days
later, in a completely fresh Streamlit session - has something to look up and act on.

replace_meal()/swap_meal() (mealplanner.planner) only ever operate on an in-memory
WeeklyPlan held in st.session_state - fine for one live browsing session, but there's
nothing for a cold click from an email to reconstruct that object from. A
ScheduledPlanState is the minimal set of inputs needed to rebuild the live WeeklyPlan
via build_plan_from_selection() and then keep editing it via replace_meal(), the same
functions the interactive UI already uses - no new meal-selection logic here, just
enough state to resume where the emailed plan left off.

Plain JSON files under scheduled_plans/, one per plan - same "not a DB table, this is
workflow/UI state rather than queryable data" reasoning as mealplanner.preferences,
just one file per plan (rather than one shared file) since several could be pending
review at once and each needs its own stable id for the email's links to reference."""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from mealplanner.etl import BASE_DIR

SCHEDULED_PLANS_DIR = BASE_DIR / "scheduled_plans"


@dataclass
class ScheduledPlanState:
    recipe_ids: list[int]
    family_size: int
    supermarket_slug: str
    dietary_filters: dict[str, bool] = field(default_factory=dict)
    excluded_ingredients: list[str] = field(default_factory=list)
    cuisine_requests: dict[str, int] = field(default_factory=dict)
    avoid_recent_days: int | None = 21
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    emailed_at: str | None = None


def _path_for(plan_id: str) -> Path:
    return SCHEDULED_PLANS_DIR / f"{plan_id}.json"


def save_scheduled_plan(state: ScheduledPlanState) -> None:
    SCHEDULED_PLANS_DIR.mkdir(exist_ok=True)
    _path_for(state.id).write_text(json.dumps(asdict(state), indent=2), encoding="utf-8")


def load_scheduled_plan(plan_id: str) -> ScheduledPlanState | None:
    try:
        data = json.loads(_path_for(plan_id).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    return ScheduledPlanState(**data)


def delete_scheduled_plan(plan_id: str) -> None:
    _path_for(plan_id).unlink(missing_ok=True)
