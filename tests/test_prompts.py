"""Questions and approvals from any session, answered from the phone while the companion app is open."""

import asyncio
import http.server
import io
import json
import logging
import shlex
import sys
import threading
from pathlib import Path

import httpx
import pytest
from fakes import FakeClaude

from claude_voice import api, phone_hook, presence, prompts
from claude_voice.oauth import OAuthProvider
from claude_voice.server import build_app, build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

SECRET = "s3cret-token-for-the-prompt-tests-x"
BEARER = {"Authorization": f"Bearer {SECRET}"}
HOST = "http://127.0.0.1:8811"

QUESTION = {
    "session_id": "s1",
    "kind": "question",
    "question": {
        "questions": [
            {
                "question": "Which colour?",
                "header": "Colour",
                "multiSelect": False,
                "options": [{"label": "red", "description": "warm"}, {"label": "blue", "description": "cool"}],
            }
        ]
    },
}
APPROVAL = {
    "session_id": "s1",
    "kind": "approval",
    "tool": "Bash",
    "input": {"command": "rm -rf build", "description": "clean"},
}


@pytest.fixture
def app(tmp_path):
    return bridge(tmp_path)[0]


AT_THE_DESK = presence.Desktop(locked=False, idle_seconds=0.0)


def bridge(tmp_path, desk=AT_THE_DESK):
    (tmp_path / "home").mkdir(exist_ok=True)
    store = Store(tmp_path / "b.db")
    oauth = OAuthProvider(store, SECRET, HOST, static_token=SECRET)
    m = SessionManager(store, project_root=tmp_path / "home", client_factory=FakeClaude())
    seen = presence.Presence(desktop=desk if callable(desk) else lambda: desk)
    seen.cache = 0  # every check reads the desktop afresh
    server = build_server(m, oauth=oauth, conversations=lambda **k: [], live_dir=tmp_path / "live", presence=seen)
    return build_app(server), seen


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=HOST)


async def test_a_prompt_waits_for_the_phone_only_while_the_app_is_open(app):
    async with client(app) as c:
        closed = (await c.post("/api/v1/prompts", json=QUESTION, headers=BEARER)).json()
        with api.HUB.subscribe():
            open_ = (await c.post("/api/v1/prompts", json=QUESTION, headers=BEARER)).json()
    assert closed["wait"] is False and open_["wait"] is True


async def test_an_approval_goes_straight_to_the_owner_with_the_approver_retired(app):
    """Nothing waits for an approver: at the laptop, with the app closed, the box shows at once."""
    async with client(app) as c:
        opened = (await c.post("/api/v1/prompts", json={**APPROVAL, "session_id": "a-role"}, headers=BEARER)).json()
        listed = (await c.get("/api/v1/prompts", headers=BEARER)).json()["prompts"]
    assert opened["wait"] is False
    assert [p["id"] for p in listed] == [opened["id"]]


async def test_a_question_waits_for_the_phone_only_while_the_owner_is_away_from_the_laptop(tmp_path):
    locked, _ = bridge(tmp_path, presence.Desktop(locked=True, idle_seconds=0.0))
    async with client(locked) as c:
        opened = (await c.post("/api/v1/prompts", json=QUESTION, headers=BEARER)).json()
    assert opened["wait"] is True


async def test_a_prompt_waits_for_the_phone_after_the_voice_called(tmp_path):
    app, seen = bridge(tmp_path, presence.Desktop(locked=None, idle_seconds=None))
    seen.heard_voice()
    async with client(app) as c:
        opened = (await c.post("/api/v1/prompts", json=QUESTION, headers=BEARER)).json()
    assert opened["wait"] is True


async def test_reading_the_desktop_never_holds_up_the_bridge(tmp_path):
    threads = []

    def desk():
        threads.append(threading.get_ident())
        return AT_THE_DESK

    app, _ = bridge(tmp_path, desk)
    async with client(app) as c:
        await c.post("/api/v1/prompts", json=QUESTION, headers=BEARER)
    assert threads and threading.get_ident() not in threads


class Lock:
    """A screen that is locked until the test unlocks it."""

    def __init__(self):
        self.locked = True

    def __call__(self):
        return presence.Desktop(locked=self.locked, idle_seconds=0.0)


