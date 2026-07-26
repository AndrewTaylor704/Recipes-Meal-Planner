"""Builds a fully-automated weekly meal plan (no human picking from a shortlist - see
mealplanner.planner.generate_plan) and emails it, with per-meal "Reject & get
alternative" links back into the already-running Streamlit app.

Meant to be run periodically via a Windows Scheduled Task (see SCHEDULING.md /
setup_schedule.py), not interactively - run manually with:
    .venv/Scripts/python.exe -m mealplanner.scheduled_report
"""

from __future__ import annotations

import os
import smtplib
import socket
import tempfile
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from mealplanner.etl import DB_PATH
from mealplanner.models import Supermarket
from mealplanner.pdf_export import export_plan_to_pdf
from mealplanner.planner import WeeklyPlan, generate_plan
from mealplanner.scheduled_plans import ScheduledPlanState, save_scheduled_plan
from mealplanner.scheduled_report_config import load_scheduled_report_config

STREAMLIT_PORT = 8501
SMTP_PASSWORD_ENV_VAR = "MEALPLANNER_SMTP_PASSWORD"


def _local_ip() -> str:
    """Best-effort LAN-reachable address for this machine - Streamlit's default
    server binds every interface (no restrictive [server] section in
    .streamlit/config.toml), so the app already listening on STREAMLIT_PORT is
    reachable at this address from any device on the same network, not just this PC."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))  # never actually sent - just prompts the OS to
        return sock.getsockname()[0]   # pick the outbound-facing interface's address
    except OSError:
        return "localhost"
    finally:
        sock.close()


def _supermarket_slug_for_name(name: str) -> str:
    engine = create_engine(f"sqlite:///{DB_PATH}")
    with Session(engine) as session:
        supermarket = session.query(Supermarket).filter_by(name=name).one()
        return supermarket.slug


def _dinner_recipe_ids(plan: WeeklyPlan) -> list[int]:
    return [pm.recipe.id for pm in plan.meals if pm.meal_type == "dinner"]


def _meals_html(plan: WeeklyPlan, base_url: str, plan_id: str) -> str:
    rows = []
    for i, pm in enumerate(plan.meals):
        recipe = pm.recipe
        cuisine_bit = f" &middot; {recipe.cuisine}" if recipe.cuisine else ""
        reject_link = f"{base_url}/?scheduled_plan={plan_id}&reject_meal={i}"
        rows.append(
            f'<tr><td><b>{pm.meal_type.title()}: {recipe.title}</b><br>'
            f'{recipe.calories:.0f} kcal/serving{cuisine_bit}</td>'
            f'<td><a href="{reject_link}">Reject &amp; get alternative</a></td></tr>'
        )
    return "<table cellpadding=\"6\">" + "".join(rows) + "</table>"


def _plain_text_summary(plan: WeeklyPlan, family_size: int) -> str:
    lines = [
        f"Meal plan at {plan.supermarket} - family of {family_size}",
        f"Total cost: £{plan.total_cost:.2f}",
        f"Calories: {plan.total_calories:.0f} / ~{plan.target_calories:.0f} target",
        f"Ingredient coverage: {plan.ingredient_coverage:.0%}",
        "",
        "Meals:",
    ]
    for pm in plan.meals:
        recipe = pm.recipe
        lines.append(f"  - {pm.meal_type.title()}: {recipe.title} ({recipe.calories:.0f} kcal/serving)")
    if plan.unmatched_ingredients:
        lines.append("")
        lines.append("Couldn't find a product match for: " + ", ".join(plan.unmatched_ingredients))
    return "\n".join(lines)


def build_report(config: dict) -> tuple[WeeklyPlan, ScheduledPlanState, str]:
    """Generates the plan and persists its ScheduledPlanState - split out from
    send_report() so tests can exercise plan-building without touching SMTP."""
    plan = generate_plan(
        family_size=config["family_size"],
        num_meals=config["num_meals"],
        calories_per_person_per_meal=config["calories_per_person_per_meal"],
        dietary_filters=config["dietary_filters"],
        supermarkets=config["supermarkets"],
        excluded_ingredients=config["excluded_ingredients"],
        cuisine_requests=config["cuisine_requests"],
    )
    supermarket_slug = _supermarket_slug_for_name(plan.supermarket)
    state = ScheduledPlanState(
        recipe_ids=_dinner_recipe_ids(plan),
        family_size=config["family_size"],
        supermarket_slug=supermarket_slug,
        dietary_filters=config["dietary_filters"],
        excluded_ingredients=config["excluded_ingredients"],
        cuisine_requests=config["cuisine_requests"],
    )
    save_scheduled_plan(state)
    return plan, state, supermarket_slug


def send_report(config: dict | None = None) -> str:
    """Builds a fresh plan and emails it. Returns the ScheduledPlanState id."""
    config = config or load_scheduled_report_config()
    plan, state, _ = build_report(config)

    with tempfile.TemporaryDirectory() as tmp_dir:
        pdf_path = str(Path(tmp_dir) / "meal_plan.pdf")
        export_plan_to_pdf(plan, config["family_size"], pdf_path)

        base_url = f"http://{_local_ip()}:{STREAMLIT_PORT}"
        message = MIMEMultipart("mixed")
        message["Subject"] = f"Your meal plan - {plan.supermarket} (£{plan.total_cost:.2f})"
        message["From"] = config["sender_email"]
        message["To"] = config["recipient_email"]

        body = MIMEMultipart("alternative")
        body.attach(MIMEText(_plain_text_summary(plan, config["family_size"]), "plain"))
        body.attach(MIMEText(
            f"<html><body>{_meals_html(plan, base_url, state.id)}"
            f"<p>{_plain_text_summary(plan, config['family_size']).replace(chr(10), '<br>')}</p>"
            f"</body></html>",
            "html",
        ))
        message.attach(body)

        with open(pdf_path, "rb") as f:
            attachment = MIMEApplication(f.read(), _subtype="pdf")
        attachment.add_header("Content-Disposition", "attachment", filename="meal_plan.pdf")
        message.attach(attachment)

        password = os.environ.get(SMTP_PASSWORD_ENV_VAR)
        if not password:
            raise RuntimeError(
                f"{SMTP_PASSWORD_ENV_VAR} isn't set - see SCHEDULING.md for how to configure it."
            )
        with smtplib.SMTP_SSL(config["smtp_host"], config["smtp_port"]) as smtp:
            smtp.login(config["sender_email"], password)
            smtp.send_message(message)

    return state.id


def main() -> None:
    plan_id = send_report()
    print(f"Sent scheduled report (plan id {plan_id})")


if __name__ == "__main__":
    main()
