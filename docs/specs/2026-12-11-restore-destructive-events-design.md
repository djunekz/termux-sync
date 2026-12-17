# Restore and Destructive Commands — JSON Events Design

Date: 2026-12-11
Status: Approved for implementation
Branch: `feat/restore-events`
Depends on: `docs/json-events.md`, protocol `v: 1`

## Context

`--json-events` shipped for `list`, `logs` and `backup`. Every other command is
still interactive: Rich prompts on stdout, no machine-readable progress, and no
way for another program to confirm a destructive action.

Restore is the largest gap. The TUI already has an approved restore cockpit
design (`termux-sync-tui: docs/specs/2026-11-21-restore-cockpit-design.md`) and
already parses `plan`, `package_diff` and `verify`. It also probes for `--yes`
by running `termux-sync logs --yes` and passing `--yes` to `delete`,
`clear-cache`, `clear-logs` and `import-config`. None of that exists in the CLI
yet.

This milestone implements the restore cockpit contract and makes the
destructive commands confirmable and scriptable without ever asking Rich to
prompt into a protocol stream.

## Goals

- Show a restore plan before any file is overwritten.
- Require an explicit confirmation before extraction starts.
- Stream download, verification, extraction and package progress as events.
- Report partial failures honestly as warnings, never as clean success.
- Make `delete`, `clear-logs`, `clear-cache` and `import-config` accept
  `--yes` and emit events for other programs.
- Refuse unattended destructive work without `--yes`.
- Sanitize every string from storage, a manifest, a log or a subprocess.
- Keep secrets out of events, including configured tokens and passwords.
- Preserve the human CLI, except for two new confirmations described below.

## Non-goals

- No new event kinds and no protocol version bump. All additions are fields
  inside `v: 1`.
- No `--yes` bypass for the restore plan gate.
- No manifest or archive format change.
- No package uninstall and no pruning of device-only packages.
- No automatic Termux restart.
- No events for `setup`, `schedule`, `daemon`, `status` or `check`.
- No file-level diff of archive contents.

## Command matrix

| Command         | `--yes`                                      | `--json-events`                  |
| --------------- | -------------------------------------------- | -------------------------------- |
| `restore`       | accepted, never bypasses the typed gate      | yes, full cockpit                |
| `delete`        | skips the prompt                             | yes, requires `--yes`            |
| `clear-logs`    | skips the prompt                             | yes, requires `--yes`            |
| `clear-cache`   | selects all targets and skips both prompts   | yes, requires `--yes`            |
| `import-config` | skips the overwrite prompt                   | yes, requires `--yes`            |
| `export-config` | skips the overwrite prompt                   | no                               |
| `logs`          | accepted and ignored, for the capability probe | already shipped                |

`--yes` is a global parser flag. Commands where it means nothing accept it and
continue, so `termux-sync logs --yes` exits `0`.

## Confirmation model

1. No `--json-events`, no `--yes`: the current Rich prompts are used.
2. `--yes`: skip prompts for `delete`, `clear-logs`, `clear-cache`,
   `import-config` and `export-config`. Never touches restore.
3. `--json-events` on a destructive command without `--yes`: emit `error`,
   exit `2`, change nothing. Unattended deletion is opt-in.
4. `--json-events` on restore: emit `plan` and the diff chunks, then block on
   one line of stdin.
   - `{"confirm":"RESTORE"}` after trimming surrounding whitespace and
     case-sensitive: proceed.
   - `{"confirm":"CANCEL"}`, EOF, malformed JSON, a non-object, a missing
     `confirm` field, or a line over 4 KiB: emit `cancelled` reason
     `declined`, remove temporary files, exit `0`.
5. Restore never treats `--yes` as the gate. `restore --json-events --yes`
   emits `error` and exits `2`; the typed confirmation is the only path.

The gate reads exactly one line from stdin. There is no timeout; the consumer
owns cancellation and cancels by signal. Before blocking, a short prompt is
written to stderr only (`Type RESTORE to continue:`), so a human running the
CLI still sees instructions while stdout stays protocol only.