async def test_a_waiting_prompt_goes_back_to_the_screen_once_the_owner_is_back(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "RECHECK", 0.05)
    screen = Lock()
    app, _ = bridge(tmp_path, screen)
    async with client(app) as c:
        opened = (await c.post("/api/v1/prompts", json=QUESTION, headers=BEARER)).json()
        assert opened["wait"] is True
        screen.locked = False
        waited = await asyncio.wait_for(c.get(f"/api/v1/prompts/{opened['id']}/wait?seconds=30", headers=BEARER), 5)
    assert waited.status_code == 409


async def test_an_answer_from_the_phone_reaches_the_waiting_session_and_is_logged(app, caplog):
    async with client(app) as c:
        with api.HUB.subscribe() as events:
            made = (await c.post("/api/v1/prompts", json=QUESTION, headers=BEARER)).json()
            listed = (await c.get("/api/v1/prompts", headers=BEARER)).json()["prompts"]
            waiting = asyncio.create_task(c.get(f"/api/v1/prompts/{made['id']}/wait?seconds=5", headers=BEARER))
            await asyncio.sleep(0.2)
            with caplog.at_level(logging.INFO, logger="claude_voice"):
                answered = await c.post(f"/api/v1/prompts/{made['id']}", json={"answer": "blue"}, headers=BEARER)
            got = (await asyncio.wait_for(waiting, 5)).json()
            again = await c.get("/api/v1/prompts", headers=BEARER)
            seen = []
            while not events.empty():
                seen.append(events.get_nowait()[0])
    assert listed[0]["kind"] == "question" and listed[0]["question"]["options"][1]["label"] == "blue"
    assert answered.status_code == 200 and got["answer"] == "blue"
    assert again.json()["prompts"] == []
    assert "prompt" in seen and "prompt_closed" in seen
    assert any(
        "answered" in r.getMessage() and "blue" in r.getMessage() and "s1" in r.getMessage() for r in caplog.records
    )


@pytest.mark.parametrize(
    ("body", "answer"),
    [
        (QUESTION, {"answer": "green"}),  # not one of the options
        (QUESTION, {"decision": "allow"}),  # an approval's answer on a question
        (QUESTION, {"answer": ["red", "blue"]}),  # two choices where only one is allowed
        (APPROVAL, {"answer": "red"}),  # a question's answer on an approval
    ],
)
async def test_an_answer_that_does_not_fit_the_prompt_is_refused(app, body, answer):
    async with client(app) as c:
        made = (await c.post("/api/v1/prompts", json=body, headers=BEARER)).json()
        refused = await c.post(f"/api/v1/prompts/{made['id']}", json=answer, headers=BEARER)
    assert refused.status_code == 409


async def test_an_approval_shows_what_would_run(app):
    async with client(app) as c:
        await c.post("/api/v1/prompts", json=APPROVAL, headers=BEARER)
        listed = (await c.get("/api/v1/prompts", headers=BEARER)).json()["prompts"]
    assert listed[0]["tool"] == "Bash" and listed[0]["input"] == "rm -rf build"


async def test_a_prompt_answered_at_the_screen_or_timed_out_is_gone_from_the_phone(app):
    async with client(app) as c:
        made = (await c.post("/api/v1/prompts", json=APPROVAL, headers=BEARER)).json()
        await c.post(f"/api/v1/prompts/{made['id']}/close", json={"how": "timeout"}, headers=BEARER)
        late = await c.post(f"/api/v1/prompts/{made['id']}", json={"decision": "allow"}, headers=BEARER)
        listed = (await c.get("/api/v1/prompts", headers=BEARER)).json()["prompts"]
    # The box now shows on the screen: still read to the voice (#628), never answered from here.
    assert late.status_code == 410 and listed == []


# -- the hook, as Claude Code runs it ----------------------------------------------------


class Bridge:
    """Stands in for the bridge as the hook sees it."""

    def __init__(self, wait=True, answer=None):
        self.wait, self.answer = wait, answer
        self.posted, self.closed = [], []

    def open(self, body):
        self.posted.append(body)
        return {"id": "p1", "wait": self.wait}

    def wait_for(self, prompt_id, seconds):
        return self.answer

    def close(self, prompt_id, how):
        self.closed.append(how)


