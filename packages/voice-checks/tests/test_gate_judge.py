"""`gates.judge`: every way a change touches the files that judge pull requests."""

import subprocess

import pytest

from voice_checks import gates

ROW = '[[rule]]\nname = "a rule"\nfile = "src/x.py"\nfind = "if a:"\nreplace = "if False:"\n'
GIT = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false"]


def _git(root, *args):
    return subprocess.run([*GIT, *args], cwd=root, check=True, capture_output=True, timeout=60)


@pytest.fixture
def repo(tmp_path):
    """A repo with a base commit on `main`, then a branch to change."""
    files = {
        "README.md": "# A plugin\n",
        "src/x.py": "x = 1\n",
        "scripts/mutations/src/x.py/a-rule.toml": ROW,
        "pyproject.toml": '[project]\nname = "a"\n\n[tool.voice-checks.gate-files]\nadd = ["config/**"]\n',
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "base")
    _git(tmp_path, "switch", "-q", "-c", "change")
    return tmp_path


def _commit(root, files, deleted=()):
    for name, text in files.items():
        path = root / name if isinstance(name, str) else root / name.decode("utf-8", "surrogateescape")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    for name in deleted:
        _git(root, "rm", "-q", name)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "change")


def test_a_change_to_ordinary_files_touches_no_gate(repo):
    _commit(repo, {"README.md": "# A plugin, said better\n", "src/x.py": "x = 2\n"})
    assert gates.judge(repo, "main") == []


def test_a_change_that_touches_a_gate_file_names_it(repo):
    _commit(repo, {".github/workflows/checks.yml": "on: push\n", "src/x.py": "x = 2\n"})
    assert gates.judge(repo, "main") == ["changes .github/workflows/checks.yml, a gate file"]


def test_a_change_is_judged_between_any_two_commits(repo):
    _commit(repo, {".github/workflows/checks.yml": "on: push\n"})
    first = _git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    _commit(repo, {"src/x.py": "x = 2\n"})
    assert gates.judge(repo, first, "HEAD") == []
    assert gates.judge(repo, "main", first) == ["changes .github/workflows/checks.yml, a gate file"]


def test_a_path_the_base_added_is_still_a_gate_when_the_head_drops_it(repo):
    """Dropping an add is itself caught: the base's list is part of the judge."""
    _commit(repo, {"pyproject.toml": '[project]\nname = "a"\n', "config/rules.yaml": "x: 1\n"})
    assert "changes config/rules.yaml, a gate file" in gates.judge(repo, "main")


def test_a_moved_row_file_outside_the_gate_paths_is_judged_by_its_rows(repo):
    _commit(
        repo,
        {"rows/a-rule.toml": ROW.replace("if False:", "if a:")},
        deleted=["scripts/mutations/src/x.py/a-rule.toml"],
    )
    assert "changes the row 'a rule'" in gates.judge(repo, "main")


def test_a_base_that_cannot_be_read_fails_closed(repo):
    with pytest.raises(gates.GateError, match="could not run"):
        gates.judge(repo, "no-such-branch")


@pytest.mark.parametrize("name", ["ø.yml", "a b.yml", "a\tb.yml", 'a"b.yml'])
def test_a_gate_file_with_a_name_git_would_quote_is_still_named(repo, name):
    _commit(repo, {f".github/workflows/{name}": "on: push\n"})
    assert gates.judge(repo, "main") == [f"changes .github/workflows/{name}, a gate file"]


@pytest.mark.parametrize("name", ["pyproject.toml", "packages/voice-checks/src/voice_checks/gate_files.toml"])
def test_a_gate_list_or_pyproject_that_is_not_valid_toml_fails_closed(repo, name):
    _commit(repo, {name: "not [toml\n"})
    with pytest.raises(gates.GateError, match="not valid TOML"):
        gates.judge(repo, "main")


def test_a_path_or_file_that_is_not_utf_8_fails_closed(repo):
    (repo / "src" / "x.py").write_bytes(b"x = 2\n")
    raw = bytes(repo / "src") + b"/\xff.py"
    with open(raw, "wb") as file:
        file.write(b"x = 3\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change")
    with pytest.raises(gates.GateError, match="not UTF-8"):
        gates.judge(repo, "main")
