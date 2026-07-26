"""build_report()/send_report() open their own DB connections (mealplanner.planner.
DB_PATH via generate_plan(), mealplanner.scheduled_report.DB_PATH for the supermarket
slug lookup) - both monkeypatched to the same temp file, same reasoning as
test_planner_integration.py. Reuses that file's _seed() helper rather than duplicating
a working recipe/product/match dataset."""

from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import mealplanner.planner as planner_module
import mealplanner.scheduled_report as scheduled_report
from mealplanner.models import Base
from mealplanner.scheduled_report_config import DEFAULTS
from test_planner_integration import _seed


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "test.db"
    monkeypatch.setattr(planner_module, "DB_PATH", path)
    monkeypatch.setattr(scheduled_report, "DB_PATH", path)
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    return path


@pytest.fixture
def config():
    return {
        **DEFAULTS,
        "family_size": 4, "num_meals": 2, "supermarkets": ["cheapmart"],
        "recipient_email": "you@example.com", "sender_email": "me@example.com",
    }


class TestBuildReport:
    def test_builds_a_plan_and_persists_matching_state(self, db_path, config, monkeypatch):
        _seed(db_path)
        from mealplanner import scheduled_plans as scheduled_plans_module
        monkeypatch.setattr(scheduled_plans_module, "SCHEDULED_PLANS_DIR", db_path.parent / "scheduled_plans")

        plan, state, supermarket_slug = scheduled_report.build_report(config)

        assert supermarket_slug == "cheapmart"
        assert state.supermarket_slug == "cheapmart"
        assert state.family_size == 4
        dinner_recipe_ids = {pm.recipe.id for pm in plan.meals if pm.meal_type == "dinner"}
        assert set(state.recipe_ids) == dinner_recipe_ids

        reloaded = scheduled_plans_module.load_scheduled_plan(state.id)
        assert reloaded is not None
        assert reloaded.recipe_ids == state.recipe_ids


class TestSendReport:
    def test_raises_a_clear_error_without_the_smtp_password_set(self, db_path, config, monkeypatch):
        _seed(db_path)
        from mealplanner import scheduled_plans as scheduled_plans_module
        monkeypatch.setattr(scheduled_plans_module, "SCHEDULED_PLANS_DIR", db_path.parent / "scheduled_plans")
        monkeypatch.delenv(scheduled_report.SMTP_PASSWORD_ENV_VAR, raising=False)

        with pytest.raises(RuntimeError, match="MEALPLANNER_SMTP_PASSWORD"):
            scheduled_report.send_report(config)

    def test_sends_an_email_with_pdf_attached_when_password_is_set(self, db_path, config, monkeypatch):
        _seed(db_path)
        from mealplanner import scheduled_plans as scheduled_plans_module
        monkeypatch.setattr(scheduled_plans_module, "SCHEDULED_PLANS_DIR", db_path.parent / "scheduled_plans")
        monkeypatch.setenv(scheduled_report.SMTP_PASSWORD_ENV_VAR, "app-password")
        # enrich_recipes (mealplanner.pdf_export) does a best-effort live network fetch
        # of each recipe's original page - never exercised in tests, mocked out here too.
        monkeypatch.setattr(scheduled_report, "export_plan_to_pdf", lambda plan, family_size, path: Path(path).write_text("fake pdf"))

        with patch("smtplib.SMTP_SSL") as mock_smtp_cls:
            mock_smtp = mock_smtp_cls.return_value.__enter__.return_value
            plan_id = scheduled_report.send_report(config)

        assert plan_id
        mock_smtp.login.assert_called_once_with("me@example.com", "app-password")
        mock_smtp.send_message.assert_called_once()
        sent_message = mock_smtp.send_message.call_args[0][0]
        assert sent_message["To"] == "you@example.com"
        assert any(part.get_content_type() == "application/pdf" for part in sent_message.walk())