## Protocol additions

All fields are additive inside `v: 1`. Consumers already ignore unknown fields
and unknown event kinds. The guarantees in `docs/json-events.md` continue to
hold: stdout is protocol only, one object per line, `ensure_ascii=True`,
escaping of U+2028/U+2029, terminal and bidi stripping, secret redaction, and
the best-effort BrokenPipe shutdown.

### `start`

Gains two optional fields:

| Field     | Type   | Meaning                                        |
| --------- | ------ | ---------------------------------------------- |
| `command` | string | Command name, for example `restore` or `delete`. |
| `target`  | string | Primary target, for example the backup name.   |

`name` and `storage` keep their current meaning. Restore emits both `name` and
`target` with the same backup name.

### `plan`

Restore only. Emitted after the manifest is read and before the confirmation
gate. Checksums have not run yet.

```json
{"v":1,"event":"plan","name":"termux_backup_20261210_041500","date":"2026-12-10T04:15:00","label":"before-upgrade","storage":"local","versions":{"backup":"1.3.10","current":"1.3.11"},"packages":1947,"to_install":120,"already_installed":1827,"device_only":210,"diff_available":true,"archives":["home.tar.gz","usr_etc.tar.gz"],"size":23940169772,"checksums":"pending"}
```

| Field             | Type    | Meaning                                              |
| ----------------- | ------- | ---------------------------------------------------- |
| `name`            | string  | Backup name.                                         |
| `date`            | string  | Manifest date.                                       |
| `label`           | string  | User label, empty when unset.                        |
| `storage`         | string  | `local`, `gdrive` or `github`.                       |
| `versions`        | object  | `backup` and `current` CLI versions.                 |
| `packages`        | number  | Packages recorded in the manifest.                   |
| `to_install`      | number  | Absent when the diff is unavailable.                 |
| `already_installed` | number | Absent when the diff is unavailable.                |
| `device_only`     | number  | Absent when the diff is unavailable.                 |
| `diff_available`  | bool    | False when the installed package list cannot be read. |
| `archives`        | array   | Archive names, sanitized.                            |
| `size`            | number  | Total archive size in bytes.                         |
| `checksums`       | string  | `pending` at plan time.                              |

### `package_diff`

Restore only. Emitted between `plan` and the gate.

```json
{"v":1,"event":"package_diff","category":"to_install","part":1,"parts":2,"packages":["pkg-a","pkg-b"]}
```

- Categories: `to_install`, `already_installed`, `device_only`.
- `part` is one-based; `parts` is the number of chunks in that category.
- At most 500 package names per chunk, and a chunk closes early once its
  encoded size approaches 48 KiB. Every emitted line stays under 64 KiB even
  if a name is pathologically long.
- Names are sorted for deterministic output.
- When `diff_available` is false, no chunks are emitted.

The diff is informational. Restore reinstalls every package from the manifest,
including already-installed ones, and never uninstalls device-only packages.

### `verify`

Restore only. Emitted once per archive after confirmation and before extraction.

```json
{"v":1,"event":"verify","state":"ok","details":"home.tar.gz a1b2c3d4e5f6"}
```

| Field     | Type   | Meaning                                  |
| --------- | ------ | ---------------------------------------- |
| `state`   | string | `ok` or `failed`.                        |
| `details` | string | Sanitized archive name and short digest. |

Any `failed` verify aborts the restore before extraction.

### `progress` unit

`progress` gains optional `unit`:

| Value      | Used by                          |
| ---------- | -------------------------------- |
| `bytes`    | download, archive reading        |
| `items`    | extraction                       |
| `packages` | package reinstall                |

Missing `unit` keeps its current meaning: unspecified units.

### `result` for restore

