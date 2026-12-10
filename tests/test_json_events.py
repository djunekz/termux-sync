import json

import pytest

import termux_sync as ts


def events(capsys):
    out = capsys.readouterr().out
    return [json.loads(line) for line in out.splitlines() if line.strip()]


@pytest.fixture
def json_mode(monkeypatch):
    from rich.console import Console

    monkeypatch.setattr(ts, "JSON_EVENTS", True)
    monkeypatch.setattr(ts, "console", Console(stderr=True))


class FakeStorage:
    def __init__(self, backups):
        self.backups = backups

    def list_backups(self):
        return self.backups


def test_list_emits_one_event_per_backup(json_mode, monkeypatch, capsys, local_cfg):
    hostile = {
        "name": "termux_backup_1",
        "date": "2026-01-01T00:00:00",
        "label": "\x1b]0;pwned\x07safe\nlabel",
        "packages": ["git", "python"],
        "files": {"home": {"size": 10}},
        "version": "1.3.10",
        "compression": "gz",
    }
    monkeypatch.setattr(ts, "get_storage", lambda cfg: FakeStorage([hostile]))

    ts.cmd_list(local_cfg)

    payloads = events(capsys)
    assert [p["event"] for p in payloads] == ["backup", "result"]
    backup = payloads[0]
    assert backup["v"] == 1
    assert backup["name"] == "termux_backup_1"
    assert backup["packages"] == 2
    assert backup["size"] == 10
    assert backup["compression"] == "GZ"
    assert "\x1b" not in backup["label"] and "\n" not in backup["label"]
    assert "pwned" not in backup["label"]
    assert payloads[1] == {"v": 1, "event": "result", "ok": True, "count": 1}


def test_list_output_is_json_only(json_mode, monkeypatch, capsys, local_cfg):
    monkeypatch.setattr(ts, "get_storage", lambda cfg: FakeStorage([]))

    ts.cmd_list(local_cfg)

    captured = capsys.readouterr()
    for line in captured.out.splitlines():
        json.loads(line)
    assert captured.out.count("\n") == 1          # the single result event
    assert "BACKUP LIST" in captured.err          # human output moved to stderr


def test_logs_emits_levels_and_redacts_secrets(json_mode, monkeypatch, capsys, tmp_path):
    log_file = tmp_path / "sync.log"
    log_file.write_text(
        "[2026-01-01 00:00:00] [INFO] token ghp_" + "a" * 36 + " used\n"
        "[2026-01-01 00:00:00] [ERROR] boom \x1b[31mred\x1b[0m\n"
        "[2026-01-01 00:00:00] [TRACE] hidden\n"
    )
    monkeypatch.setattr(ts, "LOG_FILE", log_file)
    monkeypatch.setattr(ts, "DEBUG", True)

    ts.cmd_logs(lines=10)

    payloads = events(capsys)
    logs = [p for p in payloads if p["event"] == "log"]
    assert [p["level"] for p in logs] == ["INFO", "ERROR", "TRACE"]
    assert "ghp_" not in logs[0]["message"]
    assert "[redacted]" in logs[0]["message"]
    assert "\x1b" not in logs[1]["message"]
    assert payloads[-1]["event"] == "result"


def test_backup_emits_start_stages_and_result(json_mode, termux_tree, local_cfg, capsys):
    ts.cmd_backup(local_cfg)

    payloads = events(capsys)
    kinds = [p["event"] for p in payloads]
    assert kinds[0] == "start"
    assert kinds[-1] == "result"

    stages = [p for p in payloads if p["event"] == "stage"]
    assert {p["id"] for p in stages if p["state"] == "complete"} == {
        "packages", "archive", "manifest", "upload",
    }
    assert all(p["total"] == 4 for p in stages)

    result = payloads[-1]
    assert result["ok"] is True
    assert result["name"].startswith("termux_backup_")
    assert result["packages"] == 2
    assert result["archives"] == 2


def test_backup_progress_events_carry_the_active_stage(json_mode, termux_tree, local_cfg, capsys):
    ts.cmd_backup(local_cfg)

    stages = {p["stage"] for p in events(capsys) if p["event"] == "progress"}
    assert stages
    assert "" not in stages


def test_json_events_rejected_for_other_commands(capsys):
    saved_flag, saved_console = ts.JSON_EVENTS, ts.console
    try:
        with pytest.raises(SystemExit) as exit_info:
            ts.main(["delete", "--json-events"])
    finally:
        ts.JSON_EVENTS, ts.console = saved_flag, saved_console

    assert exit_info.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "--json-events" in captured.err


def test_human_output_unchanged_without_the_flag(monkeypatch, capsys, local_cfg):
    monkeypatch.setattr(ts, "get_storage", lambda cfg: FakeStorage([
        {"name": "b1", "date": "2026-01-01T00:00:00", "label": "", "packages": [], "version": "1.3.10"},
    ]))

    ts.cmd_list(local_cfg)

    captured = capsys.readouterr()
    assert "BACKUP LIST" in captured.out
    assert '"event"' not in captured.out
