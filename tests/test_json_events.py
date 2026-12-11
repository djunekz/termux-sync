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


def test_line_breaking_and_bidi_characters_are_neutralised(json_mode, monkeypatch, capsys, local_cfg):
    hostile = {
        "name": "termux_backup_1",
        "date": "2026-01-01T00:00:00",
        "label": "safe\u2028label\u2029x\u202aevil\u2066y",
        "packages": [],
        "files": {},
        "version": "1.3.10",
        "compression": "gz",
    }
    monkeypatch.setattr(ts, "get_storage", lambda cfg: FakeStorage([hostile]))

    ts.cmd_list(local_cfg)

    raw = capsys.readouterr().out
    lines = [line for line in raw.splitlines() if line.strip()]
    assert len(lines) == 2                       # one backup + one result
    assert "\\u2028" in raw and "\\u2029" in raw  # escaped, never raw breaks
    backup = json.loads(lines[0])
    assert "\u202a" not in backup["label"]
    assert "\u2066" not in backup["label"]
    assert "safe" in backup["label"] and "label" in backup["label"]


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


def test_logs_labels_warnings(json_mode, monkeypatch, capsys, tmp_path):
    log_file = tmp_path / "sync.log"
    log_file.write_text("[2026-01-01 00:00:00] [WARN] disk almost full\n")
    monkeypatch.setattr(ts, "LOG_FILE", log_file)

    ts.cmd_logs()

    logs = [p for p in events(capsys) if p["event"] == "log"]
    assert [p["level"] for p in logs] == ["WARN"]


def test_logs_reports_an_empty_file(json_mode, monkeypatch, capsys, tmp_path):
    log_file = tmp_path / "sync.log"
    log_file.write_text("")
    monkeypatch.setattr(ts, "LOG_FILE", log_file)

    ts.cmd_logs()

    assert events(capsys) == [
        {"v": 1, "event": "result", "ok": True, "count": 0},
    ]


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


def test_backup_upload_failure_emits_a_clean_error(json_mode, termux_tree, local_cfg, monkeypatch, capsys):
    class FailingUpload:
        def upload(self, *_args):
            raise ts.UserError(
                "upload refused",
                hint="Try [bold]later[/bold].",
                title="Upload error",
            )

        def delete_old(self, *_args):
            pass

    monkeypatch.setattr(ts, "get_storage", lambda cfg: FailingUpload())

    ts.cmd_backup(local_cfg)

    payloads = events(capsys)
    stages = [p for p in payloads if p["event"] == "stage"]
    assert stages[-1]["state"] == "failed"
    error = [p for p in payloads if p["event"] == "error"][-1]
    assert error["message"] == "upload refused"
    assert error["hint"] == "Try later."
    assert error["exit_code"] == 1


def test_backup_streaming_failure_aborts_the_release(json_mode, termux_tree, local_cfg, monkeypatch, capsys):
    class FailingStream:
        def begin_stream(self, *_args):
            pass

        def stream_sink(self, *_args):
            return None

        def abort_stream(self, *_args):
            pass

        def upload(self, *_args):
            raise ts.UserError("stream died", title="Upload error")

    monkeypatch.setattr(ts, "get_storage", lambda cfg: FailingStream())

    ts.cmd_backup(local_cfg)

    captured = capsys.readouterr()
    payloads = [json.loads(line) for line in captured.out.splitlines() if line.strip()]
    assert "incomplete backup was removed" in captured.err
    assert [p for p in payloads if p["event"] == "error"][-1]["message"] == "stream died"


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


def test_list_without_backups_still_reports_a_result(json_mode, monkeypatch, capsys, local_cfg):
    monkeypatch.setattr(ts, "get_storage", lambda cfg: FakeStorage([]))

    ts.cmd_list(local_cfg)

    assert events(capsys) == [{"v": 1, "event": "result", "ok": True, "count": 0}]


