"""One row of the mutation check can be run alone, to prove it before a push.

A batch's mutation run takes the better part of an hour. When one rule survives there, the
builder fixes its test and needs to see that rule killed again, and nothing else.
"""

import importlib.util
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).parent.parent


def _mutate():
    spec = importlib.util.spec_from_file_location("mutate", ROOT / "scripts/mutate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mutate = _mutate()


def row(name):
    return {"name": name, "file": "src/a.py", "find": "^x$", "replace": "pass"}


def test_the_named_row_is_the_only_one_taken():
    rows = [row("a first rule"), row("a second rule"), row("a third rule")]
    assert mutate.named_row(rows, "a second rule") == [row("a second rule")]


def test_a_name_no_row_carries_is_refused_with_the_name():
    with pytest.raises(SystemExit, match="no row is named 'a missing rule'"):
        mutate.named_row([row("a first rule")], "a missing rule")


@pytest.mark.parametrize("flag", ["--json", "--write"])
def test_a_run_of_one_row_writes_no_evidence(monkeypatch, capsys, tmp_path, flag):
    monkeypatch.setattr(sys, "argv", ["mutate.py", "--row", "a rule", flag, str(tmp_path / "out")])
    with pytest.raises(SystemExit) as stopped:
        mutate.main()
    assert stopped.value.code == 2
    assert "--row runs one row, so it writes no evidence" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("flag", ["--changed-since", "--files-changed-since"])
def test_one_row_is_not_mixed_with_a_selection(monkeypatch, capsys, flag):
    monkeypatch.setattr(sys, "argv", ["mutate.py", "--row", "a rule", flag, "HEAD"])
    with pytest.raises(SystemExit) as stopped:
        mutate.main()
    assert stopped.value.code == 2
    assert "--row names its one row" in capsys.readouterr().err
