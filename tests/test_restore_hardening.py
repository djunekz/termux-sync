import hashlib
import io
import json
import tarfile
from pathlib import Path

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
