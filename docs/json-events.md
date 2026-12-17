# JSON event protocol

`termux-sync` can describe an operation to another program instead of to a
terminal. With `--json-events`, stdout carries one JSON object per line and
nothing else, so a reader can parse it without filtering out panels, spinners
or colour. Human-readable output is unchanged in content, but it moves to
stderr.

The flag is additive. Without it, every command behaves exactly as before,
except two new overwrite prompts in human mode: `import-config` confirms before
replacing `config.json`, and `export-config` confirms before overwriting an
existing file. `--yes` skips both.

## Availability

| Command         | `--json-events`      |
| --------------- | -------------------- |
| `list`          | yes                  |
| `logs`          | yes                  |
| `backup`        | yes                  |
| `restore`       | yes                  |
| `delete`        | yes, requires `--yes` |
| `clear-logs`    | yes, requires `--yes` |
| `clear-cache`   | yes, requires `--yes` |
| `import-config` | yes, requires `--yes` |
| `export-config` | no                   |
| others          | not yet              |

Using the flag with an unsupported command exits with status `2` and a message
on stderr. Nothing is written to stdout in that case.

The destructive commands (`delete`, `clear-logs`, `clear-cache`,
`import-config`) refuse events mode without `--yes`: they emit an `error` event
and exit `2` before changing anything. `restore` accepts the global `--yes`
flag, but in events mode it refuses it, because the typed confirmations on
stdin are the gates. Commands where `--yes` means nothing accept and ignore
it, so `logs --yes` still exits `0`.

## Envelope

Every line is a complete JSON object with at least:

| Field   | Type   | Meaning                                     |
| ------- | ------ | ------------------------------------------- |
| `v`     | number | Protocol version. Currently `2`.            |
| `event` | string | Event kind, see below.                      |

Consumers must ignore unknown fields and unknown event kinds so later
additions do not break them. A `v` greater than the version the consumer
knows means the producer is newer and the consumer should stop and report an
unsupported protocol rather than guess.

## Events

### `start`

The operation began. Emitted by `backup`, `restore` and the destructive
commands. Destructive commands emit it only after `--yes` and target validation
have passed; a refusal emits just an `error`.

```json
{"v":2,"event":"start","command":"restore","target":"termux_backup_20261210_041500","name":"termux_backup_20261210_041500","storage":"github"}
```

| Field     | Type   | Meaning                                                        |
| --------- | ------ | -------------------------------------------------------------- |
| `name`    | string | Backup name, empty when the command has none.                  |
| `storage` | string | `local`, `gdrive` or `github`, empty when unset.                |
| `command` | string | Optional. Command name, for example `restore` or `delete`.     |
| `target`  | string | Optional. Primary target, for example a backup name, a log path or a config path. |

`command` and `target` are optional additions; consumers must tolerate their
absence. `backup` emits only `name` and `storage`. Restore and the destructive
commands always emit all four fields, using an empty string when a field does
not apply: `target` holds the backup name for `restore` and `delete`, the log
path for `clear-logs`, the shortened config path for `import-config`, and is
empty for `clear-cache`; `name` and `storage` are set by `restore` and `delete`
and empty for the other destructive commands. Restore emits `name` and
`target` with the same backup name.

### `backup`

One entry of the backup list. Emitted by `list`, once per backup, before the
final `result`.

```json
{"v":2,"event":"backup","name":"termux_backup_20261210_041500","date":"2026-12-10T04:15:00","label":"before-upgrade","packages":1947,"size":23940169772,"version":"1.3.10","compression":"GZ"}
```

| Field         | Type   | Meaning                                        |
| ------------- | ------ | ---------------------------------------------- |
| `name`        | string | Backup name.                                   |
| `date`        | string | ISO-8601 timestamp from the manifest.          |
| `label`       | string | User label, empty when unset.                  |
| `packages`    | number | Number of recorded packages.                   |
| `size`        | number | Total archive size in bytes, `0` when unknown. |
| `version`     | string | `termux-sync` version that wrote the backup.   |
| `compression` | string | `GZ`, `BZ2`, `XZ`, or empty when unset.        |

An entry with an unsafe name is skipped, the same way the interactive list
refuses to display it.

### `plan`

Restore only. Emitted after the manifest is read and before the confirmation
gates. Checksums have not run yet.

```json
{"v":2,"event":"plan","name":"termux_backup_20261210_041500","date":"2026-12-10T04:15:00","label":"before-upgrade","storage":"local","versions":{"backup":"1.3.10","current":"1.3.11"},"packages":1947,"to_install":120,"already_installed":1827,"device_only":210,"diff_available":true,"archives":["home.tar.gz","usr_etc.tar.gz"],"size":23940169772,"checksums":"pending"}
```

