"""Update claude-voice in place: pull, install, test, restart, and roll back if anything fails.

It runs as its own process, started by the bridge with `systemd-run --user`, because
it restarts the bridge's service and must outlive the bridge doing so. Every step is
written to a small JSON log as it happens; the bridge, old and new, reads that log to
answer GET /api/v1/update and to tell open streams how it goes.

The rules, in order:
- local changes to tracked files stop it before anything is touched;
- an install already up to date is left alone;
- only a fast-forward is pulled, never a merge;
- if installing or the tests fail, the folder goes back to the version that ran,
  and the service is not restarted;
- all the test run printed, or printed before its time ran out, is kept in update-test.log
  beside the log, readable by the owner only, and the log's own test step names the tests
  that failed;
- the test run may use three times the CPU of the largest of the newest five good runs, and
  never under 540 s; only a run that passed, unstopped, in an update that ended updated is
  recorded, in the bridge's own state, and the kept test run names the cap and its source;
- if the new version does not come back healthy, the old one is put back,
  installed and started again.

Run: python -m claude_voice.updater --repo <clone> --log <file> [--port 8811]
"""

from __future__ import annotations

import argparse
import ast
import json
import math
import os
import re
import subprocess
import sys
import time
import unicodedata
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import cpu_watch, procs, redact, restarts, safe_git, safefile
from .config import STATE_DIR

LOG = Path("~/.local/state/claude-voice/update.json")
SERVICE = "claude-voice"
HEALTHY_WITHIN = 60.0
#: Everything the latest update's test run printed, next to the update's own log.
TEST_LOG = "update-test.log"
#: The test step's detail is kept to this many characters, room for every failing test it names;
#: every other step keeps its last 400.
TEST_DETAIL = 2000


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# The bridge runs as a systemd user service, which cannot reach the owner's ssh-agent. So the
# updater's own git commands read GitHub's ssh addresses over HTTPS: a public repository needs
# no key at all. Only these commands; the owner's remotes and terminals keep using ssh.
OVER_HTTPS = ("-c", "url.https://github.com/.insteadOf=git@github.com:")
# Every other way of reaching a remote is switched off for each fetch in safe_git.REMOTES.


def _git(repo: Path, *args: str) -> tuple[bool, str]:
    git = procs.find("git") or "git"
    try:
        # RULE: the updater reaches github over https not the owners ssh key
        leading = (*OVER_HTTPS, "-C", str(repo))
        out = safe_git.run(*leading, *args, git=git, capture_output=True, text=True, timeout=120, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    return out.returncode == 0, (out.stdout or out.stderr).strip()


class Log:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.body: dict[str, Any] = {"running": True, "pid": os.getpid(), "started_at": _now(), "steps": []}
        self.write()

    def write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.body), encoding="utf-8", newline="")
        tmp.replace(self.path)

    def step(self, step: str, ok: bool, detail: str, keep: int = 400) -> None:
        """Add a step, keeping the last `keep` characters of its detail."""
        self.body["steps"].append({"step": step, "ok": ok, "detail": detail[-keep:], "at": _now()})
        self.write()

    def finish(self, result: str, detail: str) -> dict[str, Any]:
        self.body.update(running=False, result=result, detail=detail, finished_at=_now())
        self.write()
        return {"result": result, "detail": detail}


#: How each finished update is said, by its result.
ENDINGS = {
    "updated": "The update started at {at} worked. {detail}",
    "up_to_date": "The update started at {at} found nothing new. {detail}",
    "rolled_back": "The update started at {at} was rolled back at the {failed} step{problem}. {detail}",
    "stopped": "The update started at {at} stopped at the {failed} step. {detail}",
}


def _clock(at: object) -> str:
    """An ISO time as the hour and minute on this machine's clock."""
    try:
        return datetime.fromisoformat(str(at)).astimezone().strftime("%H:%M")
    except ValueError:
        return "an unknown time"


def _one_line(detail: str) -> str:
    """The first line of a step's detail that says something, short enough to read out."""
    return _spoken(next((line.strip() for line in detail.splitlines() if line.strip()), ""))


def _spoken(text: str) -> str:
    """Words from git, uv or the service manager as they may be said: secrets hidden, no
    control characters, at most 200 characters."""
    # RULE: a failed step's words are said with secrets hidden and control characters gone
    clean = "".join(" " if unicodedata.category(ch).startswith("C") else ch for ch in redact.mask(text))
    return redact.hide(" ".join(clean.split()), 200)


