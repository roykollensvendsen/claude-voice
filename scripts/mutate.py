#!/usr/bin/env python3
"""Turn every rule off in turn and see which tests notice.

Green on a first run proves nothing: a test that has never been red tests
nothing. Where a rule is written before its test, the test is run red first.
Where a rule already exists, this is the substitute. Every rule has one row,
in a file of its own under scripts/mutations/. A repository still moving its
rows out of one shared scripts/mutations.toml is read too. Run it from the
repository root:

    uv run python scripts/mutate.py [--write evidence/tests/rule-mutations.md] [--json mutations.json]

`--json` writes the run's figures, rule by rule, for the checks to keep with
main's run; in a check, the readable table also goes to the run's summary page.
Neither is ever committed.

`--changed-since origin/main` runs only the rows added or changed since that
commit, so a batch finds a weak test in minutes before it is pushed. It writes
no evidence, since it measures only part of the table.

`--files-changed-since SHA` is what continuous integration runs (batch-only-checks
v1.1 §8 to v1.4). It takes every rule whose row, source file or test files changed,
or whose test imports a changed module under tests/. A change to a gate file or to
what judges the run takes every rule, and so does a SHA that is not an ancestor here.
A row deleted, or moved out of the rows, fails the run unless the pull request's body,
in ROWS_REMOVED, has `Row removed: <rule> - <reason>`.

A kill is not enough on its own. A mutation breaks whatever it breaks, and it
can break a test for an incidental reason — a documented example whose output
happened to change — leaving a rule looking guarded when nothing guards it. So
this also checks that the test named after the rule is one of the ones that went
red, and fails the run when it is not. `tests/test_rules_have_evidence.py` is
what requires that test to exist in the first place.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import datetime as dt
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Callable, Iterable
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parent.parent
TABLE = ROOT / "scripts/mutations.toml"
#: One row per file: scripts/mutations/<the row's file, whole>/<the rule's words>.toml. Every pull
#: request that added a row at the end of the one shared table collided with every
#: other; a file per row only meets another pull request adding the same rule.
ROWS = ROOT / "scripts/mutations"
#: Where the one mutated file is recorded while it is mutated. A `finally` does
#: not run when the process is killed, so without this a hard stop leaves a
#: source file switched off and the next person wondering why the suite is red.
RECOVERY = ROOT / "scripts/.mutate-recovery.json"
#: Where each suite run keeps its temporary files, one folder per run, removed when it
#: ends. Outside the checkout, where a test making a git repository of its own would
#: find this one instead; named after the checkout, so two never sweep each other's.
MUTATE_TMP = pathlib.Path(tempfile.gettempdir()) / (
    "claude-voice-mutate-" + hashlib.sha256(str(ROOT).encode()).hexdigest()[:8]
)


def test_name_for(rule: str) -> str:
    """The test name a rule requires: its own words, as an identifier.

    Imported by ``tests/test_rules_have_evidence.py`` so the rule is written
    once. A rule named "a spoken reply is capped" wants a test called
    ``test_a_spoken_reply_is_capped``.
    """
    words = re.sub(r"[^a-z0-9]+", "_", rule.lower())
    return "test_" + re.sub(r"_+", "_", words).strip("_")


def row_path(rule: dict) -> pathlib.PurePosixPath:
    """Where a rule's row belongs, under ``ROWS``: the whole path of the file it
    switches off, then the rule's own words.

    A rule named "a write is kept" in ``src/claude_voice/store.py`` goes in
    ``src/claude_voice/store.py/a-write-is-kept.toml``. The whole path, extension
    included, is the same layout in every repository and every language, and no
    two source files can share a folder.
    """
    words = re.sub(r"[^a-z0-9]+", "-", str(rule["name"]).lower()).strip("-")
    if not words:
        msg = f"the rule {rule['name']!r} has no letter or digit to file its row under; reword it"
        raise SystemExit(msg)
    return pathlib.PurePosixPath(rule["file"]) / f"{words}.toml"


def _rows_in(path: pathlib.Path) -> list[dict]:
    return tomllib.loads(path.read_text(encoding="utf-8")).get("rule", [])


def all_rows(table: pathlib.Path = TABLE, folder: pathlib.Path = ROWS) -> list[dict]:
    """Every row: the shared table first, then one file per row, in path order."""
    found = [(table.name, rule) for rule in (_rows_in(table) if table.exists() else [])]
    for path in sorted(folder.rglob("*.toml")) if folder.is_dir() else []:
        found += [(f"{folder.name}/{path.relative_to(folder).as_posix()}", rule) for rule in _rows_in(path)]
    where: dict[str, str] = {}
    for place, rule in found:
        if rule["name"] in where:
            msg = (
                f"the rule {rule['name']!r} has two rows, in {where[rule['name']]} and in {place};"
                f" delete one and keep {folder.name}/{row_path(rule)}"
            )
            raise SystemExit(msg)
        where[rule["name"]] = place
    return [rule for _, rule in found]


def named_row(rows: list[dict], name: str) -> list[dict]:
    """The one row called `name`, to prove it alone before a push."""
    found = [rule for rule in rows if rule["name"] == name]
    if not found:
        raise SystemExit(f"no row is named {name!r}; a row's name is its `name =` line")
    return found


def new_or_changed(now: list[dict], before: list[dict]) -> list[dict]:
    """The rows in `now` that are not word for word among `before`."""
    return [rule for rule in now if rule not in before]


def _git(root: pathlib.Path, *args: str) -> subprocess.CompletedProcess[str]:
    # A file monitor the repository's own settings name would otherwise start with diff and ls-files.
    return subprocess.run(
        ["git", "-C", str(root), "-c", "core.fsmonitor=false", *args], capture_output=True, text=True, check=False
    )


def changed_since(ref: str, root: pathlib.Path = ROOT) -> list[dict]:
    """The rows added or changed since the commit `ref`, in the order a full run takes them.

    Only files git says changed are read at `ref`, so a run over a batch costs one read per
    changed row file. Git is asked for names and raw file contents only, never a diff tool,
    filter or file monitor a repository's own settings could name. `ref` is turned into a
    commit id first, so git never reads it as one of its own options.
    """
    resolved = _git(root, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}")
    if resolved.returncode:
        raise SystemExit(f"--changed-since {ref[:40]!r} is not a commit")
    commit = resolved.stdout.strip()
    before: list[dict] = []
    now: list[dict] = []
    for was, is_now in _row_texts(commit, root):
        before += tomllib.loads(was).get("rule", []) if was else []
        now += tomllib.loads(is_now).get("rule", []) if is_now else []
    fresh = new_or_changed(now, before)
    return [rule for rule in all_rows(root / TABLE.relative_to(ROOT), root / ROWS.relative_to(ROOT)) if rule in fresh]


def _row_texts(commit: str, root: pathlib.Path) -> list[tuple[str, str]]:
    """Each row file changed since `commit`: its text then and now, empty where it was not."""
    where = [TABLE.relative_to(ROOT).as_posix(), ROWS.relative_to(ROOT).as_posix()]
    listed = _git(root, "diff", "--name-only", "--no-ext-diff", "--no-renames", commit, "--", *where)
    named = _git(root, "ls-files", "--others", "--exclude-standard", "--", *where)
    if listed.returncode or named.returncode:
        raise SystemExit(f"git could not list the changed rows: {(listed.stderr or named.stderr).strip()[:200]}")
    texts = []
    for name in sorted(set(listed.stdout.splitlines()) | set(named.stdout.splitlines())):
        old = _git(root, "cat-file", "blob", f"{commit}:{name}")
        now = (root / name).read_text(encoding="utf-8") if (root / name).exists() else ""
        texts.append((old.stdout if old.returncode == 0 else "", now))
    return texts


#: A pull request's line naming a row it removes on purpose, and why (batch-only-checks v1.4).
ROW_REMOVED = re.compile(r"^Row removed: (.+?) - \S", re.MULTILINE)


def removals_named(body: str) -> set[str]:
    """The rules a pull request's body names as removed on purpose."""
    return {name.strip() for name in ROW_REMOVED.findall(body)}


