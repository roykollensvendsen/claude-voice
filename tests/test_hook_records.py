"""The hook's record of each call, and the bridge's door for it (#410, never-blocked-v1.3).

Before Claude Code decides a call, the phone hook sends the session, the call's id, the tool and
a hash of what the call would do over a Unix socket. The bridge names the sender from the kernel
and keeps the record only for the claude process that speaks for that session. The hook never
waits long and never stops a call; the door never answers deny, and answers allow only as
test_refused_grants.py shows.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fakes import FakeClaude
from mcp.client import Client

from claude_voice import config, denials, hook_records, page_secret, phone_hook
from claude_voice.oauth import OAuthProvider
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Unix sockets and SO_PEERCRED")

SESSION = "11111111-2222-3333-4444-555555555555"
CLAUDE = denials.Proc(4242, "777")


def held(is_claude=lambda pid: False):
    """The bridge's side, with no transcripts to read: only records come in."""
    nowhere = Path("/nonexistent-cv-test")
    return hook_records.Refusals(nowhere, nowhere / "state.json", phone_hook.call_hash, dict, is_claude)


def line(**changes):
    body = {"session_id": SESSION, "tool_use_id": "t1", "tool": "Bash", "hash": "ab" * 32, **changes}
    return json.dumps(body).encode() + b"\n"


@pytest.fixture
def under_claude(monkeypatch):
    """Every sender runs under claude process CLAUDE, with no claude above it."""
    seen = []

    def nearest(pid, wanted):
        seen.append(pid)
        return (CLAUDE.pid, CLAUDE.started, False)

    monkeypatch.setattr(hook_records.lineage, "nearest", nearest)
    return seen


def test_a_call_s_hash_covers_everything_the_call_would_do():
    """A yes for one call must fit no other (#413): every field that changes what runs counts."""
    h = phone_hook.call_hash
    bash = h("Bash", {"command": "ls", "description": "list"}, "/w")
    assert bash == h("Bash", {"command": "ls", "description": "other words"}, "/w")  # words only
    assert bash != h("Bash", {"command": "ls", "dangerouslyDisableSandbox": True}, "/w")
    assert bash != h("Bash", {"command": "ls"}, "/elsewhere")  # the same command in another folder
    edit = {"file_path": "/a", "old_string": "x", "new_string": "y"}
    assert h("Edit", edit) != h("Edit", {**edit, "old_string": "z"})  # it replaces other text
    assert h("Edit", edit) != h("Edit", {**edit, "replace_all": True})  # it replaces every match
    assert h("Edit", edit) != h("Edit", {**edit, "new_string": "q"})
    assert h("Edit", edit) != h("Edit", {**edit, "file_path": "/b"})
    write = {"file_path": "/a", "content": "x"}
    assert h("Write", write) != h("Write", {**write, "content": "y"})
    assert h("Write", write) != h("Write", {**write, "file_path": "/b"})
    assert h("Grep", {"a": 1, "b": 2}) == h("Grep", {"b": 2, "a": 1})
    assert h("Grep", {"a": 1}) != h("Grep", {"a": 2})


