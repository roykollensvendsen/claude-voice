"""Updating claude-voice: pull, install, test, restart, and roll back if anything fails."""

import json
import os
import pathlib
import shlex
import subprocess
import sys
import time

import pytest
from homes import point_home
from test_runs_as_owner import PACKAGE, loaded_by

from claude_voice import hook_entry, updater


def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(folder, name):
    (folder / name).write_text(name, encoding="utf-8", newline="")
    git(folder, "add", name)
    git(folder, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", f"Add {name}")
    return git(folder, "rev-parse", "HEAD")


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


class Service:
    """Stands in for the bridge's systemd service and its health check."""

    def __init__(self, healthy=True, healthy_after_rollback=True):
        self.healthy = healthy
        self.healthy_after_rollback = healthy_after_rollback
        self.restarts = 0
        self.said = []  # each note and each restart, in the order they happened

    def restart(self):
        self.restarts += 1
        self.said.append("restart")

    def note(self, reason, frm, to):
        self.said.append((reason, frm, to))

    def health(self):
        return self.healthy if self.restarts == 1 else self.healthy_after_rollback


def run(clone, tmp_path, service, tests_pass=True):
    log = tmp_path / "update.json"
    outcome = updater.run(
        clone,
        log,
        install=lambda folder: (True, "installed"),
        tests=lambda folder: (tests_pass, "12 passed" if tests_pass else "1 failed"),
        restart=service.restart,
        healthy=service.health,
        note=service.note,
    )
    steps = [s["step"] for s in json.loads(log.read_text(encoding="utf-8"))["steps"]]
    return outcome, steps


def test_an_install_already_up_to_date_is_left_alone(install, tmp_path):
    _, clone = install
    service = Service()
    outcome, steps = run(clone, tmp_path, service)
    assert outcome["result"] == "up_to_date" and service.restarts == 0
    assert steps == ["check", "fetch", "done"]


def test_a_newer_version_is_pulled_tested_and_started(install, tmp_path):
    origin, clone = install
    new = commit(origin, "b")
    service = Service()
    outcome, steps = run(clone, tmp_path, service)
    assert outcome["result"] == "updated" and git(clone, "rev-parse", "HEAD") == new
    assert steps == ["check", "fetch", "start file", "pull", "install", "test", "restart", "verify", "rules", "done"]
    assert service.restarts == 1


START = "src/claude_voice/hook_entry.py"
#: Every file both hooks load from the start file, as the full walk over the bridge's code finds
#: them: the session hook and its helpers, the push guard and what it imports, the package's start.
LOADED = sorted(f"src/claude_voice/{name}.py" for name in loaded_by(PACKAGE, "hook_entry") - {"hook_entry"})


def _with_start_file(tmp_path, checkout=()):
    """A project holding the bridge's own start file and every file it loads, and a real clone
    whose settings start it. `checkout` is given to git for the clone alone, as a system setting
    would be: the update's own git never sees it."""
    origin, clone = (os.path.realpath(tmp_path) / pathlib.Path(name) for name in ("origin", "clone"))
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    (origin / START).parent.mkdir(parents=True)
    for path in (START, *LOADED):
        (origin / path).write_bytes((PACKAGE / pathlib.Path(path).name).read_bytes())
    # The copies hold real lines. Kept as bytes, they check out the same under any line-ending
    # setting, so a clone made with one the update's git leaves out still reads as clean.
    (origin / ".gitattributes").write_bytes(b"* -text\n")
    git(origin, "add", "-A")
    git(origin, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "Add the hook files")
    subprocess.run(["git", *checkout, "clone", "-q", str(origin), str(clone)], check=True)
    return origin, clone


def _hook_starts(clone, start):
    # Quoted as the bridge writes it, so a Windows path keeps its backslashes when read back.
    _hook_written(clone, f"python3 -I {shlex.quote(str(start))} session --repos a/b")


def _hook_written(clone, command):
    (clone / ".claude").mkdir(exist_ok=True)
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]}}
    (clone / ".claude" / "settings.local.json").write_text(json.dumps(settings), encoding="utf-8", newline="")


def _stopped_untouched(clone, before, outcome, steps, check):
    assert outcome["result"] == "stopped" and f"start file's {check} check failed" in outcome["detail"]
    assert steps == ["check", "fetch", "start file"]
    assert git(clone, "rev-parse", "HEAD") == before


@pytest.mark.skipif(sys.platform == "win32", reason="a folder link needs extra rights on Windows")
def test_an_update_stops_before_the_merge_when_the_start_file_lies_in_a_bad_place(tmp_path):
    origin, clone = _with_start_file(tmp_path)
    (clone.parent / "link").symlink_to(clone, target_is_directory=True)
    _hook_starts(clone, clone.parent / "link" / START)
    before = git(clone, "rev-parse", "HEAD")
    commit(origin, "b")
    service = Service()
    outcome, steps = run(clone, tmp_path, service)
    _stopped_untouched(clone, before, outcome, steps, "place")
    assert f"symlink at {clone.parent / 'link'}" in outcome["detail"]
    # The place is judged before the start file's path is made relative to the clone, which a
    # linked path is not: the update names the place and its fix, never a path error.
    assert hook_entry.WRITTEN_FIX in outcome["detail"] and service.restarts == 0


