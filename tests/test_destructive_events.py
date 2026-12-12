import json

import pytest  # noqa: F401  (fixtures/parametrize used by later tests in this module)

import termux_sync as ts


def events(capsys):
    out = capsys.readouterr().out
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def test_yes_is_accepted_globally(config_home):
    ts.main(["logs", "--yes"])


def test_short_yes_alias_is_accepted(config_home):
    ts.main(["logs", "-y"])


def test_help_lists_yes(capsys):
    ts.main(["--help"])
    assert "--yes" in capsys.readouterr().out
