"""Every plugin asked how it is, at once, with a short limit each (#518).

Once one plugin's status call hung for minutes while the others answered, and finding which
one took a lot of back and forth. Each plugin's status tool is called in parallel. Whatever
has not answered when the limit is up is named as too slow, and the answer goes back at once.

Only a status tool the plugin's own listing marks read-only is called, and with no arguments.
These plugins drive real devices, so a name alone never decides what is called.

Each plugin's running version is shown too (#626). A plugin runs the code its checkout held
when it started, but the checkout may move on, and its rules may name a tool the bridge never
loaded. `health` and `plugins_status` show both, each with what to do. The checkout is read
with `gitstatus.read`, which goes through safe_git, at most once per REFRESH_SECONDS per
plugin, on a thread. `health` only shows what was last read, and never runs git itself. Tool
names and rules come from the plugin, so a tool name is said aloud only when the plugin lists
it and it matches TOOL_NAME. Nothing else from the rules is ever quoted.
"""

from __future__ import annotations

import asyncio
import functools
import json
import re
import unicodedata
from collections.abc import Callable, Iterable
from typing import Any

from .plugins import as_object, exposed_name

#: How long each plugin has to answer, in seconds.
SECONDS = 4.0
#: The longest one-line state the voice is given, in characters.
LINE = 120
#: Each plugin's status call that was still running when an answer went back, by plugin name.
#: It is left to finish, since cutting one off midway can leave the plugin's connection half
#: used. Until it finishes the plugin is not asked again, so calls never pile up on its lock
#: in front of the owner's own commands.
RUNNING: dict[str, asyncio.Future[Any]] = {}
#: A terminal's codes: a colour or cursor code (ESC [ ... letter), a title or link (ESC ] ...
#: ended by BEL or ESC \), or any other two-character escape.
TERMINAL_CODE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-_])")
#: The zero-width joiner, which joins the parts of an emoji such as a family into one.
JOINER = chr(0x200D)
NOT_READ_ONLY = "its status tool is not marked read-only"
NO_TOOL = "it has no status tool"


def status_tool(tools: list[str]) -> str | None:
    """The plugin's own status tool: one named `status`, else the shortest name ending in
    `_status`, so `vacuum_status` wins over `vacuum_full_status` in any order. Between two
    of the same length, the first in the plugin's settings wins."""
    if "status" in tools:
        return "status"
    named = [t for t in tools if t.endswith("_status")]
    # RULE: the shortest status tool name is picked whatever the order
    return min(named, key=len) if named else None


def one_line(answer: Any) -> str:
    """A plugin's answer as one short line: its `say` or text when it has one, else its JSON."""
    if isinstance(answer, dict) and isinstance(answer.get("say") or answer.get("text"), str):
        said = answer.get("say") or answer["text"]
    else:
        said = json.dumps(answer, ensure_ascii=False)
    # RULE: each answer is cut to one short line
    line = next((plain for part in said.splitlines() if (plain := _plain(part))), "")
    return line if len(line) <= LINE else line[: LINE - 1].rstrip() + "…"


def _plain(text: str) -> str:
    """The text with no terminal codes and no control or invisible characters, such as ones
    that flip its direction, and its spaces evened out. A plugin's answer is read aloud and
    shown, so it hides nothing. The joiner inside an emoji made of several is kept."""
    # RULE: an answer keeps no colour or other terminal codes
    text = TERMINAL_CODE.sub("", text)
    # RULE: an answer keeps no invisible or control characters
    kept = "".join(" " if c.isspace() else c for c in text if c.isspace() or _shown(c))
    return " ".join(kept.split())


def _shown(c: str) -> bool:
    # RULE: an emoji made of several keeps its joiners
    return c == JOINER or unicodedata.category(c)[0] != "C"


