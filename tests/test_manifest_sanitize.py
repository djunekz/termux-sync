import pytest

import termux_sync as ts

POISONED = [
    {"name": "ok", "date": "[/]evil", "version": "1", "compression": "gzip", "files": {}},
    {"name": "ok", "date": "2026-01-01", "version": "1", "compression": 5, "files": {}},
    {"name": "ok", "date": "2026-01-01", "version": {}, "compression": "gzip", "files": {}},
    {"name": "ok", "date": "2026-01-01", "version": "1", "compression": "gzip", "files": {"home": {"size": 10**400}}},
    {"name": "ok", "date": "2026-01-01", "version": "1", "compression": "gzip", "files": {"home": {"size": 1e999}}},
    {"name": "ok", "date": "2026-01-01", "version": "1", "compression": "gzip", "files": {"home": {"size": "x"}}},
    {"name": "ok", "date": 7, "packages": 3, "files": [1, 2], "label": ["x"]},
    {"name": 5, "date": None, "packages": None, "files": None},
]


@pytest.mark.parametrize("manifest", POISONED)
def test_list_and_print_survive_poisoned_manifest(manifest, monkeypatch, capsys):
    ts.print_backup_list([manifest])
    monkeypatch.setattr(ts, "is_narrow", lambda: True)
    ts.print_backup_list([manifest])
    capsys.readouterr()

    class Store:
        def list_backups(self):
            return [manifest]

    monkeypatch.setattr(ts, "get_storage", lambda cfg: Store())
    ts.cmd_list({"storage": "local"})
    assert "Backup #1" in capsys.readouterr().out


@pytest.mark.parametrize("field", ["name", "date", "label", "version", "compression"])
def test_control_characters_never_reach_the_terminal(field, monkeypatch, capsys):
    payload = "\x1b]0;PWNED\x07\x1b]52;c;ZG9sbHk=\x1b\\\x9b31m\u202e"
    manifest = {"name": "n", "date": "2026-01-01", "version": "1", "compression": "gzip", "label": "l", "files": {}}
    manifest[field] = payload
    ts.print_backup_list([manifest])
    monkeypatch.setattr(ts, "is_narrow", lambda: True)
    ts.print_backup_list([manifest])

    class Store:
        def list_backups(self):
            return [manifest]

    monkeypatch.setattr(ts, "get_storage", lambda cfg: Store())
    ts.cmd_list({"storage": "local"})
    out = capsys.readouterr().out
    for bad in ("\x1b]", "\x07", "\x9b", "\u202e"):
        assert bad not in out


def test_safe_meta_strips_control_chars_and_escapes_markup():
    assert ts._safe_meta("a\x1b[31mb") == "a[31mb"
    assert ts._safe_meta("[/]evil") == "\\[/]evil"
    assert ts._safe_meta("x" * 500, 10) == "x" * 10
    assert ts._safe_meta(None) == "—"
    assert ts._safe_meta({}) == "—"
    assert ts._safe_meta("") == "—"


@pytest.mark.parametrize("value", [float("inf"), float("nan"), None, "1", True, {}, [], -5])
def test_human_size_rejects_non_finite_and_bad_types(value):
    out = ts.human_size(value)
    assert isinstance(out, str)


def test_human_size_huge_int_does_not_overflow():
    assert isinstance(ts.human_size(10**400), str)


@pytest.mark.parametrize(
    "manifest",
    [
        [],
        {"files": []},
        {"files": {"home": "x"}},
        {"files": {"home": {"archive": 5}}},
        {"files": {}, "packages": "git"},
    ],
)
def test_manifest_shape_rejects_malformed(manifest):
    assert not ts._manifest_shape_ok(manifest)


def test_manifest_shape_accepts_valid():
    assert ts._manifest_shape_ok({"files": {"home": {"archive": "home.tar.gz"}}, "packages": ["git"]})
    assert ts._manifest_shape_ok({})
