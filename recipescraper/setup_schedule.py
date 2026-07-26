"""Creates/updates the Windows Scheduled Task that runs mealplanner.scheduled_report
periodically, using the cadence currently set in scheduled_report_config.json's
"schedule" block - so changing how often you get emailed is "edit the config, re-run
this script" rather than hand-typing schtasks flags. See SCHEDULING.md.

Usage:
    .venv/Scripts/python.exe setup_schedule.py
"""

import subprocess
import sys
from pathlib import Path

from mealplanner.scheduled_report_config import load_scheduled_report_config

BASE_DIR = Path(__file__).resolve().parent
PYTHON = str(BASE_DIR / ".venv" / "Scripts" / "python.exe")
TASK_NAME = "MealPlannerScheduledReport"

_SCHTASKS_FREQUENCY = {"daily": "DAILY", "weekly": "WEEKLY", "monthly": "MONTHLY"}


def main() -> int:
    config = load_scheduled_report_config()
    schedule = config["schedule"]
    frequency = schedule.get("frequency", "weekly").lower()
    if frequency not in _SCHTASKS_FREQUENCY:
        print(f"Unknown schedule frequency {frequency!r} - expected one of {list(_SCHTASKS_FREQUENCY)}")
        return 1

    command = [
        "schtasks", "/create", "/tn", TASK_NAME, "/tr",
        f'"{PYTHON}" -m mealplanner.scheduled_report',
        "/sc", _SCHTASKS_FREQUENCY[frequency],
        "/st", schedule.get("time", "07:00"),
        "/f",  # overwrite an existing task with this name rather than erroring
    ]
    if frequency == "weekly":
        command += ["/d", schedule.get("day_of_week", "SUN")]

    print("Running:", " ".join(command))
    result = subprocess.run(command, cwd=BASE_DIR)
    if result.returncode == 0:
        print(f"\nScheduled task {TASK_NAME!r} created/updated - runs {frequency} at "
              f"{schedule.get('time', '07:00')}" + (f" on {schedule.get('day_of_week', 'SUN')}" if frequency == "weekly" else ""))
        print(f"Check anytime with: schtasks /query /tn \"{TASK_NAME}\" /v /fo LIST")
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
