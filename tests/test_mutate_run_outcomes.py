"""What one run of the mutation check says and returns, rule by rule and in its tally.

The check turns each rule's line off in turn, runs the tests and says how each rule fared.
These pin that whole run from the outside: the verdict printed for each rule, the tally, the
lists of weak rows, the exit code and the files it writes. The test run itself is a stand-in.
"""

from __future__ import annotations

import json
import sys

from fresh_runner import fresh_runner

SOURCE = "x = 1\ny = 2\nz = 3\n"


def row(name, find, replace="pass"):
    return {"name": name, "file": "src/a.py", "find": find, "replace": replace}


def run(tmp_path, monkeypatch, rows, answers, *argv, during=None):
    """One run over `rows`, with each test run giving the next of `answers`."""
    mutate = fresh_runner()
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text(SOURCE, encoding="utf-8", newline="")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("def test_one_rule():\n    pass\n", encoding="utf-8", newline="")
    (tmp_path / "scripts").mkdir()
    monkeypatch.setattr(mutate, "ROOT", tmp_path)
    monkeypatch.setattr(mutate, "ROWS", tmp_path / "scripts/mutations")
    monkeypatch.setattr(mutate, "RECOVERY", tmp_path / "scripts/.mutate-recovery.json")
    monkeypatch.setattr(mutate, "MUTATE_TMP", tmp_path / "mutate-tmp")
    monkeypatch.setattr(mutate, "stop_cleanly", lambda: None)
    monkeypatch.setattr(mutate, "all_rows", lambda: rows)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    seen = []

    def suite(targets=None):
        text = (tmp_path / "src" / "a.py").read_text(encoding="utf-8")
        seen.append((targets, text, mutate.RECOVERY.is_file()))
        if during:
            during(tmp_path / "src" / "a.py")
        return answers.pop(0)

    monkeypatch.setattr(mutate, "run_suite", suite)
    monkeypatch.setattr(sys, "argv", ["mutate.py", *argv])
    return mutate, mutate.main(), seen


def test_each_rule_is_told_killed_by_luck_or_survived_and_the_run_fails_on_a_weak_one(tmp_path, monkeypatch, capsys):
    rows = [row("one rule", "^x = 1$"), row("two rule", "^y = 2$"), row("three rule", "^z = 3$")]
    answers = [(1, ["test_one_rule"]), (2, ["test_else"]), (0, [])]
    _, code, seen = run(tmp_path, monkeypatch, rows, answers)
    out = capsys.readouterr().out
    assert code == 1
    assert "KILLED   one rule: 1" in out
    assert "BY LUCK  two rule: 2" in out
    assert "SURVIVED three rule: 0" in out
    assert "\n1/3 rules turned off the test that names them" in out
    assert "SURVIVED, so nothing protects them: three rule" in out
    assert "KILLED BY ANOTHER TEST, so the evidence is not about them: two rule" in out
    assert [text for _, text, _ in seen] == ["pass\ny = 2\nz = 3\n", "x = 1\npass\nz = 3\n", "x = 1\ny = 2\npass\n"]
    assert seen[0][0] == ["tests/test_a.py"]
    assert all(recovering for _, _, recovering in seen)
    assert (tmp_path / "src" / "a.py").read_text(encoding="utf-8") == SOURCE
    assert not (tmp_path / "scripts/.mutate-recovery.json").exists()


def test_a_run_where_every_rule_s_own_test_goes_red_passes_and_writes_its_evidence(tmp_path, monkeypatch, capsys):
    page, figures = tmp_path / "evidence.md", tmp_path / "figures.json"
    rows = [row("one rule", "^x = 1$")]
    _, code, _ = run(
        tmp_path, monkeypatch, rows, [(1, ["test_one_rule"])], "--write", str(page), "--json", str(figures)
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "\n1/1 rules turned off the test that names them" in out
    assert "SURVIVED," not in out
    assert "| one rule | 1 | `test_one_rule` | yes |" in page.read_text(encoding="utf-8")
    assert json.loads(figures.read_text(encoding="utf-8"))["killed"] == 1


def test_a_broken_row_is_named_runs_no_tests_and_fails_the_run(tmp_path, monkeypatch, capsys):
    rows = [row("two lines rule", "^[xy] = "), row("bad code rule", "^x = 1$", "x = (")]
    _, code, seen = run(tmp_path, monkeypatch, rows, [])
    out = capsys.readouterr().out
    assert code == 1
    assert seen == []
    assert "BROKEN   two lines rule: the pattern matches lines 1 and 2; name the one meant with occurrence" in out
    assert "BROKEN   bad code rule: the replacement is not valid code (line 1:" in out
    assert "BROKEN ROW, so nothing was tested" in out
    assert "two lines rule, bad code rule" in out
    assert (tmp_path / "src" / "a.py").read_text(encoding="utf-8") == SOURCE


def test_a_file_edited_while_its_rule_runs_is_left_as_edited_and_fails_the_run(tmp_path, monkeypatch, capsys):
    def edit(path):
        path.write_text("edited\n", encoding="utf-8", newline="")

    _, code, _ = run(tmp_path, monkeypatch, [row("one rule", "^x = 1$")], [(1, ["test_one_rule"])], during=edit)
    out = capsys.readouterr().out
    assert code == 1
    assert "CHANGED WHILE MUTATED, so left as they are: src/a.py" in out
    assert (tmp_path / "src" / "a.py").read_text(encoding="utf-8") == "edited\n"


def test_a_test_run_that_crashes_still_puts_the_rule_s_line_back(tmp_path, monkeypatch):
    def crash(_path):
        raise KeyboardInterrupt

    try:
        run(tmp_path, monkeypatch, [row("one rule", "^x = 1$")], [], during=crash)
    except KeyboardInterrupt:
        pass
    else:
        raise AssertionError("the crash did not reach the caller")
    assert (tmp_path / "src" / "a.py").read_text(encoding="utf-8") == SOURCE
    assert not (tmp_path / "scripts/.mutate-recovery.json").exists()


def test_a_selection_with_no_rows_changed_says_so_and_passes(tmp_path, monkeypatch, capsys):
    mutate = fresh_runner()
    monkeypatch.setattr(mutate, "ROOT", tmp_path)
    monkeypatch.setattr(mutate, "RECOVERY", tmp_path / ".mutate-recovery.json")
    monkeypatch.setattr(mutate, "MUTATE_TMP", tmp_path / "mutate-tmp")
    monkeypatch.setattr(mutate, "stop_cleanly", lambda: None)
    monkeypatch.setattr(mutate, "changed_since", lambda _ref: [])
    monkeypatch.setattr(sys, "argv", ["mutate.py", "--changed-since", "abc123"])
    assert mutate.main() == 0
    assert "no rows added or changed since abc123" in capsys.readouterr().out