```json
{"v":1,"event":"result","ok":true,"name":"termux_backup_20261210_041500","size":23940169772,"verified":true,"packages":1947,"packages_installed":1940,"packages_failed":["pkg-x"],"archives":3,"archives_failed":[],"warnings":true,"restart_required":true,"duration_ms":812345}
```

| Field               | Type           | Meaning                                  |
| ------------------- | -------------- | ---------------------------------------- |
| `ok`                | bool           | Always true for `result`.                |
| `name`              | string         | Backup name.                             |
| `size`              | number         | Total size in bytes.                     |
| `verified`          | bool           | True when every checksum matched.        |
| `packages`          | number         | Packages in the manifest.                |
| `packages_installed`| number         | Packages reinstalled successfully.       |
| `packages_failed`   | array          | Packages that failed, sanitized.         |
| `archives`          | number         | Archives extracted successfully.         |
| `archives_failed`   | array          | Archives that failed, sanitized.         |
| `warnings`          | bool           | True when any failure was tolerated.     |
| `restart_required`  | bool           | Always true for restore.                 |
| `duration_ms`       | number         | Wall-clock duration.                     |

Exit code is `0` when the restore completes, including partial completion with
`warnings: true`.

### `result` for destructive commands

```json
{"v":1,"event":"result","ok":true,"command":"delete","name":"termux_backup_1","storage":"github","deleted":true}
{"v":1,"event":"result","ok":true,"command":"clear-logs","freed":20480,"missing":false}
{"v":1,"event":"result","ok":true,"command":"clear-cache","freed":1073741824,"targets":["~/.cache","~/.npm"],"warnings":false}
{"v":1,"event":"result","ok":true,"command":"import-config","target":"~/config-export.json"}
```

| Command         | Extra fields                                  |
| --------------- | --------------------------------------------- |
| `delete`        | `name`, `storage`, `deleted`                  |
| `clear-logs`    | `freed`, `missing`                            |
| `clear-cache`   | `freed`, `targets`, `warnings`                |
| `import-config` | `target`                                      |

`targets` holds the human labels of the cleared cache directories, not raw
paths. Per-target failures emit a `log` WARNING and set `warnings: true`;
remaining targets still run. `import-config` rejects non-object JSON and skips
values containing `REDACTED`, matching the current behavior.

### `cancelled`

| Reason        | When                                             |
| ------------- | ------------------------------------------------ |
| `declined`    | Restore gate received CANCEL, EOF or bad input.  |
| `user`        | SIGINT before extraction started.                |
| `interrupted` | Ctrl+C anywhere else.                            |

An interrupt after extraction starts is not reported as `cancelled`. It emits
`error` with message `Restore interrupted after extraction started; the
environment may be partial.`, exit `1`.

## Restore pipeline

`start` → `metadata` → [`download` only when the manifest could not be
fetched without it] → `plan` → `package_diff` → gate → [`download` when
archives are not local yet] → `verify` → `extract:*` → `packages` → `cleanup` →
`result`.

1. `--name` is required in events mode. A missing name emits `error`, exit `2`.
   Human mode keeps its interactive picker.
2. `metadata`: resolve the backup and fetch only `manifest.json`. All three
   current backends can do this without the archives: local reads the backup
   directory, GitHub reuses the manifest asset fetch already used by
   `list_backups`, and GDrive uses `rclone cat` on the backup's
   `manifest.json`, matching `list_backups`. Each backend gets a
   `fetch_manifest(name)` method.
3. If a backend cannot fetch a manifest, or the fetch fails, fall back to
   downloading the backup first, emit `download` before `plan`, emit a `log`
   WARNING about the fallback, and reuse the downloaded files after
   confirmation. Never download twice.
4. An invalid or unsafe manifest emits `error` before `plan`. Nothing is
   overwritten.
5. Diff: compare the manifest package list with `get_installed_packages()`.
   Empty installed list means `diff_available: false`, counts omitted, no
   chunks. Otherwise compute the three categories.
6. `plan` is emitted with the counts and `checksums: "pending"`, the chunks
   follow, and then the gate blocks.
