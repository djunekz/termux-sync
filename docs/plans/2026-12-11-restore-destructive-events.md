# Restore and Destructive Commands Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add `--json-events` support for restore and the destructive commands, with an explicit confirmation gate before anything is overwritten or deleted.

**Architecture:** Restore keeps its current human orchestration and gains a separate `_cmd_restore_events` path that reuses the existing storage, manifest, extraction and package primitives. Each destructive command gains a small events-mode orchestrator and a `--yes` flag. All protocol additions stay inside `v: 1` and every emitted string passes through the existing sanitizer.

**Tech Stack:** Python 3.10+, Rich, pytest, ruff, mypy.

**Spec:** `docs/specs/2026-12-11-restore-destructive-events-design.md`

## Global Constraints

- `src/termux_sync/__init__.py` and `termux-sync.py` must be byte-identical after every task (CI runs `cmp`).
- Protocol stays `v: 1`; additions are fields only. No new event kinds.
- stdout in events mode carries one JSON object per line and nothing else. Human output goes to stderr.
- Every string from storage, a manifest, a log, a path or a subprocess passes through `clean_text` or `clean_note` before emission.
- `ensure_ascii=True`, U+2028/U+2029 escaping, bidi/control stripping and secret redaction are already handled by `emit`/`clean_text`; reuse them, do not reimplement.
- No version bump, no new dependency, no PyPI or `tsctl` change.
- Human CLI behavior is unchanged except the two new confirmations for `import-config` and an existing `export-config` target.
- Exit codes: `0` success and partial restore with warnings, `1` failure after work starts, `2` usage, `130` Ctrl+C.
- Line length 100 (ruff), Python 3.10 syntax (no `match` on newer-only features, no PEP 695 generics).

## Review Focus

- Gate input that is not a TTY, is closed (EOF), has no trailing newline, or is a partial write. Expected: `declined`, temp removed, exit 0, never a hang and never proceed. Pinned in Task 6 and Task 7.
- Manifest with zero files or zero packages. Expected: plan and result still emit with zeros, no chunks, no division by zero. Pinned in Task 7.
- Events restore of a valid but non-existent backup name. Expected: `error`, exit 1, no leftover temp. Pinned in Task 7.
- `clear-cache` target that vanishes or is a symlink between scan and delete. Expected: warning, other targets continue, `freed` counts only successes. Pinned in Task 4.
- Interrupt after extraction started. Expected: `error`, not `cancelled`, state honest. Pinned in Task 7.

---

### Task 1: Global `--yes` flag and capability probe

**Files:**
- Modify: `src/termux_sync/__init__.py` (`build_parser`, handler dispatch in `main`, `OPTIONS`)
- Modify: `termux-sync.py` (copy of the above)
- Test: `tests/test_destructive_events.py` (new)
- Test: `tests/conftest.py` (shared `json_mode` fixture)

**Interfaces:**
- Produces: parser flag `--yes` (`args.yes: bool`).
- Produces: `cmd_delete(cfg, backup_name="", yes=False)`, `cmd_clear_logs(yes=False)`, `cmd_clear_cache(yes=False)`, `cmd_import_config(input_path="", yes=False)`, `cmd_export_config(output_path="", yes=False)`, `cmd_restore(cfg, backup_name="", yes=False)`.
- Produces: `tests/conftest.py::json_mode`.

- [ ] **Step 1: Add the shared fixture and write the failing tests**

Move this fixture into `tests/conftest.py` (keep the existing copy in `tests/test_json_events.py`; a module fixture shadows it harmlessly):

```python
@pytest.fixture
def json_mode(monkeypatch):
    from rich.console import Console

    monkeypatch.setattr(ts, "JSON_EVENTS", True)
    monkeypatch.setattr(ts, "console", Console(stderr=True))
```

Create `tests/test_destructive_events.py` with this header and tests:

```python
import json
import types

import pytest

import termux_sync as ts


def events(capsys):
    out = capsys.readouterr().out
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def test_yes_is_accepted_globally(config_home):
    ts.main(["logs", "--yes"])


def test_help_lists_yes(capsys):
    ts.main(["--help"])
    assert "--yes" in capsys.readouterr().out
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/test_destructive_events.py -v`
Expected: FAIL, `--yes` is an unrecognized argument.

- [ ] **Step 3: Add the parser flag and thread it into the handlers**