def removed_rows(commit: str, named: set[str], root: pathlib.Path = ROOT) -> list[str]:
    """Each row deleted since `commit`, or moved out of the rows, that the body gives no reason for.

    A row moved within the rows keeps its name and is no removal: it is selected as changed.
    """
    texts = _row_texts(commit, root)
    said = _load(VOICE_CHECKS / "gates.py").row_changes([was for was, _ in texts], [now for _, now in texts])
    excused = {f"deletes the row {name!r}" for name in named}
    # RULE: a removed mutation row fails the selected run unless the body names it
    return [line for line in said if not line.startswith("changes the row") and line not in excused]


def misfiled(folder: pathlib.Path = ROWS) -> list[str]:
    """Row files that hold other than one row, or sit where their rule does not put them."""
    found = []
    for path in sorted(folder.rglob("*.toml")) if folder.is_dir() else []:
        here = pathlib.PurePosixPath(path.relative_to(folder).as_posix())
        rows = _rows_in(path)
        if len(rows) != 1:
            found.append(f"{here} holds {len(rows)} rows; give each rule a file of its own")
        elif here != (belongs := row_path(rows[0])):
            found.append(f"{here} should be {belongs}; move it there")
    return found


def line_of(text: str, pattern: str, occurrence: int) -> int:
    """Find the one line a rule lives on, by pattern rather than by number."""
    seen = 0
    for i, line in enumerate(text.splitlines()):
        if re.search(pattern, line):
            seen += 1
            if seen == occurrence:
                return i
    msg = f"no line {occurrence} matching {pattern!r}"
    raise SystemExit(msg)


def switched_off(text: str, rule: dict[str, object]) -> str:
    """The file's text with the rule's whole line replaced, keeping its indentation."""
    lines = text.splitlines()
    i = line_of(text, str(rule["find"]), int(str(rule.get("occurrence", 1))))
    # Keep the line's own indentation: a replacement that carries its own
    # would have to be kept in step with the source, and silently would not be.
    indent = lines[i][: len(lines[i]) - len(lines[i].lstrip())]
    lines[i] = indent + str(rule["replace"]).strip()
    return "\n".join(lines) + "\n"


