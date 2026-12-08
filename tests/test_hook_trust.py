"""The hook lets a call run only on an "allow" from the bridge's own process (#413).

The bridge answers a hook's record with "allow" when it used up the owner's yes for that very
call. Anything can listen on a socket, so the hook asks the kernel which process answered, and
systemd which process is the bridge. Only when the two agree does Claude Code hear "allow".
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import sys
import threading
import time

import pytest

from claude_voice import phone_hook

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Unix sockets and SO_PEERCRED")

SESSION = "11111111-2222-3333-4444-555555555555"
CALL = {
    "hook_event_name": "PreToolUse",
    "session_id": SESSION,
    "tool_use_id": "t1",
    "tool_name": "Bash",
    "tool_input": {"command": "touch made.txt"},
    "cwd": "/w",
}


def listening(path, *replies, late=0.0):
    """A socket at `path`, held by this very process, that answers each line it reads with the
    next of `replies`, waiting `late` seconds before every reply after the first. It returns
    the lines it read."""
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(1)
    heard = []

    def answer():
        with server, server.accept()[0] as conn, conn.makefile("rb") as lines:
            for n, reply in enumerate(replies):
                heard.append(lines.readline())
                time.sleep(late if n else 0)
                with contextlib.suppress(OSError):
                    conn.sendall(reply)

    threading.Thread(target=answer, daemon=True).start()
    return heard


def systemctl(tmp_path, monkeypatch, body):
    """A stand-in for systemctl that runs `body`, in a runtime folder of the user's own."""
    folder = tmp_path / "run" / str(os.getuid())
    folder.mkdir(parents=True)
    folder.chmod(0o700)
    monkeypatch.setattr(phone_hook, "RUN_USER", tmp_path / "run")
    script = tmp_path / "systemctl"
    script.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8", newline="")
    script.chmod(0o755)
    monkeypatch.setattr(phone_hook, "SYSTEMCTL", str(script))
    return folder


def test_the_hook_takes_a_grant_only_from_the_bridge_s_own_process(tmp_path, monkeypatch):
    """The bridge says "grant" and keeps the yes; the hook sends "take" only once it trusts the
    process that answered, so a yes is never used up by an answer the hook refuses (#611)."""
    monkeypatch.setattr(phone_hook, "_main_pid", lambda seconds: os.getpid())
    heard = listening(tmp_path / "a.sock", b"grant\n", b"allow\n")
    assert phone_hook.send_record(CALL, tmp_path / "a.sock")
    assert heard[1] == b"take\n"
    # another process listening where the bridge should be: it never hears a take
    monkeypatch.setattr(phone_hook, "_main_pid", lambda seconds: os.getpid() + 1)
    heard = listening(tmp_path / "b.sock", b"grant\n", b"allow\n")
    assert not phone_hook.send_record(CALL, tmp_path / "b.sock")
    assert b"take\n" not in heard


