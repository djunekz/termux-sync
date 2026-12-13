import io
import json
import pathlib
import urllib.request

import termux_sync as ts


def test_read_confirm_accepts_only_restore_and_cancel(monkeypatch):
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO('  {"confirm":"RESTORE"}  \n'))
    assert ts._read_confirm() == "RESTORE"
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