def status(body: dict[str, Any] | None, running: bool) -> dict[str, Any]:
    """What the latest update is doing, or how it ended, from its log: short enough to say."""
    if not body or not (body.get("started_at") or body.get("steps")):
        return {"state": "none", "say": "No update has run on this bridge yet."}
    steps = body.get("steps") or []
    at, last = _clock(body.get("started_at")), (steps[-1]["step"] if steps else "first")
    keep = ("started_at", "finished_at", "from", "to", "detail")
    out: dict[str, Any] = {key: body[key] for key in keep if body.get(key)} | {"step": last}
    if out.get("detail"):
        out["detail"] = _spoken(str(out["detail"]))
    if running:
        return out | {"state": "running", "say": f"An update has run since {at}; it is at the {last} step."}
    # RULE: an update whose process died is said to have stopped without finishing
    if body.get("running"):
        said = f"The update started at {at} stopped at the {last} step without finishing."
        return out | {"state": "interrupted", "say": said}
    return _ended(body, out, at, last)


def _ended(body: dict[str, Any], out: dict[str, Any], at: str, last: str) -> dict[str, Any]:
    """How a finished update ended, with the step that failed and why, if one did."""
    steps = body.get("steps") or []
    result = str(body.get("result") or "stopped")
    out |= {"state": result, "rolled_back": result == "rolled_back"}
    failed = next((s for s in steps if not s.get("ok")), None)
    # RULE: a rolled back update names the step that failed and why in one line
    if failed is not None:
        out |= {"failed_step": failed["step"], "problem": _one_line(str(failed.get("detail") or ""))}
    words = ENDINGS.get(result, "The update started at {at} ended. {detail}")
    problem = out.get("problem", "")
    # RULE: a failed step with nothing to say is named without an empty reason
    reason = f": {problem}" if problem else ""
    fill = {"at": at, "failed": out.get("failed_step", last), "problem": reason, "detail": out.get("detail", "")}
    return out | {"say": words.format(**fill).strip()}


