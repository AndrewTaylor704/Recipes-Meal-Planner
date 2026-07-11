import json

import pytest

from mealplanner import rescrape_control


@pytest.fixture(autouse=True)
def isolated_lock_path(tmp_path, monkeypatch):
    monkeypatch.setattr(rescrape_control, "LOCK_PATH", tmp_path / "refresh_logs" / ".rescrape.lock")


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

        assert status == {"pid": 12345, "started_at": 1.0, "log_path": "x.log"}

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