| Field               | Type   | Meaning                                               |
| ------------------- | ------ | ----------------------------------------------------- |
| `name`              | string | Backup name.                                          |
| `date`              | string | Manifest date.                                        |
| `label`             | string | User label, empty when unset.                         |
| `storage`           | string | `local`, `gdrive` or `github`.                        |
| `versions`          | object | `backup` and `current` CLI versions.                  |
| `packages`          | number | Packages recorded in the manifest.                    |
| `to_install`        | number | Absent when the diff is unavailable.                  |
| `already_installed` | number | Absent when the diff is unavailable.                  |
| `device_only`       | number | Absent when the diff is unavailable.                  |
| `diff_available`    | bool   | False when the installed package list cannot be read. |
| `archives`          | array  | Archive names, sanitized.                             |
| `size`              | number | Total archive size in bytes.                          |
| `checksums`         | string | `pending` at plan time.                               |

### `package_diff`

Restore only. Emitted between `plan` and the first gate.

```json
{"v":2,"event":"package_diff","category":"to_install","part":1,"parts":2,"packages":["pkg-a","pkg-b"]}
```

- Categories: `to_install`, `already_installed`, `device_only`.
- `part` is one-based; `parts` is the number of chunks in that category.
- At most 500 package names per chunk, and a chunk closes early once its encoded
  size approaches 48 KiB. Every emitted line stays under 64 KiB even if a name
  is pathologically long.
- Names are sorted for deterministic output.
- When `diff_available` is false, no chunks are emitted.

The diff is informational. Restore reinstalls every package from the manifest,
including already-installed ones, and never uninstalls device-only packages.

### Restore confirmation gates

Restore requires `--name` in events mode: a missing name emits `error` and
exits `2`. The human path keeps its interactive picker.

Restore has two confirmation gates. Both read exactly one line from stdin. A
short prompt is written to stderr only, so a human running the CLI sees
instructions while stdout stays protocol only. There is no timeout; the
consumer owns cancellation and cancels by signal.

#### First gate: RESTORE

After `plan` and the `package_diff` chunks, restore prompts
`Type RESTORE to continue:` and waits for a JSON object with a `confirm`
field:

```json
{"confirm":"RESTORE"}
```

- `RESTORE`, after trimming surrounding whitespace and matching
  case-sensitively, proceeds with verification and the auto-run check.
- `CANCEL`, `AUTORUN`, EOF, malformed JSON, a non-object, a missing `confirm`
  field, or a line over 4 KiB emits `cancelled` with reason `declined`,
  removes temporary files and exits `0`.

#### Second gate: AUTORUN

After verification, restore emits the `autorun` event. When its `files` array
is non-empty, restore prompts `Type AUTORUN to replace these files:` and waits
for a second JSON line:

```json
{"confirm":"AUTORUN"}
```

- `AUTORUN`, after trimming surrounding whitespace and matching
  case-sensitively, proceeds with extraction.
- `CANCEL`, `RESTORE`, EOF, malformed JSON, a non-object, a missing `confirm`
  field, or a line over 4 KiB emits `cancelled` with reason `declined`,
  removes temporary files and exits `0` before anything is extracted.
- When `autorun.files` is empty, the second gate is skipped.

### `verify`

Restore only. Emitted once per archive after confirmation and before
extraction.

```json
{"v":2,"event":"verify","state":"ok","details":"home.tar.gz a1b2c3d4e5f6"}
```

| Field     | Type   | Meaning                                  |
| --------- | ------ | ---------------------------------------- |
| `state`   | string | `ok` or `failed`.                        |
| `details` | string | Sanitized archive name and short digest. |

Any `failed` verify aborts the restore before extraction.

### `autorun`

Restore only. Emitted once after verification and before extraction. Lists
the files in the backup that run automatically: shell startup files, SSH
authorized keys and config, Termux boot scripts, apt config and hooks, and
`$PREFIX/etc` profile files.

```json
{"v":2,"event":"autorun","files":["~/.bashrc","$PREFIX/etc/apt/apt.conf.d/99x"]}
```

| Field   | Type  | Meaning                                                        |
| ------- | ----- | -------------------------------------------------------------- |
| `files` | array | Sanitized paths prefixed with `~/` for home or `$PREFIX/etc/`. |

The event is always emitted; `files` is empty when none were found. A non-empty
list requires the `AUTORUN` confirmation gate before extraction.

### `stage`

A step of a multi-step operation moves state. Emitted by `backup` and
`restore`.

```json
{"v":2,"event":"stage","id":"archive","label":"Archiving directories","state":"start","index":2,"total":4}
```

| Field   | Type   | Meaning                                              |
| ------- | ------ | ---------------------------------------------------- |
| `id`    | string | Stable stage id, see below.                           |
| `label` | string | Human-readable stage name.                           |
| `state` | string | `start`, `complete`, `failed` or `skipped`.          |
| `index` | number | One-based position in the stage list.                |
| `total` | number | Number of stages.                                    |

