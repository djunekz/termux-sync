import io
import json
import pathlib
import urllib.request

import pytest

import termux_sync as ts


def events(capsys):
    out = capsys.readouterr().out
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def run_backup(local_cfg, label=""):
    ts.cmd_backup(local_cfg, label=label)
    backups = ts.LocalStorage(local_cfg).list_backups()
    assert backups
    return backups[0]


@pytest.fixture(autouse=True)
def no_package_install(monkeypatch):
    """Restore tests must never run `pkg install` on the device."""
    monkeypatch.setattr(ts, "install_packages", lambda pkg_list, console: [])


def test_read_confirm_accepts_known_words(monkeypatch):
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO('  {"confirm":"RESTORE"}  \n'))
    assert ts._read_confirm() == "RESTORE"
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO('  {"confirm":" AUTORUN "}  \n'))
    assert ts._read_confirm() == "AUTORUN"
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO('{"confirm":"restore"}\n'))
    assert ts._read_confirm() is None
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO(""))
    assert ts._read_confirm() is None
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO("{" + "x" * 5000 + "}\n"))
    assert ts._read_confirm() is None


def test_read_confirm_accepts_cancel(monkeypatch):
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO('  {"confirm": " CANCEL "}  \n'))
    assert ts._read_confirm() == "CANCEL"


def test_read_confirm_limits_utf8_bytes(monkeypatch):
    line = '{"confirm":"RESTORE","note":"' + "é" * 3000 + '"}\n'
    assert len(line) < 4096 < len(line.encode("utf-8"))
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO(line))
    assert ts._read_confirm() is None


def test_chunk_names_respects_count_and_budget():
    names = [f"pkg-{i:04d}" for i in range(1201)]
    chunks = ts._chunk_names(names)
    assert [len(c) for c in chunks] == [500, 500, 201]
    assert [n for c in chunks for n in c] == names

    long_names = ["x" * 4000 for _ in range(20)]

    def size(chunk):
        return len(json.dumps(chunk, ensure_ascii=True, separators=(",", ":")))

    assert all(size(c) <= 48 * 1024 for c in ts._chunk_names(long_names))


def test_throttled_forwards_step_and_final():
    seen = []
    now = [0.0]
    forward = ts._throttled(lambda done, total: seen.append(done), clock=lambda: now[0])
    for done in range(1, 251):
        forward(done, 250)
    assert seen == [100, 200, 250]

    seen.clear()
    now[0] = 1.0
    for done in range(251, 253):
        forward(done, 400)
    assert seen == [251]  # interval elapsed, then the next step would be 300


def test_extract_calls_on_member(termux_tree, tmp_path):
    with ts.make_progress() as progress:
        archive = ts.create_archive(
            termux_tree / "usr" / "etc", tmp_path / "etc.tar.gz", "gz", [], "etc", progress
        )
    seen = []
    with ts.make_progress() as progress:
        ts.extract_archive(
            archive, tmp_path / "out", "etc", progress,
            on_member=lambda done, total: seen.append((done, total)),
        )
    assert seen[-1][0] == seen[-1][1]


def test_fetch_manifest_local(local_cfg, tmp_path):
    folder = pathlib.Path(local_cfg["local_path"]) / "b1"
    folder.mkdir(parents=True)
    ts.write_manifest(folder, {"name": "b1", "date": "2026-01-01T00:00:00"})
    assert ts.LocalStorage(local_cfg).fetch_manifest("b1")["name"] == "b1"
    assert ts.LocalStorage(local_cfg).fetch_manifest("missing") is None


def test_fetch_manifest_gdrive(local_cfg, monkeypatch):
    monkeypatch.setattr(ts.shutil, "which", lambda name: "/usr/bin/rclone")
    calls = []

    class Result:
        def __init__(self, stdout):
            self.stdout = stdout

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return Result('{"name": "b1"}')

    monkeypatch.setattr(ts.subprocess, "run", fake_run)
    storage = ts.GDriveStorage(dict(local_cfg, storage="gdrive"))
    assert storage.fetch_manifest("b1")["name"] == "b1"
    assert calls == [["rclone", "cat", "termux-sync-gdrive:/b1/manifest.json"]]

    def failing(cmd, **kwargs):
        raise ts.subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(ts.subprocess, "run", failing)
    assert storage.fetch_manifest("b1") is None
    assert storage.fetch_manifest("../etc") is None


