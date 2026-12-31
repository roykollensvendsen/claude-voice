#!/usr/bin/env python3
"""The quality ratchet: the code may get better or stay as it is, never worse unless a change says why.

It measures test coverage, the share of rules whose test notices them switched off, the
number of tests, lint and type errors, import cycles and layers among the modules, copied
code, and the most tangled function in each module, and compares them with the levels main
reached. A change that makes one worse fails, unless its pull request has a line of its own

    Ratchet-Exception: coverage - the reason

naming the measure. Main keeps its levels: continuous integration measures them after every
push to main and keeps them with that run, so a pull request never records them
(ADR-CV-009). When those levels are missing, the base is measured in a copy of it, which
takes as long again. The time the suite takes is shown, never judged (ADR-CV-021).

    uv run python scripts/ratchet.py check --base REF   # measure and compare with REF
    uv run python scripts/ratchet.py check --base REF --levels FILE --out FILE
    uv run python scripts/ratchet.py measure --out FILE  # measure only
    uv run python scripts/ratchet.py check --base origin/main --fast   # before every push

`--fast` compares only what the code shows (the most tangled function per module, the layers,
import circles and copied code) and checks the mutation rows, in seconds. It runs neither the
suite nor the mutations, so continuous integration still has the last word.

`check` reads exceptions from the environment variable RATCHET_EXCEPTIONS (continuous
integration passes the pull request's text). `--skip-mutation`, for a quick local look,
runs no mutation on either side: it keeps the figures in `--levels` when given, and
otherwise leaves mutation out of the comparison. Continuous integration never skips it.

`--mutation selected` is what continuous integration runs (batch-only-checks v1.3). The
mutation run takes only the rules the change since `--base` reaches, and each of them must
be killed. Its total is then a part of the table, so no total is compared. Every other
measure is compared as before. A full local `check` still compares the whole total.

`--mutation merged --mutations FILE` judges the same way, but runs no mutation itself. CI
splits the selected rows into parallel shards and merges their results into FILE first
(mutation-shards-v1); the merge writes FILE only when every shard passed it.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from claude_voice.held_folder import HeldFolder

# The tree to measure: this one, or a copy of the base named by RATCHET_ROOT (see measure_at).
ROOT = Path(os.environ.get("RATCHET_ROOT") or Path(__file__).resolve().parent.parent)
SOURCE = ROOT / "src"
PACKAGE = SOURCE / "claude_voice"
COVERAGE_WOBBLE = 0.5  # percentage points: coverage differs slightly between machines and versions
HIGHER = ("coverage", "mutation", "tests")
LOWER = ("lint_errors", "type_errors", "cycles", "layer_violations", "duplication")
NEW_MODULE_CEILING = 15  # the most tangled function a new module may have
BLOCK = 6  # lines in a row that count as a copied block
# Each module's layer: a module may use, when it loads, only modules in the layers below it.
LAYERS = {
    # below the foundations: how the bridge runs git, which some of them use
    "safe_git": -1,
    # what steers the next session, judged in the session hook, which loads it by its path
    "steering": -1,
    # the shell's own quoting, read the same way by the push guard and the session hook
    "shell_text": -1,
    # the line both safety hooks leave in the box log when they refuse because they failed
    "crash_line": -1,
    # the phone page's own secret, whose mark the store keeps
    "page_secret": -1,
    # how the bridge builds every tmux command, so each one names its server
    "tmuxing": -1,
    # the start file both safety hooks run through, which may import nothing of the bridge's
    "hook_entry": -1,
    # the groups an owner can switch off and the closed list of safeguards, read by config
    "features": -1,
    # the apps that may sign in from outside, read by config and judged by the OAuth provider
    "connect": -1,
    # foundations
    **dict.fromkeys(
        (
            "procs",
            "lineage",
            "listen_log",
            "listing_copy",
            "held_folder",
            "config",
            "store",
            "metrics",
            "titles",
            "tailnet",
            "envfile",
            "presence",
            "restarts",
            "invocation",
            "fields",
            "safefile",
            "owner_rules",
            "waivers",
            "never_touch",
            "cpu_watch",
            "uvlock",
            "role_lock",
            "worker_cap",
            "binding_gap",
            "session_hook",
            "literal_gh",
            "org_rules",
            "access",
            "redact",
            "transcript_files",
            "known_plugins",
            "denials",
            # a builder's own repository, which the push guard holds it to
            "home_repo",
            # how the hub may answer an OpenCode approval
            "opencode_answers",
        ),
        0,
    ),
    **dict.fromkeys(
        (
            "transcripts",
            "sessions",
            "gitstatus",
            "doctor",
            "launch",
            "roles",
            "guard",
            "usage",
            "updater",
            "software",
            "work",
            "plugins",
            "plugin_venv",
            "accepted",
            "detail",
            "oauth",
            "renames",
            "devmode",
            "terminals",
            "permissions",
            "boxes",
            "hints",
            "prompts",
            "manifest",
            "home",
            "reposync",
            "profiles",
            "roster",
            "routing",
            "calllog",
            "activity",
            "decisions",
            "backlog",
            "stalled",
            "temp_disk",
            "plugin_tip",
            "stuck",
            "role_stall",
            # how often a role's conversation was compacted, and how old it is
            "conversation_wear",
            "grants",
            "claims",
            "opencode_floor",
            # the short private note a role's old conversation leaves for its fresh start
            "handover",
        ),
        1,
    ),  # parts, each about one thing
    # parts built from parts
    **dict.fromkeys(
        (
            "events",
            "mailbox",
            "approvals",
            "machines",
            "plugin_desk",
            "plugin_status",
            "org",
            "answers",
            "install",
            "setup",
            "shipped",
            "settings_edit",
            "idle",
            "role_start",
            "opencode_doctor",
        ),
        2,
    ),
    **dict.fromkeys(("api", "phone_hook", "agent", "fleet", "hook_records"), 3),  # the doors in from outside
    "claims_door": 3,  # the door a role claims an issue through
    "rebind": 3,  # binds a role woken by cv up to its new process, from the kernel's word
    "plugin_tools": 3,  # writes the settings file through settings_edit, for the command line
    "role_up": 3,  # brings an ended role back through role_start's checks, for the command line
    "quiet": 3,  # the silent-manager look, built on idle's episode memory
    "tree": 3,  # the session tree, which reads the running sessions through events
    "harness.base": 1,  # the harness contract: what every coding harness's adapter gives
    "harness": 3,  # every other module in harness/: one coding harness behind the contract
    # the project board's sync, which the command line loads when it runs
    "tracker.verdicts": 1,
    "tracker.flow": 2,
    "tracker.github": 3,
    # the workflow gate's core, which nothing in the bridge loads yet
    **dict.fromkeys(("workflow.core.event", "workflow.core.protocol"), 1),
    "workflow.core.gate": 2,
    "serve.bridge": 4,  # the record every part in serve/ is given; it loads nothing from serve/
    "serve": 5,  # every other module in serve/: a part taken out of server whole, given what it needs
    "server": 6,  # where it is all put together
    "hook_install": 6,  # installs the phone hook from the clone the settings name, for the command line
    **dict.fromkeys(("cli", "cv"), 7),  # the command lines
}
EXCEPTION = re.compile(r"^\s*ratchet-exception:\s*([a-z_]+)", re.IGNORECASE | re.MULTILINE)


# -- measuring ---------------------------------------------------------------------------

DECISIONS = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.IfExp, ast.Assert, ast.match_case)
NESTED = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def _function_complexity(fn: ast.AST) -> int:
    """McCabe's count for one function, leaving out the functions defined inside it."""
    count = 1
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        if isinstance(node, NESTED):
            continue
        if isinstance(node, DECISIONS):
            count += 1
        elif isinstance(node, ast.BoolOp):
            count += len(node.values) - 1
        elif isinstance(node, ast.comprehension):
            count += 1 + len(node.ifs)
        stack.extend(ast.iter_child_nodes(node))
    return count


