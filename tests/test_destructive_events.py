import json
import types

import pytest

import termux_sync as ts


def events(capsys):
    out = capsys.readouterr().out
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def test_yes_is_accepted_globally(config_home):
    ts.main(["logs", "--yes"])


def test_short_yes_alias_is_accepted(config_home):
    ts.main(["logs", "-y"])


def test_help_lists_yes(capsys):
    ts.main(["--help"])
    assert "--yes" in capsys.readouterr().out


class DeleteStorage:
    def __init__(self):
        self.deleted = []

    def list_backups(self):
        return [{"name": "b1", "date": "2026-01-01T00:00:00", "label": "",
                 "packages": [], "files": {}, "version": "1.3.10", "compression": "gz"}]

    def delete_backup(self, name):
        self.deleted.append(name)


def test_delete_events_requires_yes(json_mode, monkeypatch, capsys, local_cfg):
    storage = DeleteStorage()
    monkeypatch.setattr(ts, "get_storage", lambda cfg: storage)
    with pytest.raises(SystemExit) as exc:
        ts.cmd_delete(local_cfg, backup_name="b1")
    assert exc.value.code == 2
    payloads = events(capsys)
    assert payloads[-1]["event"] == "error"
    assert payloads[-1]["exit_code"] == 2
    assert storage.deleted == []


def test_delete_events_reports_result(json_mode, monkeypatch, capsys, local_cfg):
    storage = DeleteStorage()
    monkeypatch.setattr(ts, "get_storage", lambda cfg: storage)
    ts.cmd_delete(local_cfg, backup_name="b1", yes=True)
    payloads = events(capsys)
    assert [p["event"] for p in payloads] == ["start", "result"]
    assert payloads[0]["command"] == "delete"
    assert payloads[0]["target"] == "b1"
    assert payloads[1]["deleted"] is True
    assert payloads[1]["name"] == "b1"
    assert storage.deleted == ["b1"]


def test_delete_events_rejects_unsafe_name(json_mode, monkeypatch, capsys, local_cfg):
    storage = DeleteStorage()
    monkeypatch.setattr(ts, "get_storage", lambda cfg: storage)
    with pytest.raises(SystemExit) as exc:
        ts.cmd_delete(local_cfg, backup_name="..", yes=True)
    assert exc.value.code == 2
    assert events(capsys)[-1]["event"] == "error"
    assert storage.deleted == []


def test_delete_events_rejects_path_shaped_name(json_mode, monkeypatch, capsys, local_cfg):
    storage = DeleteStorage()
    monkeypatch.setattr(ts, "get_storage", lambda cfg: storage)
    with pytest.raises(SystemExit) as exc:
        ts.cmd_delete(local_cfg, backup_name="../b1", yes=True)
    assert exc.value.code == 2
    assert events(capsys)[-1]["event"] == "error"
    assert storage.deleted == []


def test_delete_events_rejects_empty_name(json_mode, monkeypatch, capsys, local_cfg):
    storage = DeleteStorage()
    monkeypatch.setattr(ts, "get_storage", lambda cfg: storage)
    with pytest.raises(SystemExit) as exc:
        ts.cmd_delete(local_cfg, backup_name="", yes=True)
    assert exc.value.code == 2
    assert events(capsys)[-1]["event"] == "error"
    assert storage.deleted == []


def test_delete_events_accepts_padded_name(json_mode, monkeypatch, capsys, local_cfg):
    storage = DeleteStorage()
    monkeypatch.setattr(ts, "get_storage", lambda cfg: storage)
    ts.cmd_delete(local_cfg, backup_name=" b1 ", yes=True)
    assert events(capsys)[0]["target"] == "b1"
    assert storage.deleted == ["b1"]


def test_delete_events_via_main_emits_start_and_result(
    json_mode, config_home, monkeypatch, capsys
):
    storage = DeleteStorage()
    monkeypatch.setattr(ts, "get_storage", lambda cfg: storage)
    ts.main(["delete", "--json-events", "--name", "b1", "--yes"])
    payloads = events(capsys)
    assert [p["event"] for p in payloads] == ["start", "result"]
    assert payloads[0]["command"] == "delete"
    assert payloads[0]["target"] == "b1"
    assert payloads[1]["deleted"] is True
    assert payloads[1]["name"] == "b1"
    assert storage.deleted == ["b1"]


def test_clear_logs_events_requires_yes(json_mode, config_home, capsys):
    ts.LOG_FILE.write_text("keep me")
    with pytest.raises(SystemExit) as exc:
        ts.cmd_clear_logs()
    assert exc.value.code == 2
    assert ts.LOG_FILE.read_text() == "keep me"


