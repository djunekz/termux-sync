# Backup format

This document describes what a termux-sync backup looks like on disk and in
remote storage, and what a restore is expected to do with it. It is the
reference for anyone who reads or writes termux-sync backups from another
program, for example a terminal dashboard.

It describes the format written by termux-sync 1.3.x. The examples were
produced by a real backup made with 1.3.10. The restore rules describe
termux-sync releases after 1.3.10; older releases are more permissive, as noted
in the changelog.

The machine-readable event stream (`--json-events`) is a separate interface,
documented in [json-events.md](json-events.md).

## Stability

- The format below is a compatibility contract. A change that would make a
  backup unreadable by an existing reader, or make a new backup unreadable by
  an existing restore, is discussed before it is made.
- Readers must ignore fields they do not know. New fields may be added.
- There is no schema version field. The `version` field in the manifest is the
  termux-sync version that wrote the backup, not a format version.

## Backup name

```
termux_backup_YYYYMMDD_HHMMSS[_label]
```

- The timestamp is local time at the moment the backup started.
- `label` is optional. It is the label given by the user with every run of
  characters outside `[A-Za-z0-9_.-]` replaced by a single `_`, and leading and
  trailing `_` removed. For example `Before upgrade!` becomes `Before_upgrade`.
- A name is a single path component. When a name is taken from user input or
  from storage, only its last component is used (`a/b` and `a\b` both become
  `b`). A name that ends up empty, or that is `.` or `..`, is invalid and must be
  refused.

## Contents of a backup

A backup is a set of files that belong together:

| File | Always present | Meaning |
| --- | --- | --- |
| `manifest.json` | yes | Describes the backup. See below. |
| `packages.txt` | yes | Installed package names, one per line. |
| `home.tar.<ext>` | when the home directory exists | Archive of the Termux home directory. |
| `usr_etc.tar.<ext>` | when `$PREFIX/etc` exists | Archive of the Termux configuration directory. |

`<ext>` is `gz`, `bz2` or `xz`, as set by the `compression` option.

A backup can have fewer archives than expected. If a directory is missing, or
archiving one directory fails for a reason other than running out of space, the
backup continues without it, and that archive is absent from `files`. Readers
must not assume that both keys are present.

## `manifest.json`