def _load(path: pathlib.Path) -> Any:
    """A module loaded by its path: the bridge installs neither voice-checks nor its own scripts."""
    spec = importlib.util.spec_from_file_location(f"mutate_{path.stem}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"can't load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


VOICE_CHECKS = ROOT / "packages" / "voice-checks" / "src" / "voice_checks"

#: A rule's marker in the source, as the evidence checks read it. Spelled once, in voice-checks.
MARKER: re.Pattern[str] = _load(VOICE_CHECKS / "left_behind.py").MARKER

#: What judges a mutation run, beside the gate files. A change to one runs the whole table.
JUDGES = ("scripts/mutate.py", "scripts/shards.py", "scripts/ratchet.py", "tests/conftest.py", "tests/fakes*.py")
#: Gate paths that select only their own rules: a row selects itself, and a script its rules.
OWN_RULES_ONLY = ("**/scripts/mutations/**", "scripts/**")


def matches(path: str, globs: Iterable[str]) -> bool:
    """Whether a repo-relative path is one of the globs, read as the gate list reads them."""
    return bool(_load(VOICE_CHECKS / "gates.py").gate(path, globs))


def whole_table_paths(root: pathlib.Path = ROOT) -> list[str]:
    """The paths whose change runs every rule (batch-only-checks v1.3 b).

    The gate files, the judges of the run, and every path that runs every check in CI.
    """
    gates = _load(VOICE_CHECKS / "gates.py").paths(root)
    # RULE: a change to a script or a row selects only its own rules
    kept = [glob for glob in gates if glob not in OWN_RULES_ONLY]
    return sorted({*kept, *JUDGES, *_load(ROOT / "scripts" / "ci_scope.py").EVERYTHING})


def imported_files(test_file: pathlib.Path, root: pathlib.Path = ROOT) -> set[str]:
    """The files under tests/ that a test file imports, read from its text without running it."""
    tree = ast.parse(test_file.read_text(encoding="utf-8"))
    names = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    names |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    found = set()
    for name in names:
        dotted = name.removeprefix("tests.").replace(".", "/")
        for place in (f"tests/{dotted}.py", f"tests/{dotted}/__init__.py"):
            if (root / place).is_file():
                found.add(place)
    return found


def source_imports(source: pathlib.Path, root: pathlib.Path = ROOT) -> set[str]:
    """The files under src/ that a source file imports, read from its text without running it.

    Used only with --follow-source-imports (batch-only-checks v1.2 f3), off until measured.
    """
    if not source.is_file():
        return set()
    dotted: set[str] = set()
    for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            dotted |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            dotted |= _from_names(node, source, root)
    places = (f"src/{name.replace('.', '/')}{end}" for name in dotted for end in (".py", "/__init__.py"))
    return {place for place in places if (root / place).is_file()}


def _from_names(node: ast.ImportFrom, source: pathlib.Path, root: pathlib.Path) -> set[str]:
    """The dotted names a `from` import may mean: its module, and each name as a module in it."""
    module = node.module or ""
    if node.level:
        package = ".".join(source.relative_to(root / "src").parent.parts[: -(node.level - 1) or None])
        module = f"{package}.{module}".strip(".")
    return {module, *(f"{module}.{alias.name}" for alias in node.names)}


def _source_reached(rule: dict, changed: set[str], sources_of: Callable[[str], set[str]] | None) -> bool:
    """With the option on, whether the rule's source imports a changed module."""
    # RULE: with the option a rule whose source imports a changed module is selected
    return sources_of is not None and bool(changed.intersection(sources_of(rule["file"])))


def _touches(rule: dict, changed: set[str], files_of: Callable[[str], list[str]], imports_of: Callable) -> bool:
    """Whether a change reaches what a rule's verdict rests on: its source, its tests, their helpers."""
    # RULE: a rule whose source changed is selected
    if rule["file"] in changed:
        return True
    tests = files_of(test_name_for(rule["name"]))
    # RULE: a rule whose test file changed is selected
    if changed.intersection(tests):
        return True
    # RULE: a rule whose test imports a changed tests module is selected
    return any(changed.intersection(imports_of(test)) for test in tests)


def _rows_changed(rows: list[dict], touched: set[str], fresh: list[dict]) -> list[dict]:
    """The rows added or changed, and those whose file changed: a row moved within the rows is
    word for word the same, so its file's old place is what changed."""
    where = ROWS.relative_to(ROOT).as_posix()
    return [rule for rule in rows if rule in fresh or f"{where}/{row_path(rule)}" in touched]


def selected(
    rows: list[dict],
    changed: list[str],
    fresh: list[dict],
    whole: Iterable[str],
    files_of: Callable[[str], list[str]],
    imports_of: Callable[[str], set[str]],
    sources_of: Callable[[str], set[str]] | None = None,
) -> list[dict]:
    """The rows a change reaches, in their order; every row when it reaches what judges them all.

    `fresh` holds the rows added or changed; `files_of` gives a test's files, `imports_of` a
    test file's helpers under tests/, and `sources_of`, when given, a source file's imports.
    """
    # RULE: a change to a whole table path selects every rule
    if any(matches(path, whole) for path in changed):
        return list(rows)
    touched = set(changed)
    picked = _rows_changed(rows, touched, fresh)
    picked += [rule for rule in rows if _source_reached(rule, touched, sources_of)]
    # RULE: a rule whose row changed is selected
    return [rule for rule in rows if rule in picked or _touches(rule, touched, files_of, imports_of)]


def selection_base(before: str, root: pathlib.Path = ROOT) -> str | None:
    """The commit a run selects from, or None when the change cannot be traced and runs everything.

    A push names `before`: all zeros for a new branch, a commit gone from the clone, or one a
    forced push left off the branch. None of those says what changed, so none selects.
    """
    if not re.fullmatch(r"[0-9a-f]{7,64}", before) or set(before) == {"0"}:
        return None
    known = _git(root, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{before}^{{commit}}")
    if known.returncode:
        return None
    commit = known.stdout.strip()
    ancestor = _git(root, "merge-base", "--is-ancestor", commit, "HEAD")
    # RULE: a push that cannot be traced runs the whole table
    return commit if ancestor.returncode == 0 else None


def files_changed(base: str, root: pathlib.Path = ROOT) -> list[str]:
    """Every file changed since `base`, a moved file under both its names, and new untracked ones.

    It diffs the checkout against `base`. On a pull request the checkout is GitHub's merge
    commit, so a change main made after `base` is counted too, which selects more, never less.
    """
    listed = _git(root, "diff", "--name-only", "--no-ext-diff", "--no-renames", base)
    named = _git(root, "ls-files", "--others", "--exclude-standard")
    if listed.returncode or named.returncode:
        raise SystemExit(f"git could not list the changed files: {(listed.stderr or named.stderr).strip()[:200]}")
    return sorted(set(listed.stdout.splitlines()) | set(named.stdout.splitlines()))


def select_since(ref: str, root: pathlib.Path = ROOT, follow_sources: bool = False) -> list[dict]:
    """The rows whose rule a change since `ref` reaches; every row when it cannot be traced."""
    rows = all_rows(root / TABLE.relative_to(ROOT), root / ROWS.relative_to(ROOT))
    base = selection_base(ref, root)
    if base is None:
        print(f"{ref[:12]!r} is not on this branch's history here, so every rule runs")  # noqa: T201
        return rows
    return selected(
        rows,
        files_changed(base, root),
        changed_since(base, root),
        whole_table_paths(root),
        files_naming,
        lambda path: imported_files(root / path, root),
        (lambda path: source_imports(root / path, root)) if follow_sources else None,
    )


def repeated_markers(path: str, text: str) -> list[str]:
    """Each rule marked more than once in one file, with the lines of its first two markers.

    The checks read a rule's first marker only, so a second one would never be read.
    """
    first: dict[str, int] = {}
    said = []
    for number, line in enumerate(text.splitlines(), start=1):
        if (m := MARKER.search(line)) is None:
            continue
        if m.group(1) not in first:
            first[m.group(1)] = number
        elif first[m.group(1)] > 0:
            said.append(f"{path}: {m.group(1)!r} is marked on lines {first[m.group(1)]} and {number}")
            first[m.group(1)] = 0  # named once, however many more follow
    return said


def ambiguous(text: str, rule: dict[str, object]) -> str | None:
    """Why a row's pattern leaves its line unclear, as one sentence, or None when it does not.

    The sentence comes back only when the pattern matches two or more lines and the row has
    no occurrence. It is None when the row names an occurrence, which settles the line, and
    when the pattern matches one line or none. A pattern that matches nothing is not judged
    here: line_of stops the run when it looks for that rule's line.

    A pattern on several lines with no occurrence took the first of them. New code above
    the rule, with the same words, then took the rule's place, and the run tested that.
    """
    if "occurrence" in rule:
        return None
    hits = [i + 1 for i, line in enumerate(text.splitlines()) if re.search(str(rule["find"]), line)]
    if len(hits) < 2:  # noqa: PLR2004 - one line is clear
        return None
    where = ", ".join(str(n) for n in hits[:-1]) + f" and {hits[-1]}"
    return f"the pattern matches lines {where}; name the one meant with occurrence"


def broken(file: str, mutated: str) -> str | None:
    """Why a mutated Python file no longer compiles, or None when it does.

    A replacement cut off mid-expression stops the module importing, so every
    test in its files errors and none is the rule's own: the run would call the
    rule killed by another test when the row itself is wrong.
    """
    if not file.endswith(".py"):
        return None
    try:
        compile(mutated, file, "exec")
    except SyntaxError as e:
        return f"line {e.lineno}: {e.msg}"
    return None


def _open_up(place: pathlib.Path) -> None:
    """Give the owner back every right on one folder or file, adding to the rights it has.

    A link is left alone: changing its rights would change whatever it points to,
    which may be outside the run's folder.
    """
    if place.is_symlink():
        return
    with contextlib.suppress(OSError):
        place.chmod(place.stat().st_mode | stat.S_IRWXU)


def _writable_again(func: Callable[[str], object], path: str, _exc: object) -> None:
    """Let a refused delete through: open up the path and its folder, then try again."""
    for place in (pathlib.Path(path).parent, pathlib.Path(path)):
        _open_up(place)
    func(path)


def _remove(folder: pathlib.Path) -> None:
    """Delete a run's folder, even where a test took away the rights to read or delete it."""
    if not folder.exists():
        return
    # A folder a test shut (mode 0) cannot even be listed, so open every folder first;
    # the handler then covers anything that still refuses.
    for place, folders, _ in os.walk(folder):
        for name in folders:
            _open_up(pathlib.Path(place) / name)
    shutil.rmtree(folder, onexc=_writable_again)


def sweep() -> None:
    """Remove what an earlier run, killed before it could clean up, left behind."""
    # RULE: a killed run's temporary files are swept at the next start
    for left in MUTATE_TMP.iterdir() if MUTATE_TMP.is_dir() else []:
        _remove(left)


#: The runner's own source. Its rows switch its own lines off in turn, as any other file's do.
SELF = "scripts/mutate.py"


def check_self() -> None:
    """Put the runner back first, if a run was killed while one of its own lines was off.

    Every other repair stands on this one, so no row ever switches it off. The process now
    running was read from the mutated file, so once the file is back it starts over.
    """
    if not RECOVERY.is_file():
        return
    kept = json.loads(RECOVERY.read_text(encoding="utf-8"))
    path = ROOT / SELF
    if kept["file"] != SELF or path.read_bytes() == kept["original"].encode("utf-8"):
        return
    if path.read_bytes() != kept["mutated"].encode("utf-8"):
        msg = (
            f"{SELF} was left mutated by a killed run and has changed since; not touching it."
            f" Put it back with: git -C {ROOT} restore {SELF}"
        )
        raise SystemExit(msg)
    path.write_bytes(kept["original"].encode("utf-8"))
    RECOVERY.unlink()
    print(f"repaired {SELF}, left mutated by a run that was killed; starting again", flush=True)  # noqa: T201
    os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])  # noqa: S606 - the same run, restored