def test_clear_logs_events_reports_freed_size(json_mode, config_home, capsys):
    ts.LOG_FILE.write_text("x" * 2048)
    ts.cmd_clear_logs(yes=True)
    payloads = events(capsys)
    assert [p["event"] for p in payloads] == ["start", "result"]
    assert payloads[1]["freed"] == 2048
    assert payloads[1]["missing"] is False
    remaining = ts.LOG_FILE.read_text()
    assert "x" * 2048 not in remaining
    assert "Log file cleared by user" in remaining


def test_clear_logs_events_missing_file(json_mode, config_home, capsys):
    ts.cmd_clear_logs(yes=True)
    payloads = events(capsys)
    assert payloads[-1]["missing"] is True
    assert payloads[-1]["freed"] == 0


def test_clear_logs_human_yes_skips_prompt(config_home, monkeypatch):
    ts.LOG_FILE.write_text("stale entry")
    monkeypatch.setattr(
        ts,
        "Confirm",
        types.SimpleNamespace(ask=lambda *a, **k: (_ for _ in ()).throw(AssertionError)),
    )
    ts.cmd_clear_logs(yes=True)
    remaining = ts.LOG_FILE.read_text()
    assert "stale entry" not in remaining
    assert "Log file cleared by user" in remaining


def test_delete_human_yes_skips_prompt(local_cfg, monkeypatch):
    storage = DeleteStorage()
    monkeypatch.setattr(ts, "get_storage", lambda cfg: storage)
    monkeypatch.setattr(
        ts,
        "Confirm",
        types.SimpleNamespace(ask=lambda *a, **k: (_ for _ in ()).throw(AssertionError)),
    )
    ts.cmd_delete(local_cfg, backup_name="b1", yes=True)
    assert storage.deleted == ["b1"]


def test_clear_cache_events_requires_yes(json_mode, config_home, tmp_path, monkeypatch, capsys):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "junk").write_text("x")
    monkeypatch.setattr(ts, "CACHE_TARGETS", [("cache", cache)])
    with pytest.raises(SystemExit) as exc:
        ts.cmd_clear_cache()
    assert exc.value.code == 2
    assert (cache / "junk").exists()


def test_clear_cache_events_reports_freed_and_targets(
    json_mode, config_home, tmp_path, monkeypatch, capsys
):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "junk").write_text("x" * 100)
    monkeypatch.setattr(ts, "CACHE_TARGETS", [("cache", cache)])
    ts.cmd_clear_cache(yes=True)
    payloads = events(capsys)
    assert [p["event"] for p in payloads] == ["start", "result"]
    assert payloads[1]["freed"] == 100
    assert payloads[1]["targets"] == ["cache"]
    assert payloads[1]["warnings"] is False


def test_clear_cache_events_continues_after_failure(
    json_mode, config_home, tmp_path, monkeypatch, capsys
):
    good = tmp_path / "good"
    good.mkdir()
    (good / "junk").write_text("x" * 10)
    missing = tmp_path / "missing"
    missing.mkdir()
    (missing / "junk").write_text("x" * 20)
    real_unlink = ts.Path.unlink

    def flaky_unlink(self, *args, **kwargs):
        if self.parent == missing:
            raise PermissionError("nope")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(ts.Path, "unlink", flaky_unlink)
    monkeypatch.setattr(ts, "CACHE_TARGETS", [("missing", missing), ("good", good)])
    ts.cmd_clear_cache(yes=True)
    payloads = events(capsys)
    assert payloads[-1]["freed"] == 10
    assert payloads[-1]["targets"] == ["good"]
    assert payloads[-1]["warnings"] is True
    assert any(p["event"] == "log" and p["level"] == "WARN" for p in payloads)


def test_clear_cache_human_yes_selects_all(config_home, tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "junk").write_text("x")
    monkeypatch.setattr(ts, "CACHE_TARGETS", [("cache", cache)])
    ts.cmd_clear_cache(yes=True)
    assert list(cache.iterdir()) == []


def test_clear_cache_human_without_yes_confirms_first(config_home, tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "junk").write_text("x")
    monkeypatch.setattr(ts, "CACHE_TARGETS", [("cache", cache)])
    asked = []

    def deny(*args, **kwargs):
        asked.append(args)
        return False

    monkeypatch.setattr(ts, "Prompt", types.SimpleNamespace(ask=lambda *a, **k: ""))
    monkeypatch.setattr(ts, "Confirm", types.SimpleNamespace(ask=deny))
    ts.cmd_clear_cache()
    assert asked
    assert (cache / "junk").exists()


def test_import_config_events_requires_yes(json_mode, config_home, tmp_path, capsys):
    source = tmp_path / "cfg.json"
    source.write_text('{"storage": "local"}')
    with pytest.raises(SystemExit) as exc:
        ts.cmd_import_config(str(source))
    assert exc.value.code == 2
    assert not ts.CONFIG_FILE.exists()