def question_input():
    return {
        "hook_event_name": "PreToolUse",
        "session_id": "s1",
        "tool_name": "AskUserQuestion",
        "tool_input": QUESTION["question"],
    }


def test_the_hook_steps_aside_at_once_when_the_app_is_not_open():
    bridge = Bridge(wait=False)
    assert phone_hook.handle(question_input(), bridge, timeout=5) == {}


def test_the_hook_closes_a_prompt_it_steps_aside_from():
    bridge = Bridge(wait=False)
    phone_hook.handle(question_input(), bridge, timeout=5)
    assert bridge.closed == ["screen"]


def test_a_hook_that_fails_while_waiting_still_closes_its_prompt():
    class Failing(Bridge):
        def wait_for(self, prompt_id, seconds):
            raise OSError("connection dropped")

    bridge = Failing()
    assert phone_hook.handle(question_input(), bridge, timeout=5) == {}
    assert bridge.closed == ["screen"]


def test_the_hook_hands_the_phones_choice_back_as_the_questions_answer():
    out = phone_hook.handle(question_input(), Bridge(answer={"answer": "blue"}), timeout=5)
    spec = out["hookSpecificOutput"]
    assert spec["permissionDecision"] == "allow" and spec["updatedInput"]["answers"] == {"Which colour?": "blue"}


def test_the_hook_hands_the_phones_decision_back_to_a_permission_prompt():
    hook_input = {
        "hook_event_name": "PermissionRequest",
        "session_id": "s1",
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
    }
    allow = phone_hook.handle(hook_input, Bridge(answer={"decision": "allow"}), timeout=5)
    deny = phone_hook.handle(hook_input, Bridge(answer={"decision": "deny", "reason": "not now"}), timeout=5)
    assert allow["hookSpecificOutput"]["decision"] == {"behavior": "allow"}
    assert deny["hookSpecificOutput"]["decision"]["behavior"] == "deny"


def test_with_no_answer_in_time_the_hook_gives_the_question_back_to_the_screen():
    bridge = Bridge(answer=None)
    assert phone_hook.handle(question_input(), bridge, timeout=0) == {}
    assert bridge.closed == ["timeout"]


def test_a_broken_bridge_never_stops_a_session():
    class Broken(Bridge):
        def open(self, body):
            raise OSError("bridge down")

    assert phone_hook.handle(question_input(), Broken(), timeout=5) == {}


APPROVAL_INPUT = {
    "hook_event_name": "PermissionRequest",
    "session_id": "s1",
    "tool_name": "Bash",
    "tool_input": {"command": "deploy --password made-up-secret"},
}


def test_a_box_that_cannot_reach_the_bridge_leaves_a_line_in_the_log():
    class Broken(Bridge):
        def open(self, body):
            raise OSError("bridge down")

    noted = []
    assert phone_hook.handle(APPROVAL_INPUT, Broken(), timeout=5, missed=lambda b, why: noted.append((b, why))) == {}
    assert [(body["session_id"], body["tool"], why) for body, why in noted] == [("s1", "Bash", "OSError")]
    noted.clear()
    phone_hook.handle(APPROVAL_INPUT, Bridge(wait=False), timeout=5, missed=lambda b, why: noted.append(why))
    assert noted == []  # a bridge that answered was reached


