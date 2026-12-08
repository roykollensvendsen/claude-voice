"""A batch mutates only the rules its files touch (batch-only-checks v1.1, §8, and v1.2 b1, f2).

A rule's verdict rests on three files: its row, the source file the row names, and the test files
that define its test. A rule is run when any of them changed, or when its test file imports a
changed test module. A change to what judges the run, or to a gate file, runs the whole table.
"""

import importlib.util
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import ci_scope  # noqa: E402 - found through the path set just above


def _mutate():
    spec = importlib.util.spec_from_file_location("mutate", ROOT / "scripts/mutate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mutate = _mutate()

KEPT = {"name": "a kept rule", "file": "src/pkg/kept.py", "find": "^x$", "replace": "pass"}
SOURCE = {"name": "a source rule", "file": "src/pkg/source.py", "find": "^x$", "replace": "pass"}
TESTED = {"name": "a tested rule", "file": "src/pkg/tested.py", "find": "^x$", "replace": "pass"}
HELPED = {"name": "a helped rule", "file": "src/pkg/helped.py", "find": "^x$", "replace": "pass"}
ROWS = [KEPT, SOURCE, TESTED, HELPED]
TESTS = {
    "test_a_kept_rule": ["tests/test_kept.py"],
    "test_a_source_rule": ["tests/test_source.py"],
    "test_a_tested_rule": ["tests/test_tested.py"],
    "test_a_helped_rule": ["tests/test_helped.py"],
}
IMPORTS = {"tests/test_helped.py": {"tests/helpers_for_tests.py"}}
WHOLE = ("pyproject.toml", "scripts/mutate.py", "tests/fakes*.py")


def chosen(changed, fresh=(), whole=WHOLE):
    picked = mutate.selected(
        ROWS,
        list(changed),
        list(fresh),
        whole,
        lambda test: TESTS.get(test, []),
        lambda path: IMPORTS.get(path, set()),
    )
    return [rule["name"] for rule in picked]


def test_a_rule_whose_source_changed_is_selected():
    assert chosen(["src/pkg/source.py"]) == ["a source rule"]


def test_a_rule_whose_test_file_changed_is_selected():
    # the owner's case: a weakened test, with neither the source nor the row changed
    assert chosen(["tests/test_tested.py"]) == ["a tested rule"]


def test_a_rule_whose_test_imports_a_changed_tests_module_is_selected():
    assert chosen(["tests/helpers_for_tests.py"]) == ["a helped rule"]


def test_a_rule_whose_row_changed_is_selected():
    assert chosen([], fresh=[KEPT]) == ["a kept rule"]


def test_a_rule_whose_source_row_and_test_files_are_all_unchanged_is_not_selected():
    assert chosen(["README.md", "src/pkg/other.py", "tests/test_other.py"]) == []


def test_a_change_to_a_whole_table_path_selects_every_rule():
    for path in ("pyproject.toml", "scripts/mutate.py", "tests/fakes_more.py"):
        assert chosen([path]) == [rule["name"] for rule in ROWS], path


def test_the_whole_table_list_holds_every_path_that_runs_everything_in_ci():
    whole = mutate.whole_table_paths()
    for glob in ci_scope.EVERYTHING:
        assert mutate.matches(glob.replace("*", "x"), whole), glob
    for judge in ("scripts/mutate.py", "scripts/ratchet.py", "tests/conftest.py", "tests/fakes.py", "uv.lock"):
        assert mutate.matches(judge, whole), judge


def test_a_change_to_a_script_or_a_row_selects_only_its_own_rules():
    whole = mutate.whole_table_paths()
    row = "scripts/mutations/src/pkg/kept.py/a-kept-rule.toml"
    for path in ("scripts/batch.py", row, "packages/x/scripts/mutations/y.toml"):
        assert not mutate.matches(path, whole), path
    assert chosen(["scripts/batch.py", row], fresh=[KEPT], whole=whole) == ["a kept rule"]


def test_a_test_files_imports_are_read_without_running_it(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "helpers_for_tests.py").write_text("raise SystemExit('never run')\n", encoding="utf-8", newline="")
    (tests / "test_x.py").write_text(
        "import os\nfrom helpers_for_tests import thing\nimport not_here\n", encoding="utf-8", newline=""
    )
    assert mutate.imported_files(tests / "test_x.py", tmp_path) == {"tests/helpers_for_tests.py"}


def test_with_the_option_a_rule_whose_source_imports_a_changed_module_is_selected(tmp_path):
    """v1.2 f3: behind a flag that is off, until two batches have measured it."""
    pkg = tmp_path / "src" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "helper.py").write_text("x = 1\n", encoding="utf-8", newline="")
    (pkg / "source.py").write_text(
        "from . import helper\nfrom pkg.other import y\nimport os\n", encoding="utf-8", newline=""
    )
    (pkg / "other.py").write_text("y = 2\n", encoding="utf-8", newline="")
    assert mutate.source_imports(pkg / "source.py", tmp_path) == {"src/pkg/helper.py", "src/pkg/other.py"}

    def picked(changed, follow):
        rows = [SOURCE, KEPT]
        found = mutate.selected(
            rows,
            changed,
            [],
            WHOLE,
            lambda t: [],
            lambda p: set(),
            sources_of=(lambda p: mutate.source_imports(tmp_path / p, tmp_path)) if follow else None,
        )
        return [rule["name"] for rule in found]

    assert picked(["src/pkg/helper.py"], follow=False) == []
    assert picked(["src/pkg/helper.py"], follow=True) == ["a source rule"]