7. After `RESTORE`, verification always runs, including local backups.
   Mismatch or missing checksum emits `verify` `failed`, then `error`, cleans
   temporary files, and never extracts. Events mode does not offer
   "continue anyway".
8. Extraction reuses the existing safety checks: safe archive name, known
   manifest key, expected top-level directory. A refused or failed archive is
   recorded in `archives_failed`, logged, and the remaining archives continue.
9. `packages` reinstalls the manifest package list. Failures collect into
   `packages_failed`; the run continues.
10. `cleanup` removes the temporary directory.
11. `result` is emitted with counts, warning state and duration.

### Stages and weights

| id              | label    | weight |
| --------------- | -------- | -----: |
| `metadata`      | Metadata | 2      |
| `download`      | Download | 25     |
| `verify`        | Verify   | 15     |
| `extract:home`  | Home     | 20     |
| `extract:usr_etc` | Config | 5      |
| `extract:usr_lib` | Libs   | 5      |
| `packages`      | Packages | 28     |
| `cleanup`       | Cleanup  | 5      |

Every stage in the table is announced. A stage that will not run, such as an
`extract:*` key missing from the manifest, or `download` when the manifest
fallback already fetched the archives, is emitted with `state: "skipped"`.
Restore still copies local archives into the temporary restore directory, so
`download` runs in the normal local path. Consumers remove skipped stages and
normalize the remaining weights; the TUI already does this, so omitting a
stage would leave its prebuilt entry pending forever. `index` and `total`
refer to the full table.

`extract:<key>` is emitted for each extractable manifest key. The TUI restore
spec's table lists `home` and `usr_etc`; its parser appends unknown stage ids,
so `extract:usr_lib` is tolerated. The TUI table should add that row before it
consumes this protocol, and give it the matching weight. The weights sum to
105 with `usr_lib` added; consumers normalize over non-skipped stages, so the
sum need not be 100.

### Progress

- Download reports bytes.
- Verification reports archives processed as items.
- Extraction reports member count as items, throttled to one update per 100
  members or per 0.25 seconds, because a 22 GB archive can hold hundreds of
  thousands of members. `extract_archive` gains an optional counter for this;
  no per-file callback exists today.
- Package reinstall reports packages.

## Destructive commands

All four emit `start`, then `result` or `error`. Single-step operations do not
emit `stage` events.

### `delete`

- Events mode requires `--yes`; without it, `error`, exit `2`.
- Validate a safe single path component before touching storage.
- Delete through the existing `storage.delete_backup`.
- Failure emits `error`, exit `1`.

### `clear-logs`

- Events mode requires `--yes`.
- Missing file: `result` with `missing: true`, `freed: 0`.
- Otherwise record the size, truncate, emit `freed` with the old size.

### `clear-cache`

- Events mode requires `--yes`.
- `--yes` selects every existing target; human mode keeps the numbered
  selection unless `--yes` is present.
- Each target is removed with the existing code. A failure logs WARNING,
  continues, and sets `warnings: true`.
- `freed` counts only successful removals.

### `import-config`

- Events mode requires `--yes`.
- Validate an existing file, valid JSON and an object at the top level.
- Skip string values containing `REDACTED`.
- Merge over the existing config, normalize compression, save with mode `0600`.
- Emit the shortened sanitized path as `target`.

## Human-mode changes

Two confirmations are added because the rule is explicit confirmation before
anything is overwritten:

1. `import-config` currently overwrites `config.json` with no prompt. It gains
   a confirm prompt, skipped by `--yes`.
2. `export-config` silently overwrites an existing file. It gains a prompt only
   when the target exists, skipped by `--yes`.

Both are the only intentional behavior changes on the human path. `restore`,
`delete`, `clear-logs` and `clear-cache` keep their current prompts when
neither flag is used.

## Implementation notes

- `cmd_restore` keeps its current human orchestration. A separate
  `_cmd_restore_events(cfg, backup_name)` orchestrates the event path using the
  same primitives (`get_storage`, manifest helpers, `extract_archive`,
  `install_packages`), so the human path is not rewritten.