Add to `build_parser()`:

```python
parser.add_argument("--yes", action="store_true",
                    help="skip confirmations for delete, clear-logs, clear-cache, import-config and export-config")
```

Add `("-y, --yes", "Skip destructive confirmations")` to `OPTIONS`.

Give the six handler functions the `yes: bool = False` parameter and pass `args.yes` from the dispatch table in `main`. No command uses the value yet.

- [ ] **Step 4: Copy the mirror and run the tests**

Run: `cp src/termux_sync/__init__.py termux-sync.py && pytest tests/test_destructive_events.py -v && pytest -q`
Expected: PASS, existing 336 tests still pass.

- [ ] **Step 5: Commit**

```bash
git add -A
git commit -m "feat(cli): accept a global --yes flag"
```

---

### Task 2: `delete --json-events`

**Files:**
- Modify: `src/termux_sync/__init__.py` (`EVENT_COMMANDS`, `cmd_delete`, new `_cmd_delete_events`, `_require_yes`, `_op_start`)
- Modify: `termux-sync.py`
- Test: `tests/test_destructive_events.py`

**Interfaces:**
- Consumes: `--yes` from Task 1, `clean_text`, `emit`, `get_storage`, `_clean_backup_name`.
- Produces: `_require_yes(command: str, yes: bool) -> None`; emits `error` with `exit_code: 2` and calls `sys.exit(2)` when `yes` is false.
- Produces: `_op_start(command: str, target: str = "", name: str = "", storage: str = "") -> None`; emits a sanitized `start` event with `command` and `target`.
- Produces: `_emit_log(level: str, message: str) -> None`; writes the existing log file entry and, in events mode, emits a sanitized `log` event with the same level (`INFO`, `WARN`, `ERROR`, `TRACE`).
- Produces: `_cmd_delete_events(cfg: dict, backup_name: str, yes: bool) -> None`.
- Produces: `EVENT_COMMANDS` contains `delete`.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_destructive_events.py`:

```python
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


def test_delete_human_yes_skips_prompt(local_cfg, monkeypatch):
    storage = DeleteStorage()
    monkeypatch.setattr(ts, "get_storage", lambda cfg: storage)
    monkeypatch.setattr(ts, "Confirm", types.SimpleNamespace(ask=lambda *a, **k: (_ for _ in ()).throw(AssertionError)))
    ts.cmd_delete(local_cfg, backup_name="b1", yes=True)
    assert storage.deleted == ["b1"]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/test_destructive_events.py -v`
Expected: FAIL, `--json-events` is still rejected for `delete`.

- [ ] **Step 3: Implement the events path**

Add `_require_yes` and `_op_start` next to `emit`:

```python
def _require_yes(command: str, yes: bool) -> None:
    if yes:
        return
    emit("error",
         message=f"{command} needs --yes with --json-events.",
         hint="Re-run with --yes after checking the target.",
         exit_code=2)
    sys.exit(2)


def _op_start(command: str, target: str = "", name: str = "", storage: str = "") -> None:
    emit("start", command=clean_text(command, 40), target=clean_text(target, 200),
         name=clean_text(name, 200), storage=clean_text(storage, 40))


def _emit_log(level: str, message: str) -> None:
    log("WARNING" if level == "WARN" else level, message)
    if JSON_EVENTS:
        emit("log", level=level, message=clean_text(message, 2000))
```

`_emit_log` is the only path for warnings that must reach an events consumer; plain `log()` keeps writing the file as before.

In `cmd_delete`, branch first:

```python
if JSON_EVENTS:
    return _cmd_delete_events(cfg, backup_name, yes)
