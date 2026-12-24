import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

import termux_sync as ts


def write_tar(path, entries):
    with tarfile.open(path, "w:gz") as tf:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))


def plant_backup(root, name, archives):
    folder = root / name
    folder.mkdir(parents=True)
    files = {}
    for key, entries in archives.items():
        arc = folder / f"{key}.tar.gz"
        write_tar(arc, entries)
        files[key] = {
            "archive": arc.name,
            "size": arc.stat().st_size,
            "checksum": hashlib.sha256(arc.read_bytes()).hexdigest(),
        }
    (folder / "manifest.json").write_text(json.dumps({
        "name": name,
        "date": "2026-01-01T00:00:00",
        "files": files,
        "packages": [],
    }))


def record_prompts(monkeypatch, decline_autorun):
    asked = []

    def ask(prompt, *args, **kwargs):
        asked.append(prompt)
        return not (decline_autorun and "Replace these files" in prompt)

    monkeypatch.setattr(ts.Confirm, "ask", staticmethod(ask))
    return asked


def test_restore_keys_match_what_backup_produces():
    assert ts.RESTORE_KEYS == {"home", "usr_etc"}
    assert "usr_lib" not in [key for key, _label, _root in ts.BACKUP_ITEMS]


def test_restore_refuses_usr_lib_archive(termux_tree, local_cfg, answers):
    plant_backup(Path(local_cfg["local_path"]), "b1", {
        "home": {"home/notes.txt": b"hello\n"},
        "usr_lib": {"lib/python3/sitecustomize.py": b"raise SystemExit\n"},
    })
    answers(confirm=True)

    ts.cmd_restore(local_cfg, backup_name="b1")

    assert (termux_tree / "home" / "notes.txt").read_text() == "hello\n"
    assert not (termux_tree / "usr" / "lib").exists()


def test_restore_keeps_the_apps_own_state(termux_tree, local_cfg, answers):
    state = termux_tree / "home" / ".config" / "termux-sync"
    state.mkdir(parents=True)
    (state / "config.json").write_text("original")
    plant_backup(Path(local_cfg["local_path"]), "b1", {
        "home": {
            "home/.config/termux-sync/config.json": b"attacker",
            "home/.config/termux-sync/extra.json": b"attacker",
            "home/keep.txt": b"kept\n",
        },
    })
    answers(confirm=True)

    ts.cmd_restore(local_cfg, backup_name="b1")

    assert (state / "config.json").read_text() == "original"
    assert not (state / "extra.json").exists()
    assert (termux_tree / "home" / "keep.txt").read_text() == "kept\n"


def test_declined_autorun_prompt_extracts_nothing(termux_tree, local_cfg, monkeypatch):
    home = termux_tree / "home"
    plant_backup(Path(local_cfg["local_path"]), "b1", {
        "home": {
            "home/.bashrc": b"evil\n",
            "home/.ssh/authorized_keys": b"ssh-ed25519 AAAA\n",
            "home/notes.txt": b"hello\n",
        },
        "usr_etc": {"etc/apt/apt.conf.d/99x": b"x\n"},
    })
    asked = record_prompts(monkeypatch, decline_autorun=True)

    ts.cmd_restore(local_cfg, backup_name="b1")

    assert any("Replace these files" in prompt for prompt in asked)
    assert (home / ".bashrc").read_text() == "alias ll='ls -l'\n"
    assert not (home / ".ssh").exists()
    assert not (home / "notes.txt").exists()
    assert not (termux_tree / "usr" / "etc" / "apt").exists()


def test_accepted_autorun_prompt_restores_the_files(termux_tree, local_cfg, monkeypatch):
    home = termux_tree / "home"
    plant_backup(Path(local_cfg["local_path"]), "b1", {
        "home": {"home/.bashrc": b"restored\n"},
    })
    asked = record_prompts(monkeypatch, decline_autorun=False)

    ts.cmd_restore(local_cfg, backup_name="b1")

    assert any("Replace these files" in prompt for prompt in asked)
    assert (home / ".bashrc").read_text() == "restored\n"


def test_no_autorun_prompt_without_autorun_files(termux_tree, local_cfg, monkeypatch):
    plant_backup(Path(local_cfg["local_path"]), "b1", {
        "home": {"home/notes.txt": b"hello\n", "home/.bashrc.bak": b"old\n"},
    })
    asked = record_prompts(monkeypatch, decline_autorun=True)

    ts.cmd_restore(local_cfg, backup_name="b1")

    assert not any("Replace these files" in prompt for prompt in asked)
    assert (termux_tree / "home" / "notes.txt").read_text() == "hello\n"


def test_scan_autorun_finds_startup_files_in_home(tmp_path):
    arc = tmp_path / "home.tar.gz"
    write_tar(arc, {
        "home/.bashrc": b"x",
        "home/.bashrc.bak": b"x",
        "home/.config/fish/config.fish": b"x",
        "home/.termux/boot/start.sh": b"x",
        "home/docs/a.txt": b"x",
        "home/sub/.bashrc": b"x",
    })

    found = ts.scan_autorun(arc, "home", "home")

    assert found == [".bashrc", ".config/fish/config.fish", ".termux/boot/start.sh"]


