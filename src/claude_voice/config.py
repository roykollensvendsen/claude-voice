"""Where the project's repositories are: on GitHub, and as clones on this computer.

One file, ``~/.config/claude-voice/config.toml`` (or CLAUDE_VOICE_CONFIG), so someone
else can install the bridge, or contribute to it, with their clones wherever they keep
them and from a fork. Every setting has a default, worked out from the clone the bridge
runs from, so the file is only needed to change something:

    voice_instructions_file = "~/.config/claude-voice/voice-instructions.md"  # your own rules for the voice;
                                                # at the top, before any [table]; default: none
    profile = "~/.config/claude-voice/profile.toml"  # your own profile over the default one; also at
                                                # the top; default: none (docs/setup.md)
    personal_terms_file = "~/.config/your-terms"  # words a session's issue must never hold, one per
                                                # line; at the top; default: none, so every issue asks

    [repos]
    claude_voice = "roykollensvendsen/claude-voice"        # the project, on GitHub
    claude_voice_ui = "roykollensvendsen/claude-voice-ui"
    claude_voice_mobile = "roykollensvendsen/claude-voice-mobile"  # the phone app
    fork = "you/claude-voice"                               # your fork, if you have one

    [paths]
    claude_voice = "~/src/claude-voice"         # default: the clone the bridge runs from
    claude_voice_ui = "~/src/claude-voice-ui"   # default: next to it
    ui_dist = "~/src/claude-voice-ui/dist"      # default: inside it; CLAUDE_VOICE_UI_DIR wins
    contribute = "~/src/claude-voice"           # the contribute session's clone; default: claude_voice
    claude_voice_mobile = "~/src/claude-voice-mobile"  # the phone app's clone; default: next to it

    [sessions]
    remote_control = true                       # a session the bridge starts is reachable from the Claude app
    launch = "terminal"                         # or "background": where a started session runs
    terminal_command = "kitty --directory {cwd}"  # default: the first of gnome-terminal, kgx, konsole, xterm
    model = "claude-opus-5-5"                   # the full model id start_role starts roles on; default: none passed

    [work]
    board_url = "https://github.com/users/you/projects/1"  # the board the work page links to;
                                                # https only; default: no link

    [budgets]                                   # seconds each client is answered within
    claude_app = 8                              # the Claude app drops a call after about 30 s
    voice_app = 120
    default = 60

    [stalled_prompt]                            # a question left waiting while nobody is at the laptop
    enabled = true                              # whether the bridge says so (docs/event-api.md)
    after_min = 5                               # minutes it waits first

    [stuck]                                     # a session that can't ask, stuck (#414)
    enabled = true
    wait_s = 90                                 # seconds waiting before it counts as a question
    refusals = 3                                # the same call refused this many times...
    refusal_window_min = 10                     # ...within this many minutes
    quiet_min = 10                              # minutes busy with nothing new in its conversation

    [voice]                                     # the voice call's own tools (#405)
    dispatcher = true                           # false drops use_read_tool from the list

    [features]                                  # groups of the bridge switched off (ADR-CV-029)
    off = ["plugins"]                           # default: none; off wins over every key above,
                                                # and a safeguard cannot be named here

    [refused]                                   # a refused call, run once (docs/event-api.md)
    yes_from_phone = false                      # whether the page's yes is taken; on only once the
                                                # phone app shows every field of the call
"""

from __future__ import annotations

import os
import re
import subprocess
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from logging import getLogger
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import connect, features

log = getLogger(__name__)
FILE = Path("~/.config/claude-voice/config.toml")
STATE_DIR = Path("~/.local/state/claude-voice")  # what the bridge keeps between runs
#: Said under every message the voice carries, so the session words its answer for the person
#: listening and puts it where the voice reads it: a separate SendMessage can reach a relay that
#: no longer listens. The manager's check of a spoken yes strips it again (decisions.py).
READ_BY_VOICE = (
    "Your reply is read by the voice. Answer first, in this turn's reply text, and keep this "
    "turn short; never send the answer by SendMessage. Other work goes in a later turn."
)
REPO = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")
UPSTREAM = "roykollensvendsen/claude-voice"
UPSTREAM_UI = "roykollensvendsen/claude-voice-ui"
UPSTREAM_MOBILE = "roykollensvendsen/claude-voice-mobile"
LAUNCHES = ("terminal", "background")