def test_fetch_manifest_github(local_cfg, monkeypatch):
    storage = ts.GitHubStorage(
        dict(local_cfg, storage="github", github_token="t", github_repo="a/b")
    )
    release = {"assets": [{"id": 7, "name": "manifest.json"}, {"id": 8, "name": "home.tar.gz"}]}
    monkeypatch.setattr(storage, "_get_release_by_tag", lambda tag: release)
    seen = []

    class Response:
        def __init__(self, body):
            self._buffer = io.BytesIO(body)

        def read(self, size=-1):
            return self._buffer.read(size)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout=None):
        seen.append(request.full_url)
        return Response(json.dumps({"name": "b1"}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert storage.fetch_manifest("b1")["name"] == "b1"
    assert seen == ["https://api.github.com/repos/a/b/releases/assets/7"]

    def failing(request, timeout=None):
        raise OSError("network down")

    monkeypatch.setattr(urllib.request, "urlopen", failing)
    assert storage.fetch_manifest("b1") is None
    monkeypatch.setattr(storage, "_get_release_by_tag", lambda tag: {"assets": None})
    assert storage.fetch_manifest("b1") is None
    monkeypatch.setattr(storage, "_get_release_by_tag", lambda tag: None)
    assert storage.fetch_manifest("b1") is None


def test_make_progress_reports_unit(json_mode, capsys):
    with ts.make_progress(unit="items") as progress:
        task = progress.add_task("x", total=2)
        progress.advance(task, 1)
        progress.advance(task, 1)
    payloads = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert all(p.get("unit") == "items" for p in payloads if p["event"] == "progress")


def test_restore_events_plans_then_restores(termux_tree, local_cfg, json_mode, monkeypatch, capsys):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events
    (termux_tree / "home" / ".bashrc").write_text("tampered\n")
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO(
        '{"confirm":"RESTORE"}\n{"confirm":"AUTORUN"}\n'
    ))
    ts.cmd_restore(local_cfg, backup_name=backup["name"])
    payloads = events(capsys)
    kinds = [p["event"] for p in payloads]
    assert kinds.index("plan") < kinds.index("verify") < kinds.index("result")
    plan = payloads[kinds.index("plan")]
    assert plan["name"] == backup["name"]
    assert plan["date"] == backup["date"][:19]
    assert plan["checksums"] == "pending"
    assert plan["archives"]
    result = payloads[-1]
    assert result["ok"] is True
    assert result["restart_required"] is True
    assert (termux_tree / "home" / ".bashrc").read_text() == "alias ll='ls -l'\n"


def test_restore_events_lists_autorun_files_after_verify(
    termux_tree, local_cfg, json_mode, monkeypatch, capsys
):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events
    (termux_tree / "home" / ".bashrc").write_text("tampered\n")
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO(
        '{"confirm":"RESTORE"}\n{"confirm":"AUTORUN"}\n'
    ))
    ts.cmd_restore(local_cfg, backup_name=backup["name"])
    payloads = events(capsys)
    assert all(p["v"] == 2 for p in payloads)
    kinds = [p["event"] for p in payloads]
    assert kinds.index("verify") < kinds.index("autorun") < kinds.index("result")
    autorun = payloads[kinds.index("autorun")]
    assert autorun["files"] == ["~/.bashrc"]
    assert (termux_tree / "home" / ".bashrc").read_text() == "alias ll='ls -l'\n"