def test_a_grant_the_hook_does_not_trust_is_logged(tmp_path, monkeypatch):
    """A yes the hook would not take must not wait unseen; the line says it still waits."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(phone_hook, "_main_pid", lambda seconds: os.getpid() + 1)
    listening(tmp_path / "a.sock", b"grant\n", b"allow\n")
    assert not phone_hook.send_record(CALL, tmp_path / "a.sock")
    [logged] = (tmp_path / "claude-voice" / "hook-unreached.jsonl").read_text(encoding="utf-8").splitlines()
    assert {k: v for k, v in json.loads(logged).items() if k != "at"} == {
        "session": SESSION,
        "kind": "record",
        "tool": "Bash",
        "why": phone_hook.NOT_TRUSTED,
    }
    monkeypatch.setattr(phone_hook, "_main_pid", lambda seconds: os.getpid())
    listening(tmp_path / "b.sock", b"ok\n")
    assert not phone_hook.send_record(CALL, tmp_path / "b.sock")  # a plain ok is nothing to log
    assert len((tmp_path / "claude-voice" / "hook-unreached.jsonl").read_text(encoding="utf-8").splitlines()) == 1


def test_only_allow_after_a_take_lets_a_call_run(tmp_path, monkeypatch):
    monkeypatch.setattr(phone_hook, "_main_pid", lambda seconds: os.getpid())
    listening(tmp_path / "a.sock", b"ok\n")
    assert not phone_hook.send_record(CALL, tmp_path / "a.sock")
    # a bridge from before #611 answers a bare allow: the call stays refused
    listening(tmp_path / "b.sock", b"allow\n")
    assert not phone_hook.send_record(CALL, tmp_path / "b.sock")
    listening(tmp_path / "c.sock", b"grant\n", b"ok\n")
    assert not phone_hook.send_record(CALL, tmp_path / "c.sock")


def test_the_hook_s_whole_exchange_stays_inside_one_deadline(tmp_path, monkeypatch):
    """Asking systemd and the take share the one deadline the record started with, so a slow
    second step leaves the call refused."""
    monkeypatch.setattr(phone_hook, "RECORD_SECONDS", 1.0)
    monkeypatch.setattr(phone_hook, "_main_pid", lambda seconds: (time.sleep(0.6), os.getpid())[1])
    listening(tmp_path / "a.sock", b"grant\n", b"allow\n", late=0.6)
    assert not phone_hook.send_record(CALL, tmp_path / "a.sock")


def test_a_pid_a_new_process_took_while_systemd_was_asked_is_no_match(monkeypatch):
    monkeypatch.setattr(phone_hook, "_main_pid", lambda seconds: 4242)
    monkeypatch.setattr(phone_hook, "_process", lambda pid: ("100", "/usr/bin/python3"))
    assert phone_hook.from_bridge(4242, time.monotonic() + 1)
    seen = iter([("100", "/usr/bin/python3"), ("900", "/usr/bin/python3")])
    monkeypatch.setattr(phone_hook, "_process", lambda pid: next(seen))
    assert not phone_hook.from_bridge(4242, time.monotonic() + 1)


@pytest.mark.parametrize("said", ["0", "x", "", "-5", "²"])
def test_a_main_pid_of_0_or_one_that_is_not_a_number_names_no_bridge(tmp_path, monkeypatch, said):
    systemctl(tmp_path, monkeypatch, f"echo '{said}'")
    assert phone_hook._main_pid(1) is None


def test_systemd_names_the_bridge_s_main_pid(tmp_path, monkeypatch):
    systemctl(tmp_path, monkeypatch, "echo 4242")
    assert phone_hook._main_pid(1) == 4242


def test_systemd_is_asked_with_an_environment_built_here_never_the_session_s(tmp_path, monkeypatch):
    seen = tmp_path / "seen.txt"
    folder = systemctl(tmp_path, monkeypatch, f'env > "{seen}"\necho "$@" >> "{seen}"\necho 7')
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/elsewhere")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/elsewhere/bus")
    monkeypatch.setenv("CV_SESSION_ONLY", "1")
    assert phone_hook._main_pid(1) == 7
    lines = seen.read_text(encoding="utf-8").splitlines()
    assert f"XDG_RUNTIME_DIR={folder}" in lines
    assert f"DBUS_SESSION_BUS_ADDRESS=unix:path={folder}/bus" in lines
    assert "--user show --property=MainPID --value claude-voice.service" in lines
    assert not [x for x in lines if "/elsewhere" in x or "CV_SESSION_ONLY" in x]


def test_a_slow_systemd_never_gives_allow_and_never_holds_the_call(tmp_path, monkeypatch):
    systemctl(tmp_path, monkeypatch, f"exec sleep 5\necho {os.getpid()}")
    started = time.monotonic()
    assert not phone_hook.from_bridge(os.getpid(), started + phone_hook.RECORD_SECONDS)
    assert time.monotonic() - started < phone_hook.RECORD_SECONDS + 0.4
    # no time left at all: systemd is not even asked, so the slow stand-in costs nothing
    started = time.monotonic()
    assert not phone_hook.from_bridge(os.getpid(), started - 1)
    assert time.monotonic() - started < 0.2


def test_main_lets_the_call_run_only_when_the_record_said_so(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["phone_hook.py"])
    monkeypatch.setattr(phone_hook, "_token", lambda: "")
    monkeypatch.setattr(phone_hook, "record_call", lambda hook_input: True)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(CALL)))
    assert phone_hook.main() == 0
    assert json.loads(capsys.readouterr().out) == phone_hook.ALLOW
    monkeypatch.setattr(phone_hook, "record_call", lambda hook_input: False)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(CALL)))
    assert phone_hook.main() == 0
    assert capsys.readouterr().out == ""