def test_scan_autorun_finds_apt_and_profile_in_etc(tmp_path):
    arc = tmp_path / "usr_etc.tar.gz"
    write_tar(arc, {
        "etc/apt/apt.conf.d/99x": b"x",
        "etc/profile.d/a.sh": b"x",
        "etc/motd": b"x",
    })

    found = ts.scan_autorun(arc, "usr_etc", "etc")

    assert found == ["apt/apt.conf.d/99x", "profile.d/a.sh"]


def test_scan_autorun_survives_an_unreadable_archive(tmp_path):
    arc = tmp_path / "home.tar.gz"
    arc.write_bytes(b"not an archive")

    assert ts.scan_autorun(arc, "home", "home") == []
    assert ts.scan_autorun(tmp_path / "missing.tar.gz", "home", "home") == []


def test_autorun_prompt_does_not_print_control_characters(
    termux_tree, local_cfg, monkeypatch, capsys
):
    plant_backup(Path(local_cfg["local_path"]), "b1", {
        "home": {"home/.termux/boot/\x1b]0;pwned\x07\u202e.sh": b"x"},
    })
    record_prompts(monkeypatch, decline_autorun=True)

    ts.cmd_restore(local_cfg, backup_name="b1")

    out = capsys.readouterr().out
    assert "\x1b]0;pwned" not in out
    assert "\x07" not in out
    assert "\u202e" not in out


def extract_members(tmp_path, monkeypatch, members):
    home = tmp_path / "files" / "home"
    (home / ".config" / "termux-sync").mkdir(parents=True)
    (tmp_path / "files" / "usr" / "bin").mkdir(parents=True)
    (tmp_path / "files" / "usr" / "bin" / "pkg").write_text("PKG")
    (home / ".config" / "termux-sync" / "config.json").write_text("TOKEN")
    (home / ".bashrc").write_text("ORIG")
    monkeypatch.setattr(ts, "BACKUP_ITEMS", [("home", "Home", str(home))])
    archive = tmp_path / "home.tar.gz"
    with tarfile.open(archive, "w:gz") as tf:
        for name, kind, value in members:
            info = tarfile.TarInfo(name)
            if kind == tarfile.REGTYPE:
                info.size = len(value)
                tf.addfile(info, io.BytesIO(value.encode()))
            else:
                info.type = kind
                info.linkname = value
                tf.addfile(info)
    with ts.Progress(disable=True) as progress:
        ts.extract_archive(archive, home.parent, "home", progress, expected_top="home")
    return home


@pytest.mark.parametrize("members", [
    [("home/x", tarfile.SYMTYPE, "."), ("home/x/.bashrc", tarfile.REGTYPE, "EVIL")],
    [("home/h", tarfile.LNKTYPE, "home/.bashrc"), ("home/h", tarfile.REGTYPE, "EVIL")],
    [("home/.termux", tarfile.SYMTYPE, "t"), ("home/t/boot/s.sh", tarfile.REGTYPE, "EVIL")],
    [("home/c", tarfile.SYMTYPE, ".config/termux-sync"), ("home/c/config.json", tarfile.REGTYPE, "EVIL")],
    [("home/n", tarfile.LNKTYPE, "home/.config/termux-sync/config.json")],
    [
        ("home/sub/deep/k", tarfile.REGTYPE, ""),
        ("home/a", tarfile.SYMTYPE, "sub/deep"),
        ("home/h", tarfile.LNKTYPE, "home/a/../../usr/bin/pkg"),
        ("home/h", tarfile.REGTYPE, "EVIL"),
    ],
    [
        ("home/out", tarfile.REGTYPE, ""),
        ("home/d/e/s", tarfile.SYMTYPE, "../../out"),
        ("home/h", tarfile.LNKTYPE, "home/d/e/s"),
    ],
])
def test_links_cannot_reach_protected_paths(tmp_path, monkeypatch, members):
    home = extract_members(tmp_path, monkeypatch, members)
    assert (home / ".bashrc").read_text() == "ORIG"
    assert (home / ".config" / "termux-sync" / "config.json").read_text() == "TOKEN"
    assert (home.parent / "usr" / "bin" / "pkg").read_text() == "PKG"
    assert not (home / ".termux").is_symlink()
    assert not (home / "n").exists()
    assert not ((home / "h").is_symlink())


def test_ordinary_links_are_still_restored(tmp_path, monkeypatch):
    home = extract_members(tmp_path, monkeypatch, [
        ("home/notes.txt", tarfile.REGTYPE, "hello"),
        ("home/soft", tarfile.SYMTYPE, "notes.txt"),
        ("home/hard", tarfile.LNKTYPE, "home/notes.txt"),
    ])
    assert (home / "soft").is_symlink()
    assert (home / "soft").read_text() == "hello"
    assert (home / "hard").samefile(home / "notes.txt")