def test_an_update_stops_before_the_merge_when_the_new_version_has_no_start_file_there(tmp_path):
    origin, clone = _with_start_file(tmp_path)
    _hook_starts(clone, clone / START)
    before = git(clone, "rev-parse", "HEAD")
    git(origin, "mv", START, "src/claude_voice/moved.py")
    git(origin, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "Move the start file")
    service = Service()
    outcome, steps = run(clone, tmp_path, service)
    _stopped_untouched(clone, before, outcome, steps, "presence")
    assert START in outcome["detail"] and (clone / START).exists()


def test_an_update_stops_before_the_merge_when_the_start_file_lies_outside_this_checkout(tmp_path):
    """The update can only vouch for a start file inside the clone it changes; one elsewhere,
    in a real place, is not checked, so the update stops rather than go ahead unchecked."""
    origin, clone = _with_start_file(tmp_path)
    elsewhere = pathlib.Path(os.path.realpath(tmp_path)) / "elsewhere" / START
    elsewhere.parent.mkdir(parents=True)
    elsewhere.write_text("x", encoding="utf-8", newline="")
    _hook_starts(clone, elsewhere)
    before = git(clone, "rev-parse", "HEAD")
    commit(origin, "b")
    service = Service()
    outcome, steps = run(clone, tmp_path, service)
    _stopped_untouched(clone, before, outcome, steps, "outside")
    assert "outside this checkout" in outcome["detail"] and str(elsewhere) in outcome["detail"]
    assert hook_entry.WRITTEN_FIX in outcome["detail"] and service.restarts == 0


def test_an_update_stops_before_the_merge_when_the_settings_cannot_be_read(tmp_path):
    """Settings that cannot be read leave the session hook's start file unknown; going ahead
    would be a guess, so the update stops and names the file."""
    origin, clone = _with_start_file(tmp_path)
    (clone / ".claude").mkdir()
    settings = clone / ".claude" / "settings.local.json"
    settings.write_text("{ not json", encoding="utf-8", newline="")
    before = git(clone, "rev-parse", "HEAD")
    commit(origin, "b")
    service = Service()
    outcome, steps = run(clone, tmp_path, service)
    _stopped_untouched(clone, before, outcome, steps, "settings")
    assert str(settings) in outcome["detail"] and service.restarts == 0


def test_an_update_whose_settings_name_no_session_hook_goes_ahead(tmp_path):
    origin, clone = _with_start_file(tmp_path)
    _hook_written(clone, "echo another tool's own hook")
    new = commit(origin, "b")
    outcome, _ = run(clone, tmp_path, Service())
    assert outcome["result"] == "updated" and git(clone, "rev-parse", "HEAD") == new


def test_an_update_stops_before_the_merge_when_it_finds_no_start_file_its_session_hook_names(tmp_path, monkeypatch):
    """The bridge's own session hook is there, yet no start file can be read from it; going
    ahead would leave that hook unchecked, so the update stops and gives the fix."""
    origin, clone = _with_start_file(tmp_path)
    _hook_starts(clone, clone / START)
    monkeypatch.setattr(hook_entry, "start_path", lambda command, kind: None)
    before = git(clone, "rev-parse", "HEAD")
    commit(origin, "b")
    service = Service()
    outcome, steps = run(clone, tmp_path, service)
    _stopped_untouched(clone, before, outcome, steps, "unknown")
    assert "claude-voice permissions" in outcome["detail"] and service.restarts == 0


@pytest.mark.parametrize(
    ("check", "written", "fix"),
    [
        ("old-form", "python3 -I {clone}/src/claude_voice/session_hook.py --repos a/b", "write it again"),
        ("misplaced", "python3 -I {clone}/src/claude_voice/hook_entry.py guard", "remove that hook"),
        ("unknown", "python3 {clone}/src/claude_voice/hook_entry.py session --repos a/b", "write it again"),
    ],
)
def test_an_update_stops_before_the_merge_when_the_session_slot_holds_no_hook_it_can_judge(
    tmp_path, check, written, fix
):
    """Only the exact command the bridge writes names a start file the update can check; the
    old form, a guard in the session's place, or a command of another shape would be a guess."""
    origin, clone = _with_start_file(tmp_path)
    _hook_written(clone, written.format(clone=clone))
    before = git(clone, "rev-parse", "HEAD")
    commit(origin, "b")
    service = Service()
    outcome, steps = run(clone, tmp_path, service)
    _stopped_untouched(clone, before, outcome, steps, check)
    assert fix in outcome["detail"] and "claude-voice permissions" in outcome["detail"]


