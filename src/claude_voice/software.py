"""How the software is doing: each repository's quality measures, their trend, and its checks on main.

Read from the levels main keeps with each run of its checks on GitHub (ADR-CV-009), and,
for the time before that or a repository that still records them, from each clone's
``quality.json`` and its git history, kept after the file is gone. A time budget is read
from ``quality.json`` where a repository still sets one; claude-voice sets none
(ADR-CV-021). So the trend is what was measured change by change. Nothing is
estimated: a repository with nothing recorded says so.
"""

from __future__ import annotations

import contextlib
import json
import logging
import subprocess
import tempfile
import threading
import time
import tomllib
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import procs, safe_git

TREND = 30  # points of history per measure
FILE = "quality.json"
EXEMPTIONS = "quality.toml"  # the measures the owner agreed to leave outside their limits
ARTIFACT = "quality-levels"  # the name main's checks keep their measured levels under
MUTATIONS = "quality-mutations"  # and their mutation report, rule by rule, under
NEW_PER_LOOK = 5  # downloads of main's levels per look; the rest wait for the next one
EVERY = 600.0  # seconds between two builds of the report when no main has moved
LOOK = 60.0  # seconds between two looks at whether a build is due or a main has moved

log = logging.getLogger("claude_voice.software")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _git(repo: Path, *args: str) -> str | None:
    git = procs.find("git") or "git"
    try:
        out = safe_git.run("-C", str(repo), *args, git=git, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout if out.returncode == 0 else None


def _gh(args: list[str]) -> str | None:
    """GitHub's command line, or None when it is missing or the call fails."""
    gh = procs.find("gh")
    if not gh:
        return None
    try:
        out = subprocess.run([gh, *args], capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout if out.returncode == 0 else None


def levels_cache() -> Path:
    """Where main's kept levels and mutation reports are kept once downloaded, in this home."""
    return Path.home() / ".cache" / "claude-voice" / "levels"


def _run_ids(listed: str | None) -> list[int]:
    try:
        return [int(r["databaseId"]) for r in json.loads(listed or "[]")]
    except (ValueError, KeyError, TypeError):
        return []


def _finished_runs(
    repo: str,
    branch: str,
    limit: int,
    run: Callable[[list[str]], str | None],
    workflow: str = "checks",
    event: str | None = "push",
) -> list[int]:
    """The followed branch's latest finished runs of `workflow`, after a push or of `event`'s
    kind, or of every kind when it is None; newest first."""
    kind = ["--event", event] if event else []
    return _run_ids(
        run(
            ["run", "list", "--repo", repo, "--branch", branch, *kind, "--workflow", workflow]
            + ["--status", "completed", "--limit", str(limit), "--json", "databaseId"]
        )
    )


#: The workflow that runs claude-voice's whole mutation table once a week (batch-only-checks §9).
WEEKLY = "mutation-weekly"


def _download(
    repo: str,
    run_id: int,
    saved: Path,
    run: Callable[[list[str]], str | None],
    artifact: str = ARTIFACT,
    name: str = "levels.json",
) -> None:
    """Keep one run's levels (or another report it kept) on disk, or `null` for a run that kept none."""
    with tempfile.TemporaryDirectory() as tmp:
        got = run(["run", "download", str(run_id), "--repo", repo, "--name", artifact, "--dir", tmp])
        levels = Path(tmp) / name
        saved.parent.mkdir(parents=True, exist_ok=True)
        found = levels.read_text(encoding="utf-8") if got is not None and levels.exists() else "null"
        saved.write_text(found, encoding="utf-8", newline="")


def _read_saved(saved: Path) -> dict[str, Any] | None:
    try:
        levels = json.loads(saved.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return levels if isinstance(levels, dict) else None


def kept_levels(
    repo: str,
    cache: Path | None = None,
    limit: int = TREND,
    run: Callable[[list[str]], str | None] = _gh,
    branch: str = "main",
) -> list[dict[str, Any]]:
    """The levels the followed branch kept with its latest runs, oldest first.

    Only finished runs: a finished run's levels never change, so each is downloaded once
    and then read from disk, and one that kept none is remembered as having none. The newest
    are downloaded first, so a page shows today's numbers before it fills in their history.
    """
    folder = (cache or levels_cache()) / repo.replace("/", "__")
    out, fetched = [], 0
    for run_id in _finished_runs(repo, branch, limit, run):  # newest first
        saved = folder / f"{run_id}.json"
        if not saved.exists() and fetched < NEW_PER_LOOK:
            fetched += 1
            _download(repo, run_id, saved, run)
        levels = _read_saved(saved)
        if levels is not None:
            out.append(levels)
    return out[::-1]


def _a_mutation_report(report: dict[str, Any]) -> bool:
    """Whether a kept report has the shape every repository writes: {killed, total, rules}."""
    return (
        isinstance(report.get("killed"), int)
        and isinstance(report.get("total"), int)
        and isinstance(report.get("rules"), list)
    )


def kept_mutations(
    repo: str,
    cache: Path | None = None,
    limit: int = TREND,
    run: Callable[[list[str]], str | None] = _gh,
    branch: str = "main",
) -> dict[str, Any] | None:
    """The newest mutation report the followed branch kept, rule by rule, with the run it came
    from; None when no recent run kept one.

    Read like the levels: only finished runs, each downloaded once and then read from disk,
    a run that kept none remembered as having none, and no more downloads per look than the
    levels get.
    """
    folder = (cache or levels_cache()) / repo.replace("/", "__")
    fetched = 0
    # claude-voice keeps its whole report with its weekly run; a plugin keeps one with each push.
    # RULE: the mutation report is read from mains weekly run first
    weekly = _finished_runs(repo, branch, limit, run, WEEKLY, event=None)
    for run_id in weekly + _finished_runs(repo, branch, limit, run):  # newest first, weekly first
        # RULE: mutation reports are cached apart from the levels
        saved = folder / f"{run_id}.mutations.json"
        if not saved.exists():
            if fetched >= NEW_PER_LOOK:
                continue  # the next look downloads it; an older report already here still shows
            fetched += 1
            _download(repo, run_id, saved, run, MUTATIONS, "mutations.json")
        report = _read_saved(saved)
        # RULE: a mutation report of the wrong shape is not shown
        if report is not None and _a_mutation_report(report):
            return {**report, "run": run_id, "url": f"https://github.com/{repo}/actions/runs/{run_id}"}
    return None


def history(repo: Path, limit: int = TREND) -> list[dict[str, Any]]:
    """The recorded measures, oldest first: the newest `limit` versions of quality.json in git."""
    log = _git(repo, "log", f"-n{limit}", "--format=%H", "--", FILE) or ""
    out = []
    for sha in reversed(log.split()):
        shown = _git(repo, "show", f"{sha}:{FILE}")
        try:
            out.append(json.loads(shown or ""))
        except ValueError:
            continue
    return out


def _mutation(q: dict[str, Any]) -> float:
    m = q["mutation"]
    return round(100.0 * m["killed"] / max(m["total"], 1), 1)


def _mutants(q: dict[str, Any]) -> float:
    m = q["mutants"]
    return round(100.0 * m["killed"] / max(m["total"], 1), 1)


def _worst(q: dict[str, Any]) -> tuple[str, int]:
    module, score = max(q["complexity"].items(), key=lambda kv: kv[1], default=("", 0))
    return module, score


def _status(value: float, ok: float, warn: float, higher: bool = True) -> str:
    if higher:
        return "ok" if value >= ok else "warn" if value >= warn else "bad"
    return "ok" if value <= ok else "warn" if value <= warn else "bad"


# id, label, unit, how to read the value, how to word it, how to judge it
# RULE: a repository with no time budget still shows how long its tests take
def _time_text(q: dict[str, Any], v: float) -> str:
    budget = q.get("test_budget")
    return f"{v:.0f} s of a {budget['seconds']} s budget" if budget else f"{v:.0f} s"


def _time_status(q: dict[str, Any], v: float) -> str:
    budget = q.get("test_budget")
    if not budget:
        return "unknown"
    return _status(v, budget["seconds"], budget["seconds"] * (1 + budget["tolerance"]), False)


MEASURES: tuple[tuple[str, str, str, Callable[..., Any], Callable[..., str], Callable[..., str]], ...] = (
    (
        "coverage",
        "Test coverage",
        "%",
        lambda q: q["coverage"],
        lambda q, v: f"{v:.1f} % of the code runs in the tests",
        lambda q, v: _status(v, 80, 60),
    ),
    (
        "mutation",
        "Rules proven by a test",
        "%",
        _mutation,
        lambda q, v: f"{q['mutation']['killed']} of {q['mutation']['total']} rules",
        lambda q, v: _status(v, 100, 90),
    ),
    (
        # Mutation testing by a tool, such as Pitest in the phone app: every change it makes, not
        # only the rules a test is named for.
        "mutants",
        "Code changes the tests catch",
        "%",
        _mutants,
        lambda q, v: f"{q['mutants']['killed']} of {q['mutants']['total']} ({v:.0f} %)",
        lambda q, v: _status(v, 90, 75),
    ),
    (
        "tests",
        "Tests",
        "",
        lambda q: q["tests"],
        lambda q, v: f"{v} tests pass",
        lambda q, v: "ok" if v > 0 else "bad",
    ),
    (
        "problems",
        "Lint and type errors",
        "",
        lambda q: q["lint_errors"] + q["type_errors"],
        lambda q, v: "no errors" if v == 0 else f"{v} errors",
        lambda q, v: "ok" if v == 0 else "bad",
    ),
    (
        "cycles",
        "Import cycles",
        "",
        lambda q: q["cycles"],
        lambda q, v: "none" if v == 0 else f"{v} groups of modules import each other",
        lambda q, v: "ok" if v == 0 else "warn",
    ),
    (
        "layers",
        "Modules in their layers",
        "",
        lambda q: q["layer_violations"],
        lambda q, v: "every module keeps to its layer" if v == 0 else f"{v} imports reach a higher layer",
        lambda q, v: "ok" if v == 0 else "bad",
    ),
    (
        "duplication",
        "Copied code",
        "%",
        lambda q: q["duplication"],
        lambda q, v: f"{v:.1f} % of the lines sit in repeated blocks",
        lambda q, v: _status(v, 3, 6, higher=False),
    ),
    (
        "complexity",
        "Most tangled function",
        "",
        lambda q: _worst(q)[1],
        lambda q, v: f"{v}, in {Path(_worst(q)[0]).name}",
        lambda q, v: _status(v, 15, 25, higher=False),
    ),
    (
        "test_time",
        "Time the tests take",
        "s",
        lambda q: q["test_seconds"],
        _time_text,
        _time_status,
    ),
)


#: Measures only some repositories publish: shown where one does, and left out elsewhere.
PUBLISHED_ONLY = frozenset({"mutants"})


def every_measure() -> list[dict[str, str]]:
    """Every measure a report may carry, by id and unit, in the order a report gives them."""
    return [{"id": m[0], "unit": m[2]} for m in MEASURES] + [{"id": "ci", "unit": ci_metric(None)["unit"]}]


def _read(q: dict[str, Any], read: Callable[..., Any]) -> Any:
    try:
        return read(q)
    except (KeyError, TypeError, ZeroDivisionError):
        return None


def ci_metric(run: dict[str, Any] | None) -> dict[str, Any]:
    """The latest run of the checks on main, as a measure."""
    if not run:
        return {
            "id": "ci",
            "label": "Checks on main",
            "value": None,
            "unit": "",
            "text": "not known",
            "status": "unknown",
            "url": None,
            "trend": [],
        }
    conclusion, status = run.get("conclusion") or "", run.get("status") or ""
    if status != "completed":
        text, judged = "running", "unknown"
    elif conclusion == "success":
        text, judged = "passing", "ok"
    else:
        text, judged = conclusion or "failed", "bad"
    return {
        "id": "ci",
        "label": "Checks on main",
        "value": conclusion or status,
        "unit": "",
        "text": text,
        "status": judged,
        "url": run.get("url"),
        "trend": [],
    }


def _measured(folder: Path | None, kept: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Every measured version, oldest first: the file's history, then main's kept levels,
    each carrying the time budget the file sets."""
    try:
        recorded = json.loads((folder / FILE).read_text(encoding="utf-8")) if folder else None
    except (OSError, ValueError):
        recorded = None
    budget = (recorded or {}).get("test_budget")
    # RULE: a repository whose quality file is gone still shows its recorded trend
    past = [q for q in history(folder) if "coverage" in q] if folder else []
    return past + [{**q, "test_budget": budget} for q in kept or []]


def exemptions(folder: Path | None) -> dict[str, str]:
    """The reason for each measure the owner agreed to leave outside its limit, by its id."""
    try:
        entries = tomllib.loads((folder / EXEMPTIONS).read_text(encoding="utf-8")).get("exempt", []) if folder else []
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    out = {}
    for entry in entries if isinstance(entries, list) else []:
        reason, approved = str(entry.get("reason", "")).strip(), str(entry.get("approved", "")).strip()
        # RULE: an exemption counts only with a reason and the owners yes
        if reason and approved:
            out[str(entry.get("measure", ""))] = reason
    return out


def _exempt(row: dict[str, Any], reason: str | None) -> dict[str, Any]:
    if reason is None or row["status"] in ("ok", "unknown"):
        return row
    # RULE: an exempt measure is shown as exempt and never as ok
    return {**row, "status": "exempt", "text": f"{row['text']}; exempt: {reason}"}


def _metric(measure: tuple[Any, ...], past: list[dict[str, Any]], link: str) -> dict[str, Any]:
    """One measure's row: its value now, how it reads, its status and its trend."""
    id_, label, unit, read, word, judge = measure
    current = past[-1] if past else None
    value = _read(current, read) if current is not None else None
    row = {"id": id_, "label": label, "unit": unit, "url": link}
    if current is None or value is None:
        return {**row, "value": None, "text": "Nothing measured yet", "status": "unknown", "trend": []}
    trend = [v for v in (_read(q, read) for q in past) if v is not None][-TREND:]
    return {**row, "value": value, "text": word(current, value), "status": judge(current, value), "trend": trend}


def repo_report(
    name: str,
    url: str,
    folder: Path | None,
    ci: dict[str, Any] | None = None,
    kept: list[dict[str, Any]] | None = None,
    branch: str = "main",
    mutations: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One repository's measures, each with its value, status and trend, and its latest
    mutation report rule by rule (None when it keeps none)."""
    past = _measured(folder, kept)
    has_file = folder is not None and (folder / FILE).is_file()
    # RULE: a measure links to the quality file only where the repository has one
    checks = f"{url}/actions/workflows/checks.yml?query=branch%3A{branch}"
    link = f"{url}/blob/{branch}/{FILE}" if has_file and not kept else checks
    exempt = exemptions(folder)
    # RULE: a measure only some repositories publish is left out where none is kept
    shown = [m for m in MEASURES if m[0] not in PUBLISHED_ONLY or any(m[0] in q for q in past)]
    metrics = [_exempt(_metric(measure, past, link), exempt.get(measure[0])) for measure in shown]
    metrics.append(ci_metric(ci))
    return {"name": name, "url": url, "metrics": metrics, "mutations": mutations, "as_of": _now()}


def latest_run(repo: str, branch: str = "main") -> dict[str, Any] | None:
    """The latest run of the checks on the followed branch, from GitHub's command line, or None."""
    gh = procs.find("gh")
    if not gh:
        return None
    try:
        out = subprocess.run(
            [
                gh,
                "run",
                "list",
                "--repo",
                repo,
                "--branch",
                branch,
                "--workflow",
                "checks",
                "--limit",
                "1",
                "--json",
                "conclusion,status,url",
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        runs = json.loads(out.stdout or "[]") if out.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return runs[0] if runs else None


def head(repo: str, branch: str = "main", run: Callable[[list[str]], str | None] = _gh) -> str | None:
    """The commit the followed branch is at on GitHub, or None when GitHub does not say."""
    said = run(["api", f"repos/{repo}/commits/{branch}", "--jq", ".sha"])
    return (said or "").strip() or None


class Refresher:
    """The software report, built behind the bridge's back and kept, so a page gets it at once.

    A build reads git history and asks GitHub about every repository, which takes a long
    while. It runs on its own thread: at start, every ten minutes, and when a followed
    branch has moved. Asking for the report never builds it.
    """

    def __init__(
        self,
        build: Callable[[], dict[str, Any]],
        heads: Callable[[], dict[str, str | None]],
        every: float = EVERY,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._build, self._heads, self._every, self._clock = build, heads, every, clock
        self._building = threading.Lock()
        self._report: dict[str, Any] | None = None
        self._measured_at: str | None = None
        self._last: float | None = None  # when the last build ended, by the clock
        self._seen: dict[str, str] = {}  # each branch's head when the last build began
        # RULE: before the first build the software page is empty and says it is refreshing
        self._refreshing = True

    def answer(self) -> dict[str, Any]:
        """The kept report, dated now, with the time it was measured."""
        # RULE: the software page answers at once from the report it keeps
        report = self._report
        if report is None:
            return {"repos": [], "measured_at": None, "refreshing": self._refreshing}
        now, measured = _now(), self._measured_at
        repos = [{**r, "as_of": now, "measured_at": measured} for r in report.get("repos", [])]
        return {**report, "repos": repos, "as_of": now, "measured_at": measured, "refreshing": self._refreshing}

    def _due(self) -> bool:
        return self._last is None or self._clock() - self._last >= self._every

    def _moved(self, heads: dict[str, str | None]) -> bool:
        return any(sha and self._seen.get(repo) not in (None, sha) for repo, sha in heads.items())

    def tick(self) -> None:
        """Build the report when it is due or a followed branch has moved since the last build."""
        heads = self._heads()
        # RULE: a moved main starts a new build
        if self._due() or self._moved(heads):
            self.refresh(heads)

    def refresh(self, heads: dict[str, str | None] | None = None) -> bool:
        """Build the report once; False, at once, when a build is already under way."""
        # RULE: only one software build runs at a time
        if not self._building.acquire(blocking=False):
            return False
        self._refreshing = True
        try:
            self._swap(heads or {})
        finally:
            self._refreshing = False
            self._building.release()
        return True

    def _swap(self, heads: dict[str, str | None]) -> None:
        measured = self._measured_at
        report: dict[str, Any] | None
        try:
            report, measured = self._build(), _now()
        except Exception as exc:
            # RULE: a failed refresh keeps the report it had
            report = self._report
            log.warning(
                "The software page could not be measured again (%s); it keeps the report measured at %s. "
                "Check GitHub's command line with `gh auth status`; the bridge tries again in ten minutes.",
                exc,
                measured or "no time yet",
            )
        self._report, self._measured_at = report, measured
        self._last = self._clock()
        self._seen.update({repo: sha for repo, sha in heads.items() if sha})

    def start(self, look: float = LOOK) -> Callable[[], None]:
        """Keep the report fresh on a thread of its own, starting now; returns what stops it."""
        stop = threading.Event()

        def loop() -> None:
            while True:
                with contextlib.suppress(Exception):
                    self.tick()
                if stop.wait(look):
                    return

        threading.Thread(target=loop, name="software-report", daemon=True).start()
        return stop.set