```json
{
  "name": "termux_backup_20261212_011848_Before_upgrade",
  "date": "2026-12-12T01:18:48.089258",
  "label": "Before upgrade!",
  "termux_home": "/data/data/com.termux/files/home",
  "termux_usr": "/data/data/com.termux/files/usr",
  "storage": "local",
  "compression": "xz",
  "version": "1.3.10",
  "files": {
    "home": {
      "archive": "home.tar.xz",
      "size": 432,
      "checksum": "8a1da1950af2a5b34b705d6855f780756cf8116197b0758e9417873a943d6022",
      "source": "/data/data/com.termux/files/home"
    },
    "usr_etc": {
      "archive": "usr_etc.tar.xz",
      "size": 252,
      "checksum": "3092af339194366a843815bb2f0bd2f196bab10be5c57ddda3ede52dd5a8fab2",
      "source": "/data/data/com.termux/files/usr/etc"
    }
  },
  "packages": ["git", "nano", "curl"]
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `name` | string | The backup name. |
| `date` | string | ISO 8601 timestamp in local time, without a time zone, with microseconds. |
| `label` | string | The label exactly as the user typed it. It can contain any text and is not the cleaned label used in `name`. |
| `termux_home` | string | The home directory at backup time. Informational. |
| `termux_usr` | string | The Termux prefix (`$PREFIX`) at backup time. Informational. |
| `storage` | string | `local`, `gdrive` or `github`. |
| `compression` | string | `gz`, `bz2` or `xz`. |
| `version` | string | The termux-sync version that wrote the backup. |
| `files` | object | One entry per archive. The keys are `home` and `usr_etc`. |
| `packages` | array of strings | Installed package names. The authoritative package list. |

Each entry in `files`:

| Field | Type | Meaning |
| --- | --- | --- |
| `archive` | string | File name of the archive inside the backup. It is a plain file name, never a path. |
| `size` | number | Size of the archive in bytes. |
| `checksum` | string | Lowercase hexadecimal SHA-256 of the archive file as a whole. For archives that are stored in parts, it is the checksum of the reassembled file. |
| `source` | string | The directory that was archived. Informational only. A restore must never use it to decide where to extract. |

A reader that needs only the minimum can require `name`, `files` (an object whose
entries have a string `archive`) and `packages` (an array). Everything else
should be treated as optional.

All text in a manifest (`label`, `name`, package names, paths) comes from
storage and must be treated as untrusted when it is displayed or logged.

## `packages.txt`

The names of the packages that `dpkg --get-selections` reports as `install`,
joined with a newline. There is no trailing newline. The same list is stored in
the manifest, and the manifest is the one that restore uses.

## Archives

- Format: tar, compressed with gzip, bzip2 or xz. termux-sync writes them with
  Python's `tarfile`, which produces the PAX format. Readers should accept any
  tar variant.
- The top-level directory inside an archive is the base name of the directory
  that was archived: `home/` for the home directory and `etc/` for
  `$PREFIX/etc`. Every entry lives below that directory.
- Symbolic links, permissions and modification times are kept. Owner ids are
  recorded, but a restore on a different device can fail to apply them and then
  extracts without them.
- Only these two directories are archived, and only these two are restored.

### What is left out

- Every path that matches an entry of `exclude_patterns`. A pattern is matched
  against whole path components, so `.cache` matches an entry called `.cache`
  at any depth, and everything below it, but not `my.cache` or `.cachefile`. A
  pattern can contain `/`, for example `.local/share/Trash`.
- `~/.config/termux-sync`, always. It holds the GitHub token and the log, and a
  backup must not carry the credential that uploaded it.
- With `local` storage, the backup folder itself when it lies inside the
  directory being archived.

### Encryption

Backups are not encrypted. The `encrypt` and `encrypt_password` options exist
in the configuration, but they are reserved for a future release and have no
effect. Treat a backup as being as sensitive as the data in it.

## Storage layouts

### Local

```
<local_path>/<name>/manifest.json
<local_path>/<name>/packages.txt
<local_path>/<name>/home.tar.xz
<local_path>/<name>/usr_etc.tar.xz
```

- Listing reads every subdirectory of `local_path` that contains a readable
  `manifest.json`.
- After a successful upload, the newest `max_backups` backups are kept and older
  ones are removed. Only directories with a manifest that has a `name` are ever
  removed.

### GitHub

Each backup is a GitHub Release in the configured repository:

- The release tag is the backup name.
- The assets are `manifest.json`, `packages.txt` and the archives.
- An archive larger than 200 MiB is uploaded in parts named
  `<archive>.part0000`, `<archive>.part0001`, and so on (four digits, starting
  at 0). To restore, the parts are joined in name order into the original
  archive, and the `checksum` in the manifest applies to the joined file. An
  archive that fits in one part is uploaded without the `.part` suffix.
- Listing takes every release whose tag starts with `termux_backup_` and reads
  its `manifest.json` asset. A release without a readable manifest is still
  listed, with the tag as its name and the release date as its date.
- If an upload fails part-way or is interrupted, termux-sync tries to remove the
  half-finished release so that it does not count as a backup. This is best
  effort.

### Google Drive

Google Drive uses `rclone` with a remote named `termux-sync-gdrive`. A backup is
the directory `termux-sync-gdrive:<gdrive_folder_id>/<name>/` with the same files
as local storage. Listing reads `manifest.json` from every directory below the
folder.

## `config.json`

Location: `~/.config/termux-sync/config.json`. The file is written with mode
`0600` because it can hold a token. Missing keys take their default. Unknown
keys are kept.

| Key | Default | Meaning |
| --- | --- | --- |
| `storage` | `local` | `local`, `gdrive` or `github`. |
| `local_path` | `~/termux-backups` (stored as an absolute path) | Backup folder for local storage. |
| `gdrive_folder_id` | `""` | Folder below the `termux-sync-gdrive` remote. |
| `github_token` | `""` | Personal access token for GitHub storage. |
| `github_repo` | `""` | Repository in the form `owner/repo`. |
| `github_branch` | `main` | Branch of the backup repository. |
| `compression` | `gz` | `gz`, `bz2` or `xz`. An invalid value falls back to `gz`. |
| `exclude_patterns` | see below | Paths to leave out of the archives. |
| `max_backups` | `5` | How many backups to keep. |
| `encrypt` | `false` | Reserved. No effect. |
| `encrypt_password` | `""` | Reserved. No effect. |

The default `exclude_patterns` are `.cache`, `.npm`, `__pycache__`,
`node_modules`, `.gradle`, `.android`, `.thumbnails`, `DCIM`, `Movies`, `Music`,
`.local/share/Trash`, `.local/lib`, `.java`, `.m2`, `.ivy2`, `go/pkg`,
`.rustup/toolchains`, `.cargo/registry` and `.cargo/git`.

`github_token` and `encrypt_password` are secrets. A program that copies,
exports or logs the configuration must redact them.

Other files in the same folder: `sync.log` (the log) and `cron.json` (the
schedule). They are not part of a backup.

## What a restore does

An implementation that restores a backup must follow these rules.

1. **Validate the name.** Reduce it to its last path component, and refuse it if
   that is empty, `.` or `..`.
2. **Check the archives.** For every entry in `files`, the `archive` must be a
   plain file name, the file must exist, and its SHA-256 must equal `checksum`.
   termux-sync reports any mismatch and asks whether to continue. If the user
   declines, nothing is extracted. If the user accepts, the restore continues
   with the archive as it is.
3. **Ask before overwriting.** A restore replaces existing files, so it asks for
   confirmation after showing what it is about to do.
4. **Choose the destination from known keys only.** `home` is extracted into the
   parent of the home directory, and `usr_etc` into the parent of
   `$PREFIX/etc`. An entry with any other key, including `usr_lib`, is refused.
   The `source` field is never used to pick a destination.
5. **Ask again about files that run automatically.** Before extracting, the
   archives are scanned for these paths:

   | Archive | Paths |
   | --- | --- |
   | `home` | `.bashrc`, `.bash_profile`, `.bash_login`, `.profile`, `.zshrc`, `.zshenv`, `.zprofile`, `.zlogin`, `.ssh/authorized_keys`, `.ssh/rc`, `.ssh/config`, `.termux/boot`, `.config/fish/config.fish` |
   | `usr_etc` | `apt`, `profile`, `profile.d`, `bash.bashrc`, `termux-login.sh` |

   A directory in the table matches everything below it. If any are found, they
   are listed in a separate prompt that defaults to No. Declining cancels the
   restore before anything is extracted.
6. **Never replace the app's own state.** Entries below `.config/termux-sync` in
   the `home` archive are skipped with a warning in the log. Backups made
   before termux-sync 1.3.9 contain that folder, and restoring one no longer
   restores the old configuration.
7. **Check every archive entry.** The entry must lie below the expected
   top-level directory (`home` or `etc`). An entry is skipped, with a warning in
   the log, if it:
   - has an absolute path or contains `..`,
   - would be written outside the destination,
   - is a symbolic link or hard link whose target is absolute or ends up outside
     the destination,
   - is a device file or a FIFO.

   The restore then carries on with the remaining entries. This means a
   restore can report success while having skipped entries. The warnings are in
   `sync.log`.
8. **Reinstall packages.** Each name in `packages` is installed with
   `pkg install -y -- <name>`, one at a time. A name that does not match
   `[A-Za-z0-9][A-Za-z0-9+._-]*` is skipped and logged, and a package that fails
   to install does not stop the others.

## Limits to keep in mind

- The checksums are in the manifest, which is stored next to the archives. They
  protect against a damaged or incomplete upload. They do not protect against
  someone who can write to the storage, because that person can replace the
  archive and its manifest together. The prompt about files that run
  automatically (rule 5) is the check against that. Keep the backup storage
  private, and give a GitHub token only the access it needs.
- Backups are plain tar archives and are not encrypted.
- `date` has no time zone, so it is only meaningful on the device that made the
  backup.
