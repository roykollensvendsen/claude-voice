"""The edges of updating the bridge: a missing uv, a failed fetch or pull, and the real computer's parts."""

import json
import subprocess
import types

import pytest

from claude_voice import updater


def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(folder, name):
    (folder / name).write_text(name, encoding="utf-8", newline="")
    git(folder, "add", name)
    git(folder, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", f"Add {name}")


@pytest.fixture
def install(tmp_path):
    """The project's repository, and the owner's clone of it that the bridge runs from."""
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    commit(origin, "a")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    return origin, clone


def update(clone, tmp_path):
    """Run an update whose install, tests and restart must never be reached."""

    def never(*args):
        raise AssertionError("the update went past where it should have stopped")

    log = tmp_path / "update.json"
    outcome = updater.run(clone, log, install=never, tests=never, restart=never, healthy=never)
    return outcome, json.loads(log.read_text(encoding="utf-8"))["steps"]


# --- an update that stops before it pulls ---


def test_an_update_that_cannot_fetch_stops_and_says_so(install, tmp_path):
    origin, clone = install
    origin.rename(tmp_path / "gone")
    outcome, steps = update(clone, tmp_path)
    assert outcome == {"result": "stopped", "detail": "Could not fetch the latest version."}
    assert [(s["step"], s["ok"]) for s in steps] == [("check", True), ("fetch", False)]


def test_a_clone_that_moved_apart_from_the_project_is_left_for_the_owner(install, tmp_path):
    origin, clone = install
    commit(origin, "b")
    commit(clone, "c")
    outcome, steps = update(clone, tmp_path)
    assert outcome["result"] == "stopped" and "moved apart" in outcome["detail"]
    assert [(s["step"], s["ok"]) for s in steps][-1] == ("pull", False)


def test_git_that_cannot_be_started_is_a_failed_step_not_a_crash(monkeypatch, tmp_path):
    def cannot(*args, **kwargs):
        raise OSError("no git here")

    monkeypatch.setattr(updater.safe_git, "run", cannot)
    assert updater._git(tmp_path, "status") == (False, "no git here")


def test_a_start_time_that_is_not_a_time_is_said_as_unknown():
    said = updater.status({"started_at": "soon", "steps": [{"step": "fetch", "ok": True}]}, running=True)
    assert said["say"] == "An update has run since an unknown time; it is at the fetch step."


# --- uv missing or failing to start ---


@pytest.fixture
def no_uv(monkeypatch):
    monkeypatch.setattr(updater.procs, "find", lambda name: None)


def test_without_uv_nothing_is_installed_tested_or_brought(no_uv, tmp_path):
    assert updater.run_tests(tmp_path, tmp_path / "kept.log") == (False, "uv is not installed")
    assert updater._uv(tmp_path, "sync") == (False, "uv is not installed")
    assert updater.shipped_rules(tmp_path).startswith("uv is not installed")


@pytest.fixture
def uv_breaks(monkeypatch):
    def breaks(*args, **kwargs):
        raise OSError("uv could not start")

    monkeypatch.setattr(updater.procs, "find", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(updater.cpu_watch, "run", breaks)
    monkeypatch.setattr(updater.subprocess, "Popen", breaks)


def test_a_test_run_that_cannot_start_keeps_why_and_records_nothing(uv_breaks, tmp_path):
    runs = updater.TestRuns(tmp_path / "runs.json")
    kept = tmp_path / "kept.log"
    assert updater.run_tests(tmp_path, kept, runs) == (False, "uv could not start")
    assert kept.read_text(encoding="utf-8") == "uv could not start" and runs.ran is None


def test_an_install_or_rules_step_that_cannot_start_says_why(uv_breaks, tmp_path):
    assert updater._uv(tmp_path, "sync") == (False, "uv could not start")
    assert (
        updater.shipped_rules(tmp_path) == "the shipped rules were not brought to the repositories: uv could not start"
    )


def test_a_rules_step_that_runs_too_long_on_windows_is_killed_even_if_it_never_answers(monkeypatch, tmp_path):
    class Hangs:
        pid = 4242
        killed = False

        def __init__(self, *args, **kwargs):
            pass

        def communicate(self, timeout):
            raise subprocess.TimeoutExpired("uv", timeout)

        def kill(self):
            Hangs.killed = True

    monkeypatch.setattr(updater.procs, "find", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(updater.subprocess, "Popen", Hangs)
    monkeypatch.setattr(updater.sys, "platform", "win32")
    assert updater.shipped_rules(tmp_path) == "the shipped rules step ran past 300 s and was stopped"
    assert Hangs.killed


# --- the real computer's restart and health check ---


def test_a_restart_restarts_the_bridge_s_user_service(monkeypatch):
    ran = []
    monkeypatch.setattr(updater.subprocess, "run", lambda argv, **how: ran.append(argv))
    updater._restart()
    assert ran == [["systemctl", "--user", "restart", "claude-voice"]]


class Clock:
    """A clock that moves on only when the health check sleeps."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Answer:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None


def test_the_bridge_is_healthy_once_its_health_page_answers(monkeypatch):
    answers = [OSError("refused"), Answer(503), Answer(200)]
    asked = []

    def urlopen(url, timeout):
        asked.append(url)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(updater, "time", Clock())
    monkeypatch.setattr(updater.urllib.request, "urlopen", urlopen)
    assert updater._healthy(9911)() is True
    assert asked == ["http://127.0.0.1:9911/healthz"] * 3


def test_a_bridge_that_never_answers_within_a_minute_is_not_healthy(monkeypatch):
    clock = Clock()

    def urlopen(url, timeout):
        raise OSError("refused")

    monkeypatch.setattr(updater, "time", clock)
    monkeypatch.setattr(updater.urllib.request, "urlopen", urlopen)
    assert updater._healthy(9911)() is False
    assert clock.now == updater.HEALTHY_WITHIN


# --- the command line ---


@pytest.fixture
def started(monkeypatch, tmp_path):
    """The updater's command line, with the update itself and every step it wires in recorded."""
    seen = types.SimpleNamespace(run=None, calls=[], result="updated")

    def run(repo, log, **steps):
        seen.run = (repo, log, steps)
        return {"result": seen.result, "detail": ""}

    monkeypatch.setattr(updater, "run", run)
    monkeypatch.setattr(updater, "_uv", lambda repo, *args: seen.calls.append(("uv", repo, args)) or (True, ""))
    monkeypatch.setattr(updater, "run_tests", lambda repo, keep, runs: seen.calls.append(("tests", keep)) or (True, ""))
    monkeypatch.setattr(updater, "shipped_rules", lambda repo: seen.calls.append(("rules", repo)) or "")
    monkeypatch.setattr(updater.restarts, "note", lambda *args, **kw: seen.calls.append(("note", args[1], kw)))
    monkeypatch.setattr(updater, "TEST_RUNS", tmp_path / "runs.json")
    log = tmp_path / "logs" / "update.json"
    monkeypatch.setattr(updater.sys, "argv", ["updater", "--repo", str(tmp_path / "clone"), "--log", str(log)])
    return seen


def test_the_command_line_wires_each_step_to_the_clone_and_the_log_s_folder(started, tmp_path):
    assert updater.main() == 0
    repo, log, steps = started.run
    assert repo == tmp_path / "clone" and log == tmp_path / "logs" / "update.json"
    steps["install"](repo)
    steps["tests"](repo)
    steps["rules"]("abc1234")
    steps["note"]("update", "old", "new")
    assert started.calls[0] == ("uv", repo, ("sync", "--locked", "--all-extras"))
    assert started.calls[1] == ("tests", tmp_path / "logs" / updater.TEST_LOG)
    assert started.calls[2] == ("rules", repo)
    assert started.calls[3] == ("note", "update", {"frm": "old", "to": "new"})


@pytest.mark.parametrize(("result", "code"), [("up_to_date", 0), ("rolled_back", 1), ("stopped", 1)])
def test_the_command_line_fails_unless_the_update_worked_or_was_not_needed(started, result, code):
    started.result = result
    assert updater.main() == code