async def _ask(plugin: Any, tool: str) -> str:
    """The plugin's state in one line, or RuntimeError with the plugin's reason."""
    answer = await plugin.call(tool, {})
    text = "\n".join(getattr(c, "text", "") for c in answer.content or [] if getattr(c, "text", None))
    if answer.is_error:
        raise RuntimeError(text or f"{plugin.spec.name} refused")
    found = answer.structured_content if answer.structured_content is not None else as_object(text)
    return one_line(plugin.shown(found))


def _let_go(name: str, job: asyncio.Future[Any]) -> None:
    if RUNNING.get(name) is job:
        del RUNNING[name]
    if not job.cancelled():
        job.exception()  # read, so a late failure is not reported as never retrieved


def _why_not(plugin: Any) -> tuple[str | None, str | None]:
    """The status tool to call, or None and the reason it is not called."""
    tool = status_tool(list(plugin.spec.tools))
    if tool is None:
        return None, NO_TOOL
    # RULE: only a status tool the listing marks read-only is called
    if tool not in getattr(plugin, "looks", set()):
        return None, NOT_READ_ONLY
    return tool, None


async def check(plugins: list[Any], seconds: float = SECONDS) -> dict[str, Any]:
    """Who answered and how each is, who failed and why, and who was too slow."""
    if not plugins:
        return {
            "answered": [],
            "failed": [],
            "too_slow": [],
            "still_busy": [],
            "no_status_tool": [],
            "say": "No plugins are running.",
        }
    jobs: dict[str, asyncio.Future[str]] = {}
    skipped, busy = [], []
    for plugin in plugins:
        name = plugin.spec.name
        tool, why = _why_not(plugin)
        # RULE: a plugin without a read-only status tool is named and not called
        if tool is None:
            skipped.append({"plugin": name, "why": why})
        # RULE: a plugin still busy from an earlier check is not asked again
        elif name in RUNNING:
            busy.append(name)
        else:
            jobs[name] = asyncio.ensure_future(_ask(plugin, tool))
    # RULE: every plugin is asked at once and a slow one is named without holding up the answer
    if jobs:
        await asyncio.wait(jobs.values(), timeout=seconds)
    answered, failed, slow = [], [], []
    for name, job in jobs.items():
        if not job.done():
            slow.append(name)
            # RULE: a slow plugins call is left to finish and never cut off
            RUNNING[name] = job
            job.add_done_callback(functools.partial(_let_go, name))
        elif job.exception() is not None:
            # RULE: a plugin that fails is named with its reason
            failed.append({"plugin": name, "problem": str(job.exception())})
        else:
            answered.append({"plugin": name, "state": job.result()})
    return {
        "answered": answered,
        "failed": failed,
        "too_slow": slow + busy,
        "still_busy": busy,
        "no_status_tool": skipped,
        "say": _say(len(jobs) + len(busy), answered, failed, slow + busy),
    }


def _say(asked: int, answered: list[dict[str, str]], failed: list[dict[str, str]], slow: list[str]) -> str:
    """One short sentence: how many answered, and the names of those that did not."""
    parts = [f"{len(answered)} of {asked} plugins answered"]
    if failed:
        parts.append("failed: " + ", ".join(f["plugin"] for f in failed))
    if slow:
        parts.append("too slow: " + ", ".join(slow))
    return "; ".join(parts) + "."


# -- each plugin's running version ------------------------------------------------------

#: How often a plugin's checkout is read again in the background, in seconds.
REFRESH_SECONDS = 30.0
#: The tool names the voice may hear: lowercase words joined by underscores.
TOOL_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
#: The words in a plugin's rules that could be tool names.
WORD = re.compile(r"[A-Za-z0-9_-]+")
UNKNOWN = "unknown"


def _short(commit: str | None) -> str:
    return commit[:7] if commit else UNKNOWN


