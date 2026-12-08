"""The doctor: which of the bridge's dependencies are missing, what each costs, and the fix.

Only signing in to Claude Code is required; without the rest the bridge still runs,
but loses something the check names in `affects`. A contribute session needs more,
and does not start without it (`before_role`).

Everything the doctor asks of the computer goes through a `Host`, so the checks are
the same in the tests and for real. Nothing here prints a secret.
"""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from . import procs
from .config import STATE_DIR

STATUSLINE_FILE = "statusline"  # a folder of one file per session
STATUSLINE_FRESH = 6 * 3600
#: The owner's own Claude Code settings, whose `model` governs terminal sessions.
CLAUDE_SETTINGS = Path("~/.claude/settings.json")


def _own_model(settings: Path) -> str | None:
    try:
        model = json.loads(settings.expanduser().read_text(encoding="utf-8")).get("model")
    except (OSError, ValueError, AttributeError):
        return None
    return model if isinstance(model, str) and model else None


def model_drift(bridge_model: str | None, settings: Path = CLAUDE_SETTINGS) -> dict[str, Any]:
    """Whether the bridge's model for roles and Claude Code's own model differ. Only read."""
    own = _own_model(settings)
    # RULE: a bridge model that differs from the claude code model is named
    drift = bridge_model is not None and own is not None and own != bridge_model
    return check(
        "model_drift",
        "One model for roles and terminal sessions",
        not drift,
        f"roles start on {bridge_model}, terminal sessions on {own}" if drift else "no two models disagree",
        affects="which model a role runs on compared with your own sessions",
        fix="Set [sessions] model or your Claude Code model so they match; nothing is changed for you",
    )


class Host(Protocol):
    def which(self, name: str) -> str | None: ...
    def run(self, *command: str) -> tuple[int, str]: ...
    def login(self) -> tuple[bool, str]: ...
    def trusted(self, folder: Path) -> bool: ...