```

`_cmd_delete_events` order: `_require_yes("delete", yes)`; reject an empty name with `error` and `sys.exit(2)`; clean the name and reject an unsafe one the same way; emit `_op_start("delete", target=name, name=name, storage=str(cfg.get("storage") or ""))`; call `get_storage(cfg).delete_backup(name)`; emit `result` with `ok=True, command="delete", name=name, storage=..., deleted=True`. Let storage exceptions reach `main`, which emits `error` and exits 1.

Add `delete` to `EVENT_COMMANDS`.

- [ ] **Step 4: Copy the mirror and run the tests**

Run: `cp src/termux_sync/__init__.py termux-sync.py && pytest tests/test_destructive_events.py -v && pytest -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add -A
git commit -m "feat(delete): emit json events behind an explicit --yes"
```

---

### Task 3: `clear-logs --json-events`

**Files:**
- Modify: `src/termux_sync/__init__.py` (`EVENT_COMMANDS`, `cmd_clear_logs`, new `_cmd_clear_logs_events`)
- Modify: `termux-sync.py`
- Test: `tests/test_destructive_events.py`

**Interfaces:**
- Consumes: `_require_yes`, `_op_start` from Task 2.
- Produces: `_cmd_clear_logs_events(yes: bool) -> None`.
- Produces: `EVENT_COMMANDS` contains `clear-logs`.

- [ ] **Step 1: Write the failing tests**

```python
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
    assert ts.LOG_FILE.read_text() == ""


def test_clear_logs_events_missing_file(json_mode, config_home, capsys):
    ts.cmd_clear_logs(yes=True)
    payloads = events(capsys)
    assert payloads[-1]["missing"] is True
    assert payloads[-1]["freed"] == 0


def test_clear_logs_human_yes_skips_prompt(config_home, monkeypatch):
    ts.LOG_FILE.write_text("x")
    monkeypatch.setattr(ts, "Confirm", types.SimpleNamespace(ask=lambda *a, **k: (_ for _ in ()).throw(AssertionError)))
    ts.cmd_clear_logs(yes=True)
    assert ts.LOG_FILE.read_text() == ""
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/test_destructive_events.py -k clear_logs -v`
Expected: FAIL, `--json-events` is rejected for `clear-logs`.

- [ ] **Step 3: Implement the events path**

In `cmd_clear_logs`, branch first on `JSON_EVENTS` into `_cmd_clear_logs_events(yes)`. The events path calls `_require_yes("clear-logs", yes)`, emits `_op_start("clear-logs")`, and emits `result` with `ok=True, command="clear-logs", freed=<old size or 0>, missing=<bool>`. In the human path, skip the `Confirm.ask` when `yes` is true. Add `clear-logs` to `EVENT_COMMANDS`.

- [ ] **Step 4: Copy the mirror and run the tests**

Run: `cp src/termux_sync/__init__.py termux-sync.py && pytest tests/test_destructive_events.py -k clear_logs -v && pytest -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add -A
git commit -m "feat(clear-logs): emit json events behind --yes"
```

---

### Task 4: `clear-cache --json-events`

**Files:**
- Modify: `src/termux_sync/__init__.py` (`EVENT_COMMANDS`, `cmd_clear_cache`, new `_cmd_clear_cache_events`)
- Modify: `termux-sync.py`
- Test: `tests/test_destructive_events.py`

**Interfaces:**
- Consumes: `_require_yes`, `_op_start`, `CACHE_TARGETS`, `dir_size`.
- Produces: `_cmd_clear_cache_events(yes: bool) -> None`.
- Produces: `EVENT_COMMANDS` contains `clear-cache`.

- [ ] **Step 1: Write the failing tests**

```python
def test_clear_cache_events_requires_yes(json_mode, tmp_path, monkeypatch, capsys):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "junk").write_text("x")
    monkeypatch.setattr(ts, "CACHE_TARGETS", [("cache", cache)])
    with pytest.raises(SystemExit) as exc:
        ts.cmd_clear_cache()
    assert exc.value.code == 2
    assert (cache / "junk").exists()


def test_clear_cache_events_reports_freed_and_targets(json_mode, tmp_path, monkeypatch, capsys):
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


def test_clear_cache_events_continues_after_failure(json_mode, tmp_path, monkeypatch, capsys):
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