def refresh_versions(
    plugins: Iterable[Any],
    read: Callable[[str], str | None],
    now: float,
    fresh: bool = False,
    approval: Callable[[Any], dict[str, Any]] | None = None,
) -> None:
    """Read each plugin's checkout HEAD, and with `approval` the commit it was approved at,
    unless they were read less than REFRESH_SECONDS ago and `fresh` is not asked. Runs git
    through `read`, so call it on a thread."""
    for plugin in plugins:
        at = getattr(plugin, "on_disk_at", None)
        # RULE: a plugin checkout is read at most once in its interval unless asked fresh
        if fresh or at is None or now - at >= REFRESH_SECONDS:
            plugin.on_disk, plugin.on_disk_at = read(plugin.spec.cwd), now
            if approval is not None:
                plugin.approval = approval(plugin.spec)


def _unloaded(plugin: Any) -> list[str]:
    """The plugin's own tools that its rules name, and that the bridge did not offer."""
    words = set(WORD.findall(getattr(plugin, "rules", None) or ""))
    name = plugin.spec.name
    offered = set(getattr(plugin, "offered", []))
    return [
        tool
        for tool in getattr(plugin, "all_tools", [])
        # RULE: only a tool name the plugin lists and the bridge pattern allows is said aloud
        if TOOL_NAME.fullmatch(tool)
        and (tool in words or exposed_name(name, tool) in words)
        and exposed_name(name, tool) not in offered
    ]


def version_flags(plugin: Any) -> list[dict[str, Any]]:
    """What is behind in the plugin, each with the sentence the voice reads."""
    name = plugin.spec.name
    found: list[dict[str, Any]] = []
    running, on_disk = getattr(plugin, "commit", None), getattr(plugin, "on_disk", None)
    # RULE: a checkout moved past the running commit is flagged with a restart
    if running and on_disk and running != on_disk:
        found.append(
            {
                "kind": "newer_on_disk",
                "say": f"{name} runs older code than its checkout. Restart it with plugin_restart.",
            }
        )
    if _newer_approved(plugin):
        found.append(
            {
                "kind": "newer_approved",
                "say": f"{name} was approved at newer code than it runs. Restart it with plugin_restart.",
            }
        )
    if unloaded := _unloaded(plugin):
        found.append(_unloaded_flag(plugin, unloaded))
    return found


def _newer_approved(plugin: Any) -> bool:
    """Whether the owner approved another commit after the running plugin started. Both times
    are on the wall clock; an approval that kept no commit or time is never flagged."""
    approval = getattr(plugin, "approval", None) or {}
    commit, at = approval.get("commit"), approval.get("approved_at")
    running, started = getattr(plugin, "commit", None), getattr(plugin, "started_at", None)
    # RULE: an approval newer than the running plugin is flagged with a restart
    return bool(commit and running and commit != running and at is not None and started is not None and at > started)


def _unloaded_flag(plugin: Any, tools: list[str]) -> dict[str, Any]:
    name = plugin.spec.name
    named = ", ".join(exposed_name(name, t) for t in tools)
    waiting = set(getattr(plugin, "waiting", {}))
    # RULE: a tool that only waits for approval is told to be approved
    fix = "Approve it." if set(tools) <= waiting else "Add it to the plugin's tools in the settings, or approve it."
    return {
        "kind": "rules_name_unloaded_tools",
        "tools": tools,
        "say": f"{name}'s rules name {named}, which the bridge hasn't loaded. {fix}",
    }


def version_entry(plugin: Any) -> dict[str, Any]:
    """The plugin's versions and flags, from what was last read."""
    version = {"running": _short(getattr(plugin, "commit", None)), "on_disk": _short(getattr(plugin, "on_disk", None))}
    if approved := (getattr(plugin, "approval", None) or {}).get("commit"):
        version["approved"] = _short(approved)
    return {"version": version, "flags": version_flags(plugin)}


def with_versions(answer: dict[str, Any], plugins: Iterable[Any]) -> dict[str, Any]:
    """`plugins_status`'s answer with each plugin's versions, and a sentence for each flag."""
    versions = [{"plugin": p.spec.name, **version_entry(p)} for p in plugins]
    said = [f["say"] for v in versions for f in v["flags"]]
    return {**answer, "versions": versions, "say": " ".join([answer["say"], *said])}
