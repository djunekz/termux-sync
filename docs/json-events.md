# JSON event protocol

`termux-sync` can describe an operation to another program instead of to a
terminal. With `--json-events`, stdout carries one JSON object per line and
nothing else, so a reader can parse it without filtering out panels, spinners
or colour. Human-readable output is unchanged in content, but it moves to
stderr.

The flag is additive. Without it, every command behaves exactly as before.

## Availability

| Command  | `--json-events` |
| -------- | --------------- |
| `list`   | yes             |
| `logs`   | yes             |
| `backup` | yes             |
| others   | not yet         |

Using the flag with any other command exits with status `2` and a message on
stderr. Nothing is written to stdout in that case.

## Envelope

Every line is a complete JSON object with at least:

| Field   | Type   | Meaning                                     |
| ------- | ------ | ------------------------------------------- |
| `v`     | number | Protocol version. Currently `1`.            |
| `event` | string | Event kind, see below.                      |

Consumers must ignore unknown fields and unknown event kinds so later
additions do not break them. A `v` greater than the version the consumer
knows means the producer is newer and the consumer should stop and report an
unsupported protocol rather than guess.

## Events

### `start`

The operation began. Emitted by `backup`.

```json
{"v":1,"event":"start","name":"termux_backup_20261210_041500","storage":"github"}
```

| Field     | Type   | Meaning                        |
| --------- | ------ | ------------------------------ |
| `name`    | string | Backup name.                   |
| `storage` | string | `local`, `gdrive` or `github`. |

### `backup`

One entry of the backup list. Emitted by `list`, once per backup, before the
final `result`.

```json
{"v":1,"event":"backup","name":"termux_backup_20261210_041500","date":"2026-12-10T04:15:00","label":"before-upgrade","packages":1947,"size":23940169772,"version":"1.3.10","compression":"GZ"}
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

### `stage`

A step of a multi-step operation moves state. Emitted by `backup`.

```json
{"v":1,"event":"stage","id":"archive","label":"Archiving directories","state":"start","index":2,"total":4}
```

| Field   | Type   | Meaning                                              |
| ------- | ------ | ---------------------------------------------------- |
| `id`    | string | Stable stage id: `packages`, `archive`, `manifest`, `upload`. |
| `label` | string | Human-readable stage name.                           |
| `state` | string | `start`, `complete`, `failed` or `skipped`.          |
| `index` | number | One-based position in the stage list.                |
| `total` | number | Number of stages.                                    |

### `progress`

Progress inside the active stage. Emitted while archiving and uploading.

```json
{"v":1,"event":"progress","stage":"archive","current":31457280,"total":91234567,"detail":"Home directory (~)"}
```

| Field    | Type           | Meaning                                   |
| -------- | -------------- | ----------------------------------------- |
| `stage`  | string         | Id of the stage the update belongs to.    |
| `current`| number         | Units completed so far.                   |
| `total`  | number or null | Units in total when known.                |
| `detail` | string or null | Current step description, markup removed. |

Progress is advisory. A consumer must not treat a missing `progress` event as
an error, and must tolerate `current` going backwards when a new task starts.

### `log`

One log line produced during the operation.

```json
{"v":1,"event":"log","level":"INFO","message":"[2026-12-10 04:15:02] [INFO] Collected 1947 packages"}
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
{"v":1,"event":"result","ok":true,"name":"termux_backup_20261210_041500","size":91234567,"packages":1947,"archives":2,"verified":null,"storage":"local"}
```

| Field          | Type           | Meaning                                            |
| -------------- | -------------- | -------------------------------------------------- |
| `ok`           | bool           | Always `true` for `result`; failures use `error`.  |
| `count`        | number         | `list` and `logs`: number of entries emitted.      |
| `missing`      | bool           | `logs` only: the log file does not exist yet.      |
| `name`         | string         | `backup`: backup name.                             |
| `size`         | number         | `backup`: total archive size in bytes.             |
| `packages`     | number         | `backup`: packages recorded.                       |
| `archives`     | number         | `backup`: archives written.                        |
| `verified`     | bool or null   | Reserved for checksum verification.                |
| `storage`      | string         | `backup`: storage backend.                         |

Fields that do not apply to a command are absent rather than `null`, except
`verified`, which stays `null` until verification lands.

### `error`

The operation failed. The process exits non-zero after this event.

```json
{"v":1,"event":"error","message":"Upload failed: the repository was not found.","hint":"Check the repository name in termux-sync setup.","exit_code":1}
```

| Field       | Type   | Meaning                          |
| ----------- | ------ | -------------------------------- |
| `message`   | string | What went wrong.                 |
| `hint`      | string | Suggested fix, empty when none.  |
| `exit_code` | number | Process exit status.             |

### `cancelled`

The user interrupted the operation. Emitted on `Ctrl+C` before exit `130`.

```json
{"v":1,"event":"cancelled","reason":"interrupted"}
```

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
   fields keep their meaning inside protocol version `1`.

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