@pytest.mark.parametrize("line", [
    '{"confirm":"CANCEL"}\n',
    '{"confirm":"RESTORE"}\n',
    "not json\n",
    "",
])
def test_restore_events_declined_autorun_extracts_nothing(
    termux_tree, local_cfg, json_mode, monkeypatch, capsys, line
):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events
    home = termux_tree / "home"
    (home / ".bashrc").write_text("tampered\n")
    (home / "projects" / "notes.txt").write_text("tampered notes\n")
    (termux_tree / "usr" / "etc" / "motd").write_text("tampered motd\n")
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO(
        '{"confirm":"RESTORE"}\n' + line
    ))
    ts.cmd_restore(local_cfg, backup_name=backup["name"])
    payloads = events(capsys)
    assert [p["event"] for p in payloads].count("autorun") == 1
    assert payloads[-1] == {"v": 2, "event": "cancelled", "reason": "declined"}
    assert (home / ".bashrc").read_text() == "tampered\n"
    assert (home / "projects" / "notes.txt").read_text() == "tampered notes\n"
    assert (termux_tree / "usr" / "etc" / "motd").read_text() == "tampered motd\n"
    assert not (ts._tmp_root() / f"restore_{backup['name']}").exists()


def test_restore_events_autorun_accepts_only_autorun_word(
    termux_tree, local_cfg, json_mode, monkeypatch, capsys
):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events
    (termux_tree / "home" / ".bashrc").write_text("tampered\n")
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO(
        '{"confirm":"RESTORE"}\n{"confirm":"RESTORE"}\n'
    ))
    ts.cmd_restore(local_cfg, backup_name=backup["name"])
    payloads = events(capsys)
    assert payloads[-1] == {"v": 2, "event": "cancelled", "reason": "declined"}
    assert (termux_tree / "home" / ".bashrc").read_text() == "tampered\n"


def test_restore_events_decline_removes_temp(termux_tree, local_cfg, json_mode, monkeypatch, capsys):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events
    (termux_tree / "home" / ".bashrc").write_text("tampered\n")
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO('{"confirm":"CANCEL"}\n'))
    ts.cmd_restore(local_cfg, backup_name=backup["name"])
    payloads = events(capsys)
    assert payloads[-1] == {"v": 2, "event": "cancelled", "reason": "declined"}
    assert (termux_tree / "home" / ".bashrc").read_text() == "tampered\n"
    assert not (ts._tmp_root() / f"restore_{backup['name']}").exists()


def test_restore_events_checksum_failure_blocks_extraction(termux_tree, local_cfg, json_mode, monkeypatch, capsys):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events
    archive = ts.LocalStorage(local_cfg).root / backup["name"] / backup["files"]["usr_etc"]["archive"]
    archive.write_bytes(b"corrupted")
    (termux_tree / "home" / ".bashrc").write_text("tampered\n")
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO('{"confirm":"RESTORE"}\n'))
    with pytest.raises(SystemExit) as exc:
        ts.cmd_restore(local_cfg, backup_name=backup["name"])
    assert exc.value.code == 1
    payloads = events(capsys)
    assert any(p["event"] == "verify" and p["state"] == "failed" for p in payloads)
    assert payloads[-1]["event"] == "error"
    assert (termux_tree / "home" / ".bashrc").read_text() == "tampered\n"
    assert not (ts._tmp_root() / f"restore_{backup['name']}").exists()


def test_restore_events_requires_name(json_mode, local_cfg, capsys):
    with pytest.raises(SystemExit) as exc:
        ts.cmd_restore(local_cfg)
    assert exc.value.code == 2
    assert events(capsys)[-1]["exit_code"] == 2


def test_restore_events_rejects_yes(json_mode, local_cfg, capsys):
    with pytest.raises(SystemExit) as exc:
        ts.cmd_restore(local_cfg, backup_name="b1", yes=True)
    assert exc.value.code == 2


@pytest.mark.parametrize("bad_name", ["../b1", "a/b"])
def test_restore_events_rejects_unsafe_name(json_mode, local_cfg, monkeypatch, capsys, bad_name):
    storage_calls = []
    monkeypatch.setattr(ts, "get_storage", lambda cfg: storage_calls.append(cfg))
    with pytest.raises(SystemExit) as exc:
        ts.cmd_restore(local_cfg, backup_name=bad_name)
    assert exc.value.code == 2
    assert storage_calls == []
    payloads = events(capsys)
    assert payloads[-1]["event"] == "error"
    assert payloads[-1]["exit_code"] == 2