@pytest.mark.parametrize(
    "written",
    [
        "python3 -m claude_voice.hook_entry session --repos a/b",
        "claude-voice hook session",
        "python3 {link}/tools/run.py session",
        "python3 ./tools/run.py session",
        "python3 ~/clone/tools/run.py session",
        "python3 $HOME/clone/tools/run.py session",
    ],
    ids=["module", "console-script", "link", "relative", "tilde", "home-variable"],
)
def test_an_update_stops_before_the_merge_when_the_session_slot_reaches_the_bridge_another_way(
    tmp_path, monkeypatch, written
):
    """A command is the bridge's own when it names the bridge, or a path in it reaches this
    checkout by any spelling; only a command with neither is another tool's hook."""
    origin, clone = _with_start_file(tmp_path)
    (tmp_path / "link").symlink_to(clone)
    point_home(monkeypatch, tmp_path)
    _hook_written(clone, written.format(link=tmp_path / "link"))
    before = git(clone, "rev-parse", "HEAD")
    commit(origin, "b")
    outcome, steps = run(clone, tmp_path, Service())
    _stopped_untouched(clone, before, outcome, steps, "unknown")


@pytest.mark.parametrize(
    "written",
    ["tool --path=/opt/lib:~/clone/src session", "tool /opt/lib:${HOME}/clone/src session"],
    ids=["equals-then-list", "list-with-braced-home"],
)
def test_a_path_in_a_list_or_after_an_equals_sign_is_read_on_its_own(tmp_path, monkeypatch, written):
    """A search path or an option's value can carry a path into this checkout after a ":" or
    an "="; each piece is a path of its own, and ${HOME} reads the same as $HOME."""
    origin, clone = _with_start_file(tmp_path)
    point_home(monkeypatch, tmp_path)
    _hook_written(clone, written)
    before = git(clone, "rev-parse", "HEAD")
    commit(origin, "b")
    outcome, steps = run(clone, tmp_path, Service())
    _stopped_untouched(clone, before, outcome, steps, "unknown")


@pytest.mark.parametrize(
    "written",
    [
        "python3 $TOOLS/run.py session",
        "python3 $CLAUDE_PROJECT_DIR/tools/run.py session",
        "python3 ${CLAUDE_PROJECT_DIR}/tools/run.py session",
        "python3 `pwd`/tools/run.py session",
        "python3 /opt/${TOOLS}/run.py session",
    ],
    ids=["other-variable", "project-dir", "braced-project-dir", "backtick", "variable-inside-a-full-path"],
)
def test_a_path_behind_any_variable_but_home_is_the_bridge_s_own(tmp_path, monkeypatch, written):
    """The update cannot know what a variable holds when the hook runs; Claude Code points
    CLAUDE_PROJECT_DIR at this checkout. Going ahead on a guess is wrong, so it stops."""
    origin, clone = _with_start_file(tmp_path)
    monkeypatch.setenv("TOOLS", str(tmp_path / "elsewhere"))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    _hook_written(clone, written)
    before = git(clone, "rev-parse", "HEAD")
    commit(origin, "b")
    outcome, steps = run(clone, tmp_path, Service())
    _stopped_untouched(clone, before, outcome, steps, "unknown")


def _turn_into(path, kind):
    """Put a link or a folder where a committed file was, as a new version might."""
    path.unlink()
    if kind == "link":
        path.symlink_to("elsewhere.py")
    else:
        path.mkdir()
        (path / "inside.py").write_text("x", encoding="utf-8", newline="")