def test_the_log_of_unreached_boxes_never_holds_their_input(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    phone_hook.unreached(phone_hook._prompt(APPROVAL_INPUT, ""), "OSError")
    log = tmp_path / "claude-voice" / "hook-unreached.jsonl"
    [line] = log.read_text(encoding="utf-8").splitlines()
    assert set(json.loads(line)) == {"at", "session", "kind", "tool", "why"}
    assert "made-up-secret" not in line and "deploy" not in line
    assert log.stat().st_mode & 0o777 == 0o600 or sys.platform == "win32"


def test_the_log_of_unreached_boxes_keeps_two_files_at_most(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(phone_hook, "UNREACHED_BYTES", 300)
    log = tmp_path / "claude-voice" / "hook-unreached.jsonl"
    for _ in range(20):
        phone_hook.unreached(phone_hook._prompt(APPROVAL_INPUT, ""), "OSError")
    older = log.with_name(log.name + ".1")
    assert sorted(p.name for p in log.parent.iterdir()) == [log.name, older.name]
    assert older.stat().st_size <= 300 + 200 and log.stat().st_size <= 300 + 200  # one line past the bound at most
    assert json.loads(log.read_text(encoding="utf-8").splitlines()[-1])["why"] == "OSError"


def test_a_box_the_hook_has_no_token_for_leaves_a_line_in_the_log(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_VOICE_TOKEN", raising=False)
    monkeypatch.setattr(phone_hook, "ENV_FILE", tmp_path / "no-env")
    monkeypatch.setattr(phone_hook.sys, "argv", ["phone_hook.py"])
    monkeypatch.setattr(phone_hook.sys, "stdin", io.StringIO(json.dumps(APPROVAL_INPUT)))
    assert phone_hook.main() == 0
    [line] = (tmp_path / "claude-voice" / "hook-unreached.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(line)["why"] == "no token"


def test_the_hook_leaves_every_other_tool_and_event_alone():
    bridge = Bridge(answer={"answer": "blue"})
    for hook_input in (
        {"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "Bash", "tool_input": {}},
        {"hook_event_name": "PostToolUse", "session_id": "s1", "tool_name": "AskUserQuestion", "tool_input": {}},
    ):
        assert phone_hook.handle(hook_input, bridge, timeout=5) == {}
    assert bridge.posted == []


def test_the_hook_joins_several_choices_picked_on_the_phone():
    out = phone_hook.handle(question_input(), Bridge(answer={"answer": {"text": ["red", "blue"]}}), timeout=5)
    assert out["hookSpecificOutput"]["updatedInput"]["answers"] == {"Which colour?": "red, blue"}


def test_a_refusal_from_the_phone_tells_claude_why():
    hook_input = {"hook_event_name": "PermissionRequest", "session_id": "s1", "tool_name": "Bash", "tool_input": {}}
    given = phone_hook.handle(hook_input, Bridge(answer={"decision": "deny", "reason": "not now"}), timeout=5)
    bare = phone_hook.handle(hook_input, Bridge(answer={"decision": "maybe"}), timeout=5)
    assert given["hookSpecificOutput"]["decision"] == {"behavior": "deny", "message": "not now"}
    assert bare["hookSpecificOutput"]["decision"] == {"behavior": "deny", "message": "Refused from the phone."}


def test_a_question_never_opens_a_second_prompt_as_an_approval():
    # Claude Code also asks permission for the question itself once the question hook steps aside,
    # measured: PermissionRequest fires for AskUserQuestion 0.1 s after PreToolUse.
    bridge = Bridge(answer={"decision": "allow"})
    hook_input = {**question_input(), "hook_event_name": "PermissionRequest"}
    assert phone_hook.handle(hook_input, bridge, timeout=5) == {}
    assert bridge.posted == []


def test_a_call_with_several_questions_goes_to_the_screen():
    # Claude Code drops a question left out of the answers without a word, measured; the phone shows only one.
    two = question_input()
    second = {**two["tool_input"]["questions"][0], "question": "Which size?"}
    two["tool_input"] = {"questions": [two["tool_input"]["questions"][0], second]}
    bridge = Bridge(answer={"answer": "blue"})
    assert phone_hook.handle(two, bridge, timeout=5) == {}
    assert bridge.posted == []


def test_the_hook_leaves_alone_the_session_the_voice_is_talking_to():
    # Claude Code holds every hook's answer until the slowest is done, measured, so a waiting
    # phone hook would delay the voice's own refusal of the box for minutes.
    bridge = Bridge(answer={"answer": "blue"})
    assert phone_hook.handle(question_input(), bridge, timeout=5, spoken_to="s1") == {}
    assert bridge.posted == []
    assert phone_hook.handle(question_input(), Bridge(answer={"answer": "blue"}), timeout=5, spoken_to="s2")


def test_the_session_the_voice_talks_to_is_read_from_its_target_file(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert phone_hook.spoken_to() == ""
    (tmp_path / "voice-bridge").mkdir()
    target = tmp_path / "voice-bridge" / "target.json"
    target.write_text("not json", encoding="utf-8")
    assert phone_hook.spoken_to() == ""
    target.write_text(json.dumps({"kind": "project", "claude_session_id": "s1"}), encoding="utf-8")
    assert phone_hook.spoken_to() == ""
    target.write_text(json.dumps({"kind": "session", "claude_session_id": "s1"}), encoding="utf-8")
    assert phone_hook.spoken_to() == "s1"


class LostPrompts(http.server.BaseHTTPRequestHandler):
    """A bridge that has restarted: it knows no prompt any more."""

    waits = 0

    def do_GET(self):  # noqa: N802 - the name http.server calls
        LostPrompts.waits += 1
        self.send_response(404)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"error": "this prompt is gone"}')

    def log_message(self, *args):
        pass


def test_a_prompt_the_bridge_has_lost_goes_back_to_the_screen_at_once():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), LostPrompts)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        LostPrompts.waits = 0
        bridge = phone_hook.HttpBridge(f"http://127.0.0.1:{server.server_address[1]}", "t")
        with pytest.raises(LookupError):
            bridge.wait_for("p1", 300)
        assert LostPrompts.waits == 1
    finally:
        server.shutdown()


class RefusingBridge(http.server.BaseHTTPRequestHandler):
    """A bridge that opens a prompt, then refuses every wait with one status."""

    status = 500
    waits = 0
    closed: list[str] = []

    def _reply(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_POST(self):  # noqa: N802 - the name http.server calls
        sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/close"):
            RefusingBridge.closed.append(sent["how"])
            self._reply(200, {})
        else:
            self._reply(200, {"id": "p1", "wait": True})

    def do_GET(self):  # noqa: N802 - the name http.server calls
        RefusingBridge.waits += 1
        self._reply(RefusingBridge.status, {"error": "refused"})

    def log_message(self, *args):
        pass


@pytest.mark.parametrize("status", [401, 500])
def test_a_wait_the_bridge_refuses_goes_back_to_the_screen_at_once(status):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), RefusingBridge)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        RefusingBridge.status, RefusingBridge.waits, RefusingBridge.closed = status, 0, []
        bridge = phone_hook.HttpBridge(f"http://127.0.0.1:{server.server_address[1]}", "t")
        question = {"questions": [{"question": "Which?", "options": [{"label": "A"}]}]}
        hook_input = {"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion", "tool_input": question}
        assert phone_hook.handle(hook_input, bridge) == {}
        assert RefusingBridge.waits == 1
        assert RefusingBridge.closed == ["screen"]
    finally:
        server.shutdown()


def test_the_hook_is_given_to_claude_code_before_every_call_and_for_permission_prompts():
    entries = phone_hook.settings_entries("/usr/bin/python3")
    assert set(entries) == {"PreToolUse", "PermissionRequest"}
    assert [m["matcher"] for m in entries["PreToolUse"]] == ["*"]  # one entry, so a question asks once
    assert json.dumps(entries).count("phone_hook.py") == 2  # every call, permission prompts


SCRIPT = str(Path(phone_hook.__file__).resolve())


def test_the_hook_is_run_as_its_own_file_by_the_systems_python_with_the_standard_library_only():
    for entry in phone_hook.settings_entries().values():
        assert entry[0]["hooks"][0]["command"] == shlex.join(["python3", "-I", "-S", SCRIPT])


def test_installing_the_hook_keeps_every_other_setting_and_hook_and_can_run_twice(tmp_path):
    settings = tmp_path / "settings.json"
    other = {"type": "command", "command": "$HOME/.claude/hooks/no_choice_box_while_spoken_to.py"}
    settings.write_text(
        json.dumps({"model": "opus", "hooks": {"PreToolUse": [{"matcher": "AskUserQuestion", "hooks": [other]}]}}),
        encoding="utf-8",
    )
    phone_hook.install(settings, "/opt/cv/bin/python")
    phone_hook.install(settings, "/opt/cv/bin/python")
    after = json.loads(settings.read_text(encoding="utf-8"))
    assert after["model"] == "opus"
    pre = after["hooks"]["PreToolUse"]
    commands = [h["command"] for m in pre for h in m["hooks"]]
    assert (
        other["command"] in commands and commands.count(shlex.join(["/opt/cv/bin/python", "-I", "-S", SCRIPT])) == 1
    )  # once, before every call
    assert len(after["hooks"]["PermissionRequest"]) == 1
    assert (tmp_path / "settings.json.bak").exists()  # the file as it was, kept beside it


def test_installing_the_hook_again_replaces_an_older_phone_hook_line(tmp_path):
    settings = tmp_path / "settings.json"
    old = {"type": "command", "command": "/old/venv/bin/python -m claude_voice.phone_hook", "timeout": 150}
    moved = {"type": "command", "command": "python3 -I -S /old/claude-voice/src/claude_voice/phone_hook.py"}
    other = {"type": "command", "command": "$HOME/.claude/hooks/mine.py"}
    settings.write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [{"matcher": "AskUserQuestion", "hooks": [old, other]}],
                    "PermissionRequest": [{"matcher": "*", "hooks": [dict(moved)]}],
                }
            }
        ),
        encoding="utf-8",
    )
    phone_hook.install(settings, "/opt/cv/bin/python")
    hooks = json.loads(settings.read_text(encoding="utf-8"))["hooks"]
    commands = {event: [h["command"] for m in hooks[event] for h in m["hooks"]] for event in hooks}
    new = shlex.join(["/opt/cv/bin/python", "-I", "-S", SCRIPT])
    assert commands["PreToolUse"] == [other["command"], new]  # every call
    assert commands["PermissionRequest"] == [new]