`backup` uses the stage ids `packages`, `archive`, `manifest` and `upload`.

A restore that reaches extraction announces every stage in this table:

| id                | label    | weight |
| ----------------- | -------- | -----: |
| `metadata`        | Metadata | 2      |
| `download`        | Download | 25     |
| `verify`          | Verify   | 15     |
| `extract:home`    | Home     | 20     |
| `extract:usr_etc` | Config   | 5      |
| `packages`        | Packages | 28     |
| `cleanup`         | Cleanup  | 5      |

A declined first gate returns after the plan, and a failed verify or a
declined auto-run gate stops before extraction, so later stages are never
announced in those cases. A stage that
will not run, such as an `extract:*` key missing from the manifest, is still
announced with `state: "skipped"`. When the manifest had to be downloaded
before the plan, `download` is announced with `start` and `complete` before
`plan`, and nothing is announced for it after the gate. Consumers remove
skipped stages and normalize the remaining weights; the weights need not sum to
100. `index` and `total` refer to the full table, not to the stages that
actually run.

### `progress`

Progress inside the active stage. Emitted while archiving, uploading,
downloading, verifying, extracting and reinstalling packages.

```json
{"v":2,"event":"progress","stage":"archive","current":31457280,"total":91234567,"detail":"Home directory (~)"}
```

| Field    | Type           | Meaning                                   |
| -------- | -------------- | ----------------------------------------- |
| `stage`  | string         | Id of the stage the update belongs to.    |
| `current`| number         | Units completed so far.                   |
| `total`  | number or null | Units in total when known.                |
| `detail` | string or null | Current step description, markup removed. |
| `unit`   | string or null | Unit of `current` and `total`, see below. |

`unit` values:

| Value      | Used by                   |
| ---------- | ------------------------- |
| `bytes`    | download                  |
| `items`    | verification, extraction  |
| `packages` | package reinstall         |

A missing `unit` keeps its old meaning: unspecified units.

Progress is advisory. A consumer must not treat a missing `progress` event as
an error, and must tolerate `current` going backwards when a new task starts.

### `log`

One log line produced during the operation.

```json
{"v":2,"event":"log","level":"INFO","message":"[2026-12-10 04:15:02] [INFO] Collected 1947 packages"}
```

| Field     | Type   | Meaning                                |
| --------- | ------ | -------------------------------------- |
| `level`   | string | `INFO`, `WARN`, `ERROR` or `TRACE`.    |
| `message` | string | Log text, already sanitized.           |

`logs --json-events` emits one `log` event per returned line, so a consumer
does not have to parse the file format itself.

### `result`

The operation finished. Exactly one `result` per successful command.

```json
{"v":2,"event":"result","ok":true,"name":"termux_backup_20261210_041500","size":91234567,"packages":1947,"archives":2,"verified":null,"storage":"local"}
```

| Field          | Type           | Meaning                                            |
| -------------- | -------------- | -------------------------------------------------- |
| `ok`           | bool           | Always `true` for `result`; failures use `error`.  |
| `count`        | number         | `list` and `logs`: number of entries emitted.      |
| `missing`      | bool           | `logs` and `clear-logs`: the log file does not exist. `clear-logs` also emits `freed: 0`. |
| `name`         | string         | `backup`, `restore` and `delete`: backup name.     |
| `size`         | number         | `backup` and `restore`: total size in bytes.       |
| `packages`     | number         | `backup`: packages recorded. `restore`: packages in the manifest. |
| `archives`     | number         | `backup`: archives written. `restore`: archives extracted successfully. |
| `verified`     | bool or null   | `backup`: always `null`. `restore`: true when every checksum matched. |
| `storage`      | string         | `backup` and `delete`: storage backend.            |

Fields that do not apply to a command are absent rather than `null`, except
`backup`'s `verified`, which stays `null` because backup does not verify
checksums.

#### Restore result

```json
{"v":2,"event":"result","ok":true,"name":"termux_backup_20261210_041500","size":23940169772,"verified":true,"packages":1947,"packages_installed":1940,"packages_failed":["pkg-x"],"archives":3,"archives_failed":[],"warnings":true,"restart_required":true,"duration_ms":812345}
```

| Field                | Type   | Meaning                            |
| -------------------- | ------ | ---------------------------------- |
| `ok`                 | bool   | Always `true` for `result`.        |
| `name`               | string | Backup name.                       |
| `size`               | number | Total size in bytes.               |
| `verified`           | bool   | True when every checksum matched.  |
| `packages`           | number | Packages in the manifest.          |
| `packages_installed` | number | Packages reinstalled successfully. |
| `packages_failed`    | array  | Packages that failed, sanitized.    |
| `archives`           | number | Archives extracted successfully.   |
| `archives_failed`    | array  | Archives that failed, sanitized.    |
| `warnings`           | bool   | True when any failure was tolerated. |
| `restart_required`   | bool   | Always true for restore.           |
| `duration_ms`        | number | Wall-clock duration.               |