def test_a_selection_that_reaches_no_rule_passes_the_ratchet(tmp_path, capsys, monkeypatch):
    """Review b1: the runner's own words for no rule, read by the ratchet as CI reads them."""
    import ratchet

    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)  # CI's summary file is outside the test's folder
    assert mutate._nothing_selected("a" * 40, None) == 0
    said = capsys.readouterr().out
    done = ratchet.subprocess.CompletedProcess([], 0, said, "")
    monkeypatch.setattr(ratchet, "_run", lambda *args, **kwargs: done)
    figures = ratchet.mutation_figures(False, None, None, since="a" * 40)
    assert figures == {"killed": 0, "total": 0}
    assert ratchet.not_killed(figures) == []


def test_removed_rows_are_judged_on_pull_requests_and_not_again_on_mains_push():
    """Review b2: the batch was judged with its body; main's push has no body to name them."""
    assert mutate.judges_removals("pull_request") is True
    assert mutate.judges_removals("") is True  # a local run judges them too
    assert mutate.judges_removals("push") is False


def test_a_removed_row_is_named_in_the_log_as_well(tmp_path, capsys, monkeypatch):
    base, kept = rows_repo(tmp_path)
    git(tmp_path, "rm", "-q", str(kept))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.delenv("ROWS_REMOVED", raising=False)
    assert mutate._unnamed_removals(base, tmp_path) is True
    said = capsys.readouterr()
    assert "a kept rule" in said.out and "a kept rule" in said.err
    # on main's push the same removal is not judged again
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    assert mutate._unnamed_removals(base, tmp_path) is False


def test_a_base_that_cannot_be_traced_fails_the_removed_row_check(tmp_path, capsys, monkeypatch):
    """Quality's review c1: an untraced base on a pull request must not pass the check unseen."""
    rows_repo(tmp_path)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.delenv("ROWS_REMOVED", raising=False)
    assert mutate._unnamed_removals("0" * 40, tmp_path) is True
    assert "cannot be traced" in capsys.readouterr().out
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    assert mutate._unnamed_removals("0" * 40, tmp_path) is False


def git(repo, *args):
    run = subprocess.run(
        ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return run.stdout.strip()


def commit(repo, name):
    (repo / name).write_text(f"{name}\n", encoding="utf-8", newline="")
    git(repo, "add", name)
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", name)
    return git(repo, "rev-parse", "HEAD")


def test_a_push_of_several_commits_selects_every_commits_files(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    before = commit(tmp_path, "base.txt")
    for name in ("four.py", "nine.py", "twelve.py"):
        commit(tmp_path, name)
    base = mutate.selection_base(before, tmp_path)
    assert base == before
    assert sorted(mutate.files_changed(base, tmp_path)) == ["four.py", "nine.py", "twelve.py"]


def toml(rule):
    return "\n".join(["[[rule]]", *(f"{key} = {value!r}" for key, value in rule.items()), ""])


def rows_repo(repo):
    git(repo, "init", "-q", "-b", "main")
    for rule in (KEPT, SOURCE):
        path = repo / "scripts/mutations" / mutate.row_path(rule)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(toml(rule), encoding="utf-8", newline="")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "rows")
    return git(repo, "rev-parse", "HEAD"), repo / "scripts/mutations" / mutate.row_path(KEPT)


def test_a_removed_mutation_row_fails_the_selected_run_unless_the_body_names_it(tmp_path):
    base, kept = rows_repo(tmp_path)
    git(tmp_path, "rm", "-q", str(kept))
    assert mutate.removed_rows(base, set(), tmp_path) == ["deletes the row 'a kept rule'"]


def test_a_row_removed_with_its_reason_in_the_body_passes(tmp_path):
    base, kept = rows_repo(tmp_path)
    git(tmp_path, "rm", "-q", str(kept))
    named = mutate.removals_named("Some text.\nRow removed: a kept rule - the rule went with its code\n")
    assert named == {"a kept rule"}
    assert mutate.removed_rows(base, named, tmp_path) == []
    assert mutate.removals_named("Row removed: a kept rule -\n") == set()  # a reason is required


def test_a_row_renamed_out_of_the_rows_counts_as_removed(tmp_path):
    base, kept = rows_repo(tmp_path)
    (tmp_path / "elsewhere").mkdir()
    git(tmp_path, "mv", str(kept), "elsewhere/kept.toml")
    assert mutate.removed_rows(base, set(), tmp_path) == ["deletes the row 'a kept rule'"]


def test_a_row_renamed_within_the_rows_passes_and_is_selected(tmp_path):
    base, kept = rows_repo(tmp_path)
    moved = kept.parent / "moved.toml"
    git(tmp_path, "mv", str(kept), str(moved))
    assert mutate.removed_rows(base, set(), tmp_path) == []
    assert "a kept rule" in [rule["name"] for rule in mutate.select_since(base, tmp_path)]


def test_a_push_that_cannot_be_traced_runs_the_whole_table(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, "base.txt")
    git(tmp_path, "checkout", "-q", "-b", "side")
    side = commit(tmp_path, "side.txt")
    git(tmp_path, "checkout", "-q", "main")
    commit(tmp_path, "main.txt")
    assert mutate.selection_base("0" * 40, tmp_path) is None  # a branch's first push
    assert mutate.selection_base(side, tmp_path) is None  # a forced push: not an ancestor
    assert mutate.selection_base("f" * 40, tmp_path) is None  # not in the clone at all