def test_installing_the_hook_again_drops_the_retired_approver_entry(tmp_path):
    settings = tmp_path / "settings.json"
    hook = {"type": "command", "command": "python3 -I -S /old/claude-voice/src/claude_voice/phone_hook.py"}
    settings.write_text(
        json.dumps({"hooks": {"PreToolUse": [{"matcher": r"mcp__.+__approver_[a-z_]+", "hooks": [hook]}]}}),
        encoding="utf-8",
    )
    phone_hook.install(settings, "/opt/cv/bin/python")
    pre = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert [m["matcher"] for m in pre] == ["*"]


def _checkout(root, linked_from=None):
    """A planted clone holding the hook: a main checkout, or one linked to `linked_from`'s."""
    hook = root / "src" / "claude_voice" / "phone_hook.py"
    hook.parent.mkdir(parents=True)
    hook.write_text("", encoding="utf-8")
    if linked_from is None:
        (root / ".git").mkdir()
    else:
        (root / ".git").write_text(f"gitdir: {linked_from}/.git/worktrees/{root.name}\n", encoding="utf-8")
    return hook


def test_the_phone_hook_is_installed_only_from_a_main_checkout(tmp_path, monkeypatch):
    """A linked worktree is the copy a session may change, and the hook would run from it as the owner."""
    main = tmp_path / "claude-voice"
    _checkout(main)
    linked = _checkout(tmp_path / "w", linked_from=main)
    settings = tmp_path / "settings.json"
    monkeypatch.setattr(phone_hook, "__file__", str(linked))
    monkeypatch.setattr("sys.argv", ["phone_hook", "--install", str(settings)])
    with pytest.raises(SystemExit) as refused:
        phone_hook.main()
    assert not settings.exists()
    said = str(refused.value)
    assert shlex.join(["python3", "-I", "-S", str(main / "src" / "claude_voice" / "phone_hook.py")]) in said