class ConfigError(ValueError):
    pass


@dataclass
class Repos:
    claude_voice: str = UPSTREAM
    claude_voice_ui: str = UPSTREAM_UI
    claude_voice_mobile: str = UPSTREAM_MOBILE
    fork: str | None = None


@dataclass
class Paths:
    claude_voice: Path | None
    claude_voice_ui: Path | None
    ui_dist: Path | None
    contribute: Path | None
    claude_voice_mobile: Path | None = None


@dataclass
class Sessions:
    remote_control: bool = True
    launch: str = "terminal"
    terminal_command: str | None = None
    model: str | None = None  # the full model id the bridge starts roles on; None passes none (#609)
    max_workers: int | None = None  # how many Claude Code sessions may run before a builder start is refused


#: A full model id, such as claude-opus-5-5. An alias ("opus") names other models over time.
#: The one suffix allowed, [1m], picks the context size of that same model, so it is kept on purpose.
MODEL_ID = re.compile(r"claude(?:-[a-z0-9]+)*-[0-9]+(?:-[a-z0-9]+)*(?:\[1m\])?")


PLUGIN_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")


@dataclass
class PluginSpec:
    """Another local MCP server whose approved tools the voice may call through the bridge."""

    name: str
    command: str
    args: list[str]
    cwd: str
    tools: list[str]
    timeout: float = 30.0
    branch: str = "main"  # the branch its checkout follows; a voice approval needs it level with this


def _plugins(raw: Any, home: str) -> list[PluginSpec]:
    return [plugin_spec(str(name), body, home) for name, body in (raw or {}).items()]


def plugin_spec(name: str, body: Any, home: str) -> PluginSpec:
    """One [plugins.<name>] table as the bridge reads it, or ConfigError."""
    body = body if isinstance(body, dict) else {}
    tools = body.get("tools")
    # RULE: a plugin without a command or any allowed tool is refused
    if not PLUGIN_NAME.fullmatch(name) or not body.get("command") or not body.get("cwd") or not tools:
        raise ConfigError(f"[plugins.{name}] needs a lowercase name, a command, a cwd and at least one tool")
    return PluginSpec(
        name=name,
        command=str(body["command"]),
        args=[str(a) for a in body.get("args") or []],
        cwd=str(_path(body["cwd"], home)),
        tools=[str(t) for t in tools],
        timeout=float(body.get("timeout", 30.0)),
        branch=str(body.get("branch") or "main"),
    )


MACHINE_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")


@dataclass
class MachineSpec:
    """Another of the owner's machines, running `claude-voice agent`, reached over the tailnet."""

    name: str
    address: str
    port: int = 8812
    timeout: float = 30.0


def _machines(raw: Any) -> list[MachineSpec]:
    from . import tailnet

    out = []
    for name, body in (raw or {}).items():
        body = body if isinstance(body, dict) else {}
        port = body.get("port", 8812)
        whole = isinstance(port, int) and not isinstance(port, bool)
        # RULE: a machine without a tailnet address is refused
        if not (MACHINE_NAME.fullmatch(str(name)) and tailnet.on_tailnet(str(body.get("address", ""))) and whole):
            raise ConfigError(f"[machines.{name}] needs a lowercase name and a tailnet address, such as 100.64.0.2")
        out.append(MachineSpec(str(name), str(body["address"]), port, float(body.get("timeout", 30.0))))
    return out


def _agent(raw: dict[str, Any] | None, home: str) -> tuple[bool, Path]:
    raw = raw or {}
    sessions = raw.get("sessions", False)
    if not isinstance(sessions, bool):
        raise ConfigError(f"[agent] sessions = {sessions!r} is not true or false")
    return sessions, _path(raw.get("root"), home) or Path(home)


BUDGETS = {"claude_app": 8.0, "voice_app": 120.0, "default": 60.0}


class Budgets:
    """How long each client is answered within, in seconds: the Claude app drops a tool call
    after about 30 seconds, counted from before a reconnect, so it gets well under a third of
    that, with room for its own round trip. The voice app waits longer. Slow work goes on in
    the background."""

    def __init__(self, seconds: Mapping[str, float] | None = None) -> None:
        self._seconds = {**BUDGETS, **(seconds or {})}

    def seconds(self, client: str) -> float:
        return self._seconds.get(client, self._seconds["default"])


