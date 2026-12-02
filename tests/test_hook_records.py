"""The hook's record of each call, and the bridge's door for it (#410, never-blocked-v1.3).

Before Claude Code decides a call, the phone hook sends the session, the call's id, the tool and
a hash of what the call would do over a Unix socket. The bridge names the sender from the kernel
and keeps the record only for the claude process that speaks for that session. The hook never
waits long and never stops a call; the door never answers allow or deny.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import time

import pytest

from claude_voice import denials, hook_records, phone_hook

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Unix sockets and SO_PEERCRED")

SESSION = "11111111-2222-3333-4444-555555555555"
CLAUDE = denials.Proc(4242, "777")


def matcher():
    return denials.Matcher(denials.Binder(lambda proc: True), phone_hook.call_hash)


def line(**changes):
    body = {"session_id": SESSION, "tool_use_id": "t1", "tool": "Bash", "hash": "ab" * 32, **changes}
    return json.dumps(body).encode() + b"\n"


@pytest.fixture
def under_claude(monkeypatch):
    """Every sender runs under claude process CLAUDE, with no claude above it."""
    seen = []

    def nearest(pid, name):
        seen.append((pid, name))
        return (CLAUDE.pid, CLAUDE.started, False)

    monkeypatch.setattr(hook_records.lineage, "nearest", nearest)
    return seen


def test_a_call_is_hashed_by_what_it_would_do():
    bash = phone_hook.call_hash("Bash", {"command": "ls", "description": "list"})
    assert bash == phone_hook.call_hash("Bash", {"command": "ls", "description": "other words"})
    assert bash != phone_hook.call_hash("Bash", {"command": "ls", "dangerouslyDisableSandbox": True})
    edit = phone_hook.call_hash("Edit", {"file_path": "/a", "old_string": "x", "new_string": "y"})
    assert edit == phone_hook.call_hash("Edit", {"file_path": "/a", "old_string": "z", "new_string": "y"})
    assert edit != phone_hook.call_hash("Edit", {"file_path": "/a", "old_string": "x", "new_string": "q"})
    assert phone_hook.call_hash("Grep", {"a": 1, "b": 2}) == phone_hook.call_hash("Grep", {"b": 2, "a": 1})


def test_a_record_line_that_is_too_long_or_not_four_strings_is_dropped():
    assert hook_records.parse(line()) == denials.Record(SESSION, "t1", "Bash", "ab" * 32)
    assert hook_records.parse(line(tool="x" * hook_records.MAX_LINE)) is None
    assert hook_records.parse(line(hash=7)) is None
    assert hook_records.parse(line(tool_use_id="")) is None
    assert hook_records.parse(b"[1, 2]\n") is None
    assert hook_records.parse(b"not json\n") is None


def test_a_record_is_kept_for_the_claude_process_above_its_sender(under_claude):
    m = matcher()
    assert hook_records.keep(m, line(), 9999)
    assert under_claude == [(9999, "claude")]
    assert m.binder.bound[SESSION] == CLAUDE
    assert not hook_records.keep(m, line(), None)  # the kernel did not name the sender


def test_a_socket_peer_with_no_claude_ancestor_is_dropped(monkeypatch):
    monkeypatch.setattr(hook_records.lineage, "nearest", lambda pid, name: None)
    m = matcher()
    assert not hook_records.keep(m, line(), os.getpid())
    assert SESSION not in m.binder.bound


def test_a_claude_under_another_claude_is_not_bound(monkeypatch):
    monkeypatch.setattr(hook_records.lineage, "nearest", lambda pid, name: (CLAUDE.pid, CLAUDE.started, True))
    m = matcher()
    assert not hook_records.keep(m, line(), os.getpid())
    assert SESSION not in m.binder.bound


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
    m = matcher()
    server = await hook_records.serve(m, path)
    try:
        assert path.stat().st_mode & 0o777 == 0o600
        await asyncio.to_thread(phone_hook.send_record, hook_input(), path)
        assert under_claude == [(os.getpid(), "claude")]  # the sender's pid, from the socket
        want = denials.Record(SESSION, "t1", "Bash", phone_hook.call_hash("Bash", {"command": "touch made.txt"}))
        assert m.records == {"t1": want}
    finally:
        server.close()
        await server.wait_closed()


async def test_the_record_socket_is_bound_inside_a_folder_only_the_owner_can_open(tmp_path):
    path = tmp_path / "run" / "hook.sock"
    path.parent.mkdir(mode=0o755)  # a folder others could look into, as a first start might find it
    server = await hook_records.serve(matcher(), path)
    try:
        assert path.parent.stat().st_mode & 0o777 == 0o700
    finally:
        server.close()
        await server.wait_closed()


async def test_without_peer_credentials_nothing_listens(monkeypatch, tmp_path):
    monkeypatch.delattr(socket, "SO_PEERCRED")
    assert await hook_records.serve(matcher(), tmp_path / "hook.sock") is None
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


def test_the_record_socket_lives_in_the_runtime_folder(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert phone_hook.record_socket() == tmp_path / "claude-voice" / "hook.sock"
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert phone_hook.record_socket() is None
