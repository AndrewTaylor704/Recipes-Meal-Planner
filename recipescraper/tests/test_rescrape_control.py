import json
import os

import pytest

from mealplanner import rescrape_control


@pytest.fixture(autouse=True)
def isolated_lock_path(tmp_path, monkeypatch):
    monkeypatch.setattr(rescrape_control, "LOCK_PATH", tmp_path / "refresh_logs" / ".rescrape.lock")
    # _find_detail_log_path globs BASE_DIR/"refresh_logs" directly (not LOCK_PATH) -
    # isolate it too, or tests would glob this actual project's real refresh_logs/.
    monkeypatch.setattr(rescrape_control, "BASE_DIR", tmp_path)


class TestRescrapeStatus:
    def test_no_lock_file_means_not_running(self):
        assert rescrape_control.rescrape_status() is None

    def test_lock_file_with_live_pid_returns_info(self, monkeypatch):
        rescrape_control.LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        rescrape_control.LOCK_PATH.write_text(
            json.dumps({"pid": 12345, "started_at": 1.0, "log_path": "x.log"}), encoding="utf-8"
        )
        monkeypatch.setattr(rescrape_control, "_pid_is_running", lambda pid: True)

        status = rescrape_control.rescrape_status()

        assert status == {"pid": 12345, "started_at": 1.0, "log_path": "x.log", "detail_log_path": None}

    def test_finds_the_detail_log_written_by_run_full_refresh(self, monkeypatch, tmp_path):
        # run_full_refresh.py writes refresh_logs/refresh_<its own timestamp>.log,
        # a different name/timestamp than this module's own ui_triggered_*.log -
        # matched by mtime rather than a shared filename.
        rescrape_control.LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        started_at = 1000.0
        rescrape_control.LOCK_PATH.write_text(
            json.dumps({"pid": 12345, "started_at": started_at, "log_path": "x.log"}), encoding="utf-8"
        )
        monkeypatch.setattr(rescrape_control, "_pid_is_running", lambda pid: True)

        refresh_logs = tmp_path / "refresh_logs"
        refresh_logs.mkdir(parents=True, exist_ok=True)
        detail_log = refresh_logs / "refresh_20260722_081827.log"
        detail_log.write_text("Crawled 315 pages", encoding="utf-8")
        os.utime(detail_log, (started_at + 2, started_at + 2))

        status = rescrape_control.rescrape_status()

        assert status["detail_log_path"] == str(detail_log)

    def test_detail_log_older_than_the_rescrape_is_ignored(self, monkeypatch, tmp_path):
        # A leftover log from a previous, already-finished rescrape shouldn't be
        # mistaken for this one's progress.
        rescrape_control.LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        started_at = 1000.0
        rescrape_control.LOCK_PATH.write_text(
            json.dumps({"pid": 12345, "started_at": started_at, "log_path": "x.log"}), encoding="utf-8"
        )
        monkeypatch.setattr(rescrape_control, "_pid_is_running", lambda pid: True)

        refresh_logs = tmp_path / "refresh_logs"
        refresh_logs.mkdir(parents=True, exist_ok=True)
        old_log = refresh_logs / "refresh_old.log"
        old_log.write_text("stale run", encoding="utf-8")
        os.utime(old_log, (started_at - 100, started_at - 100))

        status = rescrape_control.rescrape_status()

        assert status["detail_log_path"] is None

    def test_stale_lock_file_with_dead_pid_is_cleaned_up(self, monkeypatch):
        rescrape_control.LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        rescrape_control.LOCK_PATH.write_text(
            json.dumps({"pid": 99999, "started_at": 1.0, "log_path": "x.log"}), encoding="utf-8"
        )
        monkeypatch.setattr(rescrape_control, "_pid_is_running", lambda pid: False)

        status = rescrape_control.rescrape_status()

        assert status is None
        assert not rescrape_control.LOCK_PATH.exists()

    def test_corrupt_lock_file_is_cleaned_up(self):
        rescrape_control.LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        rescrape_control.LOCK_PATH.write_text("not json", encoding="utf-8")

        status = rescrape_control.rescrape_status()

        assert status is None
        assert not rescrape_control.LOCK_PATH.exists()


class TestStartRescrape:
    def test_raises_when_already_running(self, monkeypatch):
        monkeypatch.setattr(rescrape_control, "rescrape_status", lambda: {"pid": 1, "started_at": 1.0, "log_path": "x"})

        with pytest.raises(RuntimeError, match="already running"):
            rescrape_control.start_rescrape()

    def test_launches_process_and_writes_lock_file(self, monkeypatch):
        monkeypatch.setattr(rescrape_control, "rescrape_status", lambda: None)

        class _FakeProcess:
            pid = 4242

        monkeypatch.setattr(rescrape_control.subprocess, "Popen", lambda *a, **k: _FakeProcess())

        info = rescrape_control.start_rescrape()

        assert info["pid"] == 4242
        assert rescrape_control.LOCK_PATH.exists()
        saved = json.loads(rescrape_control.LOCK_PATH.read_text(encoding="utf-8"))
        assert saved["pid"] == 4242