def complexity(folder: Path) -> dict[str, int]:
    """The most tangled function in each module under `folder`, by McCabe's count."""
    out = {}
    for path in sorted(folder.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        scores = [
            _function_complexity(n) for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        if scores:
            out[path.relative_to(folder).as_posix()] = max(scores)
    return out


def _modules(package_dir: Path) -> dict[str, Path]:
    """Every module in the package, in its sub-packages too, by its dotted name inside it."""
    return {
        ".".join(p.relative_to(package_dir).with_suffix("").parts): p
        for p in sorted(package_dir.rglob("*.py"))
        if p.stem != "__init__"
    }


def _module_named(target: str, names: set[str]) -> str | None:
    """The module a dotted name inside the package points into: the longest of its starts that is one."""
    parts = target.split(".")
    starts = (".".join(parts[:i]) for i in range(len(parts), 0, -1))
    return next((start for start in starts if start in names), None)


def _import_targets(node: ast.ImportFrom | ast.Import, here: list[str], package: str) -> list[str]:
    """What one import names, each as a dotted name inside the package; `here` is the
    importing module's own sub-package, as parts."""
    if isinstance(node, ast.Import):
        return [a.name.removeprefix(package + ".") for a in node.names if a.name.startswith(package + ".")]
    base = node.module or ""
    if node.level:
        origin = here[: len(here) - (node.level - 1)] if node.level - 1 <= len(here) else None
        if origin is None:
            return []
        base = ".".join([*origin, *([base] if base else [])])
    elif base == package or base.startswith(package + "."):
        base = base.removeprefix(package).removeprefix(".")
    else:
        return []
    return [f"{base}.{a.name}".lstrip(".") for a in node.names] + ([base] if base else [])


def _imports(path: Path, package: str, names: set[str], name: str = "") -> set[str]:
    """The package's modules `path` imports when it is loaded (not inside a function).
    `name` is the module's own dotted name inside the package, for its relative imports."""
    here = name.split(".")[:-1]
    found: set[str] = set()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, (ast.ImportFrom, ast.Import)):
            hits = (_module_named(t, names) for t in _import_targets(node, here, package))
            found.update(hit for hit in hits if hit)
    return found


def _layer(name: str, layers: dict[str, int]) -> int | None:
    """A module's layer: its own entry, or else its top sub-package's, which covers every module in it."""
    # RULE: a module in a sub-package is held to its sub-package's layer
    return layers.get(name, layers.get(name.split(".")[0]))


def cycles(package_dir: Path) -> int:
    """How many groups of modules import each other in a circle when they load."""
    modules = _modules(package_dir)
    names = set(modules)
    graph = {n: _imports(modules[n], package_dir.name, names, n) - {n} for n in names}
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    groups = 0

    def visit(node: str) -> None:  # Tarjan's strongly connected components
        nonlocal groups
        index[node] = low[node] = len(index)
        stack.append(node)
        on_stack.add(node)
        for nxt in graph[node]:
            if nxt not in index:
                visit(nxt)
                low[node] = min(low[node], low[nxt])
            elif nxt in on_stack:
                low[node] = min(low[node], index[nxt])
        if low[node] == index[node]:
            size = 0
            while True:
                top = stack.pop()
                on_stack.discard(top)
                size += 1
                if top == node:
                    break
            groups += size > 1

    for name in sorted(names):
        if name not in index:
            visit(name)
    return groups


def layer_breaches(package_dir: Path, layers: dict[str, int]) -> list[str]:
    """Every load-time import that reaches up or sideways, and every module with no layer."""
    modules = _modules(package_dir)
    found = []
    for name, path in modules.items():
        own = _layer(name, layers)
        if own is None:
            found.append(f"{name} has no layer")
            continue
        for used in sorted(_imports(path, package_dir.name, set(modules), name) - {name}):
            theirs = _layer(used, layers)
            if theirs is not None and theirs >= own:
                found.append(f"{name} (layer {own}) imports {used} (layer {theirs})")
    return found


def duplication(folder: Path) -> float:
    """The share of non-blank source lines, in percent, that sit in a block of BLOCK or more
    lines appearing more than once, within a file or across files, ignoring indentation."""
    files = {
        p: [" ".join(line.split()) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
        for p in sorted(folder.rglob("*.py"))
    }
    where: dict[tuple[str, ...], list[tuple[Path, int]]] = {}
    for path, lines in files.items():
        for i in range(len(lines) - BLOCK + 1):
            where.setdefault(tuple(lines[i : i + BLOCK]), []).append((path, i))
    copied = {(p, j) for spots in where.values() if len(spots) > 1 for p, i in spots for j in range(i, i + BLOCK)}
    total = sum(len(lines) for lines in files.values())
    return round(100 * len(copied) / total, 2) if total else 0.0


def _run(*command: str, cwd: Path = ROOT, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, check=False)


def children_cpu() -> float | None:
    """CPU seconds used so far by the child processes this one has waited for, or None where
    the system cannot say (Windows has no `resource` module).

    RUSAGE_CHILDREN counts only children that were waited for. `_run` waits, so a suite run
    through it counts. So does the `uv run pytest` it runs: pytest counts because uv waits
    for it, and uv because `_run` waits for uv. A process left running is not counted.
    """
    if sys.platform == "win32":  # so the type checker, run for Windows, skips what follows
        return None
    try:
        import resource
    except ImportError:
        return None
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    return used.ru_utime + used.ru_stime


def timed[T](run: Callable[[], T]) -> tuple[T, float, float | None]:
    """Run, and say how long it took on the clock and how much of that was CPU work."""
    before, started = children_cpu(), time.monotonic()
    result = run()
    wall, after = round(time.monotonic() - started, 1), children_cpu()
    return result, wall, (round(after - before, 1) if before is not None and after is not None else None)


def mutation_command(report: Path | None, since: str | None = None) -> list[str]:
    """The mutation run, asked to write its report rule by rule where the checks keep it.

    With `since`, only the rules a change since that commit reaches (batch-only-checks v1.3)."""
    selection = ["--files-changed-since", since] if since else []
    return ["uv", "run", "python", "scripts/mutate.py", *selection, *(["--json", str(report)] if report else [])]


#: What a check says when the mutation run stopped before any rule, on removed rows the
#: pull request's body gives no reason for. No count of rules is reported: none ran.
STOPPED = "mutation run stopped: removed rows not named in the body"


def merged_figures(mutations: Path | None) -> dict[str, int]:
    """The figures CI's sharded mutation run merged into one file; no mutation runs here.

    The merge writes the file only when every shard passed it, so a missing one is a failure."""
    try:
        found = json.loads(mutations.read_text(encoding="utf-8")) if mutations else None
    except (OSError, ValueError):
        found = None
    # RULE: a check given merged figures runs no mutation and fails when they are missing
    if not isinstance(found, dict):
        print("mutation: no merged figures from the mutation shards; the merge step's log says why", file=sys.stderr)
        return {"killed": 0, "total": 1}
    return {"killed": int(found["killed"]), "total": int(found["total"])}


def mutation_figures(
    skip_mutation: bool,
    recorded: dict[str, Any] | None,
    mutations: Path | None,
    since: str | None = None,
    merged: bool = False,
) -> dict[str, int] | None:
    """How many rules the mutation run saw guarded. A quick look keeps the recorded figures,
    or has none when nothing was recorded: then mutation is left out of the comparison."""
    if skip_mutation:
        # RULE: a quick measure with no recorded figures runs no mutation
        return recorded.get("mutation") if recorded else None
    if merged:
        return merged_figures(mutations)
    mutate = _run(*mutation_command(mutations, since))
    tally = re.search(r"(\d+)/(\d+) rules turned off.*$", mutate.stdout, re.MULTILINE)
    removed = re.findall(r"^REMOVED  (.+)$", mutate.stdout, re.MULTILINE)
    # RULE: a mutation run stopped on unnamed removed rows says so and names them
    if tally is None and removed:
        for line in (STOPPED, *removed):
            print(f"mutation: {line}", file=sys.stderr)
        return {"killed": 0, "total": 0, "stopped": 1}
    killed, total = (int(tally[1]), int(tally[2])) if tally else (0, 1)
    if mutate.returncode:
        # RULE: a mutation run that is not clean names its weak rules in the log
        for line in weak_rows(mutate.stdout[tally.end() :] if tally else mutate.stderr[-2000:]):
            print(f"mutation: {line}", file=sys.stderr)
    return {"killed": killed if mutate.returncode == 0 else min(killed, total - 1), "total": total}


def weak_rows(summary: str) -> list[str]:
    """The runner's closing lines after its tally: each kind of weak rule, with their names."""
    return [line for line in summary.splitlines() if line.strip()]


#: What a measure run says when the tree's own suite fails, and how a check knows it.
SUITE_RED = "The suite fails; the ratchet measures a green tree."

#: The exit status of a check whose base cannot be measured: neither a pass (0) nor a level
#: made worse by the change (1).
BASE_UNMEASURED = 3


class BaseUnmeasured(SystemExit):
    """The base's own suite is red, so it has no levels to compare a change with."""

    def __init__(self, ref: str, said: str) -> None:
        failed = re.search(r"^FAILED (\S+)", said, re.MULTILINE)
        self.ref, self.first = ref, failed[1] if failed else None
        super().__init__(BASE_UNMEASURED)

    def __str__(self) -> str:
        short = self.ref[:7] if re.fullmatch(r"[0-9a-f]{8,40}", self.ref) else self.ref
        first = self.first or "its first failure is in the log above"
        return (
            f"base {short} can't be measured: main's own suite is red ({first}). "
            "This is not this pull request's fault. Fix main first; until then this check stays red."
        )


def measure(
    skip_mutation: bool = False,
    recorded: dict[str, Any] | None = None,
    mutations: Path | None = None,
    since: str | None = None,
    failed: list[str] | None = None,
    merged: bool = False,
) -> dict[str, Any]:
    """Every measure, from the tree as it is. A red suite stops it, unless `failed` is given and
    there are base levels: then the failure is added there, the measures the suite gives keep the
    base's figures, and every other measure is still taken. With `merged`, the mutation figures
    are read from `mutations`, where CI's sharded run merged them."""
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "coverage.json"
        suite, seconds, cpu = timed(
            lambda: _run("uv", "run", "pytest", "-q", "-p", "no:cacheprovider", "--cov", f"--cov-report=json:{report}")
        )
        passed = re.search(r"(\d+) passed", suite.stdout)
        tests = int(passed[1]) if passed else 0
        if suite.returncode:
            coverage, tests, seconds, cpu = suite_red(suite.stdout, failed, recorded)
            skip_mutation = True  # with a red suite every rule turned off would look caught
        else:
            coverage = round(json.loads(report.read_text(encoding="utf-8"))["totals"]["percent_covered"], 2)
    lint = _run("uv", "run", "ruff", "check", ".", "--output-format", "json")
    types = _run("uv", "run", "mypy", "src", "scripts")
    type_errors = re.search(r"Found (\d+) errors?", types.stdout)
    return {
        "coverage": coverage,
        "mutation": mutation_figures(skip_mutation, recorded, mutations, since, merged),
        "tests": tests,
        "lint_errors": len(json.loads(lint.stdout or "[]")),
        "type_errors": int(type_errors[1]) if type_errors else 0,
        "cycles": cycles(PACKAGE),
        "layer_violations": len(layer_breaches(PACKAGE, LAYERS)),
        "duplication": duplication(SOURCE),
        "complexity": complexity(SOURCE),
        "test_seconds": seconds,
        "test_cpu_seconds": cpu,
    }


def suite_red(out: str, failed: list[str] | None, recorded: dict[str, Any] | None) -> tuple[Any, Any, Any, Any]:
    """A red suite stops the measure, unless `failed` is given and there are base levels: then the
    failure is added there, and the measures only a green suite gives keep the base's figures."""
    why = f"{SUITE_RED}\n" + out[-2000:]
    # RULE: a red suite is listed with every other check that fails
    if failed is None or recorded is None:
        raise SystemExit(why)
    failed.append(why)
    return recorded["coverage"], recorded["tests"], recorded["test_seconds"], recorded.get("test_cpu_seconds")


def static_measures(source: Path) -> dict[str, Any]:
    """The measures read from the code alone, with no suite and no mutation run: seconds."""
    package = source / PACKAGE.name
    return {
        "cycles": cycles(package),
        "layer_violations": len(layer_breaches(package, LAYERS)),
        "duplication": duplication(source),
        "complexity": complexity(source),
    }


def static_at(ref: str) -> dict[str, Any]:
    """The code-only measures of `ref`, read in a copy of it that is removed afterwards."""
    held = hold()
    try:
        copy = held.path / "base"
        copy_of(ref, copy)
        return static_measures(copy / "src")
    finally:
        held.remove()


def rule_rows() -> list[str]:
    """What is wrong with the mutation rows, by their own tests alone."""
    checked = _run("uv", "run", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_rules_have_evidence.py")
    return [] if checked.returncode == 0 else ["the rule rows do not match the code:\n" + checked.stdout[-2000:]]


def fast(ref: str) -> list[str]:
    """A quick check before a push: the code-only measures against `ref`, and the rule rows."""
    allowed = exceptions(os.environ.get("RATCHET_EXCEPTIONS", ""))
    # RULE: a fast check compares only what the code shows, and the rule rows
    return compare(static_at(ref), static_measures(SOURCE), allowed) + rule_rows()


# -- comparing ---------------------------------------------------------------------------


def _score(value: Any) -> float:
    if isinstance(value, dict):  # mutation: the share of rules whose test noticed
        return 100.0 * value["killed"] / max(value["total"], 1)
    return float(value)


def _worse(metric: str, base: Any, now: Any) -> bool:
    wobble = COVERAGE_WOBBLE if metric == "coverage" else 0.0
    if metric in HIGHER:
        return _score(now) < _score(base) - wobble
    return _score(now) > _score(base)


def _differs(metric: str, recorded: Any, now: Any) -> bool:
    wobble = COVERAGE_WOBBLE if metric == "coverage" else 0.0
    return abs(_score(now) - _score(recorded)) > wobble


def not_killed(figures: dict[str, int] | None) -> list[str]:
    """What a selected mutation run left unguarded: every rule it took must be killed."""
    if figures is None:
        return ["mutation has no figure from the selected run"]
    if figures.get("stopped"):
        return [STOPPED]
    missed = figures["total"] - figures["killed"]
    return [f"mutation: {missed} of {figures['total']} selected rules not killed"] if missed else []


def compare(
    base: dict[str, Any], now: dict[str, Any], allowed: set[str], skip_mutation: bool = False, selected: bool = False
) -> list[str]:
    """What is wrong: a measure worse than the base without an exception, or a measure one side
    has no figure for. The time the suite takes is never one of them. Better levels need no
    recording: main measures its own. Only a check asked to skip the mutation run may lack it.

    A `selected` check ran only the rules its change reaches, so it compares no mutation total."""
    found = []
    for metric in (*HIGHER, *LOWER):
        if metric == "mutation" and selected:
            # RULE: a selected mutation run fails on any rule not killed and compares no total
            found += not_killed(now["mutation"])
            continue
        if metric not in base:
            continue  # a measure added since the base: nothing to compare with yet
        if base[metric] is None or now[metric] is None:
            # RULE: a mutation run is left out only when the check was asked to skip it
            if metric == "mutation" and skip_mutation:
                continue
            # RULE: a measure missing on either side fails the check
            found.append(f"{metric} has no figure on one side: {base[metric]} -> {now[metric]}")
            continue
        # RULE: a measure that gets worse fails the check
        if _worse(metric, base[metric], now[metric]) and metric not in allowed:
            found.append(f"{metric} got worse: {base[metric]} -> {now[metric]}")
    if "complexity" not in allowed:
        found += complexity_found(base["complexity"], now["complexity"])
    return found


def complexity_found(base: dict[str, int], now: dict[str, int]) -> list[str]:
    """Each module whose most tangled function got worse, or a new module past the ceiling."""
    found = []
    for module, score in now.items():
        before = base.get(module)
        if before is not None and score > before:
            found.append(f"complexity of {module} got worse: {before} -> {score}")
        if before is None and score > NEW_MODULE_CEILING:
            found.append(f"{module} is new and has a function of complexity {score}; keep it at {NEW_MODULE_CEILING}")
    return found


def notes(now: dict[str, Any]) -> list[str]:
    """How long the suite took, shown and never judged."""
    wall, cpu = now.get("test_seconds"), now.get("test_cpu_seconds")
    if cpu is None:
        return [f"CPU time cannot be read on this system; the suite took {wall} s on the clock, judged by nothing"]
    return [f"The suite took {wall} s on the clock and {cpu} s of CPU work, judged by nothing"]


def exceptions(text: str) -> set[str]:
    """The measures a pull request allows to get worse, each on a `Ratchet-Exception:` line."""
    return {m.lower() for m in EXCEPTION.findall(text or "")}


def write_levels(path: Path, now: dict[str, Any]) -> None:
    """Write the measured levels, for main to keep with its run."""
    path.write_text(json.dumps(now, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="")


def base_levels(kept: Path | None, measure_base: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Main's kept levels for the base, or, when they are missing, the base measured."""
    try:
        levels = json.loads(kept.read_text(encoding="utf-8")) if kept else None
    except (OSError, ValueError):
        levels = None
    if isinstance(levels, dict) and "coverage" in levels:
        return levels
    # RULE: when main's levels are missing, the base is measured
    return measure_base()


#: Every folder the ratchet measures the base in starts so, and holds a lock while in use.
RUN_PREFIX = "claude-voice-ratchet-"


def hold(dir: Path | None = None) -> HeldFolder:
    """A folder of the ratchet's own in the temporary folder, locked while the ratchet runs.

    A kill runs no cleanup, so the next ratchet sweeps away every such folder whose lock is free.
    The module is imported here, never when this script loads: `measure` runs this script in a
    copy of main, whose package may not have it.
    """
    from claude_voice import held_folder

    return held_folder.HeldFolder(RUN_PREFIX, dir)


def sweep(place: Path | None = None) -> None:
    """Remove the folders a ratchet killed before it could clean up left behind."""
    from claude_voice import held_folder

    held_folder.sweep(Path(place or tempfile.gettempdir()), RUN_PREFIX)


#: git, set to fetch a commit by its id whether or not a branch points at it. The newer protocol
#: does by default; the older one, still chosen by an old git or a person's own settings,
#: refuses unless the serving side allows it.
ANY_COMMIT = ("git", "-c", "protocol.version=2", "-c", "uploadpack.allowAnySHA1InWant=true")


def forget_the_callers_repository() -> None:
    """Drop git's variables for one repository, as git itself lists them, for this process and all
    it starts. `git rebase --exec` in a worktree hands its command GIT_DIR, and git in a folder of
    this script's own would then work in the caller's repository, as the tests once did."""
    listed = subprocess.run(  # noqa: S603
        ["git", "rev-parse", "--local-env-vars"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    # RULE: the ratchet's git never reaches the repository git's own variables name
    for name in listed:
        os.environ.pop(name, None)


def copy_of(ref: str, copy: Path) -> None:
    """Check `ref` out into `copy`, a repository of its own holding that commit's history and no ref.

    A worktree would share every branch of this clone, and git keeps a record of it that a
    killed run leaves behind. `ref` may be any commit this clone has, a branch tip or not:
    CI's base is main's commit when the pull request began, which main may have moved past.
    """
    sha = _run("git", "rev-parse", "--verify", f"{ref}^{{commit}}", cwd=ROOT)
    if sha.returncode:
        raise SystemExit(f"Cannot find {ref} to measure it:\n{sha.stderr}")
    copy.mkdir(parents=True)
    # RULE: the base is measured where no other branch can be seen
    steps = (
        ("git", "init", "-q"),
        # RULE: the base may be a commit no branch points at
        # some of main's own tests read its history, so the copy carries it too
        # RULE: the copy of the base carries its history
        (*ANY_COMMIT, "fetch", "-q", str(ROOT), sha.stdout.strip()),
        ("git", "checkout", "-q", "--detach", "FETCH_HEAD"),
    )
    for step in steps:
        done = _run(*step, cwd=copy)
        if done.returncode:
            raise SystemExit(f"Cannot check out {ref} to measure it:\n{done.stderr}")


def measure_at(ref: str, skip_mutation: bool = False) -> dict[str, Any]:
    """Measure `ref` in a copy of it, with this ratchet, so both sides are measured alike.

    The copy keeps its own tests and scripts unchanged: this ratchet runs from where it is
    and is pointed at the copy, so the base is measured exactly as it stands. A quick look
    measures the base without its mutation run, as it does the change."""
    held = hold()
    try:  # the copy is made inside the held folder, so a stop at any point removes it too
        copy, out = held.path / "base", held.path / "levels.json"
        copy_of(ref, copy)
        synced = _run("uv", "sync", "--locked", "--all-extras", cwd=copy)
        if synced.returncode:
            raise SystemExit(f"Cannot install {ref} to measure it:\n{synced.stderr[-2000:]}")
        env = {**os.environ, "RATCHET_ROOT": str(copy)}
        here = str(Path(__file__).resolve())
        # RULE: a quick check measures the base without its mutation run
        quick = ["--skip-mutation"] if skip_mutation else []
        measured = _run("uv", "run", "python", here, "measure", "--out", str(out), *quick, cwd=copy, env=env)
        # RULE: a base whose own suite is red is said to be unmeasurable
        if measured.returncode and SUITE_RED in measured.stdout + measured.stderr:
            raise BaseUnmeasured(ref, measured.stdout + measured.stderr)
        if measured.returncode:
            raise SystemExit(f"Measuring {ref} failed:\n{measured.stdout[-2000:]}{measured.stderr[-2000:]}")
        return dict(json.loads(out.read_text(encoding="utf-8")))
    finally:
        held.remove()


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
            # RULE: a stopped ratchet still removes its copy of main
            signal.signal(getattr(signal, name), stop)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("check", "measure"))
    parser.add_argument("--base", help="the git ref to compare with, usually main")
    parser.add_argument("--levels", type=Path, help="main's kept levels for the base, if there are any")
    parser.add_argument("--out", type=Path, help="where to write the levels measured now")
    parser.add_argument("--skip-mutation", action="store_true")
    parser.add_argument("--mutations", type=Path, help="where the mutation run writes its report, rule by rule")
    parser.add_argument("--fast", action="store_true", help="only what the code shows, and the rule rows: no suite")
    parser.add_argument(
        "--mutation",
        choices=("all", "selected", "merged"),
        default="all",
        help="selected: mutate only the rules the change since --base reaches, each must be killed, no total;"
        " merged: read those figures from --mutations, where CI's mutation shards merged them",
    )
    return parser


def _refuse_contradictions(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Stop, as argparse does, on settings that cannot hold together."""
    if args.mutation != "all" and args.skip_mutation:
        parser.error(f"--mutation {args.mutation} judges the selected rules; it cannot also skip the mutation run")
    if args.mutation == "merged" and args.mutations is None:
        parser.error("--mutation merged reads the merged figures from --mutations")
    # RULE: a fast measure never writes levels
    if args.action == "measure" and args.fast and args.out:
        parser.error("--fast measures only what the code shows; levels written from it would read as a full record")


def _measure_here(args: argparse.Namespace) -> int:
    """Measure this tree and print the levels; write them too when asked."""
    if args.action == "measure" and args.fast:
        # RULE: a fast measure gives only what the code shows
        print(json.dumps(static_measures(SOURCE), indent=2, sort_keys=True))
        return 0
    now = measure(args.skip_mutation)
    if args.out:
        write_levels(args.out, now)
    print(json.dumps(now, indent=2, sort_keys=True))
    return 0


def main() -> int:
    parser = _parser()
    args = parser.parse_args()
    _refuse_contradictions(parser, args)
    forget_the_callers_repository()
    stop_cleanly()
    if args.action == "measure":
        return _measure_here(args)
    sweep()  # only when checking: a measure run is inside a check that has swept
    if not args.base:
        print("check needs --base, the ref to compare with (usually origin/main).", file=sys.stderr)
        return 1
    if args.fast:
        # RULE: a fast check never runs the suite or the mutations
        return said(fast(args.base))
    return _full_check(args, args.mutation != "all", args.mutation == "merged")


def _full_check(args: argparse.Namespace, selected: bool, merged: bool) -> int:
    """Measure this tree in full and compare it with the base's levels. A merged check is a
    selected one whose figures CI's mutation shards gathered."""
    try:
        # a selected check compares no mutation total, so the base needs no mutation run
        base = base_levels(args.levels, lambda: measure_at(args.base, args.skip_mutation or selected))
    except BaseUnmeasured as red:
        # RULE: the check names mains red suite and not the pull request
        print(str(red), file=sys.stderr)
        return BASE_UNMEASURED
    failed: list[str] = []
    since = commit_of(args.base) if selected else None
    now = measure(args.skip_mutation, base, args.mutations, since, failed, merged)
    # RULE: a red suite never writes new levels
    if args.out and not failed:
        write_levels(args.out, now)
    for note in notes(now):
        print(note)
    allowed = exceptions(os.environ.get("RATCHET_EXCEPTIONS", ""))
    return said(failed + compare(base, now, allowed, args.skip_mutation, selected))


def commit_of(ref: str) -> str:
    """`ref` as a commit id, for the mutation run's selection; as given when this clone lacks it,
    and the mutation run then takes every rule."""
    sha = _run("git", "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}", cwd=ROOT)
    return sha.stdout.strip() if sha.returncode == 0 else ref


def said(found: list[str]) -> int:
    """Print what got worse, or that nothing did, and give the exit code."""
    for problem in found:
        print(problem, file=sys.stderr)
    if not found:
        print("The ratchet holds: nothing got worse than the base.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