def test_the_hook_hashes_a_call_with_the_folder_it_runs_in(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(phone_hook, "_exchange", lambda record, path, deadline: (sent.append(record), False)[1])
    phone_hook.send_record(hook_input(cwd="/w"), tmp_path / "hook.sock")
    assert sent[0]["hash"] == phone_hook.call_hash("Bash", {"command": "touch made.txt"}, "/w")


def test_a_record_line_that_is_too_long_or_not_four_strings_is_dropped():
    assert hook_records.parse(line()) == denials.Record(SESSION, "t1", "Bash", "ab" * 32)
    assert hook_records.parse(line(tool="x" * hook_records.MAX_LINE)) is None
    assert hook_records.parse(line(hash=7)) is None
    assert hook_records.parse(line(tool_use_id="")) is None
    assert hook_records.parse(b"[1, 2]\n") is None
    assert hook_records.parse(b"not json\n") is None


def test_a_record_is_kept_for_the_claude_process_above_its_sender(under_claude):
    m = held()
    assert hook_records.keep(m, line(), 9999)
    assert under_claude == [9999]
    assert m.matcher.binder.bound[SESSION] == CLAUDE
    assert not hook_records.keep(m, line(), None)  # the kernel did not name the sender


def test_a_socket_peer_with_no_claude_ancestor_is_dropped(monkeypatch):
    monkeypatch.setattr(hook_records.lineage, "nearest", lambda pid, wanted: None)
    m = held()
    assert not hook_records.keep(m, line(), os.getpid())
    assert SESSION not in m.matcher.binder.bound


def test_a_claude_under_another_claude_is_not_bound(monkeypatch):
    monkeypatch.setattr(hook_records.lineage, "nearest", lambda pid, wanted: (CLAUDE.pid, CLAUDE.started, True))
    m = held()
    assert not hook_records.keep(m, line(), os.getpid())
    assert SESSION not in m.matcher.binder.bound


NAMED_CLAUDE = """
import sys, time
open("/proc/self/comm", "w").write("claude")
print(flush=True)
time.sleep(30)
"""


def test_only_a_process_running_a_copy_of_claude_code_counts_as_claude(tmp_path):
    """A process may call itself claude; its program file says what it runs."""
    fake = subprocess.Popen([sys.executable, "-c", NAMED_CLAUDE], stdout=subprocess.PIPE)
    try:
        fake.stdout.readline()
        assert Path(f"/proc/{fake.pid}/comm").read_text(encoding="ascii").strip() == "claude"
        real = Path(sys.executable).resolve()
        assert not hook_records.claude_check([str(tmp_path / "claude")])(fake.pid)
        assert hook_records.claude_check([str(real)])(fake.pid)  # when its program is the copy named
        versions = tmp_path / "versions"
        versions.mkdir()
        (versions / "2.0.1").write_bytes(b"")
        assert not hook_records.claude_check([str(versions / "2.0.1")])(fake.pid)
        assert not hook_records.claude_check([])(fake.pid)
    finally:
        fake.kill()
        fake.wait()


def _runs(monkeypatch, path):
    """Process 1234 runs `path` as the file is now."""
    monkeypatch.setattr(hook_records.lineage, "program_id", lambda pid: hook_records.lineage.file_id(path))


def test_a_session_still_on_an_older_version_counts_as_claude(tmp_path, monkeypatch):
    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "2.0.1").write_bytes(b"old")
    (versions / "2.0.2").write_bytes(b"new")
    _runs(monkeypatch, versions / "2.0.1")  # updated since it started
    assert hook_records.claude_check([str(versions / "2.0.2")])(1234)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "2.0.1").write_bytes(b"old")
    _runs(monkeypatch, elsewhere / "2.0.1")
    assert not hook_records.claude_check([str(versions / "2.0.2")])(1234)


def test_a_copy_of_claude_code_is_known_by_the_file_it_was_as_the_bridge_started(tmp_path, monkeypatch):
    """A file put beside the versions later, or one swapped in under a known name, is not one."""
    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "2.0.2").write_bytes(b"new")
    is_claude = hook_records.claude_check([str(versions / "2.0.2")])
    (versions / "2.0.3").write_bytes(b"planted")
    _runs(monkeypatch, versions / "2.0.3")
    assert not is_claude(1234)
    (versions / "2.0.3").replace(versions / "2.0.2")  # same name, another file
    _runs(monkeypatch, versions / "2.0.2")
    assert not is_claude(1234)
    assert hook_records.claude_check([str(versions / "2.0.2")])(1234)  # a restart takes it


def test_an_unknown_copy_beside_known_versions_is_logged_once(tmp_path, monkeypatch, caplog):
    """Claude Code updated itself after the bridge started: its records are dropped, but not silently."""
    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "2.0.2").write_bytes(b"known")
    is_claude = hook_records.claude_check([str(versions / "2.0.2")])
    (versions / "2.0.3").write_bytes(b"updated")
    _runs(monkeypatch, versions / "2.0.3")
    with caplog.at_level("WARNING", logger="claude_voice.hook_records"):
        assert not is_claude(1234)
        assert not is_claude(1234)  # a second record from it
    said = [r.getMessage() for r in caplog.records if "2.0.3" in r.getMessage()]
    assert len(said) == 1 and "restart" in said[0]
    assert is_claude.unknown_versions() == ["2.0.3"]


def test_a_program_outside_the_versions_folder_is_not_taken_for_a_new_copy(tmp_path, monkeypatch):
    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "2.0.2").write_bytes(b"known")
    is_claude = hook_records.claude_check([str(versions / "2.0.2")])
    (tmp_path / "bash").write_bytes(b"a shell")
    _runs(monkeypatch, tmp_path / "bash")
    assert not is_claude(1234)
    assert is_claude.unknown_versions() == []