def _budgets(raw: dict[str, Any] | None) -> Budgets:
    raw = raw or {}
    for key, value in raw.items():
        # RULE: a time budget that is not a positive number is refused
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise ConfigError(f"[budgets] {key} = {value!r} is not a positive number of seconds")
    return Budgets({k: float(v) for k, v in raw.items()})


@dataclass(frozen=True)
class StalledPrompt:
    """Whether the bridge speaks up about a question left waiting, and after how long."""

    enabled: bool = True
    after_min: float = 5


def _stalled_prompt(raw: dict[str, Any] | None) -> StalledPrompt:
    raw = raw or {}
    enabled, after = raw.get("enabled", True), raw.get("after_min", 5)
    if not isinstance(enabled, bool):
        raise ConfigError(f"[stalled_prompt] enabled = {enabled!r} is not true or false")
    # RULE: a wait for a stalled prompt that is not a positive number is refused
    if isinstance(after, bool) or not isinstance(after, (int, float)) or after <= 0:
        raise ConfigError(f"[stalled_prompt] after_min = {after!r} is not a positive number of minutes")
    return StalledPrompt(enabled, after)


@dataclass(frozen=True)
class Stuck:
    """Whether the bridge says a session that can't ask is stuck, and its three thresholds."""

    enabled: bool = True
    wait_s: float = 90
    refusals: int = 3
    refusal_window_min: float = 10
    quiet_min: float = 10

    def limits(self) -> Any:
        """The thresholds as stuck.Limits; imported here, so the settings import nothing of the bridge."""
        from .stuck import Limits

        return Limits(self.wait_s, self.refusals, self.refusal_window_min, self.quiet_min)


def _positive(name: str, value: Any, whole: bool = False) -> None:
    number = isinstance(value, int | float) and not isinstance(value, bool) and not (whole and isinstance(value, float))
    # RULE: a stuck setting that is not a positive number is refused
    if not number or value <= 0:
        kind = "whole number" if whole else "number"
        raise ConfigError(f"[stuck] {name} = {value!r} is not a positive {kind}")


def _stuck(raw: dict[str, Any] | None) -> Stuck:
    raw = raw or {}
    default = Stuck()
    enabled = raw.get("enabled", default.enabled)
    if not isinstance(enabled, bool):
        raise ConfigError(f"[stuck] enabled = {enabled!r} is not true or false")
    values = {name: raw.get(name, getattr(default, name)) for name in ("wait_s", "refusal_window_min", "quiet_min")}
    for name, value in values.items():
        _positive(name, value)
    refusals = raw.get("refusals", default.refusals)
    _positive("refusals", refusals, whole=True)
    return Stuck(enabled, values["wait_s"], refusals, values["refusal_window_min"], values["quiet_min"])


@dataclass(frozen=True)
class Voice:
    """The voice call's own tools: whether use_read_tool is offered. Off only narrows."""

    dispatcher: bool = True


def _voice(raw: dict[str, Any] | None) -> Voice:
    dispatcher = (raw or {}).get("dispatcher", Voice.dispatcher)
    # RULE: a voice dispatcher that is not true or false is refused
    if not isinstance(dispatcher, bool):
        raise ConfigError(f"[voice] dispatcher = {dispatcher!r} is not true or false")
    return Voice(dispatcher)


def _features_off(raw: Any) -> frozenset[str]:
    """[features] off: the groups the owner switched off (ADR-CV-029). Only switching off can
    be written here, so anything else stops the bridge at start with the reason."""
    if raw is None:
        return frozenset()
    if not isinstance(raw, dict):
        raise ConfigError("[features] is not a table; write [features] and off = [...] under it")
    # RULE: features takes only the key off
    for key in raw.keys() - {"off"}:
        raise ConfigError(f"[features] {key} is not a setting; the only key is off, a list of groups to switch off")
    off = raw.get("off", [])
    # RULE: features off is a list of names
    if not isinstance(off, list) or not all(isinstance(name, str) for name in off):
        raise ConfigError(f"[features] off = {off!r} is not a list of group names")
    known = features.groups()
    for name in off:
        # RULE: a safeguard named in features off stops the bridge
        if name in features.SAFEGUARDS:
            raise ConfigError(
                f"[features] off names {name!r}, {features.SAFEGUARDS[name]}: "
                "it is a safeguard and cannot be switched off"
            )
        # RULE: an unknown group in features off stops the bridge naming the known ones
        if name not in known:
            raise ConfigError(f"[features] off names {name!r}, which is not a group; the groups are {', '.join(known)}")
    return frozenset(off)  # Config adds the groups these take with them


