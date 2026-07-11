"""Lets the Streamlit UI kick off (and check on) a full web rescrape without blocking
the app - launches run_full_refresh.py as a detached background process and tracks it
via a small lock file (PID + start time + log path). Streamlit reruns the whole script
on every interaction, so a plain Python variable holding a Popen handle wouldn't survive
between reruns - the lock file is what makes "is a rescrape still running?" answerable
from a fresh script execution.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time

from mealplanner.etl import BASE_DIR

LOCK_PATH = BASE_DIR / "refresh_logs" / ".rescrape.lock"
PYTHON = str(BASE_DIR / ".venv" / "Scripts" / "python.exe")
REFRESH_SCRIPT = str(BASE_DIR / "run_full_refresh.py")


def _pid_is_running(pid: int) -> bool:
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True, timeout=5
        )
        return str(pid) in result.stdout
    except (OSError, subprocess.SubprocessError):
        return False


def rescrape_status() -> dict | None:
    """Returns {"pid", "started_at", "log_path"} if a rescrape is currently running,
    else None - also cleans up a stale lock file left behind by a rescrape that finished
    (or was killed) without anything removing it."""
    if not LOCK_PATH.exists():
        return None
    try:
        info = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        LOCK_PATH.unlink(missing_ok=True)
        return None
    if not _pid_is_running(info.get("pid", -1)):
        LOCK_PATH.unlink(missing_ok=True)
        return None
    return info


def start_rescrape() -> dict:
    """Launches run_full_refresh.py as a detached background process. Raises
    RuntimeError if one is already running (checked via rescrape_status(), not just the
    lock file's existence, so a stale lock never blocks a real restart)."""
    if rescrape_status() is not None:
        raise RuntimeError("A rescrape is already running.")

    LOCK_PATH.parent.mkdir(exist_ok=True)
    log_path = BASE_DIR / "refresh_logs" / f"ui_triggered_{int(time.time())}.log"
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    with open(log_path, "w", encoding="utf-8") as f:
        process = subprocess.Popen(
            [PYTHON, REFRESH_SCRIPT], cwd=BASE_DIR, stdout=f, stderr=subprocess.STDOUT,
            creationflags=creationflags,
        )
    info = {"pid": process.pid, "started_at": time.time(), "log_path": str(log_path)}
    LOCK_PATH.write_text(json.dumps(info), encoding="utf-8")
    return info