def in_order(rows: list[dict]) -> list[dict]:
    """Every row, the runner's own last, each group in the order it came.

    A row of the runner's own is the one that can leave the runner itself broken when a run
    is killed. Last, every other file's evidence is already gathered by then.
    """
    # RULE: the runner's own rows run last
    return sorted(rows, key=lambda rule: rule["file"] == SELF)


def repair() -> None:
    """Put back a file an earlier run was killed in the middle of mutating."""
    if not RECOVERY.is_file():
        return
    kept = json.loads(RECOVERY.read_text(encoding="utf-8"))
    path = ROOT / kept["file"]
    if path.read_text(encoding="utf-8") == kept["mutated"]:
        path.write_text(kept["original"], encoding="utf-8", newline="")
        print(f"repaired {kept['file']}, left mutated by a run that was killed")  # noqa: T201
    else:
        print(f"{kept['file']} was left mutated and has since changed; not touching it")  # noqa: T201
    RECOVERY.unlink()


def restore(path: pathlib.Path, original: str, mutated: str) -> bool:
    """Put a file back, unless somebody else changed it while the suite ran."""
    if path.read_text(encoding="utf-8") != mutated:
        # Restoring now would overwrite an edit made while this was running,
        # which is a silent way to lose somebody's work.
        # RULE: a file changed during the run is never restored over
        return False
    path.write_text(original, encoding="utf-8", newline="")
    return True