@pytest.mark.skipif(sys.platform == "win32", reason="a committed link needs extra rights on Windows")
@pytest.mark.parametrize("kind", ["link", "folder"])
@pytest.mark.parametrize("name", [START, *LOADED])
def test_an_update_stops_before_the_merge_when_a_hook_file_in_the_new_version_is_not_a_plain_file(tmp_path, name, kind):
    """Presence alone would pass a link or a folder; after the merge every shell command would
    be refused, since a hook could not load it. Each file either hook loads is checked."""
    origin, clone = _with_start_file(tmp_path)
    _hook_starts(clone, clone / START)
    before = git(clone, "rev-parse", "HEAD")
    _turn_into(origin / name, kind)
    git(origin, "add", "-A")
    git(origin, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", f"Make {name} a {kind}")
    service = Service()
    outcome, steps = run(clone, tmp_path, service)
    _stopped_untouched(clone, before, outcome, steps, "mode")
    assert name in outcome["detail"] and service.restarts == 0


@pytest.mark.skipif(sys.platform == "win32", reason="a committed link needs extra rights on Windows")
def test_an_update_checks_a_file_a_hook_starts_to_load_in_the_new_version(tmp_path):
    """A file the new version's guard starts to import is found from the code itself, and checked."""
    origin, clone = _with_start_file(tmp_path)
    _hook_starts(clone, clone / START)
    before = git(clone, "rev-parse", "HEAD")
    guard = origin / "src/claude_voice/guard.py"
    guard.write_text(
        guard.read_text(encoding="utf-8") + "\nfrom claude_voice import added\n", encoding="utf-8", newline=""
    )
    (origin / "src/claude_voice/added.py").symlink_to("elsewhere.py")
    git(origin, "add", "-A")
    git(origin, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "Load a new file")
    outcome, steps = run(clone, tmp_path, Service())
    _stopped_untouched(clone, before, outcome, steps, "mode")
    assert "src/claude_voice/added.py" in outcome["detail"]


def test_an_update_whose_start_file_stays_in_a_real_place_goes_ahead(tmp_path):
    origin, clone = _with_start_file(tmp_path)
    _hook_starts(clone, clone / START)
    new = commit(origin, "b")
    outcome, steps = run(clone, tmp_path, Service())
    assert outcome["result"] == "updated" and git(clone, "rev-parse", "HEAD") == new
    assert "start file" in steps


def test_a_clone_checked_out_with_crlf_endings_is_not_taken_for_local_changes(tmp_path):
    """Git for Windows turns on CRLF endings in its system settings, which the update's own git
    leaves out. The test project keeps its files' bytes as they are, so its clone reads as clean
    under that setting. This proves the test project, not a real clone of the bridge."""
    origin, clone = _with_start_file(tmp_path, checkout=("-c", "core.autocrlf=true"))
    _hook_starts(clone, clone / START)
    new = commit(origin, "b")
    outcome, steps = run(clone, tmp_path, Service())
    assert outcome["result"] == "updated" and git(clone, "rev-parse", "HEAD") == new
    assert "start file" in steps


def test_an_update_merges_exactly_the_commit_it_checked(tmp_path):
    """A newer commit that reaches the clone after the check is not merged: it was never checked."""
    origin, clone = _with_start_file(tmp_path)
    checked_one = commit(origin, "b")
    git(clone, "fetch", "-q")
    checked = []

    def place(repo, target):
        checked.append(target)
        commit(origin, "c")
        git(clone, "fetch", "-q")  # the project's branch moves on while the update runs
        return None

    stopped = updater._merge(clone, updater.Log(tmp_path / "update.json"), place)
    assert stopped is None and checked == [checked_one]
    assert git(clone, "rev-parse", "HEAD") == checked_one


def test_an_update_whose_branch_has_no_project_branch_to_follow_stops_and_says_so(tmp_path):
    """With no upstream there is nothing to check, so the start file's checks are never asked."""
    _, clone = _with_start_file(tmp_path)
    git(clone, "branch", "--unset-upstream")
    before = git(clone, "rev-parse", "HEAD")
    asked = []
    log = updater.Log(tmp_path / "update.json")
    stopped = updater._merge(clone, log, lambda repo, target: asked.append(target))
    assert stopped is not None and stopped["result"] == "stopped"
    assert "follows no branch of the project's" in stopped["detail"]
    assert asked == [] and git(clone, "rev-parse", "HEAD") == before


def test_local_changes_stop_the_update_before_anything_is_touched(install, tmp_path):
    origin, clone = install
    commit(origin, "b")
    (clone / "a").write_text("my own change", encoding="utf-8", newline="")
    before = git(clone, "rev-parse", "HEAD")
    service = Service()
    outcome, steps = run(clone, tmp_path, service)
    assert outcome["result"] == "stopped" and "local changes" in outcome["detail"]
    assert git(clone, "rev-parse", "HEAD") == before and (clone / "a").read_text(encoding="utf-8") == "my own change"
    assert service.restarts == 0


def test_an_update_whose_tests_fail_is_rolled_back_without_a_restart(install, tmp_path):
    origin, clone = install
    before = git(clone, "rev-parse", "HEAD")
    commit(origin, "b")
    service = Service()
    outcome, steps = run(clone, tmp_path, service, tests_pass=False)
    assert outcome["result"] == "rolled_back" and git(clone, "rev-parse", "HEAD") == before
    assert service.restarts == 0 and "rollback" in steps


def test_an_update_that_does_not_come_back_healthy_is_rolled_back_and_restarted(install, tmp_path):
    origin, clone = install
    before = git(clone, "rev-parse", "HEAD")
    commit(origin, "b")
    service = Service(healthy=False)
    outcome, steps = run(clone, tmp_path, service)
    assert outcome["result"] == "rolled_back" and git(clone, "rev-parse", "HEAD") == before
    assert service.restarts == 2  # once for the update, once for the version that worked


def test_an_update_notes_why_before_it_restarts_the_bridge(install, tmp_path):
    origin, clone = install
    before = git(clone, "rev-parse", "HEAD")
    new = commit(origin, "b")
    service = Service()
    run(clone, tmp_path, service)
    assert service.said == [("update", before, new), "restart"]


def test_a_rollback_notes_why_before_it_restarts_the_bridge(install, tmp_path):
    origin, clone = install
    before = git(clone, "rev-parse", "HEAD")
    new = commit(origin, "b")
    service = Service(healthy=False)
    run(clone, tmp_path, service)
    assert service.said == [("update", before, new), "restart", ("rollback", new, before), "restart"]


def test_an_update_whose_tests_fail_notes_nothing(install, tmp_path):
    origin, clone = install
    commit(origin, "b")
    service = Service()
    run(clone, tmp_path, service, tests_pass=False)
    assert service.said == []


def test_only_one_update_runs_at_a_time(install, tmp_path):
    _, clone = install
    log = tmp_path / "update.json"
    log.write_text(
        json.dumps({"running": True, "pid": __import__("os").getpid(), "steps": []}), encoding="utf-8", newline=""
    )
    assert updater.running(log) is True
    log.write_text(
        json.dumps({"running": True, "pid": 999999999, "steps": []}), encoding="utf-8", newline=""
    )  # a run that died
    assert updater.running(log) is False


# -- through the bridge -----------------------------------------------------------------


import httpx  # noqa: E402
from fakes import FakeClaude  # noqa: E402
from mcp.client import Client  # noqa: E402

from claude_voice import api  # noqa: E402
from claude_voice.oauth import OAuthProvider  # noqa: E402
from claude_voice.server import build_app, build_server  # noqa: E402
from claude_voice.sessions import SessionManager  # noqa: E402
from claude_voice.store import Store  # noqa: E402

SECRET = "s3cret-token-for-the-update-tests-x"
BEARER = {"Authorization": f"Bearer {SECRET}"}


class Launcher:
    def __init__(self):
        self.started = []

    def __call__(self, repo, log):
        self.started.append((repo, log))


def bridge_with_update(tmp_path, launcher):
    (tmp_path / "home").mkdir(exist_ok=True)
    store = Store(tmp_path / "b.db")
    oauth = OAuthProvider(store, SECRET, "http://127.0.0.1:8811", static_token=SECRET)
    m = SessionManager(store, project_root=tmp_path / "home", client_factory=FakeClaude())
    server = build_server(
        m,
        oauth=oauth,
        conversations=lambda **k: [],
        live_dir=tmp_path / "live",
        update_log=tmp_path / "update.json",
        launch_update=launcher,
        bridge_folder=tmp_path,
    )
    return server, build_app(server)


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8811")


async def test_the_app_and_the_voice_start_an_update_that_runs_outside_the_bridge(tmp_path):
    launcher = Launcher()
    server, app = bridge_with_update(tmp_path, launcher)
    async with client(app) as c:
        started = await c.post("/api/v1/update", headers=BEARER)
        state = (await c.get("/api/v1/update", headers=BEARER)).json()
    assert started.status_code == 202 and launcher.started == [(tmp_path, tmp_path / "update.json")]
    assert "drops" in started.json()["note"]
    assert state["running"] is False and state["steps"] == []  # the launcher here writes nothing
    async with Client(server) as mcp:
        out = (await mcp.call_tool("update_bridge", {})).structured_content
    assert out["started"] is True and len(launcher.started) == 2


async def test_a_second_update_is_refused_while_one_runs(tmp_path):
    import os

    launcher = Launcher()
    (tmp_path / "update.json").write_text(
        json.dumps({"running": True, "pid": os.getpid(), "steps": []}), encoding="utf-8", newline=""
    )
    _, app = bridge_with_update(tmp_path, launcher)
    async with client(app) as c:
        again = await c.post("/api/v1/update", headers=BEARER)
    assert again.status_code == 409 and launcher.started == []


async def test_each_step_of_an_update_reaches_open_streams(tmp_path):
    launcher = Launcher()
    server, app = bridge_with_update(tmp_path, launcher)
    log = tmp_path / "update.json"
    with api.HUB.subscribe() as events:
        async with client(app) as c:
            log.write_text(
                json.dumps(
                    {"running": True, "pid": 1, "steps": [{"step": "check", "ok": True, "detail": "", "at": "t"}]}
                ),
                encoding="utf-8",
                newline="",
            )
            await c.get("/api/v1/update", headers=BEARER)
            log.write_text(
                json.dumps(
                    {
                        "running": False,
                        "pid": 1,
                        "result": "up_to_date",
                        "steps": [
                            {"step": "check", "ok": True, "detail": "", "at": "t"},
                            {"step": "done", "ok": True, "detail": "", "at": "t"},
                        ],
                    }
                ),
                encoding="utf-8",
                newline="",
            )
            await c.get("/api/v1/update", headers=BEARER)
        seen = []
        while not events.empty():
            seen.append(events.get_nowait())
    steps = [d["step"] for name, d in seen if name == "update"]
    assert steps == ["check", "done"]


async def test_the_bridge_says_which_version_runs_and_where_its_folder_stands(tmp_path):
    _, app = bridge_with_update(tmp_path, Launcher())
    async with client(app) as c:
        out = (await c.get("/api/v1/bridge", headers=BEARER)).json()
    assert set(out) == {"version", "git", "started_at"}


async def test_the_update_runs_in_the_clone_the_settings_name(tmp_path):
    from claude_voice import config

    launcher = Launcher()
    clone = tmp_path / "my-cv"
    clone.mkdir()
    settings = tmp_path / "config.toml"
    settings.write_text(f"[paths]\nclaude_voice = '{clone}'\n", encoding="utf-8", newline="")
    (tmp_path / "home").mkdir(exist_ok=True)
    store = Store(tmp_path / "b.db")
    m = SessionManager(store, project_root=tmp_path / "home", client_factory=FakeClaude())
    server = build_server(
        m,
        conversations=lambda **k: [],
        live_dir=tmp_path / "live",
        update_log=tmp_path / "update.json",
        launch_update=launcher,
        repo_config=config.load(settings, own_clone=None, env={}),
    )
    async with Client(server) as mcp:
        await mcp.call_tool("update_bridge", {})
    assert launcher.started[0][0] == clone


def test_the_updater_reaches_github_over_https_not_the_owners_ssh_key(monkeypatch, tmp_path):
    """The service cannot reach the owner's ssh-agent, so GitHub's ssh addresses are read over HTTPS."""
    seen = []

    def run(command, **kwargs):
        seen.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(updater.subprocess, "run", run)
    updater._git(tmp_path, "fetch", "--quiet")
    fetch = next(words for words in seen if "fetch" in words)  # the first call reads the repo's own settings
    at = fetch.index("url.https://github.com/.insteadOf=git@github.com:")
    assert fetch[at - 1] == "-c" and at < fetch.index("-C") < fetch.index("fetch")


def test_a_refused_fetch_says_why_and_what_to_do():
    said = updater.fetch_failure("git@github.com: Permission denied (publickey).\nfatal: Could not read")
    assert "GitHub refused" in said and "private" in said
    assert (
        updater.fetch_failure("fatal: unable to access: Could not resolve host")
        == "Could not fetch the latest version."
    )


#: What a failing run prints on stdout: the failing tests by name, then pytest's last line.
FAILING_RUN = """\
..F.E                                                                    [100%]
=================================== FAILURES ===================================
____________________________ test_a_thing_holds ________________________________
E   assert 1 == 2
=========================== short test summary info ============================
FAILED tests/test_things.py::test_a_thing_holds - assert 1 == 2
ERROR tests/test_other.py::test_another_thing - RuntimeError: no room
1 failed, 2 passed, 1 error in 3.21s
"""
#: What it prints on stderr: a warning, which used to be the only thing an update kept.
WARNING = "PytestDeprecationWarning: The configuration option asyncio_default_fixture_loop_scope is unset.\n"


@pytest.fixture
def suite(monkeypatch):
    """Stands in for `uv run pytest` printing a failing run, and records how it was started."""
    seen = []

    def run(command, cwd, **kwargs):
        seen.append(command)
        return updater.cpu_watch.Finished(1, FAILING_RUN + WARNING, "")

    monkeypatch.setattr(updater.procs, "find", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(updater.cpu_watch, "run", run)
    return seen


def test_a_failing_update_names_the_tests_that_failed(suite, tmp_path):
    """The saved detail names each failing test, though a warning was the last thing printed."""
    ok, detail = updater.run_tests(tmp_path, tmp_path / "update-test.log")
    assert not ok
    assert detail.splitlines() == [
        "FAILED tests/test_things.py::test_a_thing_holds - assert 1 == 2",
        "ERROR tests/test_other.py::test_another_thing - RuntimeError: no room",
        "1 failed, 2 passed, 1 error in 3.21s",
    ]
    assert "-rfE" in suite[0]


def test_an_update_keeps_everything_its_tests_printed(suite, tmp_path):
    """The whole run is kept in a file, replaced by the next run."""
    kept = tmp_path / "update-test.log"
    kept.write_text("an older run", encoding="utf-8", newline="")
    updater.run_tests(tmp_path, kept)
    assert kept.read_text(encoding="utf-8") == "cap 540 s, no record\n" + FAILING_RUN + WARNING
    assert [p.name for p in tmp_path.iterdir()] == ["update-test.log"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_the_kept_test_run_is_readable_by_its_owner_alone(suite, tmp_path):
    kept = tmp_path / "update-test.log"
    kept.write_text("an older run", encoding="utf-8", newline="")
    kept.chmod(0o644)
    updater.run_tests(tmp_path, kept)
    assert kept.stat().st_mode & 0o777 == 0o600


def test_at_most_eight_failing_tests_are_named():
    output = "".join(f"FAILED tests/t.py::test_{n} - boom\n" for n in range(12)) + "12 failed in 1.00s\n"
    detail = updater.failure_summary(output).splitlines()
    assert detail[:8] == [f"FAILED tests/t.py::test_{n} - boom" for n in range(8)]
    assert detail[8:] == ["and 4 more", "12 failed in 1.00s"]


def test_the_failing_tests_names_fit_in_the_update_s_log(install, tmp_path):
    """The test step's detail is kept whole, where another step's is cut to its last 400 characters."""
    origin, clone = install
    commit(origin, "b")
    names = [f"FAILED tests/test_a_long_module_name_{n}.py::test_a_rather_long_test_name_{n}" for n in range(8)]
    said = "\n".join([*names, "8 failed in 9.99s"])
    updater.run(
        clone,
        tmp_path / "update.json",
        install=lambda folder: (True, "installed"),
        tests=lambda folder: (False, said),
        restart=lambda: None,
        healthy=lambda: True,
    )
    steps = json.loads((tmp_path / "update.json").read_text(encoding="utf-8"))["steps"]
    assert next(s for s in steps if s["step"] == "test")["detail"] == said


def test_a_stopped_test_run_keeps_what_it_printed_and_says_why_it_was_stopped(monkeypatch, tmp_path):
    """A run stopped by the CPU watch keeps its output so far, and the reason, and fails."""
    why = "Stopped: the tests used 541 CPU-seconds, over the cap of 540."
    seen = []

    def run(command, cwd, **kwargs):
        seen.append(kwargs)
        return updater.cpu_watch.Finished(None, "..F\nFAILED tests/t.py::test_x\n", why)

    monkeypatch.setattr(updater.procs, "find", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(updater.cpu_watch, "run", run)
    kept = tmp_path / "update-test.log"
    ok, detail = updater.run_tests(tmp_path, kept)
    assert not ok
    assert kept.read_text(encoding="utf-8") == f"cap 540 s, no record\n..F\nFAILED tests/t.py::test_x\n{why}\n"
    assert detail.splitlines() == ["FAILED tests/t.py::test_x", why]
    assert seen == [{"cap": updater.TESTS_CPU_CAP}]


def recorded(tmp_path, body):
    """A record of earlier test runs holding `body` as written, and the reader over it."""
    path = tmp_path / "update-test-runs.json"
    path.write_text(body, encoding="utf-8", newline="")
    return updater.TestRuns(path)


def test_with_no_record_the_test_run_cap_is_540(tmp_path):
    assert updater.TestRuns(tmp_path / "none.json").cap() == (540.0, "cap 540 s, no record")


def test_the_test_run_cap_is_three_times_the_largest_of_the_newest_five_good_runs_and_never_below_540(tmp_path):
    assert recorded(tmp_path, "[100, 100, 100]").cap()[0] == 540.0
    assert recorded(tmp_path, "[250]").cap() == (750.0, "cap 750 s = 3 × 250 s, from 1 run")
    assert recorded(tmp_path, "[400, 100, 120, 110, 130, 204]").cap() == (612.0, "cap 612 s = 3 × 204 s, from 5 runs")


@pytest.mark.parametrize(
    "body",
    ["", "garbage", '{"runs": [250]}', '[NaN, Infinity, -Infinity, -5, 0, true, null, "250", [250]]'],
)
def test_a_recorded_run_that_is_not_a_finite_number_above_0_is_dropped(tmp_path, body):
    assert recorded(tmp_path, body).cap() == (540.0, "cap 540 s, no record")


def test_a_good_run_beside_dropped_ones_still_counts(tmp_path):
    assert recorded(tmp_path, "[NaN, 250, -1]").cap()[0] == 750.0


@pytest.fixture
def timed(monkeypatch):
    """Each test run takes 200 CPU-seconds and ends as the test says; returns the setter."""
    ends = {"code": 0, "note": ""}
    clock = iter(range(0, 10_000, 200))
    monkeypatch.setattr(updater.procs, "find", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(updater, "_children_cpu", lambda: float(next(clock)))
    monkeypatch.setattr(
        updater.cpu_watch,
        "run",
        lambda command, cwd, **kw: updater.cpu_watch.Finished(ends["code"], "1 passed\n", ends["note"]),
    )
    return ends


@pytest.mark.parametrize(("code", "note"), [(0, ""), (1, ""), (None, "Stopped: the tests had hung.")])
def test_only_a_test_run_that_passed_and_was_not_stopped_is_recorded(timed, tmp_path, code, note):
    timed.update(code=code, note=note)
    runs = updater.TestRuns(tmp_path / "update-test-runs.json")
    updater.run_tests(tmp_path, tmp_path / "update-test.log", runs)
    runs.keep()
    assert runs.seconds() == ([200.0] if code == 0 else [])


def test_a_sixth_recorded_run_pushes_out_the_oldest(timed, tmp_path):
    runs = recorded(tmp_path, "[1, 2, 3, 4, 5]")
    updater.run_tests(tmp_path, tmp_path / "update-test.log", runs)
    runs.keep()
    assert runs.seconds() == [2.0, 3.0, 4.0, 5.0, 200.0]


def test_the_kept_test_run_names_its_cap_and_where_it_came_from(timed, tmp_path):
    kept = tmp_path / "update-test.log"
    updater.run_tests(tmp_path, kept, recorded(tmp_path, "[250]"))
    assert kept.read_text(encoding="utf-8").splitlines()[0] == "cap 750 s = 3 × 250 s, from 1 run"


@pytest.mark.parametrize("healthy", [True, False])
def test_only_the_test_run_of_an_update_that_ends_updated_is_recorded(install, tmp_path, healthy):
    origin, clone = install
    commit(origin, "b")
    kept = []
    outcome = updater.run(
        clone,
        tmp_path / "update.json",
        install=lambda folder: (True, "installed"),
        tests=lambda folder: (True, "1 passed"),
        restart=lambda: None,
        healthy=lambda: healthy,
        kept=lambda: kept.append(True),
    )
    assert outcome["result"] == ("updated" if healthy else "rolled_back")
    assert kept == ([True] if healthy else [])


def test_the_record_of_test_runs_is_the_bridge_s_own():
    assert updater.TEST_RUNS == updater.STATE_DIR / "update-test-runs.json"


def test_an_install_has_no_cpu_cap_and_says_why_it_was_stopped(monkeypatch, tmp_path):
    why = "Stopped: uv sync used under 1 CPU-second in 10 min, so the run had hung."
    seen = []

    def run(command, cwd, **kwargs):
        seen.append(kwargs)
        return updater.cpu_watch.Finished(None, "Resolved 53 packages\n", why)

    monkeypatch.setattr(updater.procs, "find", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(updater.cpu_watch, "run", run)
    assert updater._uv(tmp_path, "sync") == (False, why)
    assert seen == [{"cap": None, "what": "uv sync"}]


def test_an_update_brings_the_shipped_rules_to_the_repositories_once_the_bridge_answers(install, tmp_path):
    """Rolling restart v2, §8a: new rules that only take rights away reach the repositories."""
    origin, clone = install
    new = commit(origin, "b")
    asked: list[str] = []

    def rules(sha):
        asked.append(sha)
        return "garage: written"

    log = tmp_path / "update.json"
    service = Service()
    updater.run(
        clone,
        log,
        install=lambda f: (True, ""),
        tests=lambda f: (True, ""),
        restart=service.restart,
        healthy=service.health,
        rules=rules,
    )
    steps = json.loads(log.read_text(encoding="utf-8"))["steps"]
    assert asked == [new]
    assert [s["step"] for s in steps][-3:] == ["verify", "rules", "done"]
    assert next(s for s in steps if s["step"] == "rules")["detail"] == "garage: written"


def test_an_update_that_is_rolled_back_leaves_the_rules_alone(install, tmp_path):
    origin, clone = install
    commit(origin, "b")
    asked: list[str] = []
    updater.run(
        clone,
        tmp_path / "update.json",
        install=lambda f: (True, ""),
        tests=lambda f: (False, "1 failed"),
        restart=lambda: None,
        healthy=lambda: True,
        rules=lambda sha: asked.append(sha) or "",
    )
    assert asked == []


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX")
def test_a_shipped_rules_step_that_runs_too_long_is_stopped_with_everything_it_started(tmp_path, monkeypatch):
    """The step's own uv may start children; on a time-out the whole group goes."""
    marker = tmp_path / "child.pid"
    fake = tmp_path / "uv"
    fake.write_text(f"#!/bin/sh\nsleep 60 &\necho $! > {marker}\nwait\n", encoding="utf-8", newline="")
    fake.chmod(0o755)
    monkeypatch.setattr(updater.procs, "find", lambda name: str(fake))
    monkeypatch.setattr(updater, "SHIPPED_SECONDS", 1.0)
    began = time.monotonic()
    said = updater.shipped_rules(tmp_path)
    assert "stopped" in said and time.monotonic() - began < 10
    child = int(marker.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and os.path.exists(f"/proc/{child}") and "Z" not in _state(child):
        time.sleep(0.1)
    assert not os.path.exists(f"/proc/{child}") or "Z" in _state(child)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc and names a process with prctl")
def test_a_process_whose_name_holds_a_space_and_a_bracket_still_shows_its_state(tmp_path):
    """The name sits in brackets in the status line, and may hold either; the state follows it."""
    ready = tmp_path / "ready"
    name = "a) b c"
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import ctypes, sys, time\n"
            f"ctypes.CDLL(None).prctl(15, {name.encode()!r}, 0, 0, 0)\n"
            "open(sys.argv[1], 'w', encoding='utf-8').close()\n"
            "time.sleep(30)\n",
            str(ready),
        ]
    )
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not ready.exists():
            time.sleep(0.05)
        with open(f"/proc/{child.pid}/comm", encoding="utf-8") as comm:
            assert comm.read().strip() == name
        assert _state(child.pid) in {"S", "R"}
    finally:
        child.kill()
        child.wait()


def _state(pid):
    try:
        # A process's name sits in this line as raw bytes, in whatever encoding it was given.
        # It is bracketed and may hold spaces or a ")" of its own, so the state is read after the last ")".
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as stat:
            return stat.read().rpartition(")")[2].split()[0]
    except OSError:
        return "Z"