def test_the_hook_installs_from_a_main_checkout(tmp_path, monkeypatch):
    hook = _checkout(tmp_path / "claude-voice")
    settings = tmp_path / "settings.json"
    monkeypatch.setattr(phone_hook, "__file__", str(hook))
    monkeypatch.setattr("sys.argv", ["phone_hook", "--install", str(settings)])
    assert phone_hook.main() == 0
    # Read the command out of the JSON: on Windows the file escapes the path's backslashes.
    installed = json.loads(settings.read_text(encoding="utf-8"))
    commands = [h["command"] for entry in installed["hooks"]["PreToolUse"] for h in entry["hooks"]]
    assert any(str(hook) in command for command in commands)


# -- prompts nobody waits on any more ----------------------------------------------------


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


ASKED_MS = 1794564000000  # 2026-11-13T10:00:00Z, when the prompt below was asked


def book_with():
    clock, seen = Clock(), []
    book = prompts.Book(lambda kind, data: seen.append((kind, data)), clock)
    asked = "2026-11-13T10:00:00+00:00"
    book.add({"id": "p1", "session": "s1", "kind": "question", "asked_at": asked, "answer": None})
    return book, clock, seen


def test_a_prompt_the_hook_still_waits_on_is_never_closed():
    book, clock, _ = book_with()
    with book.waiting(book.items["p1"]):
        clock.now += 3600
        assert book.sweep([]) == []
    clock.now += prompts.GRACE - 1  # between two of the hook's wait calls
    assert book.sweep([]) == []
    assert "p1" in book.items