def test_clear_cache_human_yes_selects_all(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "junk").write_text("x")
    monkeypatch.setattr(ts, "CACHE_TARGETS", [("cache", cache)])
    ts.cmd_clear_cache(yes=True)
    assert list(cache.iterdir()) == []
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/test_destructive_events.py -k clear_cache -v`
Expected: FAIL, `--json-events` is rejected for `clear-cache`.

- [ ] **Step 3: Implement the events path**

In `cmd_clear_cache`, branch first into `_cmd_clear_cache_events(yes)`. The events path selects every existing target (no prompts), removes each target's children exactly like the human loop, calls `_emit_log("WARN", ...)` and sets `warnings=True` on a per-target exception, and accumulates `freed` only for successes. Emit `result` with `ok=True, command="clear-cache", freed, targets=<labels of successes>, warnings`. In the human path, `yes=True` selects all existing targets and skips both confirmations. Add `clear-cache` to `EVENT_COMMANDS`.

- [ ] **Step 4: Copy the mirror and run the tests**

Run: `cp src/termux_sync/__init__.py termux-sync.py && pytest tests/test_destructive_events.py -k clear_cache -v && pytest -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add -A
git commit -m "feat(clear-cache): emit json events behind --yes"
```

---

### Task 5: `import-config --json-events` and the two overwrite prompts

**Files:**
- Modify: `src/termux_sync/__init__.py` (`EVENT_COMMANDS`, `cmd_import_config`, new `_cmd_import_config_events`, `cmd_export_config`)
- Modify: `termux-sync.py`
- Test: `tests/test_destructive_events.py`

**Interfaces:**
- Consumes: `_require_yes`, `_op_start`, `load_config`, `save_config`, `short_path`, `clean_text`.
- Produces: `_cmd_import_config_events(input_path: str, yes: bool) -> None`.
- Produces: `EVENT_COMMANDS` contains `import-config`.

- [ ] **Step 1: Write the failing tests**

```python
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


def test_import_config_human_prompt_can_decline(config_home, tmp_path, monkeypatch, capsys):
    source = tmp_path / "cfg.json"
    source.write_text('{"storage": "local"}')
    monkeypatch.setattr(ts.Confirm, "ask", staticmethod(lambda *a, **k: False))
    ts.cmd_import_config(str(source))
    assert not ts.CONFIG_FILE.exists()


def test_export_config_asks_before_overwriting(config_home, tmp_path, monkeypatch, capsys):
    target = tmp_path / "out.json"
    target.write_text("old")
    monkeypatch.setattr(ts.Confirm, "ask", staticmethod(lambda *a, **k: False))
    ts.cmd_export_config(str(target))
    assert target.read_text() == "old"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/test_destructive_events.py -k "import_config or export_config" -v`
Expected: FAIL, no confirmation gate and `--json-events` rejected.

- [ ] **Step 3: Implement**

In `cmd_import_config`, branch first into `_cmd_import_config_events(input_path, yes)`. The events path calls `_require_yes("import-config", yes)`, rejects an empty path with `error`/exit 2, reuses the current validation, applies the merge and save, then emits `result` with `ok=True, command="import-config", target=clean_text(short_path(src), 400)`.

In the human path, insert the overwrite confirmation after validation and before `save_config`; skip it when `yes`.

In `cmd_export_config`, before opening the output file: if it exists and `yes` is false, ask `Confirm.ask("[bold]Overwrite …?[/bold]", default=False)` and return on decline. Add `import-config` to `EVENT_COMMANDS`; leave `export-config` out.

- [ ] **Step 4: Copy the mirror and run the tests**

Run: `cp src/termux_sync/__init__.py termux-sync.py && pytest tests/test_destructive_events.py -v && pytest -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add -A
git commit -m "feat(import-config): confirm overwrites and emit json events"
```

---

### Task 6: Restore primitives

**Files:**
- Modify: `src/termux_sync/__init__.py` (`_read_confirm`, `_chunk_names`, `_throttled`, `extract_archive`, `make_progress`, `_EventProgress`, `LocalStorage.fetch_manifest`, `GDriveStorage.fetch_manifest`, `GitHubStorage.fetch_manifest`)
- Modify: `termux-sync.py`
- Test: `tests/test_restore_events.py` (new)

**Interfaces:**
- Produces: `_read_confirm(max_bytes: int = 4096) -> str | None`; returns `"RESTORE"` or `"CANCEL"` only, `None` for everything else.
- Produces: `_chunk_names(names: list[str], limit: int = 500, budget: int = 48 * 1024) -> list[list[str]]`.
- Produces: `_throttled(callback: Callable[[int, int], None], *, step: int = 100, interval: float = 0.25, clock: Callable[[], float] = time.monotonic) -> Callable[[int, int], None]`; the returned callable forwards at most one call per `step` items or `interval` seconds, and always forwards the final call where `done == total`.
- Produces: `extract_archive(..., on_member: Callable[[int, int], None] | None = None)`; calls `on_member(done, total)` per member.
- Produces: `make_progress(transient=False, percent=False, unit: str | None = None)`; preserves the two existing positional arguments.
- Produces: `<Storage>.fetch_manifest(backup_name: str) -> dict | None` on all three storages.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_restore_events.py` with:

```python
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
        archive = ts.create_archive(termux_tree / "usr" / "etc", tmp_path / "etc.tar.gz", "gz", [], "etc", progress)
    seen = []
    with ts.make_progress() as progress:
        ts.extract_archive(archive, tmp_path / "out", "etc", progress, on_member=lambda done, total: seen.append((done, total)))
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/test_restore_events.py -v`
Expected: FAIL with missing attributes.

- [ ] **Step 3: Implement the primitives**

- `_read_confirm`: read with `sys.stdin.readline(max_bytes + 1)`; return `None` when the line is empty, longer than `max_bytes`, not valid JSON, not a dict, or the `confirm` value is not one of the two exact strings after `.strip()`.
- `_chunk_names`: walk the list, close a chunk at `limit` or when `len(json.dumps(chunk, ensure_ascii=True, separators=(",", ":")).encode())` would exceed `budget`.
- `_throttled`: keep `last` time and last `done`; forward when `done % step == 0`, when the elapsed time exceeds `interval`, or when `done == total`.
- `extract_archive`: add `on_member=None`, materialize `members = tf.getmembers()` once, call `on_member(index, len(members))` after each member completes (including skipped unsafe members).
- `_EventProgress.__init__(self, unit=None)`; `_report` adds `"unit": self.unit`. `make_progress` gains `unit=None` and passes it to `_EventProgress`.
- `fetch_manifest`: local reads `read_manifest(self.root / cleaned)`; GDrive runs `rclone cat <remote>/manifest.json` and parses the JSON; GitHub finds the release with `_get_release_by_tag` and downloads the `manifest.json` asset using the existing `_asset_url`/`_asset_headers`. Return `None` on any error.

- [ ] **Step 4: Copy the mirror and run the tests**

Run: `cp src/termux_sync/__init__.py termux-sync.py && pytest tests/test_restore_events.py -v && pytest -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add -A
git commit -m "feat(restore): add event-mode primitives"
```

---

### Task 7: Restore event orchestration

**Files:**
- Modify: `src/termux_sync/__init__.py` (`cmd_restore`, new `_cmd_restore_events`, `_RESTORE_PHASE`, `main` interrupt handling, `install_packages` progress unit, `EVENT_COMMANDS`)
- Modify: `termux-sync.py`
- Test: `tests/test_restore_events.py`

**Interfaces:**
- Consumes: every primitive from Task 6, plus existing `get_storage`, `get_installed_packages`, `_manifest_shape_ok`, `_backup_size`, `_backup_date`, `extract_archive`, `install_packages`, `sha256`, `read_manifest`, `_clean_backup_name`.
- Produces: `_cmd_restore_events(cfg: dict, backup_name: str, yes: bool) -> None`.
- Produces: module global `_RESTORE_PHASE: str | None`, set to `"protected"` immediately before the first extraction and back to `None` on exit.
- Produces: `EVENT_COMMANDS` contains `restore`.

- [ ] **Step 1: Write the failing tests**

Create a helper in `tests/test_restore_events.py` that runs a real local backup through `termux_tree`/`local_cfg` (mirror `run_backup` from `tests/test_commands.py`), then add:

```python
def test_restore_events_plans_then_restores(termux_tree, local_cfg, json_mode, monkeypatch, capsys):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events
    (termux_tree / "home" / ".bashrc").write_text("tampered\n")
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO('{"confirm":"RESTORE"}\n'))
    ts.cmd_restore(local_cfg, backup_name=backup["name"])
    payloads = events(capsys)
    kinds = [p["event"] for p in payloads]
    assert kinds.index("plan") < kinds.index("verify") < kinds.index("result")
    plan = payloads[kinds.index("plan")]
    assert plan["name"] == backup["name"]
    assert plan["checksums"] == "pending"
    assert plan["archives"]
    result = payloads[-1]
    assert result["ok"] is True
    assert result["restart_required"] is True
    assert (termux_tree / "home" / ".bashrc").read_text() == "alias ll='ls -l'\n"


def test_restore_events_decline_removes_temp(termux_tree, local_cfg, json_mode, monkeypatch, capsys):
    backup = run_backup(local_cfg)
    capsys.readouterr()  # discard backup events
    (termux_tree / "home" / ".bashrc").write_text("tampered\n")
    monkeypatch.setattr(ts.sys, "stdin", io.StringIO('{"confirm":"CANCEL"}\n'))
    ts.cmd_restore(local_cfg, backup_name=backup["name"])
    payloads = events(capsys)
    assert payloads[-1] == {"v": 1, "event": "cancelled", "reason": "declined"}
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


def test_restore_events_requires_name(json_mode, local_cfg, capsys):
    with pytest.raises(SystemExit) as exc:
        ts.cmd_restore(local_cfg)
    assert exc.value.code == 2
    assert events(capsys)[-1]["exit_code"] == 2


def test_restore_events_rejects_yes(json_mode, local_cfg, capsys):
    with pytest.raises(SystemExit) as exc:
        ts.cmd_restore(local_cfg, backup_name="b1", yes=True)
    assert exc.value.code == 2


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


def test_restore_events_missing_backup(termux_tree, local_cfg, json_mode, monkeypatch, capsys):
    with pytest.raises(SystemExit) as exc:
        ts.cmd_restore(local_cfg, backup_name="nope")
    assert exc.value.code == 1
    assert events(capsys)[-1]["event"] == "error"
    assert not (ts._tmp_root() / "restore_nope").exists()


def test_restore_interrupt_after_extraction_is_error(json_mode, config_home, monkeypatch, capsys):
    monkeypatch.setattr(ts, "_RESTORE_PHASE", "protected")
    monkeypatch.setattr(ts, "load_config", lambda: dict(ts.DEFAULT_CONFIG))
    monkeypatch.setattr(ts, "cmd_restore", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(SystemExit) as exc:
        ts.main(["restore", "--name", "b1"])
    assert exc.value.code == 1
    assert events(capsys)[-1]["event"] == "error"
```

The interrupt test relies on `main`'s dispatch lambda resolving `cmd_restore` through the module global at call time.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/test_restore_events.py -v`
Expected: FAIL, restore rejects `--json-events` or ignores the gate.

- [ ] **Step 3: Implement `_cmd_restore_events`**

`cmd_restore` branches first:

```python
if JSON_EVENTS:
    return _cmd_restore_events(cfg, backup_name, yes)
```

The orchestrator follows this order:

1. Reject `yes` and an empty name with `error`/exit 2.
2. Clean and validate the name; unsafe names are `error`/exit 2.
3. Create `tmp_dir = _tmp_root() / f"restore_{name}"` and `tmp_dir.mkdir(parents=True, exist_ok=True)`. Wrap steps 4-12 in `try/finally`; in `finally`, remove `tmp_dir` when the run did not reach the cleanup stage, so every failure and interrupt leaves no temp.
4. `_op_start("restore", target=name, name=name, storage=cfg["storage"])`, then set `_RESTORE_PHASE = "metadata"`.
5. `metadata` stage start. `storage = get_storage(cfg)`. Fetch the manifest with `storage.fetch_manifest(name)`. On `None`, call `_emit_log("WARN", ...)`, run the `download` stage, and `read_manifest(tmp_dir)`. Validate with `_manifest_shape_ok`; invalid emits `error` and exits 1. `metadata` complete.
6. Build the diff: `installed = get_installed_packages()`; `backup_pkgs = [clean_text(p, 200) for p in manifest.get("packages", []) if isinstance(p, str)]`; if `installed` is empty set `diff_available=False`, else compute the three sets and counts.
7. Emit `plan` with `clean_text` on every string, `versions={"backup": ..., "current": VERSION}`, `archives=[clean_text(info["archive"], 200) ...]`, `size=_backup_size(manifest)`, `checksums="pending"`.
8. Emit `package_diff` chunks with `_chunk_names` for each non-empty category.
9. Write `Type RESTORE to continue: ` to `sys.stderr` and flush, then `_read_confirm()`. Anything other than `"RESTORE"` emits `cancelled` reason `declined` and returns.
10. In the normal path, run the `download` stage (`storage.download(name, tmp_dir, make_progress(unit="bytes"))`). In the fallback path the stage already ran before `plan`; do not emit it again. Run `verify`: for each manifest file, apply the existing safe-name check, `sha256`, and emit `verify` with `ok`/`failed`; on any failure emit `error` and exit 1. Set `_RESTORE_PHASE = "protected"` before extraction.
11. For `home`, `usr_etc`, `usr_lib`: if the key is absent emit `extract:<key>` `skipped`; otherwise stage start, `extract_archive(..., on_member=_throttled(...))` with a callback that emits `progress` unit `items`, stage complete on success or failed + `archives_failed` + `_emit_log("WARN", ...)` on exception (continue).
12. `packages` stage with `install_packages(backup_pkgs, console)`; change that function's `make_progress` call to `make_progress(transient=True, percent=True, unit="packages" if JSON_EVENTS else None)`. `cleanup` stage removes `tmp_dir`. Emit `result` with the fields from the spec, `duration_ms` measured with `time.monotonic()`, `warnings=bool(archives_failed or packages_failed)`, `restart_required=True`. Set `_RESTORE_PHASE = None`.