#: Colour codes pytest writes around FAILED, which a line-anchored pattern
#: would otherwise never match.
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def files_naming(test: str) -> list[str]:
    """The test files that define `test`; the whole suite when none does."""
    pattern = re.compile(rf"^\s*(?:async )?def {re.escape(test)}\(", re.MULTILINE)
    found = [
        p.relative_to(ROOT).as_posix()
        for p in sorted((ROOT / "tests").rglob("test_*.py"))
        if pattern.search(p.read_text(encoding="utf-8"))
    ]
    return found


def run_suite(targets: list[str] | None = None) -> tuple[int, list[str], list[str]]:
    """Run the tests (only `targets` when given) and give back how many went red, the names of
    those that failed, and what each ERROR line names: a test at setup or teardown, or a file."""
    # Two mutations that replace equal-length text leave files of identical
    # size, and CPython validates a cached .pyc from the source's modification
    # time and size -- both at one-second resolution. Inside the same second
    # the next run would import the previous mutation's bytecode and measure
    # the wrong rule, so no bytecode is written at all.
    # RULE: two mutations never share a bytecode cache
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    MUTATE_TMP.mkdir(parents=True, exist_ok=True)
    temporary = pathlib.Path(tempfile.mkdtemp(prefix="run-", dir=MUTATE_TMP))
    # A mutant that switches off a cleanup leaks into the suite's temporary folder. Pointing that
    # here keeps the leak in this run's folder, removed below, out of the machine's.
    # RULE: a mutant's leaked temporary folder stays inside the run's own folder
    env["TMPDIR"] = str(temporary)
    try:
        # A plain run is enough here, unlike a ratchet step: nothing outside stops it on its own.
        # A stop ends this whole process, whose own handling puts the mutated line back in a
        # `finally`, and `subprocess.run` kills the suite when its wait is cut short.
        r = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "--tb=no",
                "--color=no",
                "-p",
                "no:cacheprovider",
                f"--basetemp={temporary}",
                *(targets or []),
            ],
            capture_output=True,
            text=True,
            cwd=ROOT,
            check=False,
            env=env,
        )
    finally:
        # RULE: a suite run leaves no temporary files behind
        _remove(temporary)
    # --color=no covers the usual run; stripping covers a configuration that
    # turns colour back on, which would otherwise make every kill unattributable.
    # RULE: a coloured failure line is still attributed
    plain = ANSI.sub("", r.stdout)
    return outcome(plain)


def outcome(plain: str) -> tuple[int, list[str], list[str]]:
    """What a quiet pytest run printed, read as how many went red, which failed, and which errored.

    A test can go red at setup or teardown, and a test file can fail to load: pytest names each
    of those on an ERROR line, not a FAILED one. Both count, and both are kept, so a rule whose
    own test only errored is named as such instead of being taken for another test's kill.
    """
    summary = next((line for line in reversed(plain.splitlines()) if line.strip()), "")
    # RULE: failures and errors both count as tests gone red
    red = sum(int(n) for n in re.findall(r"(\d+) (?:failed|errors?)\b", summary))
    failed = re.findall(r"^FAILED (\S+)", plain, re.MULTILINE)
    errored = re.findall(r"^ERROR (\S+)", plain, re.MULTILINE)
    return red, [_test_name(f) for f in failed], errored


def _test_name(test_id: str) -> str:
    """A test's own name from its pytest id: no file, no class and no parameters."""
    return test_id.split("::")[-1].split("[")[0]


def stop_cleanly() -> None:
    """Turn a polite stop into an ordinary exit, so every `with` and `finally` still runs.

    CI cancels a run, and a closed terminal ends one, with a stop signal. Python's own answer to
    it is to end at once, cleaning up nothing, which left whole folders in the temporary folder.
    """

    def stop(signum: int, _frame: object) -> None:
        # A second signal (GitHub sends an interrupt, then a stop) must not cut the cleanup short.
        for later in ("SIGTERM", "SIGHUP", "SIGINT"):
            if hasattr(signal, later):
                signal.signal(getattr(signal, later), signal.SIG_IGN)
        raise SystemExit(128 + signum)

    for name in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, name):  # Windows has neither
            # RULE: a stopped mutation run still cleans up
            signal.signal(getattr(signal, name), stop)


def _checked(parser: argparse.ArgumentParser) -> argparse.Namespace:
    """The command line, refused where its options cannot go together."""
    args = parser.parse_args()
    if args.changed_since and args.changed_since.startswith("-"):
        # git would read such a ref as one of its own options, such as --output=FILE
        parser.error("--changed-since takes a commit, not an option")
    if args.changed_since and (args.json or args.write):
        parser.error("--changed-since runs only some rows, so it writes no evidence; drop --json and --write")
    if args.files_changed_since is not None and (args.changed_since or args.write):
        parser.error("--files-changed-since runs a selection: not with --changed-since, and it writes no evidence")
    if args.row is not None:
        _check_one_row(parser, args)
    if args.plan is not None:
        _check_sharded(parser, args)
    elif args.shard or args.merge:
        parser.error("--shard and --merge need --plan, the file the plan step wrote")
    return args


