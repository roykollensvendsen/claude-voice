"""Let the owner answer a session's question or approve its tool from the phone.

Claude Code runs this hook before it shows a question (a PreToolUse hook on
AskUserQuestion) or a permission prompt (a PermissionRequest hook), in every
session. It hands the prompt to the bridge. When the companion app is open the
bridge says to wait, and the hook waits for the phone's answer and gives it back
to Claude Code, so the box never shows. When the app is not open, when no answer
comes in time, or when anything goes wrong, the hook steps aside and the box
shows in the terminal exactly as before. It never stops a session.

It also steps aside, without asking the bridge, for a call with several
questions (the phone shows one), and for the session the voice is talking to,
where another hook refuses the box at once and must not be kept waiting.

Installed in the owner's own Claude Code settings; run as ``python3 -I -S
<checkout>/src/claude_voice/phone_hook.py``, with Claude Code's hook input on stdin.
It uses the standard library only, so it needs none of the bridge's packages.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shlex
import socket
import stat
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

TIMEOUT = 300  # seconds the hook waits for the phone before the box shows at the screen
ENV_FILE = Path("~/.config/claude-voice/env")
RECORD_SECONDS = 0.5  # the longest a call waits for the bridge to take its record
RUN_USER = Path("/run/user")  # each user's runtime folder is here, named by the user's id
UNIT = "claude-voice.service"  # the bridge's systemd user unit, as deploy/install.sh names it
SYSTEMCTL = "/usr/bin/systemctl"  # by its whole path: never one a session put on the PATH
#: What the hook tells Claude Code when the bridge used up the owner's yes for this very call.
ALLOW = {
    "hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
        "permissionDecisionReason": "The owner said yes to this one call, from the phone.",
    }
}
#: Past this, the log of unreached boxes becomes hook-unreached.jsonl.1 and a new one starts:
#: two files at most, as with boxes.jsonl.
UNREACHED_BYTES = 2_000_000
#: Why a call stayed refused though the bridge offered the owner's yes for it: the hook could not
#: confirm in time that the bridge answered. The yes is not used up, and waits for a rerun.
NOT_TRUSTED = "allow not trusted; the owner's yes still waits"


class Bridge(Protocol):
    def open(self, body: dict[str, Any]) -> dict[str, Any]: ...
    def wait_for(self, prompt_id: str, seconds: float) -> dict[str, Any] | None: ...
    def close(self, prompt_id: str, how: str) -> None: ...


def handle(
    hook_input: dict[str, Any],
    bridge: Bridge,
    timeout: float = TIMEOUT,
    spoken_to: str = "",
    missed: Callable[[dict[str, Any], str], None] = lambda body, why: None,
) -> dict[str, Any]:
    """Claude Code's hook answer: the phone's answer, or nothing so the box shows.

    ``spoken_to`` is the session the voice is talking to, if any (see ``spoken_to()``).
    ``missed`` is told of a prompt that never reached the bridge, and why (see ``unreached()``)."""
    body = _prompt(hook_input, spoken_to)
    if body is None:
        return {}
    answer = _ask_phone(body, bridge, timeout, missed)
    if answer is None:
        return {}
    if body["kind"] == "question":
        return _question_answer(hook_input.get("tool_input") or {}, answer)
    return _approval_answer(answer)


def _prompt(hook_input: dict[str, Any], spoken_to: str) -> dict[str, Any] | None:
    """What to show on the phone, or None for a hook event the phone does not answer."""
    event = hook_input.get("hook_event_name")
    tool = str(hook_input.get("tool_name") or "")
    tool_input = hook_input.get("tool_input") or {}
    session = str(hook_input.get("session_id") or "")
    if event == "PreToolUse" and tool == "AskUserQuestion":
        return _question(session, tool_input, spoken_to)
    # RULE: a question never opens a second prompt as an approval
    if event == "PermissionRequest" and tool != "AskUserQuestion":
        # The folder the session works in and its permission mode, so the bridge can sort the
        # prompt and say why it came.
        return {
            "session_id": session,
            "kind": "approval",
            "tool": tool,
            "input": tool_input,
            "cwd": hook_input.get("cwd"),
            "mode": hook_input.get("permission_mode"),
        }
    return None


def _question(session: str, tool_input: dict[str, Any], spoken_to: str) -> dict[str, Any] | None:
    """A question to show on the phone, or None when it belongs on the screen."""
    # RULE: a call with several questions goes to the screen
    if len(tool_input.get("questions") or []) > 1:
        return None
    # RULE: the hook leaves alone the session the voice is talking to
    if spoken_to and session == spoken_to:
        return None
    return {"session_id": session, "kind": "question", "question": tool_input}


def _ask_phone(
    body: dict[str, Any], bridge: Bridge, timeout: float, missed: Callable[[dict[str, Any], str], None]
) -> dict[str, Any] | None:
    """The phone's answer, or None when nobody is looking, none came in time, or the bridge failed."""
    try:
        opened = bridge.open(body)  # no encoding: the bridge's own call, not a file
    except Exception as failed:
        # RULE: a box that cannot reach the bridge leaves a line in the log
        missed(body, type(failed).__name__)
        return None  # a bridge that is down or broken never stops a session
    prompt_id = str(opened.get("id"))
    try:
        if not opened.get("wait"):
            # RULE: the hook closes a prompt it steps aside from
            bridge.close(prompt_id, "screen")
            return None  # nobody is looking at the phone: the box shows as before
        answer = bridge.wait_for(prompt_id, timeout)
        if answer is None:
            bridge.close(prompt_id, "timeout")
        return answer
    except Exception:
        with contextlib.suppress(Exception):
            bridge.close(prompt_id, "screen")  # the box shows, so the phone stops showing it
        return None