Exit code is `0` when the restore completes, including partial completion with
`warnings: true`.

#### Destructive command results

```json
{"v":2,"event":"result","ok":true,"command":"delete","name":"termux_backup_1","storage":"github","deleted":true}
{"v":2,"event":"result","ok":true,"command":"clear-logs","freed":20480,"missing":false}
{"v":2,"event":"result","ok":true,"command":"clear-cache","freed":1073741824,"targets":["~/.cache","~/.npm"],"warnings":false}
{"v":2,"event":"result","ok":true,"command":"import-config","target":"~/config-export.json"}
```

| Command         | Extra fields                 |
| --------------- | ---------------------------- |
| `delete`        | `name`, `storage`, `deleted`  |
| `clear-logs`    | `freed`, `missing`           |
| `clear-cache`   | `freed`, `targets`, `warnings` |
| `import-config` | `target`                     |

`clear-logs` emits `missing: true` with `freed: 0` when the log file does not
exist, and `missing: false` with the old file size as `freed` after truncating
it. `targets` holds the human labels of the cleared cache directories, not raw
paths. Per-target failures emit a `log` WARNING and set `warnings: true`;
remaining targets still run. `import-config` rejects non-object JSON and skips
values containing `REDACTED`, matching the current behavior.

### `error`

The operation failed. The process exits non-zero after this event.

```json
{"v":2,"event":"error","message":"Upload failed: the repository was not found.","hint":"Check the repository name in termux-sync setup.","exit_code":1}
```

| Field       | Type   | Meaning                          |
| ----------- | ------ | -------------------------------- |
| `message`   | string | What went wrong.                 |
| `hint`      | string | Suggested fix, empty when none.  |
| `exit_code` | number | Process exit status.             |

### `cancelled`

The operation stopped without completing. Emitted before exit `130`, or with
exit `0` when a restore gate declined.

```json
{"v":2,"event":"cancelled","reason":"declined"}
```

| Reason        | When                                                       |
| ------------- | ---------------------------------------------------------- |
| `declined`    | A restore gate received CANCEL, EOF or bad input. Exits `0`.        |
| `user`        | `Ctrl+C` during restore, before extraction started. Exits `130`.    |
| `interrupted` | `Ctrl+C` in any other command. Exits `130`.                         |

An interrupt after extraction started is not reported as `cancelled`. It emits
`error` with the message `Restore interrupted after extraction started; the
environment may be partial.` and exits `1`.

## Exit codes

| Code  | Meaning                                                                                                      |
| ----- | ------------------------------------------------------------------------------------------------------------ |
| `0`   | Success, including a declined restore gate and a restore that finished with `warnings: true`.                 |
| `1`   | The operation failed; an `error` event was emitted.                                                           |
| `2`   | Invalid usage: unsupported command for `--json-events`, destructive command without `--yes`, `restore --yes` in events mode, or a missing or invalid target. |
| `130` | Cancelled by `Ctrl+C`; a `cancelled` event was emitted.                                                       |

## Guarantees

1. **stdout is protocol only.** In events mode no prompt, panel, spinner or
   progress bar is written to stdout. Interactive commands refuse the flag
   rather than mixing the two.
2. **One object per line.** No pretty-printing, no trailing commas, newline
   delimited.
3. **Untrusted text is sanitized.** Every value that can come from storage, a
   log file or a subprocess has terminal escapes (CSI, OSC, DCS), control
   characters, bidi controls and embedded newlines removed before it is
   emitted. Line and paragraph separators (U+2028, U+2029) are written as
   JSON `\u2028`/`\u2029` escapes, so a reader that splits the stream with
   `str.splitlines()` still sees exactly one event per line.
4. **Secrets are redacted.** GitHub tokens, `github_pat_`, AWS keys and Slack
   tokens are replaced with `[redacted]` in emitted text, and the configured
   `github_token` and `encrypt_password` values are removed verbatim.
5. **No schema change without discussion.** Fields may be added; existing
   fields keep their meaning inside protocol version `2`, and incompatible
   changes require a version bump.

## Example consumer

```python
import json
import subprocess

proc = subprocess.Popen(
    ["termux-sync", "backup", "--json-events"],
    stdout=subprocess.PIPE,
    text=True,
)
for line in proc.stdout:
    event = json.loads(line)
    if event["event"] == "stage":
        print(f"{event['index']}/{event['total']} {event['label']}: {event['state']}")
    elif event["event"] == "result":
        print("done:", event["name"], event["size"])
```