def _check_one_row(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """A run of one row proves that row only: it writes nothing, and takes no other selection."""
    if args.json or args.write:
        parser.error("--row runs one row, so it writes no evidence; drop --json and --write")
    if args.changed_since or args.files_changed_since is not None:
        parser.error("--row names its one row; drop --changed-since and --files-changed-since")


def judges_removals(event: str) -> bool:
    """Whether this run judges removed rows: a pull request does, with the body that names them.

    Main's push has no body. The batch that removed a row was judged on its pull request, so the
    push that lands it is not judged again.
    """
    # RULE: removed rows are judged on pull requests and not again on mains push
    return event != "push"


def _unnamed_removals(since: str, root: pathlib.Path = ROOT) -> bool:
    """Say each row removed since `since` that the body in ROWS_REMOVED gives no reason for."""
    base = selection_base(since, root)
    judged = judges_removals(os.environ.get("GITHUB_EVENT_NAME", ""))
    # RULE: a base that cannot be traced fails the removed row check
    untraced = judged and base is None
    if untraced:
        print(f"REMOVED  {since[:12]!r} cannot be traced here, so no row can be shown kept")  # noqa: T201
    gone = removed_rows(base, removals_named(os.environ.get("ROWS_REMOVED", "")), root) if judged and base else []
    for line in gone:
        print(f"REMOVED  {line}")  # noqa: T201
        # RULE: a removed row is named in the log as well
        print(f"mutation: {line}", file=sys.stderr)  # noqa: T201
    if gone:
        print("Name each on a line of the body: Row removed: <rule> - <reason>")  # noqa: T201
    return bool(gone) or untraced


def _nothing_selected(since: str, to: pathlib.Path | None) -> int:
    """A selection that reaches no rule passes, and says so in the tally the ratchet reads."""
    print(f"no rule's row, source or tests changed since {since[:12]}")  # noqa: T201
    # RULE: a selection that reaches no rule passes the ratchet
    print("\n0/0 rules turned off the test that names them")  # noqa: T201
    publish(to, [])
    return 0


def _chosen(changed_since_ref: str | None, files_since: str | None, follow_sources: bool = False) -> list[dict]:
    """The rows this run takes: a selection, the rows changed, or every row."""
    if files_since is not None:
        return select_since(files_since, follow_sources=follow_sources)
    return changed_since(changed_since_ref) if changed_since_ref else all_rows()


def _parser() -> argparse.ArgumentParser:
    """The command line this check takes."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", type=pathlib.Path, help="write the evidence table here")
    parser.add_argument("--json", type=pathlib.Path, help="write the run's figures here, for the checks to keep")
    parser.add_argument(
        "--changed-since",
        metavar="REF",
        help="run only the rows added or changed since this commit, such as origin/main, before a push",
    )
    parser.add_argument(
        "--files-changed-since",
        metavar="SHA",
        help="run only the rules whose row, source or tests changed since this commit; every rule"
        " when it is not an ancestor here. ROWS_REMOVED holds the body that names removed rows",
    )
    parser.add_argument(
        "--follow-source-imports",
        action="store_true",
        help="with --files-changed-since, also the rules whose source imports a changed src/ module;"
        " off until two batches have measured it",
    )
    parser.add_argument(
        "--row", metavar="NAME", help="run only the row with this name, to prove its test before a push"
    )
    parser.add_argument(
        "--plan",
        type=pathlib.Path,
        metavar="FILE",
        help="the shard plan: written with --files-changed-since, read with --shard or --merge",
    )
    parser.add_argument("--shards", type=int, default=6, help="with --plan, how many shards the rows are dealt to")
    parser.add_argument("--shard", metavar="I/N", help="run shard I of N from --plan; --json is its file")
    parser.add_argument(
        "--merge",
        type=pathlib.Path,
        nargs="+",
        metavar="SHARD_FILE",
        help="judge every shard's file against --plan; --json gets the figures of one run",
    )
    return parser


def _check_sharded(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """A sharded run is one of three steps, each with only the options it reads."""
    if args.shard and args.merge:
        parser.error("--shard runs one shard and --merge judges them all; give one")
    if args.changed_since or args.write or args.row is not None:
        parser.error("--plan is CI's split run; drop --changed-since, --write and --row")
    if (args.shard or args.merge) and (args.json is None or args.files_changed_since is not None):
        parser.error("--shard and --merge read the plan's selection and need --json to write to")
    if not (args.shard or args.merge) and args.files_changed_since is None:
        parser.error("--plan alone writes the plan, from --files-changed-since")
    if args.shards < 1:
        parser.error("--shards takes one or more")


def main() -> int:
    """Mutate every rule in turn, restore the tree, and report."""
    args = _checked(_parser())

    check_self()
    stop_cleanly()
    repair()
    sweep()
    if args.plan is not None:
        return _sharded(args)
    if args.files_changed_since is not None and _unnamed_removals(args.files_changed_since):
        return 1
    chosen = _chosen(args.changed_since, args.files_changed_since, args.follow_source_imports)
    rules = in_order(named_row(chosen, args.row) if args.row is not None else chosen)
    # RULE: an empty rule table is not a crash
    if not rules:
        return _none_to_run(args)
    results, bad_rows, lost = _run_rules(rules)
    failing = _tally(results, bad_rows, lost)
    if args.write:
        args.write.write_text(report(results, *_weak(results)), encoding="utf-8", newline="")
    publish(args.json, results)
    return 1 if failing else 0


def _none_to_run(args: argparse.Namespace) -> int:
    """What a run with no rule to take says and returns: a selection, or a table with no rows."""
    if args.files_changed_since is not None:
        return _nothing_selected(args.files_changed_since, args.json)
    if args.changed_since:
        print(f"no rows added or changed since {args.changed_since}")  # noqa: T201
        return 0
    # A scaffolded repository starts with a table of comments and no rows.
    print(f"no rules in {ROWS.relative_to(ROOT).as_posix()} yet; add one file per rule the code enforces")  # noqa: T201
    return 0


def _split() -> Any:
    """The shard rules, read from disk afresh, as a row of their own may have switched one off."""
    spec = importlib.util.spec_from_file_location("mutation_shards", ROOT / "scripts/shards.py")
    assert spec is not None and spec.loader is not None  # noqa: S101 - the file sits beside this one
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _head() -> str:
    """The commit this checkout stands on."""
    return _git(ROOT, "rev-parse", "HEAD").stdout.strip()


def _sharded(args: argparse.Namespace) -> int:
    """One of the three steps of CI's split run: the plan, one shard, or the merge."""
    split = _split()
    if args.merge:
        return _merge(split, args)
    if args.shard:
        return _shard(split, args)
    return _plan(split, args)


def _plan(split: Any, args: argparse.Namespace) -> int:
    """Select the rows once, deal them to the shards, and write the plan every shard reads."""
    since = args.files_changed_since
    if _unnamed_removals(since):
        return 1
    chosen = in_order(select_since(since, follow_sources=args.follow_source_imports))
    rows = split.keyed([(str(row_path(rule)), rule) for rule in chosen])
    run = f"{os.environ.get('GITHUB_RUN_ID', 'local')}.{os.environ.get('GITHUB_RUN_ATTEMPT', '1')}"
    planned = split.plan(rows, since, _head(), args.shards, run, SELF)
    args.plan.write_text(json.dumps(planned, indent=2) + "\n", encoding="utf-8", newline="")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with pathlib.Path(out).open("a", encoding="utf-8", newline="") as page:
            page.write("".join(f"{line}\n" for line in split.outputs(planned)))
    print(f"planned {planned['count']} rows in {args.shards} shards")  # noqa: T201
    return 0


def _shard(split: Any, args: argparse.Namespace) -> int:
    """Run one shard's own rows, on the plan's commit only, and write its file once all are back."""
    planned = json.loads(args.plan.read_text(encoding="utf-8"))
    found = re.fullmatch(r"(\d+)/(\d+)", args.shard)
    if not found or int(found[2]) != planned["shards"] or int(found[1]) >= planned["shards"]:
        raise SystemExit(f"--shard {args.shard} is not one of the plan's {planned['shards']} shards")
    problem = split.head_problem(planned, _head())
    if problem:
        raise SystemExit(problem)
    index = int(found[1])
    rules = split.shard_rows(planned, index)
    results, bad_rows, lost = _run_rules(rules)
    failing = _tally(results, bad_rows, lost)
    rows = _statuses(planned["lists"][index], rules, results, bad_rows, lost)
    args.json.write_text(
        json.dumps(split.shard_file(planned, index, rows), indent=2) + "\n", encoding="utf-8", newline=""
    )
    return 1 if failing else 0


def _statuses(keys: list[str], rules: list[dict], results: list[Result], bad: list[str], lost: list[str]) -> list[dict]:
    """Each of a shard's rows with what became of it, in the shard's order."""
    ran = {result[0]: result for result in results}
    rows = []
    for key, rule in zip(keys, rules, strict=True):
        row: dict[str, Any] = {"key": key, "name": rule["name"], "file": rule["file"]}
        if rule["name"] in bad:
            row["status"] = "BROKEN"
        elif rule["name"] in ran:
            _, _, count, own, by_own = ran[rule["name"]]
            verdict = "KILLED" if by_own else ("BY LUCK" if count else "SURVIVED")
            row |= {"tests_red": count, "own_test": own, "own_test_red": by_own}
            row["status"] = "CHANGED" if rule["file"] in lost else verdict
        rows.append(row)
    return rows


def _shard_doc(path: pathlib.Path) -> Any:
    """One shard's file as sent, or None when it is missing or not JSON."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _merge(split: Any, args: argparse.Namespace) -> int:
    """Judge every shard's file against the plan; write one run's figures only when all pass."""
    planned = _shard_doc(args.plan)
    if not isinstance(planned, dict):
        print("mutation: there is no plan; the plan job's log says why", file=sys.stderr)  # noqa: T201
        return 1
    sent: dict[int, Any] = {}
    problems = []
    for path in args.merge:
        doc = _shard_doc(path)
        index = doc.get("index") if isinstance(doc, dict) else None
        if isinstance(index, int) and index not in sent:
            sent[index] = doc
        elif doc is not None:
            problems.append(f"{path.name} is not one shard's own file")
    problems += split.merge_problems(planned, sent, json.loads(os.environ.get("NEEDS") or "{}"), _head())
    for problem in problems:
        print(f"mutation: {problem}", file=sys.stderr)  # noqa: T201
    if problems:
        return 1
    results = split.results(planned, sent)
    _tally(results, [], [])
    publish(args.json, results)
    return 0


#: One rule's run: its name, its file, the tests gone red, its own test's name, and whether that one went red.
Result = tuple[str, str, int, str, bool]


def _run_rules(rules: list[dict]) -> tuple[list[Result], list[str], list[str]]:
    """Turn each rule's line off in turn and run its tests, putting the line back after.

    Gives the results, the rows that could not be run, and the files changed while mutated.
    """
    results: list[Result] = []
    lost: list[str] = []
    bad_rows: list[str] = []
    standing: tuple[pathlib.Path, str, str] | None = None
    try:
        for rule in rules:
            path = ROOT / rule["file"]
            # Read each file as it is now, not as it was when the run began: a
            # bulk snapshot taken up front is restored over anything edited
            # since, and losing an edit that way costs more than the run.
            text = path.read_text(encoding="utf-8")
            mutated, fault = _mutated_or_fault(text, rule)
            if fault:
                bad_rows.append(rule["name"])
                print(f"BROKEN   {rule['name']}: {fault}")  # noqa: T201
                continue
            RECOVERY.write_text(
                json.dumps({"file": rule["file"], "original": text, "mutated": mutated}), encoding="utf-8", newline=""
            )
            path.write_text(mutated, encoding="utf-8", newline="")
            standing = (path, text, mutated)
            # Only the files holding the rule's own test: the suite once per rule outgrew
            # the time the check has. A rule with no test of its own runs the whole suite.
            ran = run_suite(files_naming(test_name_for(rule["name"])))
            if not restore(path, text, mutated):
                lost.append(rule["file"])
            standing = None
            RECOVERY.unlink(missing_ok=True)
            results.append(_judged(rule, *ran))
    finally:
        if standing is not None:
            restore(*standing)
        RECOVERY.unlink(missing_ok=True)
    return results, bad_rows, lost


def _mutated_or_fault(text: str, rule: dict) -> tuple[str, str | None]:
    """The file with the rule's line off, or why the row cannot be run, as one sentence."""
    unclear = ambiguous(text, rule)
    if unclear:
        return "", unclear
    mutated = switched_off(text, rule)
    why = broken(rule["file"], mutated)
    if why:
        return mutated, f"the replacement is not valid code ({why})"
    return mutated, None


def _judged(rule: dict, count: int, failed: list[str], errored: list[str]) -> Result:
    """One rule's result, said as its verdict; when its own test did not fail, what did."""
    # A kill by some other test is not evidence about this rule.
    own = test_name_for(rule["name"])
    # RULE: a rule's own test that errors at setup or teardown still kills it, and is named so
    only_errored = own not in failed and own in [_test_name(e) for e in errored if "::" in e]
    by_its_own = own in failed or only_errored
    verdict = "KILLED  " if by_its_own else ("BY LUCK " if count else "SURVIVED")
    said = " (its own test errored at setup or teardown)" if only_errored else ""
    print(f"{verdict} {rule['name']}: {count}{said}")  # noqa: T201
    if not by_its_own:
        # RULE: a rule its own test did not kill shows what failed and what errored
        print(f"         failed: {', '.join(failed) or 'none'}; errors: {', '.join(errored) or 'none'}")  # noqa: T201
    return (rule["name"], rule["file"], count, own, by_its_own)


def _tally(results: list[Result], bad_rows: list[str], lost: list[str]) -> bool:
    """Say how the run went, and whether any of it fails the check."""
    survived, lucky = _weak(results)
    proven = len(results) - len(survived) - len(lucky)
    print(f"\n{proven}/{len(results)} rules turned off the test that names them")  # noqa: T201
    if survived:
        print("SURVIVED, so nothing protects them:", ", ".join(survived))  # noqa: T201
    if lucky:
        print("KILLED BY ANOTHER TEST, so the evidence is not about them:", ", ".join(lucky))  # noqa: T201
    if bad_rows:
        print(  # noqa: T201
            "BROKEN ROW, so nothing was tested; make the replacement a whole valid line,"
            " and give a pattern on several lines its occurrence:",
            ", ".join(bad_rows),
        )
    if lost:
        print("CHANGED WHILE MUTATED, so left as they are:", ", ".join(sorted(set(lost))))  # noqa: T201
        print("Edit the tree while this runs and the result is not about your code.")  # noqa: T201
    return bool(survived or lucky or lost or bad_rows)


def _weak(results: list[Result]) -> tuple[list[str], list[str]]:
    """The rules nothing noticed, and those only another test noticed."""
    survived = [name for name, _, count, _, _ in results if count == 0]
    lucky = [name for name, _, count, _, own in results if count and not own]
    return survived, lucky


def figures(results: list[Result]) -> dict[str, Any]:
    """The run as numbers, in the shape every voice repository writes."""
    rules = [
        {"name": name, "file": file, "tests_red": count, "own_test_red": by_own}
        for name, file, count, _, by_own in results
    ]
    # RULE: the mutation report counts only rules whose own test went red
    return {"killed": sum(rule["own_test_red"] for rule in rules), "total": len(rules), "rules": rules}


def publish(to: pathlib.Path | None, results: list[Result]) -> None:
    """Give the run to the checks: its figures to `to`, its table to the run's summary page."""
    if to:
        to.write_text(json.dumps(figures(results), indent=2) + "\n", encoding="utf-8", newline="")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with pathlib.Path(summary).open("a", encoding="utf-8", newline="") as page:
            page.write(report(results, *_weak(results)))


def report(results: list[Result], survived: list[str], lucky: list[str]) -> str:
    """Render the run as the evidence page."""
    rows = "\n".join(
        f"| {name} | {count} | `{own}` | {'yes' if by_own else 'NO'} |" for name, _, count, own, by_own in results
    )
    proven = len(results) - len(survived) - len(lucky)
    verdict = (
        f"**Result: {proven} of {len(results)} rules turned off the test that names them.**"
        + (" None survived." if not survived else f" Survived: {', '.join(survived)}.")
        + ("" if not lucky else f" Killed only by other tests: {', '.join(lucky)}.")
    )
    return f"""# Every rule, turned off in turn

*Run {dt.datetime.now(dt.UTC).date()} by `python scripts/mutate.py --write
evidence/tests/rule-mutations.md`, which is how to repeat it. The script
restores every file it touched before it exits. Each rule runs the test files
that hold its own test, so a count is the failures in those files.*

Green on a first run proves nothing: a test that has never been red tests
nothing. Where a rule is written before its test, the test is run red first.
Where a rule already exists, this is the substitute. Each rule is disabled in
turn, by replacing its one line with something that can never hold, and the
suite is run. A rule whose removal breaks no test is a rule nothing protects.

{verdict}

| Rule turned off | Tests that went red | The test that names it | Did that one go red? |
|---|---|---|---|
{rows}

## What this does not prove

That the rules are the right rules, or that a rule catches every case of what
it names. It proves each rule is load-bearing: switch it off and a named test
says so. The last column is why that is worth more than a count: a mutation can
break a test for an incidental reason, and a `NO` there fails this script even
though something went red. A new rule follows the order in `CONTRIBUTING.md`
instead, a failing test first, and gets a row of its own under `scripts/mutations/`,
which `tests/test_rules_have_evidence.py` requires.
"""


if __name__ == "__main__":
    sys.exit(main())