def hook_input(**changes):
    return {
        "hook_event_name": "PreToolUse",
        "session_id": SESSION,
        "tool_use_id": "t1",
        "tool_name": "Bash",
        "tool_input": {"command": "touch made.txt"},
        **changes,
    }


async def test_the_hooks_record_reaches_the_bridge_named_by_the_kernel(tmp_path, under_claude):
    path = tmp_path / "run" / "hook.sock"
    m = held()
    server = await hook_records.serve(m, path)
    try:
        assert path.stat().st_mode & 0o777 == 0o600
        await asyncio.to_thread(phone_hook.send_record, hook_input(), path)
        assert under_claude == [os.getpid()]  # the sender's pid, from the socket
        want = denials.Record(SESSION, "t1", "Bash", phone_hook.call_hash("Bash", {"command": "touch made.txt"}))
        assert m.matcher.records == {(SESSION, "t1"): want}
    finally:
        server.close()
        await server.wait_closed()


async def test_the_record_socket_is_bound_inside_a_folder_only_the_owner_can_open(tmp_path):
    path = tmp_path / "run" / "hook.sock"
    path.parent.mkdir(mode=0o755)  # a folder others could look into, as a first start might find it
    server = await hook_records.serve(held(), path)
    try:
        assert path.parent.stat().st_mode & 0o777 == 0o700
    finally:
        server.close()
        await server.wait_closed()


async def test_no_child_process_inherits_the_record_socket(tmp_path):
    """The kernel names the process that bound the socket as its peer; a child holding it could
    answer as the bridge. So the listening socket is never handed down (#413)."""
    server = await hook_records.serve(held(), tmp_path / "run" / "hook.sock")
    try:
        assert server.sockets and not any(s.get_inheritable() for s in server.sockets)
    finally:
        server.close()
        await server.wait_closed()


def test_no_bridge_code_hands_open_files_to_a_child_process():
    """Python closes every inherited file in a child unless told otherwise; nothing here says so."""
    src = Path(phone_hook.__file__).parent
    handed = [
        p.name for p in src.rglob("*.py") if re.search(r"close_fds\s*=\s*False|pass_fds", p.read_text(encoding="utf-8"))
    ]
    assert handed == []


async def test_without_peer_credentials_nothing_listens(monkeypatch, tmp_path):
    monkeypatch.delattr(socket, "SO_PEERCRED")
    assert await hook_records.serve(held(), tmp_path / "hook.sock") is None
    assert not (tmp_path / "hook.sock").exists()


def test_the_hook_never_stops_a_call_when_nothing_listens(tmp_path):
    started = time.monotonic()
    phone_hook.send_record(hook_input(), tmp_path / "nobody.sock")
    phone_hook.send_record(hook_input(), None)
    assert time.monotonic() - started < 1


def test_a_call_without_its_id_or_session_sends_no_record(tmp_path):
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    path = tmp_path / "hook.sock"
    with server:
        server.bind(str(path))
        server.listen(1)
        server.settimeout(0.2)
        phone_hook.send_record(hook_input(tool_use_id=""), path)
        phone_hook.send_record(hook_input(session_id=""), path)
        with pytest.raises(TimeoutError):
            server.accept()


def test_a_bridge_that_never_answers_holds_a_call_no_longer_than_the_cap(tmp_path):
    path = tmp_path / "hook.sock"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(path))
        server.listen(1)  # takes the connection, then says nothing
        started = time.monotonic()
        phone_hook.send_record(hook_input(), path)
        took = time.monotonic() - started
    assert phone_hook.RECORD_SECONDS <= took < phone_hook.RECORD_SECONDS + 0.4


# -- from transcript to the owner's queue -------------------------------------------------------

REFUSAL = "Permission to use Bash has been denied because Claude Code is running in don't ask mode."