class RealHost:
    """This computer."""

    def which(self, name: str) -> str | None:
        return procs.find(name)

    def run(self, *command: str) -> tuple[int, str]:
        path = self.which(command[0])
        if not path:
            return 127, ""
        try:
            out = subprocess.run([path, *command[1:]], capture_output=True, text=True, timeout=20, check=False)
        except (OSError, subprocess.SubprocessError):
            return 1, ""
        return out.returncode, out.stdout

    def login(self) -> tuple[bool, str]:
        from .cli import claude_code_login

        return claude_code_login()

    def trusted(self, folder: Path) -> bool:
        """Whether Claude Code has been told it may work in `folder` (its trust question)."""
        try:
            config = json.loads(Path("~/.claude.json").expanduser().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        project = (config.get("projects") or {}).get(str(folder.resolve())) or {}
        return bool(project.get("hasTrustDialogAccepted"))


def check(
    id: str,
    title: str,
    ok: bool,
    detail: str,
    *,
    required: bool = False,
    affects: str = "",
    fix: str = "",
    fix_url: str | None = None,
) -> dict[str, Any]:
    return {
        "id": id,
        "title": title,
        "ok": ok,
        "required": required,
        "affects": affects,
        "detail": detail,
        "fix": "" if ok else fix,
        "fix_url": None if ok else fix_url,
    }


def _tool(host: Host, name: str, title: str, affects: str, fix: str, url: str) -> dict[str, Any]:
    found = host.which(name)
    return check(
        name,
        title,
        bool(found),
        f"{name} is at {found}" if found else f"{name} is not installed",
        affects=affects,
        fix=fix,
        fix_url=url,
    )


def _git(host: Host, affects: str) -> dict[str, Any]:
    return _tool(host, "git", "Git", affects, "Install git with your package manager", "https://git-scm.com/downloads")


def _uv(host: Host, affects: str) -> dict[str, Any]:
    fix = "curl -LsSf https://astral.sh/uv/install.sh | sh"
    return _tool(host, "uv", "uv", affects, fix, "https://docs.astral.sh/uv/")


def _gh(host: Host) -> dict[str, Any]:
    affects = "pull requests on the cards, and the contribute session"
    if not host.which("gh"):
        return check(
            "gh",
            "GitHub CLI",
            False,
            "gh is not installed",
            affects=affects,
            fix="Install it from https://cli.github.com, then run: gh auth login",
            fix_url="https://cli.github.com",
        )
    code, _ = host.run("gh", "auth", "status")
    return check(
        "gh",
        "GitHub CLI",
        code == 0,
        "gh is installed and signed in" if code == 0 else "gh is installed but not signed in",
        affects=affects,
        fix="gh auth login",
        fix_url="https://cli.github.com/manual/gh_auth_login",
    )


def _tailscale(host: Host) -> dict[str, Any]:
    affects = "reaching the bridge from the phone"
    if not host.which("tailscale"):
        return check(
            "tailscale",
            "Tailscale",
            False,
            "tailscale is not installed",
            affects=affects,
            fix="Install Tailscale and sign in: https://tailscale.com/download",
            fix_url="https://tailscale.com/download",
        )
    code, out = host.run("tailscale", "status", "--json")
    try:
        state = json.loads(out).get("BackendState") if code == 0 else None
    except ValueError:
        state = None
    return check(
        "tailscale",
        "Tailscale",
        state == "Running",
        f"Tailscale is {state or 'not answering'}",
        affects=affects,
        fix="sudo tailscale up",
        fix_url="https://tailscale.com/kb/1080/cli",
    )


def _serve_status(host: Host) -> dict[str, Any]:
    """What `tailscale serve` says it serves, or nothing when it cannot be read."""
    code, out = host.run("tailscale", "serve", "status", "--json")
    try:
        return json.loads(out) if code == 0 and out.strip() else {}
    except ValueError:
        return {}


def _web_ports(status: dict[str, Any], port: int, funnel: set[str]) -> list[str]:
    """The web ports, answered only by name, that lead to the bridge and Funnel does not open."""
    return [
        hostport
        for hostport, web in (status.get("Web") or {}).items()
        if hostport not in funnel
        and any(f"127.0.0.1:{port}" in str(h.get("Proxy", "")) for h in (web.get("Handlers") or {}).values())
    ]


def _tcp_ports(status: dict[str, Any], port: int, funnel: set[str]) -> list[str]:
    """The plain TCP forwards, which answer by address too, that lead to the bridge off Funnel."""
    funnel_ports = {h.rsplit(":", 1)[-1] for h in funnel}
    return [
        f"tcp port {listen}"
        for listen, tcp in (status.get("TCP") or {}).items()
        if str((tcp or {}).get("TCPForward", "")).endswith(f":{port}") and listen not in funnel_ports
    ]


LOOPBACK_NAMES = ("127.0.0.1", "localhost", "::1")


def _leads_to(target: str, port: int) -> bool:
    """Whether a forward's target, written any way Tailscale takes, is this computer's `port`."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(target if "://" in target else f"tcp://{target}")
        return parts.hostname in LOOPBACK_NAMES and parts.port == port
    except ValueError:
        return False


def _forward(where: str, kind: str, listen: str, port: int) -> dict[str, str]:
    command = "funnel" if kind == "funnel" else "serve"
    flag = "--tcp" if kind == "tcp" else "--https"
    return {
        "detail": f"The local port {port} is forwarded to the tailnet at {where}",
        "fix": f"Remove that forward with `tailscale {command} {flag}={listen} off`.",
    }


def local_port_forwards(status: dict[str, Any], port: int) -> list[dict[str, str]]:
    """Every forward Tailscale serves that leads to the local port, with the step that removes it."""
    return _tcp_forwards(status, port) + _web_forwards(status, port)


def _tcp_forwards(status: dict[str, Any], port: int) -> list[dict[str, str]]:
    """Each plain TCP forward Tailscale serves that leads to `port`."""
    found = []
    for listen, tcp in (status.get("TCP") or {}).items():
        # RULE: any forward of the local port fails the check
        if _leads_to(str((tcp or {}).get("TCPForward", "")), port):
            found.append(_forward(f"tcp port {listen}", "tcp", listen, port))
    return found


def _web_forwards(status: dict[str, Any], port: int) -> list[dict[str, str]]:
    """Each web or Funnel address Tailscale serves with a handler that leads to `port`."""
    found = []
    funnel = set((status.get("AllowFunnel") or {}).keys())
    for hostport, web in (status.get("Web") or {}).items():
        if _handler_leads_to(web, port):
            kind = "funnel" if hostport in funnel else "web"
            found.append(_forward(hostport, kind, hostport.rsplit(":", 1)[-1], port))
    return found


def _handler_leads_to(web: dict[str, Any] | None, port: int) -> bool:
    """Whether any handler of one served web address proxies to `port`."""
    handlers = (web or {}).get("Handlers") or {}
    return any(_leads_to(str((h or {}).get("Proxy", "")), port) for h in handlers.values())


def serve_status() -> dict[str, Any]:
    """What `tailscale serve` says it serves on this computer, or nothing when it cannot say."""
    return _serve_status(RealHost())


def _tailnet_port(host: Host, port: int) -> dict[str, Any]:
    """A `tailscale serve` port, not open to Funnel, that leads to this bridge."""
    fix = (
        f"By name: tailscale serve --bg --https=8814 http://127.0.0.1:{port} ; "
        f"by address (when the phone cannot look the name up): tailscale serve --bg --tcp=8813 tcp://127.0.0.1:{port}"
    )
    affects = "the companion app on the phone"
    if not host.which("tailscale"):
        return check("tailnet_port", "Tailnet-only port", False, "tailscale is not installed", affects=affects, fix=fix)
    status = _serve_status(host)
    funnel = set((status.get("AllowFunnel") or {}).keys())
    ours = _web_ports(status, port, funnel) + _tcp_ports(status, port, funnel)
    return check(
        "tailnet_port",
        "Tailnet-only port",
        bool(ours),
        f"the bridge is served on the tailnet at {', '.join(sorted(ours))}"
        if ours
        else "no tailnet-only tailscale serve port leads to the bridge",
        affects=affects,
        fix=fix,
        fix_url="https://tailscale.com/kb/1312/serve",
    )


def _statusline(state_dir: Path) -> dict[str, Any]:
    path = state_dir.expanduser() / STATUSLINE_FILE
    try:
        newest = max((p.stat().st_mtime for p in path.glob("*.json")), default=None) if path.is_dir() else None
    except OSError:
        newest = None
    age = time.time() - newest if newest is not None else None
    fresh = age is not None and age < STATUSLINE_FRESH
    return check(
        "statusline",
        "Status line figures",
        fresh,
        "the status line wrote its figures lately"
        if fresh
        else f"{path} is missing"
        if age is None
        else f"{path} has not been written for {round(age / 3600)} hours",
        affects="the plan's five-hour and weekly bars, and how full each session is",
        fix=f"Make your Claude Code status line script also write its input to {path}/<session id>.json "
        "(see docs/event-api.md, Usage)",
        fix_url="https://code.claude.com/docs/en/statusline",
    )


def _session_hook(host: Host) -> dict[str, Any]:
    """Whether the hook that asks before a recursive remove in a repository starts and answers."""
    from . import session_hook

    python = host.which("python3")
    if python is None:
        return session_hook.self_check([], run=_never_runs)
    return session_hook.self_check([python, "-I", session_hook.__file__])


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def start_file_place(folder: Path) -> dict[str, Any]:
    """Whether the start file the clone's written session hook names lies where both hooks may be
    loaded from, judged by the very function the hooks run. It reads the path the settings start,
    never the file this bridge imported, since the two can differ."""
    from . import hook_entry, permissions

    try:
        settings = permissions._read(folder / permissions.SETTINGS)
    except (permissions.PermissionsError, OSError) as exc:
        # RULE: the doctor names clone settings it cannot read as what they are
        return check(
            "start_file_place",
            "The hooks' start file lies in a real folder",
            False,
            f"{folder}'s settings can't be read, so no session hook is known there: {exc}",
            affects="every session in that folder: its settings may start no hook, or the wrong one",
            fix=f"Make {folder / permissions.SETTINGS} valid JSON again, then run `claude-voice permissions`",
        )
    # RULE: the doctor names a session hook slot that starts another hook
    if kind := permissions.misplaced_hook(settings):
        return check(
            "start_file_place",
            "The hooks' start file lies in a real folder",
            False,
            f"{folder}'s settings start the {hook_entry.HOOKS[kind]} where only the session hook belongs",
            affects="every command a session runs there is judged by the wrong hook",
            fix="Remove that hook from .claude/settings.json, then run `claude-voice permissions`",
        )
    start = hook_entry.start_path(permissions.written_hook(settings) or "", "session")
    why = hook_entry.unsafe_place(start) if start else None
    # RULE: the doctor names a start file under a link or a linked worktree
    ok = why is None
    return check(
        "start_file_place",
        "The hooks' start file lies in a real folder",
        ok,
        f"{start or 'no start file'} is written in {folder}'s session hook"
        if ok
        else f"both hooks would refuse every command ({why})",
        affects="every shell command a session runs: both hooks refuse each one",
        fix=_capital(hook_entry.place_fix(why or "")),
    )


#: How many crash refusals of the safety hooks within the window make the doctor flag them.
HOOK_CRASHES_FLAGGED = 3
HOOK_CRASH_WINDOW = timedelta(hours=1)


def hook_crashes(state_dir: Path) -> dict[str, Any]:
    """Whether the safety hooks keep failing: each failure refused a command and left a line
    in the box log, so a run of them means sessions are being refused for no rule at all."""
    from . import boxes

    hooks = boxes.crashed_hooks(state_dir.expanduser() / boxes.LOG.name, datetime.now(UTC) - HOOK_CRASH_WINDOW)
    found = sum(hooks.values())
    # RULE: three hook crashes in an hour are flagged with the next step
    ok = found < HOOK_CRASHES_FLAGGED
    # RULE: the doctor names each safety hook that failed
    named = ", ".join(f"{hook} {count}" for hook, count in sorted(hooks.items()))
    return check(
        "hook_crashes",
        "No safety hook is failing",
        ok,
        f"the safety hooks failed and refused {found} commands in the last hour" + (f" ({named})" if named else ""),
        affects="every session's shell commands: each one the failing hook checks is refused",
        fix="A safety hook is failing; check the bridge log and tell the manager",
    )


def _never_runs(*args: Any, **kwargs: Any) -> Any:
    raise OSError("python3 is not installed")


def _approver_left(state_dir: Path, roles: Iterable[str]) -> dict[str, Any]:
    """Whether anything of the retired approver is still on disk. Nothing reads it, so it is only named."""
    folder = state_dir.expanduser() / "approver"
    left = [f"the folder {folder}"] if folder.exists() else []
    left += ["the [roles.approver] table in the roles file"] if "approver" in roles else []
    return check(
        "approver_left",
        "Nothing left of the retired approver",
        not left,
        # RULE: what is left of the retired approver is named for the owner
        "nothing of the approver is left" if not left else "still there, and read by nothing: " + "; ".join(left),
        affects="nothing: the approver is retired, and the bridge reads none of it",
        fix="Remove " + " and ".join(left) + ", and the role:approver setting with it if the bridge lists one",
    )


def unrecorded_builders(running: Iterable[tuple[str, str]], launched: set[str]) -> dict[str, Any]:
    """Whether each running builder session, given as (session id, role name), was started by
    the bridge as its role. One that was not has no role record, so the claims door refuses it."""
    # RULE: a running builder the bridge did not start as its role is named for the owner
    missing = sorted({name for sid, name in running if sid not in launched})
    return check(
        "builders_recorded",
        "Every running builder has a role record",
        not missing,
        "every running builder was started as its role"
        if not missing
        else "; ".join(f"builder role {name} runs with no role record" for name in missing),
        affects="claiming an issue: the bridge refuses a claim from a builder it did not start",
        fix="Close that session, then start it again by its role: start_role, or cv up",
    )


def _role_clone(role: dict[str, Any]) -> tuple[Path | None, dict[str, Any]]:
    from .roles import folder_for

    try:
        folder = folder_for(role)
    except LookupError as exc:
        return None, check(
            "role_clone",
            "Your clone of claude-voice",
            False,
            str(exc),
            required=True,
            affects="the contribute session",
            fix="git clone https://github.com/roykollensvendsen/claude-voice",
        )
    is_git = (folder / ".git").exists()
    return folder, check(
        "role_clone",
        "Your clone of claude-voice",
        is_git,
        f"{folder} is a git clone" if is_git else f"{folder} is not a git clone",
        required=True,
        affects="the contribute session",
        fix=f"git clone https://github.com/{role.get('upstream', '')} {folder}",
    )


def _role_trust(host: Host, folder: Path) -> dict[str, Any]:
    ok = host.trusted(folder)
    return check(
        "role_trust",
        "Claude Code trusts the clone",
        ok,
        f"Claude Code may work in {folder}" if ok else f"Claude Code has not been allowed to work in {folder}",
        required=True,
        affects="the contribute session",
        fix=f"cd {folder} && claude, then answer yes when it asks whether to trust the folder",
    )


def examine(
    host: Host,
    role: dict[str, Any] | None,
    state_dir: Path = STATE_DIR,
    port: int = 8811,
    roles: Iterable[str] = (),
    model: str | None = None,
) -> dict[str, Any]:
    """Every check, the required ones first. `model` is the bridge's [sessions] model."""
    signed_in, detail = host.login()
    checks = [
        check(
            "claude_signed_in",
            "Claude Code signed in",
            signed_in,
            detail,
            required=True,
            affects="everything: no session can work",
            fix="Run `claude`, type /login and sign in with your Claude account",
            fix_url="https://code.claude.com/docs/en/setup",
        ),
        _git(host, "git status on the cards, and the contribute session"),
        _gh(host),
        _uv(host, "updating claude-voice, and running its tests"),
        _tailscale(host),
        _tailnet_port(host, port),
        _statusline(state_dir),
        _session_hook(host),
        hook_crashes(state_dir),
        _approver_left(state_dir, roles),
        model_drift(model),
    ]
    if role is not None:
        folder, clone = _role_clone(role)
        checks.append({**clone, "required": False})
        if folder is not None:
            checks.append({**_role_trust(host, folder), "required": False})
            checks.append(start_file_place(folder))
    return {
        "ready": all(c["ok"] for c in checks if c["required"]),
        "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "checks": checks,
    }


def before_role(host: Host, role: dict[str, Any]) -> list[dict[str, Any]]:
    """What stops a contribute session from working: nothing means it may start."""
    needed = [_git(host, "the contribute session"), _gh(host), _uv(host, "the contribute session's tests")]
    folder, clone = _role_clone(role)
    needed.append(clone)
    if folder is not None and clone["ok"]:
        needed.append(_role_trust(host, folder))
    return [c for c in needed if not c["ok"]]