def test_import_config_events_skips_redacted_values(json_mode, config_home, tmp_path, capsys):
    ts.save_config({"storage": "github", "github_token": "secret-token-value"})
    source = tmp_path / "cfg.json"
    source.write_text('{"storage": "local", "github_token": "*** REDACTED ***"}')
    ts.cmd_import_config(str(source), yes=True)
    payloads = events(capsys)
    assert [p["event"] for p in payloads] == ["start", "result"]
    saved = json.loads(ts.CONFIG_FILE.read_text())
    assert saved["storage"] == "local"
    assert saved["github_token"] == "secret-token-value"
    assert "REDACTED" not in payloads[-1]["target"]


def test_import_config_events_redacts_secret_in_source_path(
    json_mode, config_home, tmp_path, capsys
):
    token = "ghp-custom-secret-value-123"
    ts.save_config(dict(ts.DEFAULT_CONFIG, github_token=token))
    secret_dir = tmp_path / token
    secret_dir.mkdir()
    source = secret_dir / "cfg.json"
    source.write_text('{"storage": "local"}')
    ts.cmd_import_config(str(source), yes=True)
    out = capsys.readouterr().out
    payloads = [json.loads(line) for line in out.splitlines() if line.strip()]
    assert [p["event"] for p in payloads] == ["start", "result"]
    assert token not in out
    assert all(token not in p["target"] for p in payloads)


def test_import_config_events_rejects_empty_path(json_mode, config_home, capsys):
    with pytest.raises(SystemExit) as exc:
        ts.cmd_import_config("", yes=True)
    assert exc.value.code == 2
    payloads = events(capsys)
    assert [p["event"] for p in payloads] == ["error"]
    assert payloads[-1]["exit_code"] == 2
    assert not ts.CONFIG_FILE.exists()


def test_import_config_events_missing_source_starts_then_errors(
    json_mode, config_home, tmp_path, capsys
):
    missing = tmp_path / "nope.json"
    with pytest.raises(SystemExit) as exc:
        ts.main(["import-config", str(missing), "--json-events", "--yes"])
    assert exc.value.code == 1
    payloads = events(capsys)
    assert [p["event"] for p in payloads] == ["start", "error"]
    assert payloads[-1]["exit_code"] == 1
    assert not ts.CONFIG_FILE.exists()


def test_import_config_via_main_emits_events(json_mode, config_home, tmp_path, capsys):
    source = tmp_path / "cfg.json"
    source.write_text('{"storage": "local"}')
    ts.main(["import-config", str(source), "--json-events", "--yes"])
    payloads = events(capsys)
    assert [p["event"] for p in payloads] == ["start", "result"]
    assert payloads[0]["command"] == "import-config"


def test_import_config_human_prompt_can_decline(config_home, tmp_path, monkeypatch, capsys):
    source = tmp_path / "cfg.json"
    source.write_text('{"storage": "local"}')
    monkeypatch.setattr(ts, "Confirm", types.SimpleNamespace(ask=lambda *a, **k: False))
    ts.cmd_import_config(str(source))
    assert not ts.CONFIG_FILE.exists()


def test_import_config_human_decline_keeps_config_bytes(
    config_home, tmp_path, monkeypatch
):
    ts.save_config(dict(ts.DEFAULT_CONFIG, max_backups=3))
    before = ts.CONFIG_FILE.read_bytes()
    source = tmp_path / "cfg.json"
    source.write_text('{"max_backups": 9}')
    monkeypatch.setattr(ts, "Confirm", types.SimpleNamespace(ask=lambda *a, **k: False))
    ts.cmd_import_config(str(source))
    assert ts.CONFIG_FILE.read_bytes() == before


def test_import_config_human_yes_skips_prompt(config_home, tmp_path, monkeypatch):
    source = tmp_path / "cfg.json"
    source.write_text('{"storage": "local"}')
    monkeypatch.setattr(
        ts,
        "Confirm",
        types.SimpleNamespace(ask=lambda *a, **k: (_ for _ in ()).throw(AssertionError)),
    )
    ts.cmd_import_config(str(source), yes=True)
    assert json.loads(ts.CONFIG_FILE.read_text())["storage"] == "local"


def test_export_config_asks_before_overwriting(config_home, tmp_path, monkeypatch, capsys):
    target = tmp_path / "out.json"
    target.write_text("old")
    monkeypatch.setattr(ts, "Confirm", types.SimpleNamespace(ask=lambda *a, **k: False))
    ts.cmd_export_config(str(target))
    assert target.read_text() == "old"


def test_export_config_yes_overwrites_existing(config_home, tmp_path, monkeypatch):
    target = tmp_path / "out.json"
    target.write_text("old")
    monkeypatch.setattr(
        ts,
        "Confirm",
        types.SimpleNamespace(ask=lambda *a, **k: (_ for _ in ()).throw(AssertionError)),
    )
    ts.cmd_export_config(str(target), yes=True)
    assert json.loads(target.read_text())["storage"] == "local"