Wrap step 11's section in `try/except BaseException` only to reset `_RESTORE_PHASE`; re-raise.

Update `main`'s `KeyboardInterrupt` handler:

```python
except KeyboardInterrupt:
    if JSON_EVENTS and _RESTORE_PHASE == "protected":
        emit("error",
             message="Restore interrupted after extraction started; the environment may be partial.",
             hint="Check the restore result and rerun if needed.",
             exit_code=1)
        sys.exit(1)
    emit("cancelled", reason="user" if _RESTORE_PHASE else "interrupted")
    _abort()
```

Add `restore` to `EVENT_COMMANDS`.

- [ ] **Step 4: Copy the mirror and run the tests**

Run: `cp src/termux_sync/__init__.py termux-sync.py && pytest tests/test_restore_events.py -v && pytest -q`
Expected: PASS. If the local restore copies archives, the test must still see the original file content unchanged on decline and checksum failure.

- [ ] **Step 5: Commit**

```bash
git add -A
git commit -m "feat(restore): stream plan, confirmation and progress events"
```

---

### Task 8: Protocol docs, changelog and full verification

**Files:**
- Modify: `docs/json-events.md`
- Modify: `README.md`
- Modify: `CHANGELOG.md`
- Modify: `termux-sync.py` (final mirror copy)

**Interfaces:**
- Consumes: the completed implementation from Tasks 1-7.

- [ ] **Step 1: Update the protocol document**

In `docs/json-events.md`:

- Extend the availability table with `restore`, `delete`, `clear-logs`, `clear-cache`, `import-config`; keep `export-config` and the rest as unsupported.
- Document the optional `start` fields `command` and `target`.
- Add sections for `plan`, `package_diff`, `verify`, `progress.unit`, the restore `result`, and the destructive `result` shapes, copying the tables and examples from the spec.
- Document the stdin confirmation lines, the 4 KiB limit, the `declined`/`user`/`interrupted` reasons, and the protected-phase error.
- Add the exit-code list: 0, 1, 2, 130.
- Leave the five existing guarantees unchanged.

- [ ] **Step 2: Update README and CHANGELOG**

- `README.md` events section: list the new commands and `--yes`.
- `CHANGELOG.md` under `[Unreleased]` → `Added`: the restore cockpit events, destructive `--yes`/events, and the two new overwrite prompts.

- [ ] **Step 3: Run the full verification**

Run:

```bash
cp src/termux_sync/__init__.py termux-sync.py
cmp src/termux_sync/__init__.py termux-sync.py
ruff check src tests
mypy
pytest -q
```

Expected: `cmp` exits 0, ruff and mypy clean, the whole suite passes (existing 336 plus the new tests).

- [ ] **Step 4: Commit**

```bash
git add -A
git commit -m "docs(json-events): document restore and destructive events"
```

---

## Self-Review

- Spec coverage: restore plan/diff/verify/progress/result → Task 7; destructive commands → Tasks 2-5; confirmation model and exit codes → Tasks 1-5 and 7; sanitization/redaction reuse → Global Constraints and every emit call; docs → Task 8.
- Type consistency: `_require_yes(command, yes)`, `_op_start(...)`, `_read_confirm() -> str | None`, `_chunk_names(...)`, `_throttled(...)`, `fetch_manifest(...) -> dict | None` are defined once and consumed under the same names.
- Review Focus: gate edge cases pinned in Task 6; zero-file/zero-package plan in Task 7; missing backup in Task 7; cache race in Task 4; protected interrupt in Task 7.