def _refused_yes(raw: Any) -> bool:
    """[refused] yes_from_phone: whether the page's yes for a refused call is taken. Off unless
    the owner turns it on, since a yes is fair only from a screen that shows the whole call."""
    value = raw.get("yes_from_phone", False) if isinstance(raw, dict) else False
    if not isinstance(value, bool):
        raise ConfigError(f"[refused] yes_from_phone = {value!r} is not true or false")
    return value


@dataclass
class Config:
    repos: Repos
    paths: Paths
    file: Path | None
    sessions: Sessions = field(default_factory=Sessions)
    budgets: Budgets = field(default_factory=Budgets)
    plugins: list[PluginSpec] = field(default_factory=list)
    machines: list[MachineSpec] = field(default_factory=list)
    agent_sessions: bool = False  # on another machine: whether its agent offers its sessions
    agent_root: Path = field(default_factory=Path.home)  # where that agent starts sessions
    voice_instructions_file: Path | None = None  # the owner's own rules, added to the voice's instructions
    profile: Path | None = None  # the user's own profile, laid over the default (docs/setup.md)
    personal_terms_file: Path | None = None  # words an issue a session files must never hold
    activity_orgs: tuple[str, ...] = ()  # the programmes the activity view reads (docs/activity.md)
    activity_phone_orgs: tuple[str, ...] = ()  # of those, the ones served beyond this computer
    board_url: str | None = None  # [work] board_url: the project board the work page links to
    stalled_prompt: StalledPrompt = field(default_factory=StalledPrompt)
    stuck: Stuck = field(default_factory=Stuck)
    voice: Voice = field(default_factory=Voice)
    refused_yes: bool = False  # [refused] yes_from_phone: whether the page's yes is taken
    recovery: Recovery = field(default_factory=lambda: Recovery())  # [recovery]: cv up --all (#627)
    features_off: frozenset[str] = frozenset()  # [features] off: groups switched off (ADR-CV-029)
    connect: connect.Connect = field(default_factory=connect.Connect)  # [connect]: outside apps (ADR-CV-030)

    def __post_init__(self) -> None:
        # A role is placed by the org chart, so the roles go with it (ADR-CV-029's table). Done
        # here, where the groups are kept, so a Config built in code gets it as one read from file.
        # RULE: with the org chart off the roles are off too
        self.features_off = features.with_those_it_takes(self.features_off)


@dataclass(frozen=True)
class Recovery:
    """[recovery]: what `cv up --all` may bring back after a crash."""

    skip: tuple[str, ...] = ()  # sessions the owner retired, by name; never brought back
    home: bool = False  # whether a session working in the home folder may be brought back


def _recovery(raw: Any) -> Recovery:
    if raw is None:
        return Recovery()
    skip, home = (raw.get("skip", []), raw.get("home", False)) if isinstance(raw, dict) else (None, None)
    # RULE: a recovery skip list that is not a list of names is refused
    if not isinstance(skip, list) or not all(isinstance(s, str) for s in skip):
        raise ConfigError(f"[recovery] skip = {skip!r} is not a list of session names")
    if not isinstance(home, bool):
        raise ConfigError(f"[recovery] home = {home!r} is not true or false")
    return Recovery(tuple(skip), home)


def _repo(value: Any, key: str) -> str:
    # RULE: a repository that is not owner slash name is refused
    if not isinstance(value, str) or not REPO.fullmatch(value) or ".." in value:
        raise ConfigError(f"[repos] {key} = {value!r} is not owner/name, such as roykollensvendsen/claude-voice")
    return value


def _path(value: Any, home: str) -> Path | None:
    if not value:
        return None
    text = str(value)
    if text.startswith("~"):
        text = home + text[1:]
    return Path(text)


def _read(file: Path) -> dict[str, Any]:
    """The settings file's tables, or one plain refusal naming where the TOML breaks."""
    with file.open("rb") as f:
        try:
            return tomllib.load(f)
        except tomllib.TOMLDecodeError as exc:
            # RULE: a settings file that is not valid TOML is refused naming where to fix it
            raise ConfigError(f"{file} is not valid TOML: {exc}; fix the TOML there, or restore the file") from None