def _question_answer(tool_input: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any]:
    questions = tool_input.get("questions") or [{}]
    chosen = answer.get("answer")
    text = chosen.get("text") if isinstance(chosen, dict) else chosen
    value = ", ".join(text) if isinstance(text, list) else str(text)
    updated = {**tool_input, "answers": {str(questions[0].get("question", "")): value}}
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "updatedInput": updated,
        }
    }


def _approval_answer(answer: dict[str, Any]) -> dict[str, Any]:
    decision: dict[str, Any] = {"behavior": "allow" if answer.get("decision") == "allow" else "deny"}
    if decision["behavior"] == "deny":
        decision["message"] = str(answer.get("reason") or "Refused from the phone.")
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}


class HttpBridge:
    """The bridge's prompts API on this computer."""

    def __init__(self, base: str, token: str) -> None:
        self.base, self.token = base.rstrip("/"), token

    def _call(self, method: str, path: str, body: dict[str, Any] | None, timeout: float) -> tuple[int, Any]:
        """The status and body of one request; a refusal is a status, a broken connection raises."""
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(  # noqa: S310 - always this computer's bridge
            self.base + path,
            data=data,
            method=method,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
                raw = response.read()
                return response.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as refused:
            return refused.code, None

    def open(self, body: dict[str, Any]) -> dict[str, Any]:
        status, opened = self._call("POST", "/api/v1/prompts", body, 5)
        if status != 200 or not isinstance(opened, dict):
            raise OSError(f"the bridge refused the prompt with {status}")
        return opened

    def wait_for(self, prompt_id: str, seconds: float) -> dict[str, Any] | None:
        remaining = seconds
        while remaining > 0:
            chunk = min(remaining, 50)
            status, body = self._call("GET", f"/api/v1/prompts/{prompt_id}/wait?seconds={chunk}", None, chunk + 10)
            # RULE: a prompt the bridge has lost goes back to the screen at once
            if status in (404, 410):
                raise LookupError(f"the bridge no longer knows prompt {prompt_id}")
            # RULE: a wait the bridge refuses goes back to the screen at once
            if status not in (200, 204):
                raise OSError(f"the bridge refused the wait for prompt {prompt_id} with {status}")
            if status == 200 and body:
                return body
            remaining -= chunk
        return None

    def close(self, prompt_id: str, how: str) -> None:
        try:
            self._call("POST", f"/api/v1/prompts/{prompt_id}/close", {"how": how}, 5)
        except (OSError, urllib.error.URLError):
            pass


def _sha(text: Any) -> str:
    return hashlib.sha256(str(text or "").encode()).hexdigest()


#: What each tool's call is hashed by, where the whole input would say too much or too little.
_HASHED: dict[str, Callable[[dict[str, Any], str], list[Any]]] = {
    # RULE: a call's hash covers everything the call would do
    "Bash": lambda g, cwd: [g.get("command"), bool(g.get("dangerouslyDisableSandbox")), cwd],
    "Edit": lambda g, cwd: [
        g.get("file_path"),
        _sha(g.get("old_string")),
        _sha(g.get("new_string")),
        bool(g.get("replace_all")),
    ],
    "Write": lambda g, cwd: [g.get("file_path"), _sha(g.get("content"))],
}


def call_hash(tool: str, given: dict[str, Any], cwd: str = "") -> str:
    """The sha256 of everything a call would do, so a yes for one call fits no other (#413):
    a command with its sandbox flag and the folder it runs in; an edit's path, the text it
    replaces, its new text and whether it replaces every match; a written file's path and
    content; or else the whole input with its keys sorted. The bridge works it out again from
    the transcript, with this same function, and a row needs both to agree."""
    shape = _HASHED.get(tool)
    what: Any = shape(given, cwd) if shape else given
    return hashlib.sha256(json.dumps([tool, what], sort_keys=True).encode()).hexdigest()


def runtime_dir(base: Path | None = None) -> Path | None:
    """The user's own runtime folder, /run/user/<uid>, named from the uid and never from the
    environment: a session may run with no XDG_RUNTIME_DIR, or one pointing elsewhere (#610).
    None unless it is a directory, not a link, owned by that uid and open to nobody else."""
    if sys.platform == "win32" or not hasattr(os, "getuid"):
        return None
    uid = os.getuid()
    folder = (base or RUN_USER) / str(uid)
    try:
        held = folder.lstat()
    except OSError:
        return None
    # RULE: the runtime folder is used only when it is the user's own private directory
    if not stat.S_ISDIR(held.st_mode) or held.st_uid != uid or stat.S_IMODE(held.st_mode) != 0o700:
        return None
    return folder


def record_socket(base: Path | None = None) -> Path | None:
    """Where the bridge takes the hook's records of calls, or None where there is no such place.
    The hook and the bridge both name it here, so the two sides cannot disagree."""
    runtime = runtime_dir(base)
    return runtime / "claude-voice" / "hook.sock" if runtime else None


def claims_socket(base: Path | None = None) -> Path | None:
    """Where a role claims an issue from the bridge, beside the hook's socket, or None where
    there is no such place. The bridge and `cv claim` both name it here."""
    sockets = record_socket(base)
    return sockets.with_name("claims.sock") if sockets else None


def send_record(hook_input: dict[str, Any], path: Path | None) -> bool:
    """Tell the bridge of a call before Claude Code decides it: the session, the call's id, the
    tool and the hash of what it would do. Nothing listening, or any error, sends nothing and
    never delays the call more than a moment; the record lets a refusal reach the owner.

    Whether the call may run: only when the bridge used up the owner's yes for it (#413), after
    the hook trusted that the bridge answered (#611)."""
    record = {
        "session_id": str(hook_input.get("session_id") or ""),
        "tool_use_id": str(hook_input.get("tool_use_id") or ""),
        "tool": str(hook_input.get("tool_name") or ""),
    }
    # RULE: a call without its id or session sends no record
    if path is None or not (record["session_id"] and record["tool_use_id"]):
        return False
    record["hash"] = _hash_of(hook_input)
    return _exchange(record, path, time.monotonic() + RECORD_SECONDS)


def _log_untrusted(record: dict[str, str]) -> None:
    """One line in the unreached log when the bridge offered a grant the hook would not take."""
    unreached({"session_id": record["session_id"], "kind": "record", "tool": record["tool"]}, NOT_TRUSTED)


def _hash_of(hook_input: dict[str, Any]) -> str:
    """The hash of the call in a hook's input, with the folder it runs in."""
    given = hook_input.get("tool_input") or {}
    return call_hash(str(hook_input.get("tool_name") or ""), given, str(hook_input.get("cwd") or ""))


def _exchange(record: dict[str, str], path: Path, deadline: float) -> bool:
    """One record line over the bridge's socket, all of it done by `deadline` (time.monotonic).
    When the bridge answers "grant", the hook checks that the process holding the other end, as
    the kernel names it, is the bridge's own; only then does it send "take". Whether the bridge
    then used up the owner's yes for this call (#611)."""
    if sys.platform == "win32" or not hasattr(socket, "SO_PEERCRED"):
        return False  # no Unix socket there; record_socket() names no place either
    with contextlib.suppress(OSError), socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as line:
        line.settimeout(RECORD_SECONDS)
        line.connect(str(path))
        peer = struct.unpack("3i", line.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]
        line.sendall(json.dumps(record).encode() + b"\n")
        # the bridge answers once the record is in, before the call can be refused
        if line.recv(16) != b"grant\n":
            return False
        # RULE: the hook takes a grant only from the bridge's own process
        trusted = peer > 0 and from_bridge(peer, deadline)
        if not trusted:
            # RULE: a grant the hook does not trust is logged
            _log_untrusted(record)
            return False
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        # RULE: the hook's whole exchange stays inside one deadline
        line.settimeout(left)
        line.sendall(b"take\n")
        return line.recv(16) == b"allow\n"
    return False


def from_bridge(pid: int, deadline: float) -> bool:
    """Whether `pid` is the bridge's own process: the main process systemd runs for its unit.
    The process is read before and after systemd is asked, so a pid that a new process took in
    between is no match. Past `deadline` (time.monotonic) the answer is no."""
    before = _process(pid)
    # RULE: a pid a new process took while systemd was asked is no match
    return before is not None and _main_pid(deadline - time.monotonic()) == pid and _process(pid) == before


def _process(pid: int) -> tuple[str, str] | None:
    """When a process started (stat field 22) and the program it runs; None when it is gone."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
        program = os.readlink(f"/proc/{pid}/exe")
    except OSError:
        return None
    return text[text.rindex(")") + 2 :].split()[19], program


def _main_pid(seconds: float) -> int | None:
    """The pid systemd names as the bridge unit's main process, asked with an environment built
    here, never the session's: a hook has no XDG_RUNTIME_DIR, and a session's own could point
    anywhere. None when there is no time left, no answer in time, or no running main process."""
    runtime = runtime_dir()
    if runtime is None or seconds <= 0:
        return None
    # RULE: systemd is asked with an environment built here, never the session's
    env = {"XDG_RUNTIME_DIR": str(runtime), "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus"}
    command = [SYSTEMCTL, "--user", "show", "--property=MainPID", "--value", UNIT]
    try:
        done = subprocess.run(command, env=env, capture_output=True, timeout=seconds, check=False)  # noqa: S603
    except (OSError, subprocess.SubprocessError):
        return None
    text = done.stdout.decode("ascii", "replace").strip()
    # RULE: a main pid of 0 or one that is not a number names no bridge
    return int(text) if text.isdecimal() and int(text) > 0 else None


def record_call(hook_input: Any) -> bool:
    """Send the bridge the record of a call that is about to be decided. Whether the call may
    run, as the owner's yes for it, used up by the bridge's own process."""
    if isinstance(hook_input, dict) and hook_input.get("hook_event_name") == "PreToolUse":
        return send_record(hook_input, record_socket())
    return False


def spoken_to() -> str:
    """The session the voice is talking to, or nothing: the file the box-refusing hook reads too."""
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    try:
        chosen = json.loads((Path(base) / "voice-bridge" / "target.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(chosen, dict) or chosen.get("kind") != "session":
        return ""
    return str(chosen.get("claude_session_id") or "")


def unreached(body: dict[str, Any], why: str) -> None:
    """Add one line to the log of prompts that never reached the bridge, so they can be counted.

    The line holds the time, the session, the kind of prompt, the tool and why; never the
    input, which may hold a secret. Writing it never stops the hook."""
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    path = Path(base) / "claude-voice" / "hook-unreached.jsonl"
    line = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "session": body.get("session_id"),
        "kind": body.get("kind"),
        "tool": body.get("tool", "AskUserQuestion"),
        # RULE: the log of unreached boxes never holds their input
        "why": why,
    }
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        # RULE: the log of unreached boxes keeps two files at most
        if path.is_file() and path.stat().st_size > UNREACHED_BYTES:
            os.replace(path, path.with_name(path.name + ".1"))
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as log:
            log.write(json.dumps(line) + "\n")


def _token() -> str:
    token = os.environ.get("CLAUDE_VOICE_TOKEN", "")
    if token:
        return token
    try:
        for line in ENV_FILE.expanduser().read_text(encoding="utf-8").splitlines():
            if line.startswith("CLAUDE_VOICE_TOKEN="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def settings_entries(python: str = "python3") -> dict[str, list[dict[str, Any]]]:
    """The hook entries for the owner's Claude Code settings. The hook runs as its own file,
    with the standard library only, so no installed package or link to one is loaded."""
    # RULE: the phone hook runs isolated from the sessions folder
    command = shlex.join([python, "-I", "-S", str(Path(__file__).resolve())])
    hook = {"type": "command", "command": command, "timeout": TIMEOUT + 30}
    return {
        # every call, so a refused one can reach the owner; a question also goes to the phone
        "PreToolUse": [{"matcher": "*", "hooks": [hook]}],
        "PermissionRequest": [{"matcher": "*", "hooks": [dict(hook)]}],
    }


def _ours(hook: dict[str, Any]) -> bool:
    """Whether a settings hook entry is a phone hook line, with any Python and any flags,
    run as a module or as its own file from any checkout."""
    words = str(hook.get("command") or "").split()
    last = words[-1].strip("'\"").replace("\\", "/") if words else ""
    return words[-2:] == ["-m", "claude_voice.phone_hook"] or last.endswith("/claude_voice/phone_hook.py")


def _without_ours(matchers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """An event's matcher groups with every phone hook line taken out, and any group left empty.

    An earlier phone hook line, from another venv or an older version, gives way to the new one.
    """
    # RULE: installing the hook again replaces an older phone hook line
    kept = [{**m, "hooks": [h for h in m.get("hooks", []) if not _ours(h)]} for m in matchers]
    return [m for m in kept if m["hooks"]]


def install(settings: Path, python: str) -> None:
    """Add the hook to a Claude Code settings file, keeping every other setting and hook.
    Running it again changes nothing; the file as it was is kept beside it as .bak."""
    try:
        current = json.loads(settings.read_text(encoding="utf-8")) if settings.exists() else {}
    except ValueError as exc:
        raise SystemExit(f"{settings} is not valid JSON; fix it first: {exc}") from None
    if settings.exists():
        settings.with_name(settings.name + ".bak").write_text(settings.read_text(encoding="utf-8"), encoding="utf-8")
    hooks = current.setdefault("hooks", {})
    for event, entries in settings_entries(python).items():
        hooks[event] = _without_ours(hooks.get(event, [])) + entries
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")


def _install_here() -> int:
    """`--install [settings file]`: the hook in the owner's settings, or in the file named."""
    target = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("~/.claude/settings.json").expanduser()
    # RULE: the phone hook is installed only from a main checkout
    if why := _not_from_a_main_checkout(Path(__file__).resolve()):
        raise SystemExit(why)
    install(target, "python3")
    print(f"Installed the phone hook in {target}")
    return 0


def _not_from_a_main_checkout(hook: Path) -> str | None:
    """Why the hook may not be installed from where it lies, or None from a main checkout.

    The owner's rules guard the hook in a clone's own folder, not in a linked worktree, which a
    session may change; the hook then runs as the owner. So a linked worktree names the command
    for its main checkout instead."""
    root = hook.parents[2]
    git = root / ".git"
    if git.is_dir():
        return None
    if git.is_file():
        line = git.read_text(encoding="utf-8").strip()
        if line.startswith("gitdir:"):
            main = Path(line.removeprefix("gitdir:").strip()).parents[2]
            again = shlex.join(["python3", "-I", "-S", str(main / hook.relative_to(root)), "--install"])
            return f"{hook} is in a linked worktree, which a session may change; run instead:\n  {again}"
    return f"{hook} is not in a git checkout; install it from your clone of claude-voice"


def main() -> int:
    if sys.argv[1:2] == ["--install"]:
        return _install_here()
    try:
        hook_input = json.load(sys.stdin)
    except ValueError:
        return 0
    if record_call(hook_input):
        sys.stdout.write(json.dumps(ALLOW))
        return 0
    token = _token()
    if not token:
        # RULE: a box the hook has no token for leaves a line in the log
        if (body := _prompt(hook_input, "")) is not None:
            unreached(body, "no token")
        return 0
    port = os.environ.get("CLAUDE_VOICE_PORT", "8811")
    bridge = HttpBridge(f"http://127.0.0.1:{port}", token)
    out = handle(hook_input, bridge, spoken_to=spoken_to(), missed=unreached)
    if out:
        sys.stdout.write(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