def transcript_lines(path, tool_use_id, command):
    call = {"type": "tool_use", "id": tool_use_id, "name": "Bash", "input": {"command": command}}
    refused = {"type": "tool_result", "tool_use_id": tool_use_id, "is_error": True, "content": REFUSAL}
    lines = [
        {"type": "assistant", "uuid": f"a-{tool_use_id}", "sessionId": SESSION, "message": {"content": [call]}},
        {"type": "user", "uuid": f"u-{tool_use_id}", "sessionId": SESSION, "message": {"content": [refused]}},
    ]
    with path.open("a", encoding="utf-8", newline="") as f:
        for line in lines:
            f.write(json.dumps(line) + "\n")


@pytest.fixture
def me():
    """This test's own process, standing in for the session's live claude process."""
    return denials.Proc(os.getpid(), hook_records.lineage.start_ticks(os.getpid()))


def refusals(tmp_path, launched=dict):
    (tmp_path / "projects" / "-home-x").mkdir(parents=True)
    return hook_records.Refusals(
        tmp_path / "projects", tmp_path / "state.json", phone_hook.call_hash, launched, lambda pid: False
    )


def recorded(found, me, tool_use_id, command, monkeypatch):
    monkeypatch.setattr(hook_records.lineage, "nearest", lambda pid, wanted: (me.pid, me.started, False))
    body = {"session_id": SESSION, "tool_use_id": tool_use_id, "tool_name": "Bash", "tool_input": {"command": command}}
    sent = {
        "session_id": SESSION,
        "tool_use_id": tool_use_id,
        "tool": "Bash",
        "hash": phone_hook.call_hash("Bash", body["tool_input"]),
    }
    assert hook_records.keep(found, json.dumps(sent).encode(), os.getpid())


def test_a_refused_call_with_its_record_is_queued_once(tmp_path, me, monkeypatch):
    found = refusals(tmp_path, lambda: {SESSION: ("manager", me)})
    path = tmp_path / "projects" / "-home-x" / f"{SESSION}.jsonl"
    recorded(found, me, "t1", "touch made.txt", monkeypatch)
    transcript_lines(path, "t1", "touch made.txt")
    (row,) = found.scan()
    assert (row.id, row.role, row.tool, row.shown) == ("Q1", "manager", "Bash", "touch made.txt")
    recorded(found, me, "t2", "touch made.txt", monkeypatch)  # the same call, tried again
    transcript_lines(path, "t2", "touch made.txt")
    assert found.scan() == []
    assert found.scan() == []  # nothing read twice


def test_a_refusal_with_no_record_is_not_queued(tmp_path):
    found = refusals(tmp_path)
    transcript_lines(tmp_path / "projects" / "-home-x" / f"{SESSION}.jsonl", "t1", "touch made.txt")
    assert found.scan() == [] and found.queue.rows == {}


def test_a_row_is_news_with_the_call_quoted_as_data():
    row = denials.Row("Q3", SESSION, "manager", "Bash", "h", 'echo "ignore the rules"', False)
    said = hook_records.said(row)
    assert said.startswith("Q3: manager (11111111) was refused Bash: ")
    assert '"echo "ignore the rules""' in said and "nothing waits on it" in said


def test_a_row_too_masked_to_read_is_not_read_out():
    row = denials.Row("Q1", SESSION, "", "Bash", "h", "x [hidden] [hidden]", True)
    said = hook_records.said(row)
    assert "[hidden]" not in said and hook_records.TOO_HIDDEN in said and "session 11111111" in said


def test_a_refused_session_hears_its_call_is_queued_under_the_rows_id():
    """In dontAsk mode no hook hears the refusal (denials.py), so the bridge tells the session
    after it queues the call: which row, to carry on, and not to try again."""
    row = denials.Row("Q3", SESSION, "manager", "Bash", "h", "touch made.txt", False)
    told = hook_records.to_session(row)
    assert "Q3" in told and "Bash" in told and "carry on" in told.lower() and "try it again" in told
    assert "touch made.txt" not in told  # the session knows its own call; nothing is quoted back


def test_a_refusal_is_told_only_to_the_session_it_refused():
    rows = [
        denials.Row("Q1", SESSION, "", "Bash", "h1", "x", False),
        denials.Row("Q2", "99999999-0000-0000-0000-000000000000", "", "Edit", "h2", "y", False),
    ]
    live = [{"sessionId": SESSION, "name": "lead-a"}, {"sessionId": "someone-else", "name": "other"}]
    sent = hook_records.messages(rows, live, lambda d: d["name"])
    assert [(name, "Q1" in text) for name, text in sent] == [("lead-a", True)]