def load(path: Path | None = FILE, own_clone: Path | None = None, env: Mapping[str, str] = os.environ) -> Config:
    """The settings: the file laid over the defaults."""
    home = env.get("HOME") or str(Path.home())
    raw: dict[str, Any] = {}
    file = _path(env.get("CLAUDE_VOICE_CONFIG"), home) or (_path(str(path), home) if path else None)
    if file is not None and file.is_file():
        raw = _read(file)
    if "approver" in raw:
        # RULE: an old approver block is ignored with a warning
        log.warning("%s: [approver] is no longer read, since the approver is retired; remove the block", file)
    return Config(
        _repos(raw.get("repos") or {}),
        _paths(raw.get("paths") or {}, own_clone, env, home),
        file,
        _sessions(raw.get("sessions") or {}),
        _budgets(raw.get("budgets")),
        _plugins(raw.get("plugins"), home),
        _machines(raw.get("machines")),
        *_agent(raw.get("agent"), home),
        _path(raw.get("voice_instructions_file"), home),
        _path(raw.get("profile"), home),
        _path(raw.get("personal_terms_file"), home),
        *_activity(raw.get("activity")),
        _board_url(raw.get("work")),
        _stalled_prompt(raw.get("stalled_prompt")),
        _stuck(raw.get("stuck")),
        _voice(raw.get("voice")),
        _refused_yes(raw.get("refused")),
        _recovery(raw.get("recovery")),
        _features_off(raw.get("features")),
        _connect(raw.get("connect")),
    )


def _connect(raw: Any) -> connect.Connect:
    try:
        return connect.parse(raw)
    except connect.ConnectError as exc:
        raise ConfigError(str(exc)) from None


def _board_url(raw: Any) -> str | None:
    """[work] board_url, passed on only as an https address with a host; anything else is none."""
    value = raw.get("board_url") if isinstance(raw, dict) else None
    if not isinstance(value, str):
        return None
    parts = urlsplit(value)
    # RULE: only an https board link is passed on
    if parts.scheme != "https" or not parts.hostname:
        return None
    return value


def _codes(raw: dict[str, Any], key: str) -> tuple[str, ...]:
    value = raw.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ConfigError(f"[activity] {key} = {value!r} is not a list of programme codes")
    return tuple(value)


def _activity(raw: Any) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """[activity]: which programmes the activity view reads, and which of them leave this computer."""
    raw = raw if isinstance(raw, dict) else {}
    orgs, phone = _codes(raw, "orgs"), _codes(raw, "phone_orgs")
    # RULE: a phone programme that is not read is refused
    if not set(phone) <= set(orgs):
        raise ConfigError(f"[activity] phone_orgs {sorted(set(phone) - set(orgs))} are not in orgs")
    return orgs, phone


def _repos(raw: dict[str, Any]) -> Repos:
    """The [repos] table over the defaults: each one checked to be owner/name."""
    return Repos(
        claude_voice=_repo(raw.get("claude_voice", UPSTREAM), "claude_voice"),
        claude_voice_ui=_repo(raw.get("claude_voice_ui", UPSTREAM_UI), "claude_voice_ui"),
        claude_voice_mobile=_repo(raw.get("claude_voice_mobile", UPSTREAM_MOBILE), "claude_voice_mobile"),
        fork=_repo(raw["fork"], "fork") if raw.get("fork") else None,
    )


def _paths(raw: dict[str, Any], own_clone: Path | None, env: Mapping[str, str], home: str) -> Paths:
    """The [paths] table, each folder falling back to one found from the clone the bridge runs from."""
    voice = _path(raw.get("claude_voice"), home) or own_clone
    ui = _path(raw.get("claude_voice_ui"), home) or (voice.parent / "claude-voice-ui" if voice else None)
    dist = (
        _path(env.get("CLAUDE_VOICE_UI_DIR"), home) or _path(raw.get("ui_dist"), home) or (ui / "dist" if ui else None)
    )
    contribute = _path(raw.get("contribute"), home) or voice
    mobile = _path(raw.get("claude_voice_mobile"), home) or (voice.parent / "claude-voice-mobile" if voice else None)
    return Paths(voice, ui, dist, contribute, mobile)