def test_restore_events_diff_unavailable(termux_tree, local_cfg, json_mode, monkeypatch, capsys):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events
    monkeypatch.setattr(ts, "get_installed_packages", lambda: [])
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO('{"confirm":"CANCEL"}\n'))
    ts.cmd_restore(local_cfg, backup_name=backup["name"])
    plan = [p for p in events(capsys) if p["event"] == "plan"][0]
    assert plan["diff_available"] is False
    assert "to_install" not in plan


def test_restore_events_chunks_packages(termux_tree, local_cfg, json_mode, monkeypatch, capsys):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events
    manifest_path = ts.LocalStorage(local_cfg).root / backup["name"] / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["packages"] = [f"pkg-{i:04d}" for i in range(1201)]
    manifest_path.write_text(json.dumps(manifest))
    monkeypatch.setattr(ts, "get_installed_packages", lambda: ["pkg-0000"])
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO('{"confirm":"CANCEL"}\n'))
    ts.cmd_restore(local_cfg, backup_name=backup["name"])
    payloads = events(capsys)
    chunks = [p for p in payloads if p["event"] == "package_diff"]
    assert sorted({(p["category"], p["part"]) for p in chunks}) == [
        ("already_installed", 1), ("to_install", 1),
        ("to_install", 2), ("to_install", 3),
    ]


def test_restore_events_empty_manifest(termux_tree, local_cfg, json_mode, monkeypatch, capsys):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events
    manifest_path = ts.LocalStorage(local_cfg).root / backup["name"] / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["files"] = {}
    manifest["packages"] = []
    manifest_path.write_text(json.dumps(manifest))
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO('{"confirm":"RESTORE"}\n'))
    ts.cmd_restore(local_cfg, backup_name=backup["name"])
    payloads = events(capsys)
    plan = [p for p in payloads if p["event"] == "plan"][0]
    assert plan["packages"] == 0
    assert plan["archives"] == []
    assert payloads[-1]["ok"] is True
    assert payloads[-1]["archives"] == 0


def test_restore_events_fallback_downloads_once_before_plan(
    termux_tree, local_cfg, json_mode, monkeypatch, capsys
):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events

    class ManifestMiss:
        def __init__(self, inner):
            self.inner = inner
            self.downloads = 0

        def fetch_manifest(self, name):
            return None

        def download(self, name, dest, progress):
            self.downloads += 1
            self.inner.download(name, dest, progress)

    storage = ManifestMiss(ts.LocalStorage(local_cfg))
    monkeypatch.setattr(ts, "get_storage", lambda cfg: storage)
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO('{"confirm":"CANCEL"}\n'))
    ts.cmd_restore(local_cfg, backup_name=backup["name"])
    payloads = events(capsys)
    kinds = [p["event"] for p in payloads]
    plan_at = kinds.index("plan")
    download_at = [i for i, p in enumerate(payloads)
                   if p["event"] == "stage" and p["id"] == "download"]
    assert [payloads[i]["state"] for i in download_at] == ["start", "complete"]
    assert download_at[-1] < plan_at
    assert storage.downloads == 1
    warn_at = [i for i, p in enumerate(payloads)
               if p["event"] == "log" and p["level"] == "WARN"]
    assert warn_at and warn_at[0] < plan_at
    assert not [i for i in download_at if i > plan_at]
    assert payloads[-1] == {"v": 2, "event": "cancelled", "reason": "declined"}


def test_restore_events_missing_backup(termux_tree, local_cfg, json_mode, monkeypatch, capsys):
    with pytest.raises(SystemExit) as exc:
        ts.cmd_restore(local_cfg, backup_name="nope")
    assert exc.value.code == 1
    assert events(capsys)[-1]["event"] == "error"
    assert not (ts._tmp_root() / "restore_nope").exists()