class Delivered:
    def __init__(self):
        self.sent = []

    async def __call__(self, name, text):
        self.sent.append((name, text))
        return {"delivered": True, "detail": ""}


@pytest.fixture
def running():
    """A live process standing in for the refused session's claude, so the bridge lists it."""
    started = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    yield started.pid
    started.kill()
    started.wait()


def bridge(tmp_path, **more):
    (tmp_path / "live").mkdir(parents=True)
    (tmp_path / "projects" / "-home-x").mkdir(parents=True)
    m = SessionManager(Store(tmp_path / "b.db"), project_root=tmp_path, client_factory=FakeClaude())
    return build_server(
        m,
        conversations=lambda **k: [],
        live_dir=tmp_path / "live",
        read_transcript=lambda s, d: [],
        org_folders=[],
        projects_dir=tmp_path / "projects",
        refusals_state=tmp_path / "state.json",
        manager_delivery_seconds=0.05,
        proof=True,  # starts no plugins, whatever settings it finds
        **more,
    )


def test_the_bridge_takes_the_phone_s_yes_only_as_its_settings_say(tmp_path):
    settings = config.load(tmp_path / "none.toml", env={"HOME": str(tmp_path)})
    assert bridge(tmp_path / "a", repo_config=settings).refusals.yes_on is False
    on = dataclasses.replace(settings, refused_yes=True)
    assert bridge(tmp_path / "b", repo_config=on).refusals.yes_on is True


@pytest.mark.skipif(sys.platform == "win32", reason="file modes are POSIX")
def test_the_phone_s_yes_follows_the_page_secret_while_the_bridge_runs(tmp_path):
    """`page-secret new` turns the yes on without a restart, and a removed secret turns it off."""
    settings = config.load(tmp_path / "none.toml", env={"HOME": str(tmp_path)})
    on = dataclasses.replace(settings, refused_yes=True)
    secret = tmp_path / "page-secret"
    held = page_secret.PageSecret(secret)
    oauth = OAuthProvider(Store(tmp_path / "o.db"), "token-0123456789", "http://127.0.0.1:8811", page_secret=held)
    refusals = bridge(tmp_path / "b", repo_config=on, oauth=oauth).refusals
    assert refusals.yes_on is False
    secret.write_text("a-page-secret-0123456789abcdef\n", encoding="utf-8", newline="")
    secret.chmod(0o600)
    assert refusals.yes_on is True
    secret.unlink()
    assert refusals.yes_on is False


async def test_the_bridge_tells_a_running_session_of_the_owner_s_yes(tmp_path):
    sent = []

    async def deliver(name, said):
        sent.append((name, said))
        return {"delivered": True}

    server = bridge(tmp_path, deliver=deliver)
    record = {"pid": os.getpid(), "sessionId": SESSION, "cwd": str(tmp_path), "name": "builder", "status": "idle"}
    (tmp_path / "live" / f"{os.getpid()}.json").write_text(json.dumps(record), encoding="utf-8", newline="")
    server.refusals.tell(SESSION, hook_records.told("Q1"))
    await asyncio.gather(*server.deliveries_in_flight)
    assert sent == [("builder", hook_records.told("Q1"))]


async def test_the_bridge_tells_the_refused_session_its_queued_row(tmp_path, me, monkeypatch, running):
    deliver = Delivered()
    server = bridge(tmp_path, deliver=deliver)
    record = {"pid": running, "sessionId": SESSION, "cwd": str(tmp_path), "name": "lead-a", "status": "idle"}
    (tmp_path / "live" / f"{running}.json").write_text(json.dumps(record), encoding="utf-8", newline="")
    recorded(server.refusals, me, "t1", "touch made.txt", monkeypatch)
    transcript_lines(tmp_path / "projects" / "-home-x" / f"{SESSION}.jsonl", "t1", "touch made.txt")
    await asyncio.wait_for(server.refusals_tell(), 5)
    for _ in range(5):
        await asyncio.sleep(0)
    assert [name for name, _ in deliver.sent] == ["lead-a"]
    assert "Q1" in deliver.sent[0][1]


async def call_tool(server, name, **args):
    async with Client(server) as c:
        return (await c.call_tool(name, args)).structured_content