- `_read_confirm()` reads one bounded line from `sys.stdin`, parses a JSON
  object, and returns the trimmed string value or `None` on any problem.
- Command handlers take `yes: bool = False`. `main` passes `args.yes`.
- `EVENT_COMMANDS` gains `restore`, `delete`, `clear-logs`, `clear-cache` and
  `import-config`.
- `--yes` is added to the parser, to `OPTIONS`, and to the examples.
- `_require_yes(command)` emits the `error` event and exits `2` before any
  destructive work.
- A module-level restore phase flag tells `main`'s `KeyboardInterrupt` handler
  whether to emit `cancelled` (`user` before extraction) or `error`
  (after extraction started). `declined` comes from the gate itself.
- Every emitted string passes through `clean_text` or `clean_note`; storage
  text, manifest fields, package names, archive names, paths and error strings
  are all untrusted.
- A BrokenPipe during the gate or any stage disables event emission and lets
  the command finish. The existing `emit` behavior is reused.
- `src/termux_sync/__init__.py` and `termux-sync.py` stay byte-identical.

## Testing

Restore:

- `plan` after a manifest-only fetch for local, GitHub and GDrive fakes; the
  fallback path through a storage without `fetch_manifest` (`download` before
  `plan`, `log` warning, no second download).
- Diff set algebra; unavailable diff when `dpkg` yields nothing; 500-name
  chunking; every emitted line under 64 KiB.
- Gate: exact `RESTORE`, surrounding whitespace, lowercase rejected, partial
  rejected, `CANCEL`, EOF, malformed JSON, non-object, missing field, oversize
  line.
- Checksum failure emits `verify failed` and `error`, and extraction is never
  called.
- Partial extraction and partial package install produce `warnings: true` with
  populated failure lists.
- `cancelled` reasons `declined`, `user` and `interrupted`.
- Interrupt after extraction starts produces `error`, not `cancelled`.
- Hostile manifest fields and error text: ESC/OSC sequences, control
  characters, bidi overrides, U+2028/U+2029, embedded newlines.
- Configured `github_token` and `encrypt_password` redacted, including a classic
  40-hex token inside an `x-access-token:...@` URL, and nothing leaks to stdout.
- Closed stdout pipe before and after the gate: no traceback, command finishes.

Destructive:

- Each command refuses without `--yes` in events mode, exits `2`, and changes
  nothing.
- `delete` rejects unsafe names.
- `clear-logs` missing file.
- `clear-cache` per-target failure continues and reports warnings.
- `import-config` rejects non-object JSON and skips `REDACTED` values.
- `export-config` prompts only for an existing target.
- `logs --yes` exits `0`, preserving the capability probe.

General:

- `ruff check src tests`, `mypy`, full `pytest` suite, and
  `cmp src/termux_sync/__init__.py termux-sync.py`.
- Existing tests pass unchanged, except the two new confirmation tests.

## Acceptance criteria

- Human CLI behavior is unchanged except for the two new confirmations.
- `plan` appears before any file is overwritten.
- No extraction happens without an accepted `RESTORE`.
- A failed checksum always prevents extraction.
- Partial failures are reported with `warnings: true`, never as clean success.
- Every destructive command requires `--yes` in events mode and changes
  nothing without it.
- No secret appears in events, logs or error output.
- Storage, manifest and subprocess text is sanitized on every emitted string.
- The restore event stream is parseable by the TUI parser and by
  `splitlines()`.
- A closed consumer pipe never turns into a traceback.
- `termux-sync.py` is byte-identical to `src/termux_sync/__init__.py`.
- All checks pass.

## Rollout

- Branch `feat/restore-events` from `main` at `8bdc879`.
- Additive protocol, documented before the TUI consumes it.
- No version bump in this pull request; release happens separately.
- No PyPI or `tsctl` change in this milestone.