def test_restore_interrupt_after_extraction_is_error(json_mode, config_home, monkeypatch, capsys):
    monkeypatch.setattr(ts._RESTORE_PHASE, "current", "protected")
    monkeypatch.setattr(ts, "load_config", lambda: dict(ts.DEFAULT_CONFIG))
    monkeypatch.setattr(ts, "cmd_restore", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(SystemExit) as exc:
        ts.main(["restore", "--name", "b1"])
    assert exc.value.code == 1
    assert events(capsys)[-1]["event"] == "error"


def test_read_confirm_rejects_lone_surrogate(monkeypatch):
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO('{"confirm":"RESTORE","note":"\ud800"}\n'))
    assert ts._read_confirm() is None


@pytest.mark.parametrize("line", ["not json\n", "[1, 2]\n", '{"other":"x"}\n'])
def test_restore_events_gate_rejects_bad_input(
    termux_tree, local_cfg, json_mode, monkeypatch, capsys, line
):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO(line))
    ts.cmd_restore(local_cfg, backup_name=backup["name"])
    payloads = events(capsys)
    assert payloads[-1] == {"v": 2, "event": "cancelled", "reason": "declined"}
    assert not (ts._tmp_root() / f"restore_{backup['name']}").exists()


HOSTILE = "bad\x1b]0;title\x07 \u202e reversed \u2028 line \u2029"


def test_restore_events_sanitizes_manifest_text(
    termux_tree, local_cfg, json_mode, monkeypatch, capsys
):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events
    manifest_path = ts.LocalStorage(local_cfg).root / backup["name"] / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["label"] = HOSTILE
    manifest["version"] = HOSTILE
    manifest_path.write_text(json.dumps(manifest))
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO('{"confirm":"CANCEL"}\n'))
    ts.cmd_restore(local_cfg, backup_name=backup["name"])
    out = capsys.readouterr().out
    payloads = [json.loads(line) for line in out.splitlines() if line.strip()]
    plan = [p for p in payloads if p["event"] == "plan"][0]
    for value in (plan["label"], plan["versions"]["backup"]):
        assert "\x1b" not in value
        assert "\x07" not in value
        assert "\u202e" not in value
    assert "\u2028" not in out
    assert "\u2029" not in out


def test_restore_events_sanitizes_error_text(
    termux_tree, local_cfg, json_mode, monkeypatch, capsys
):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events

    def failing_download(self, name, dest, progress):
        raise RuntimeError(HOSTILE)

    monkeypatch.setattr(ts.LocalStorage, "download", failing_download)
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO('{"confirm":"RESTORE"}\n'))
    with pytest.raises(SystemExit) as exc:
        ts.cmd_restore(local_cfg, backup_name=backup["name"])
    assert exc.value.code == 1
    out = capsys.readouterr().out
    payloads = [json.loads(line) for line in out.splitlines() if line.strip()]
    error = [p for p in payloads if p["event"] == "error"][-1]
    assert "\x1b" not in error["message"]
    assert "\x07" not in error["message"]
    assert "\u202e" not in error["message"]
    assert "\u2028" not in out


def test_restore_events_redacts_configured_secrets(
    termux_tree, local_cfg, json_mode, monkeypatch, capsys
):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events
    cfg = dict(local_cfg, github_token="customtoken123", encrypt_password="hunter2secret")
    monkeypatch.setattr(ts, "_CONFIG_SECRETS", [])
    ts._register_config_secrets(cfg)
    manifest_path = ts.LocalStorage(cfg).root / backup["name"] / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["label"] = "token customtoken123 pass hunter2secret"
    manifest_path.write_text(json.dumps(manifest))
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO('{"confirm":"CANCEL"}\n'))
    ts.cmd_restore(cfg, backup_name=backup["name"])
    out = capsys.readouterr().out
    assert "customtoken123" not in out
    assert "hunter2secret" not in out
    payloads = [json.loads(line) for line in out.splitlines() if line.strip()]
    plan = [p for p in payloads if p["event"] == "plan"][0]
    assert "[redacted]" in plan["label"]