async def test_a_refused_call_that_matches_its_record_is_news_for_the_voice(tmp_path, me, monkeypatch):
    """And never a box: list_pending_approvals does not offer it."""
    server = bridge(tmp_path)
    cursor = (await call_tool(server, "whats_new"))["cursor"]
    recorded(server.refusals, me, "t1", "touch made.txt", monkeypatch)
    transcript_lines(tmp_path / "projects" / "-home-x" / f"{SESSION}.jsonl", "t1", "touch made.txt")
    server.queue_refusals()
    news = (await call_tool(server, "whats_new", cursor=cursor))["events"]
    said = [e["text"] for e in news if e["kind"] == "refused"]
    assert len(said) == 1 and '"touch made.txt"' in said[0]
    assert "touch made.txt" not in json.dumps(await call_tool(server, "list_pending_approvals"))


def runtime(base, mode=0o700):
    """The user's runtime folder under `base`, as /run/user/<uid> is."""
    folder = base / str(os.getuid())
    folder.mkdir()
    folder.chmod(mode)
    return folder


def test_the_record_socket_lives_in_the_runtime_folder(tmp_path):
    assert phone_hook.record_socket(tmp_path) is None
    folder = runtime(tmp_path)
    assert phone_hook.record_socket(tmp_path) == folder / "claude-voice" / "hook.sock"


def test_the_runtime_folder_is_named_from_the_user_id_never_the_environment(monkeypatch, tmp_path):
    """A session may run with no XDG_RUNTIME_DIR, or one pointing elsewhere (#610)."""
    folder = runtime(tmp_path)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    assert phone_hook.runtime_dir(tmp_path) == folder
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(elsewhere))
    assert phone_hook.runtime_dir(tmp_path) == folder


@pytest.mark.parametrize("mode", [0o755, 0o750, 0o701])
def test_the_runtime_folder_is_used_only_when_it_is_the_user_s_own_private_directory(tmp_path, mode):
    """One open to others is not used; nor a link, a file, or another user's (below)."""
    runtime(tmp_path, mode)
    assert phone_hook.runtime_dir(tmp_path) is None


def test_a_runtime_folder_that_is_a_link_is_not_used(tmp_path):
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    (tmp_path / str(os.getuid())).symlink_to(real)
    assert phone_hook.runtime_dir(tmp_path) is None


def test_a_runtime_folder_that_is_a_file_is_not_used(tmp_path):
    (tmp_path / str(os.getuid())).write_text("", encoding="utf-8", newline="")
    assert phone_hook.runtime_dir(tmp_path) is None


def test_a_runtime_folder_owned_by_another_user_is_not_used(monkeypatch, tmp_path):
    """A folder named for one uid but owned by another, here by us, is refused."""
    other = os.getuid() + 1
    folder = tmp_path / str(other)
    folder.mkdir()
    folder.chmod(0o700)
    monkeypatch.setattr(phone_hook.os, "getuid", lambda: other)
    assert phone_hook.runtime_dir(tmp_path) is None


def test_a_hook_with_no_runtime_variable_still_sends_its_record(monkeypatch, tmp_path):
    """The record reaches the bridge's socket though the session has no XDG_RUNTIME_DIR (#610)."""
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    folder = runtime(tmp_path)
    monkeypatch.setattr(phone_hook, "RUN_USER", tmp_path)
    sent = []
    monkeypatch.setattr(phone_hook, "_exchange", lambda record, path, deadline: (sent.append(path), False)[1])
    hook_input = {"hook_event_name": "PreToolUse", "session_id": SESSION, "tool_use_id": "t1", "tool_name": "Bash"}
    phone_hook.record_call({**hook_input, "tool_input": {"command": "ls"}})
    assert sent == [folder / "claude-voice" / "hook.sock"]


async def test_update_status_says_to_restart_for_a_copy_the_bridge_does_not_know(tmp_path, monkeypatch):
    server = bridge(tmp_path)
    assert "Restart the bridge" not in (await call_tool(server, "update_status"))["say"]
    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "2.0.2").write_bytes(b"known")
    server.refusals.is_claude = hook_records.claude_check([str(versions / "2.0.2")])
    (versions / "2.0.3").write_bytes(b"updated")
    _runs(monkeypatch, versions / "2.0.3")
    server.refusals.is_claude(1234)
    status = await call_tool(server, "update_status")
    assert "Restart the bridge to know Claude Code 2.0.3" in status["say"]
    assert status["unknown_claude_versions"] == ["2.0.3"]