def read(path: Path = LOG) -> dict[str, Any] | None:
    """The latest update's log, or None when there is none to read."""
    try:
        body = json.loads(path.expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return body if isinstance(body, dict) else None


def running(path: Path = LOG) -> bool:
    """Whether an update is under way: its log says so and its process is alive."""
    try:
        body = json.loads(path.expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(body.get("running")) and procs.alive(int(body.get("pid") or 0))


#: The modes git gives a plain file; a link (120000) or a folder (040000) cannot be loaded.
PLAIN = ("100644", "100755")
#: The package the hooks' own imports name.
PACKAGE = "claude_voice"
#: Calls that load a bridge module by its dotted name.
BY_NAME = frozenset({"import_module", "__import__"})


def hook_files(read: Callable[[str], str | None], present: set[str], start: str) -> list[str]:
    """Every bridge module the start file loads, followed all the way down through the code that
    `read` gives for each, so a file a hook starts to load is checked with no list kept by hand.
    The package's own start is always counted. A name a from-import takes is a module only when
    `present` holds it; every other load is counted whether or not its file is there."""
    seen: list[str] = []
    todo = ["__init__", start]
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.append(name)
            # RULE: an update checks a file a hook starts to load in the new version
            todo += _named_loads(read(name) or "", present)
    return seen


def _named_loads(text: str, present: set[str]) -> list[str]:
    """The bridge modules one file's code names as loads: its imports of the package, a module
    named in writing to an importer, and a file named beside it."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    return [name for node in ast.walk(tree) for name in _loaded(node, present)]


def _loaded(node: ast.AST, present: set[str]) -> list[str]:
    if isinstance(node, ast.ImportFrom):
        return _from_loads(node, present)
    if isinstance(node, ast.Import):
        return [a.name.removeprefix(f"{PACKAGE}.") for a in node.names if a.name.startswith(f"{PACKAGE}.")]
    if isinstance(node, ast.Call):
        return _call_loads(node)
    return []


def _from_loads(node: ast.ImportFrom, present: set[str]) -> list[str]:
    """The bridge modules one from-import loads: its module, or the names it takes that are modules."""
    module = node.module or ""
    in_package = node.level == 1 or (node.level == 0 and module.split(".")[0] == PACKAGE)
    base = module if node.level else module.removeprefix(PACKAGE).lstrip(".")
    if not in_package:
        return []
    return [base] if base else [a.name for a in node.names if a.name in present]


def _call_loads(node: ast.Call) -> list[str]:
    """The bridge module one call names in writing: to an importer, as a file beside it, or by stem."""
    if not (node.args and isinstance(node.args[0], ast.Constant)):
        return []
    called, word = getattr(node.func, "attr", getattr(node.func, "id", "")), str(node.args[0].value)
    if called in BY_NAME and word.startswith(f"{PACKAGE}."):
        return [word.removeprefix(f"{PACKAGE}.")]
    if called == "with_name" and word.endswith(".py"):
        return [word.removesuffix(".py")]
    return [word] if called == "_beside" else []


def _not_plain(repo: Path, target: str, start: str) -> list[str]:
    """Which of the start file and the files it loads, all the way down in the new version's own
    code, are no plain file in `target`. A path the new version lacks counts too."""
    folder, _, start_name = start.rpartition("/")
    prefix = f"{folder}/" if folder else ""
    ok, out = _git(repo, "ls-tree", target, "--", prefix or ".")
    modes = {}  # each line is "<mode> <type> <object>\t<path>"
    for line in out.splitlines() if ok else ():
        meta, _, path = line.partition("\t")
        modes[path] = meta.split(" ", 1)[0]

    stem = start_name.removesuffix(".py")
    paths = {stem: start}

    def path_of(name: str) -> str:
        return paths.get(name) or f"{prefix}{name.replace('.', '/')}.py"

    def read(name: str) -> str | None:
        path = path_of(name)
        if modes.get(path) not in PLAIN:
            return None  # a link or a folder is reported, never read
        shown, text = _git(repo, "show", f"{target}:{path}")
        return text if shown else None

    present = {path.removeprefix(prefix).removesuffix(".py") for path in modes if path.endswith(".py")}
    wanted = [path_of(name) for name in hook_files(read, present, stem)]
    return [path for path in wanted if modes.get(path) not in PLAIN]


#: Names that mark a command as the bridge's own: its package, its console script, its hook files.
OWN_HOOK_FILES = ("hook_entry.py", "session_hook.py")
OWN_NAMES = ("claude_voice", "claude-voice", *OWN_HOOK_FILES)


def _hook_commands(settings: dict[str, Any]) -> list[str]:
    """Every command these settings run before a tool."""
    entries = (settings.get("hooks") or {}).get("PreToolUse") or []
    return [str(hook.get("command", "")) for entry in entries for hook in entry.get("hooks") or []]


#: $HOME and ${HOME}, the one variable the update reads as the hook will: the owner's home.
HOME_VARIABLE = re.compile(r"\$\{HOME\}|\$HOME(?![A-Za-z0-9_])")


def _reaches(part: str, repo: Path) -> bool:
    """Whether a piece that looks like a path lands inside this checkout, once ~, $HOME and any
    link on the way are followed; a relative path is read from the checkout, where sessions run.
    Another variable or a backtick holds what the hook's own run gives it, which the update
    cannot know; Claude Code even points CLAUDE_PROJECT_DIR at this checkout. Such a path counts
    as ours, so the update stops rather than go ahead on a guess."""
    if "/" not in part:
        return False
    part = HOME_VARIABLE.sub(lambda _: os.path.expanduser("~"), part)
    # RULE: a path behind any variable but home is the bridge's own
    if "$" in part or "`" in part:
        return True
    place = os.path.realpath(Path(repo, os.path.expanduser(part)))
    return Path(place).is_relative_to(os.path.realpath(repo))


def _is_own_hook(command: str, repo: Path) -> bool:
    """Whether a command is the bridge's own by any spelling: it names the bridge, or one of its
    paths reaches this checkout. Only a command with neither is another tool's hook."""
    from . import hook_entry

    words = hook_entry._words(command) or command.split()
    # RULE: a path in a list or after an equals sign is read on its own
    parts = [part for word in words for part in re.split("[=:]", word)]
    return any(name in command for name in OWN_NAMES) or any(_reaches(part, repo) for part in parts)


def _slot_trouble(settings: dict[str, Any], written: str | None, repo: Path) -> tuple[str, str] | None:
    """Why the session slot holds no hook whose start file the update can check, with the fix
    `permissions --check` gives; None when it holds the bridge's own new form, or nothing of ours at all."""
    from . import cli, hook_entry, permissions

    if hook_entry.session_hook_form(written or "") == "old":
        return "old-form", cli.OLD_HOOK
    if kind := permissions.misplaced_hook(settings):
        return "misplaced", cli.MISPLACED.format(kind=hook_entry.HOOKS[kind])
    ours = [] if written else [command for command in _hook_commands(settings) if _is_own_hook(command, repo)]
    # RULE: an update whose settings name no session hook goes ahead
    if not ours:
        return None
    return "unknown", f"the session hook {ours[0]!r} is not the shape the bridge writes. {cli.REWRITE}"


def start_file_place(repo: Path, target: str) -> tuple[str, str] | None:
    """Which check the start file this clone's session hook names fails, and why; None when all
    pass. It runs before the merge, so an update that would leave both hooks refusing every
    command stops while nothing has changed. The place is judged by the code still in place."""
    from . import cli, hook_entry, permissions

    try:
        settings = permissions._read(repo / permissions.SETTINGS)
    except permissions.PermissionsError as exc:
        # Unreadable settings leave the start file the sessions run unknown; going ahead is a guess.
        # RULE: an update stops before the merge when the settings cannot be read
        return "settings", f"{repo / permissions.SETTINGS} cannot be read ({exc}), so the start file is unknown"
    written = permissions.written_hook(settings)
    if trouble := _slot_trouble(settings, written, repo):
        return trouble
    if not written:
        return None  # these settings name no session hook, so the merge cannot break one
    start = hook_entry.start_path(written, "session")
    # The bridge's own hook is there; going ahead without its start file would be a guess.
    # RULE: an update stops before the merge when it finds no start file its session hook names
    if not start:
        return "unknown", f"no start file can be read from the session hook {written!r}. {cli.REWRITE}"
    why = hook_entry.unsafe_place(start)
    # RULE: an update stops before the merge when the start file lies in a bad place
    if why:
        return "place", f"{why}; fix: {hook_entry.place_fix(why)}"
    try:
        inside = Path(start).relative_to(os.path.realpath(repo)).as_posix()
    except ValueError:
        inside = ""  # the update can vouch only for a start file inside the clone it changes
    # RULE: an update stops before the merge when the start file lies outside this checkout
    if not inside:
        return "outside", f"the start file {start} lies outside this checkout; fix: {hook_entry.WRITTEN_FIX}"
    ok, _ = _git(repo, "rev-parse", "--verify", "--quiet", f"{target}:{inside}")
    # RULE: an update stops before the merge when the new version has no start file there
    if not ok:
        return "presence", f"the new version has no {inside}, which the session hook starts"
    bad = _not_plain(repo, target, inside)
    # RULE: an update stops before the merge when a hook file in the new version is not a plain file
    if bad:
        return "mode", f"in the new version {', '.join(bad)} is not a plain file the hooks can load"
    return None


def _merge(repo: Path, log: Log, place: Callable[[Path, str], tuple[str, str] | None]) -> dict[str, Any] | None:
    """Merge the project's branch once the start file's checks pass; how the update ended when
    a check or the merge stops it, and None when the merge went ahead."""
    found, target = _git(repo, "rev-parse", "@{upstream}")
    # RULE: an update whose branch has no project branch to follow stops and says so
    if not found:
        log.step("upstream", False, target or "git rev-parse @{upstream} failed")
        return log.finish("stopped", "The update changed nothing: this branch follows no branch of the project's.")
    failed = place(repo, target)
    if failed:
        check, why = failed
        log.step("start file", False, f"the {check} check failed: {why}")
        return log.finish("stopped", f"The update changed nothing: the start file's {check} check failed ({why}).")
    log.step("start file", True, "the session hook's start file is in a real place in the new version")
    # The sha the checks read, never @{upstream} again: a fetch in between would land unchecked.
    # RULE: an update merges exactly the commit it checked
    ok, out = _git(repo, "merge", "--ff-only", target)
    if not ok:
        log.step("pull", False, out)
        return log.finish("stopped", "The local branch has moved apart from the project's; update it by hand.")
    return None


def run(
    repo: Path,
    log_path: Path,
    install: Callable[[Path], tuple[bool, str]],
    tests: Callable[[Path], tuple[bool, str]],
    restart: Callable[[], None],
    healthy: Callable[[], bool],
    note: Callable[[str, str, str], object] = lambda reason, frm, to: None,
    rules: Callable[[str], str] = lambda sha: "",
    kept: Callable[[], None] = lambda: None,
    place: Callable[[Path, str], tuple[str, str] | None] = start_file_place,
) -> dict[str, Any]:
    """Update the clone, and say why before each restart through `note(reason, from, to)`."""
    log = Log(log_path)
    # RULE: local changes stop the update before anything is touched
    ok, changed = _git(repo, "status", "--porcelain", "--untracked-files=no")
    if not ok or changed:
        log.step("check", False, changed or "git status failed")
        return log.finish("stopped", "There are local changes; commit or stash them, then update again.")
    _, before = _git(repo, "rev-parse", "HEAD")
    log.body["from"] = before
    log.step("check", True, f"no local changes at {before[:7]}")

    ok, out = _git(repo, "fetch", "--quiet")
    _, behind = _git(repo, "rev-list", "--count", "HEAD..@{upstream}")
    if not ok:
        log.step("fetch", False, out)
        return log.finish("stopped", fetch_failure(out))
    log.step("fetch", True, f"{behind or 0} new commits")
    if (behind or "0") == "0":
        log.step("done", True, "already up to date")
        return log.finish("up_to_date", "Already the latest version.")

    stopped = _merge(repo, log, place)
    if stopped:
        return stopped
    _, after = _git(repo, "rev-parse", "HEAD")
    log.body["to"] = after
    log.step("pull", True, f"{before[:7]} → {after[:7]}")

    def roll_back(reason: str, restarted: bool) -> dict[str, Any]:
        ok, out = _git(repo, "reset", "--hard", before)
        install(repo)
        if restarted:
            # RULE: a rollback notes why before it restarts the bridge
            note("rollback", after, before)
            restart()
            back = healthy()
            log.step("rollback", ok and back, f"back on {before[:7]}; {'healthy' if back else 'NOT healthy'}")
        else:
            log.step("rollback", ok, f"back on {before[:7]}")
        return log.finish("rolled_back", reason)

    for step, action, keep in (("install", install, 400), ("test", tests, TEST_DETAIL)):
        ok, out = action(repo)
        log.step(step, ok, out, keep)
        # RULE: an update whose tests fail is rolled back without a restart
        if not ok:  # roll back
            return roll_back(f"The new version failed to {step}; the old one is kept.", restarted=False)

    log.step("restart", True, "the voice drops for a few seconds")
    # RULE: an update notes why before it restarts the bridge
    note("update", before, after)
    restart()
    if not healthy():
        log.step("verify", False, "the bridge did not answer after the restart")
        return roll_back("The new version did not start; the old one is back.", restarted=True)
    log.step("verify", True, "the bridge answers")
    # RULE: an update brings the shipped rules to the repositories once the bridge answers
    log.step("rules", True, rules(after))
    # RULE: only the test run of an update that ends updated is recorded
    kept()
    log.step("done", True, f"now on {after[:7]}")
    return log.finish("updated", f"Updated to {after[:7]}.")


# -- the real computer ---------------------------------------------------------------


REFUSED = ("Permission denied", "Authentication failed", "could not read Username", "Repository not found")


def fetch_failure(output: str) -> str:
    """What to tell the owner when fetching the latest version failed."""
    if any(sign in output for sign in REFUSED):
        return (
            "Could not fetch the latest version: GitHub refused. The bridge reads GitHub over HTTPS "
            "without a key, which works for a public repository; a private repository or fork needs "
            "its own read-only access set up for the bridge's service."
        )
    return "Could not fetch the latest version."


#: How many failing tests the test step's detail names; the rest are counted.
NAMED = 8
FAILURE = re.compile(r"^(FAILED|ERROR) ")
SUMMARY = re.compile(r"\b\d+ (passed|failed|errors?|skipped|deselected)\b|\bno tests ran\b")


def failure_summary(output: str) -> str:
    """The failing tests pytest named, at most eight, then its last summary line."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    failures = [line[:200] for line in lines if FAILURE.match(line)]
    rest = [line for line in lines if not FAILURE.match(line)]
    summary = next((line for line in reversed(rest) if SUMMARY.search(line)), rest[-1] if rest else "")
    more = [f"and {len(failures) - NAMED} more"] if len(failures) > NAMED else []
    return "\n".join([*failures[:NAMED], *more, summary[:200]]).strip()


#: The least CPU seconds the update's test run may use: three times the suite's old budget, so only
#: a spin reaches it. A record of recent good runs can raise the cap, never lower it.
TESTS_CPU_CAP = 540.0
#: The bridge's own record of the CPU seconds recent good test runs used. Only the updater writes
#: it, and sessions are refused it, since it sets the next run's cap.
TEST_RUNS = STATE_DIR / "update-test-runs.json"
KEPT_RUNS = 5


def _children_cpu() -> float:
    """CPU seconds used so far by the child processes this one has waited for."""
    times = os.times()
    return times.children_user + times.children_system


def _good(n: object) -> bool:
    return isinstance(n, int | float) and not isinstance(n, bool) and math.isfinite(n) and n > 0


class TestRuns:
    """The CPU seconds of the newest good test runs, and the cap they give the next one."""

    __test__ = False  # not a test class, whatever its name

    def __init__(self, path: Path) -> None:
        self.path = path
        self.ran: float | None = None  # this update's run, recorded only once the update is done

    def seconds(self) -> list[float]:
        try:
            body = json.loads(self.path.expanduser().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        # RULE: a recorded run that is not a finite number above 0 is dropped
        good = [float(n) for n in body if _good(n)] if isinstance(body, list) else []
        return good[-KEPT_RUNS:]

    def cap(self) -> tuple[float, str]:
        """The next run's cap, and a line saying where it came from."""
        runs = self.seconds()
        if not runs:
            return TESTS_CPU_CAP, f"cap {TESTS_CPU_CAP:.0f} s, no record"
        top = max(runs)
        # RULE: the test run cap is three times the largest of the newest five good runs and never below 540
        cap = max(TESTS_CPU_CAP, 3 * top)
        return cap, f"cap {cap:.0f} s = 3 × {top:.0f} s, from {len(runs)} run{'s' if len(runs) > 1 else ''}"

    def keep(self) -> None:
        """Record this update's run, once the update is done; only the newest five stay."""
        if self.ran is not None:
            # RULE: a sixth recorded run pushes out the oldest
            runs = [*self.seconds(), self.ran][-KEPT_RUNS:]
            self.path.expanduser().parent.mkdir(parents=True, exist_ok=True)
            safefile.replace(self.path.expanduser(), json.dumps(runs) + "\n")


def run_tests(repo: Path, keep: Path, runs: TestRuns | None = None) -> tuple[bool, str]:
    """Run the suite, keep all it printed in `keep`, and name the tests that failed."""
    uv = procs.find("uv")
    if not uv:
        return False, "uv is not installed"
    command = [uv, "run", "pytest", "-q", "-p", "no:cacheprovider", "-rfE"]
    cap, source = runs.cap() if runs else (TESTS_CPU_CAP, f"cap {TESTS_CPU_CAP:.0f} s, no record")
    try:
        # stderr goes in with stdout, so a warning printed last cannot hide the summary.
        # A busy machine only slows the run: it is stopped on CPU, never on the clock.
        before = _children_cpu()
        done = cpu_watch.run(command, repo, cap=cap)
        used = _children_cpu() - before
    except (OSError, subprocess.SubprocessError) as exc:
        safefile.replace(keep, str(exc))
        return False, str(exc)
    said = f"{done.output.rstrip()}\n{done.note}\n".lstrip() if done.note else done.output
    # RULE: the kept test run names its cap and where it came from
    safefile.replace(keep, f"{source}\n{said}")
    # RULE: only a test run that passed and was not stopped is recorded
    if runs is not None and done.code == 0 and not done.note and _good(used):
        runs.ran = used
    return done.code == 0, failure_summary(said)


def _uv(repo: Path, *args: str) -> tuple[bool, str]:
    uv = procs.find("uv")
    if not uv:
        return False, "uv is not installed"
    try:
        # No CPU cap for an install: only a run that has hung is stopped.
        done = cpu_watch.run([uv, *args], repo, cap=None, what=f"uv {args[0]}" if args else "uv")
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    tail = [*done.output.strip().splitlines(), *([done.note] if done.note else [])]
    return done.code == 0, tail[-1] if tail else ""


SHIPPED_SECONDS = 300.0


def shipped_rules(repo: Path) -> str:
    """Run the new version's `permissions --shipped` and say what it did, briefly. It runs as
    its own process, so the rules and the code that judges them are the new version's."""
    uv = procs.find("uv")
    if not uv:
        return "uv is not installed, so the shipped rules were not brought to the repositories"
    command = [uv, "run", "--locked", "claude-voice", "permissions", "--shipped"]
    try:
        run = subprocess.Popen(
            command,
            cwd=repo,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=sys.platform != "win32",
        )
    except OSError as exc:
        return f"the shipped rules were not brought to the repositories: {exc}"
    try:
        said, _ = run.communicate(timeout=SHIPPED_SECONDS)
    except subprocess.TimeoutExpired:
        # RULE: a shipped rules step that runs too long is stopped with everything it started
        if sys.platform == "win32":
            run.kill()
        else:
            import signal  # here, as SIGKILL exists only off Windows

            os.killpg(run.pid, signal.SIGKILL)
        try:
            run.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        return f"the shipped rules step ran past {SHIPPED_SECONDS:.0f} s and was stopped"
    return (said or "").strip()[-2000:]


def _restart() -> None:
    subprocess.run(["systemctl", "--user", "restart", SERVICE], capture_output=True, timeout=120, check=False)


def _healthy(port: int) -> Callable[[], bool]:
    def check() -> bool:
        deadline = time.monotonic() + HEALTHY_WITHIN
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as r:  # noqa: S310
                    if r.status == 200:
                        return True
            except OSError:
                pass
            time.sleep(1)
        return False

    return check


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m claude_voice.updater")
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--log", default=str(LOG))
    parser.add_argument("--port", type=int, default=8811)
    args = parser.parse_args()
    runs = TestRuns(TEST_RUNS)
    outcome = run(
        args.repo,
        Path(args.log).expanduser(),
        install=lambda repo: _uv(repo, "sync", "--locked", "--all-extras"),
        tests=lambda repo: run_tests(repo, Path(args.log).expanduser().parent / TEST_LOG, runs),
        restart=_restart,
        healthy=_healthy(args.port),
        note=lambda reason, frm, to: restarts.note(STATE_DIR, reason, "update_bridge", frm=frm, to=to),
        rules=lambda sha: shipped_rules(args.repo),
        kept=runs.keep,
    )
    return 0 if outcome["result"] in ("updated", "up_to_date") else 1


if __name__ == "__main__":
    sys.exit(main())


# The kinds of change a commit subject names (Conventional Commits), in the order they are told.
KINDS = (
    ("feat", "New"),
    ("fix", "Fixed"),
    ("perf", "Faster"),
    ("refactor", "Reworked"),
    ("docs", "Documentation"),
    ("test", "Tests"),
    ("build", "Build"),
    ("ci", "Continuous integration"),
    ("chore", "Housekeeping"),
    ("style", "Style"),
    ("revert", "Reverted"),
)
SUBJECT = re.compile(r"(?P<type>[a-z]+)(?:\([^)]*\))?(?P<bang>!)?:\s*(?P<rest>.+)")


def group_commits(commits: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """Commits (short hash, subject), oldest first, grouped by kind with new things first."""
    known = dict(KINDS)
    groups: dict[str, list[dict[str, Any]]] = {}
    for sha, subject in commits:
        m = SUBJECT.fullmatch(subject.strip())
        kind = m["type"] if m and m["type"] in known else "other"
        text = m["rest"] if m and kind != "other" else subject.strip()
        groups.setdefault(kind, []).append({"sha": sha, "subject": text, "breaking": bool(m and m["bang"])})
    order = [k for k, _ in KINDS] + ["other"]
    titles = {**known, "other": "Other"}
    return [{"type": k, "title": titles[k], "commits": groups[k]} for k in order if k in groups]


def changes(repo: Path) -> dict[str, Any]:
    """What an update would bring: the commits on GitHub this clone has not pulled, grouped."""
    fetched, detail = _git(repo, "fetch", "--quiet")
    _, current = _git(repo, "rev-parse", "--short", "HEAD")
    _, latest = _git(repo, "rev-parse", "--short", "@{upstream}")
    ok, out = _git(repo, "log", "--reverse", "--format=%h%x00%s", "HEAD..@{upstream}")
    commits = [tuple(line.split("\0", 1)) for line in out.splitlines() if "\0" in line] if ok else []
    return {
        "current": current,
        "latest": latest,
        "behind": len(commits),
        "groups": group_commits([(sha, subject) for sha, subject in commits]),
        "fetched": fetched,
        **({} if fetched else {"note": f"Could not reach GitHub, so this may be old: {detail[-200:]}"}),
        "checked_at": _now(),
    }