def _sessions(raw: dict[str, Any]) -> Sessions:
    launch = raw.get("launch", "terminal")
    # RULE: a way of starting a session that does not exist is refused
    if launch not in LAUNCHES:
        raise ConfigError(f"[sessions] launch = {launch!r} is not one of: {', '.join(LAUNCHES)}")
    remote = raw.get("remote_control", True)
    if not isinstance(remote, bool):
        raise ConfigError(f"[sessions] remote_control = {remote!r} is not true or false")
    command = raw.get("terminal_command")
    model, cap = _model(raw.get("model")), _max_workers(raw.get("max_workers"))
    return Sessions(remote, launch, str(command) if command else None, model, cap)


def _max_workers(value: Any) -> int | None:
    if value is None:
        return None
    # RULE: a worker cap that is not a positive whole number is refused
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError(f"[sessions] max_workers = {value!r} is not a positive whole number")
    return value


def _model(value: Any) -> str | None:
    if value is None:
        return None
    # RULE: a model setting that is not a full model id is refused
    if not isinstance(value, str) or not MODEL_ID.fullmatch(value):
        raise ConfigError(f"[sessions] model = {value!r} is not a full model id, such as claude-opus-5-5")
    return value


def _remotes(folder: Path) -> list[str]:
    from . import procs, safe_git

    git = procs.find("git") or "git"
    try:
        out = safe_git.run(
            "-C", str(folder), "remote", "-v", git=git, capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return [line.split()[1] for line in out.stdout.splitlines() if len(line.split()) >= 2]


def _names(url: str, repo: str) -> bool:
    tail = re.sub(r"\.git/?$", "", url.strip()).lower()
    return tail.endswith("/" + repo.lower()) or tail.endswith(":" + repo.lower())


def _clone_check(
    id: str, title: str, folder: Path | None, wanted: list[str], where: str, affects: str
) -> dict[str, Any]:
    from .doctor import check

    fix = f"Clone it with `git clone https://github.com/{wanted[0]} <folder>`, then set [paths] {where} in {FILE}"
    if folder is None:
        return check(id, title, False, "no folder is set and none could be worked out", affects=affects, fix=fix)
    if not folder.is_dir():
        return check(id, title, False, f"{folder} does not exist", affects=affects, fix=fix)
    if not (folder / ".git").exists():
        return check(id, title, False, f"{folder} is not a git clone", affects=affects, fix=fix)
    remotes = _remotes(folder)
    if not any(_names(url, repo) for url in remotes for repo in wanted):
        seen = ", ".join(sorted({re.sub(r"^.*[:/]([^/:]+/[^/]+?)(\.git)?/?$", r"\1", u) for u in remotes})) or "none"
        return check(
            id,
            title,
            False,
            f"{folder} points at {seen}, not {' or '.join(wanted)}",
            affects=affects,
            fix=f"Point it at the right repository, or set [repos] (and fork) in {FILE}",
        )
    return check(id, title, True, f"{folder} is a clone of {' or '.join(wanted)}", affects=affects)


def check_paths(cfg: Config) -> list[dict[str, Any]]:
    """For the doctor: does each folder exist, is it a clone, and of the right repository."""
    from .doctor import check

    voice = [cfg.repos.claude_voice, *([cfg.repos.fork] if cfg.repos.fork else [])]
    dist = cfg.paths.ui_dist
    built = dist is not None and (dist / "index.html").is_file()
    return [
        _clone_check(
            "path_claude_voice",
            "The claude-voice clone",
            cfg.paths.claude_voice,
            voice,
            "claude_voice",
            "updating the bridge",
        ),
        _clone_check(
            "path_claude_voice_ui",
            "The claude-voice-ui clone",
            cfg.paths.claude_voice_ui,
            [cfg.repos.claude_voice_ui],
            "claude_voice_ui",
            "building the companion app",
        ),
        check(
            "path_ui_dist",
            "The companion app's built files",
            built,
            f"{dist} holds the built app" if built else f"{dist} has no built app (no index.html)",
            affects="the companion app on the phone",
            fix=f"Build it in {cfg.paths.claude_voice_ui} (its README says how), or set [paths] ui_dist in {FILE}",
        ),
        _clone_check(
            "path_contribute",
            "The contribute session's clone",
            cfg.paths.contribute,
            voice,
            "contribute",
            "the contribute session",
        ),
    ]