class BrokenStdout:
    def write(self, text):
        raise BrokenPipeError

    def flush(self):
        raise BrokenPipeError

    def fileno(self):
        raise OSError("no fileno")


def test_restore_events_closed_stdout_before_gate(
    termux_tree, local_cfg, json_mode, monkeypatch, capsys
):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events
    monkeypatch.setattr(ts.sys, "stdout", BrokenStdout())
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO('{"confirm":"CANCEL"}\n'))
    ts.cmd_restore(local_cfg, backup_name=backup["name"])  # no traceback
    assert not (ts._tmp_root() / f"restore_{backup['name']}").exists()


def test_restore_events_closed_stdout_after_gate(
    termux_tree, local_cfg, json_mode, monkeypatch, capsys
):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events

    class BreakAfterGate(io.StringIO):
        def readline(self, *args):
            line = super().readline(*args)
            monkeypatch.setattr(ts.sys, "stdout", BrokenStdout())
            return line

    monkeypatch.setattr(ts.sys, "stdin", BreakAfterGate(
        '{"confirm":"RESTORE"}\n{"confirm":"AUTORUN"}\n'
    ))
    ts.cmd_restore(local_cfg, backup_name=backup["name"])  # no traceback
    assert (termux_tree / "home" / ".bashrc").read_text() == "alias ll='ls -l'\n"
    assert not (ts._tmp_root() / f"restore_{backup['name']}").exists()


def test_restore_events_partial_extraction_warns(
    termux_tree, local_cfg, json_mode, monkeypatch, capsys
):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events
    real_extract = ts.extract_archive

    def flaky(archive, dest, label, progress, **kwargs):
        if str(archive).endswith("usr_etc.tar.gz"):
            raise OSError("boom")
        return real_extract(archive, dest, label, progress, **kwargs)

    monkeypatch.setattr(ts, "extract_archive", flaky)
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO(
        '{"confirm":"RESTORE"}\n{"confirm":"AUTORUN"}\n'
    ))
    ts.cmd_restore(local_cfg, backup_name=backup["name"])
    result = events(capsys)[-1]
    assert result["ok"] is True
    assert result["warnings"] is True
    assert result["archives_failed"] == [backup["files"]["usr_etc"]["archive"]]
    assert result["archives"] == 1


def test_restore_events_partial_packages_warns(
    termux_tree, local_cfg, json_mode, monkeypatch, capsys
):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events
    monkeypatch.setattr(ts, "install_packages", lambda pkg_list, console: ["python"])
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO(
        '{"confirm":"RESTORE"}\n{"confirm":"AUTORUN"}\n'
    ))
    ts.cmd_restore(local_cfg, backup_name=backup["name"])
    result = events(capsys)[-1]
    assert result["ok"] is True
    assert result["warnings"] is True
    assert result["packages_failed"] == ["python"]


def test_restore_interrupt_before_extraction_is_user(
    json_mode, config_home, monkeypatch, capsys
):
    monkeypatch.setattr(ts._RESTORE_PHASE, "current", "metadata")
    monkeypatch.setattr(ts, "load_config", lambda: dict(ts.DEFAULT_CONFIG))
    monkeypatch.setattr(
        ts, "cmd_restore", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt())
    )
    with pytest.raises(SystemExit) as exc:
        ts.main(["restore", "--name", "b1"])
    assert exc.value.code == 130
    assert events(capsys)[-1] == {"v": 2, "event": "cancelled", "reason": "user"}


def test_interrupt_outside_restore_is_interrupted(
    json_mode, config_home, monkeypatch, capsys
):
    monkeypatch.setattr(ts._RESTORE_PHASE, "current", None)
    monkeypatch.setattr(ts, "load_config", lambda: dict(ts.DEFAULT_CONFIG))
    monkeypatch.setattr(
        ts, "cmd_backup", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt())
    )
    with pytest.raises(SystemExit) as exc:
        ts.main(["backup"])
    assert exc.value.code == 130
    assert events(capsys)[-1] == {"v": 2, "event": "cancelled", "reason": "interrupted"}