def test_logs_reports_a_missing_file(json_mode, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(ts, "LOG_FILE", tmp_path / "absent.log")

    ts.cmd_logs()

    assert events(capsys) == [
        {"v": 1, "event": "result", "ok": True, "count": 0, "missing": True},
    ]


def test_progress_stand_in_tracks_tasks(json_mode, capsys, monkeypatch):
    monkeypatch.setattr(ts, "_EVENT_STAGE", {"id": "archive"})
    progress = ts.make_progress()

    with progress as active:
        task = active.add_task("[cyan]Home directory", total=4)
        active.advance(task)
        active.update(task, completed=3, description="[green]half")
        active.remove_task(task)

    payloads = events(capsys)
    assert [p["current"] for p in payloads] == [0, 1, 3]
    assert payloads[0]["detail"] == "Home directory"
    assert payloads[2]["detail"] == "half"
    assert all(p["stage"] == "archive" for p in payloads)


def test_emit_survives_a_closed_pipe(json_mode, monkeypatch, capsys):
    class ClosedPipe:
        def write(self, *_args):
            raise BrokenPipeError

        def flush(self):
            raise BrokenPipeError

        def fileno(self):
            raise OSError("closed")

    monkeypatch.setattr(ts.sys, "stdout", ClosedPipe())

    ts.emit("stage", id="archive", label="x", state="active")
    ts.emit("result", ok=True)                   # must stay a silent no-op

    assert ts.JSON_EVENTS is False
    assert capsys.readouterr().out == ""


def test_clean_text_redacts_configured_secrets(monkeypatch):
    monkeypatch.setattr(ts, "_CONFIG_SECRETS", ["s3cr3t-value"])

    assert ts.clean_text("token=s3cr3t-value") == "token=[redacted]"


def test_load_config_registers_configured_secrets(monkeypatch, tmp_path):
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps({
        "github_token": "tok-abc-123456",
        "encrypt_password": "pw-123456789",
    }))
    monkeypatch.setattr(ts, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(ts, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(ts, "_CONFIG_SECRETS", [])

    ts.load_config()

    assert ts.clean_text("tok-abc-123456") == "[redacted]"
    assert ts.clean_text("pw-123456789") == "[redacted]"
    assert ts.clean_note("[bold]tok-abc-123456[/bold]") == "[redacted]"


def test_progress_update_without_detail(json_mode, capsys):
    progress = ts.make_progress()

    with progress as active:
        task = active.add_task("Home directory", total=2)
        active.update(task, completed=1)
        active.update(task, description="[green]half")

    payloads = events(capsys)
    assert payloads[-2]["current"] == 1
    assert payloads[-2]["detail"] is None
    assert payloads[-1]["detail"] == "half"


def test_main_emits_an_error_event(json_mode, monkeypatch, capsys):
    def explode(cfg):
        raise ts.UserError(
            "storage is [cyan]unreachable[/cyan]",
            hint="Check the [bold]path[/bold].",
            title="Storage error",
        )

    saved_flag, saved_console = ts.JSON_EVENTS, ts.console
    monkeypatch.setattr(ts, "load_config", lambda: dict(ts.DEFAULT_CONFIG))
    monkeypatch.setattr(ts, "cmd_list", explode)
    try:
        with pytest.raises(SystemExit) as exit_info:
            ts.main(["list", "--json-events"])
    finally:
        ts.JSON_EVENTS, ts.console = saved_flag, saved_console

    assert exit_info.value.code == 1
    payload = events(capsys)[-1]
    assert payload["event"] == "error"
    assert "storage is unreachable" in payload["message"]
    assert payload["hint"] == "Check the path."
    assert payload["exit_code"] == 1


def test_main_emits_cancelled_on_interrupt(json_mode, monkeypatch, capsys):
    def interrupt(cfg):
        raise KeyboardInterrupt

    saved_flag, saved_console = ts.JSON_EVENTS, ts.console
    monkeypatch.setattr(ts, "load_config", lambda: dict(ts.DEFAULT_CONFIG))
    monkeypatch.setattr(ts, "cmd_list", interrupt)
    try:
        with pytest.raises(SystemExit) as exit_info:
            ts.main(["list", "--json-events"])
    finally:
        ts.JSON_EVENTS, ts.console = saved_flag, saved_console

    assert exit_info.value.code == 130
    assert events(capsys)[-1] == {"v": 1, "event": "cancelled", "reason": "interrupted"}