@pytest.mark.parametrize(
    ("live", "how"),
    [
        ([], "ended"),
        ([{"sessionId": "s1", "status": "busy", "statusUpdatedAt": ASKED_MS + 5000}], "moved_on"),
        ([{"sessionId": "s1", "status": "waiting", "statusUpdatedAt": ASKED_MS + 5000}], "hook_gone"),
        ([{"sessionId": "s1", "status": "busy", "statusUpdatedAt": ASKED_MS - 5000}], "hook_gone"),
    ],
)
def test_a_prompt_with_no_hook_waiting_on_it_closes(live, how):
    book, clock, seen = book_with()
    clock.now += prompts.GRACE + 1
    assert book.sweep(live) == [("p1", how)]
    assert book.items == {} and seen == [("prompt_closed", {"id": "p1", "how": how})]


def test_an_answered_prompt_the_hook_never_collected_goes_quietly():
    book, clock, seen = book_with()
    book.items["p1"]["answer"] = {"answer": "blue"}
    clock.now += prompts.GRACE + 1
    book.sweep([])
    assert book.items == {} and seen == []  # it was announced as closed when it was answered


async def test_the_phone_no_longer_lists_a_prompt_whose_hook_went_away(tmp_path):
    (tmp_path / "home").mkdir()
    store = Store(tmp_path / "b.db")
    oauth = OAuthProvider(store, SECRET, HOST, static_token=SECRET)
    m = SessionManager(store, project_root=tmp_path / "home", client_factory=FakeClaude())
    server = build_server(m, oauth=oauth, conversations=lambda **k: [], live_dir=tmp_path / "live")
    clock = server.prompt_book.clock = Clock()
    async with client(build_app(server)) as c:
        made = (await c.post("/api/v1/prompts", json=APPROVAL, headers=BEARER)).json()
        await c.get(f"/api/v1/prompts/{made['id']}/wait?seconds=0", headers=BEARER)
        clock.now += prompts.GRACE + 1
        server.sweep_prompts()
        listed = (await c.get("/api/v1/prompts", headers=BEARER)).json()["prompts"]
    assert listed == []


def _opened(caplog):
    return [r.getMessage() for r in caplog.records if r.name == "claude_voice" and " opened for " in r.getMessage()]


async def test_an_opened_question_is_logged_with_its_id_session_and_kind_never_its_text(app, caplog):
    async with client(app) as c:
        with caplog.at_level(logging.DEBUG):
            made = (await c.post("/api/v1/prompts", json=QUESTION, headers=BEARER)).json()
    assert _opened(caplog) == [f"prompt {made['id']} opened for s1: question"]
    assert not any(word in caplog.text for word in ("Which colour", "Colour", "red", "blue", "warm", "cool"))


async def test_a_logged_question_names_its_session_on_one_line(app, caplog):
    """The session id comes from the hook's input, so a line break in it can't forge a second log line."""
    body = {**QUESTION, "session_id": "s1\nprompt x opened for s2: approval"}
    async with client(app) as c:
        with caplog.at_level(logging.INFO, logger="claude_voice"):
            made = (await c.post("/api/v1/prompts", json=body, headers=BEARER)).json()
    assert _opened(caplog) == [f"prompt {made['id']} opened for s1 prompt x opened for s2: approval: question"]
