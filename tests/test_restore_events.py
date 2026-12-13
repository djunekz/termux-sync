import io
import json
import pathlib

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


def test_make_progress_reports_unit(json_mode, capsys):
    with ts.make_progress(unit="items") as progress:
        task = progress.add_task("x", total=2)
        progress.advance(task, 1)
        progress.advance(task, 1)
    payloads = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert all(p.get("unit") == "items" for p in payloads if p["event"] == "progress")
