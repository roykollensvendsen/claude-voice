"""Each plugin's running version, and a flag when newer code waits on disk (#626)."""

import subprocess
from types import SimpleNamespace

import pytest
from mcp.client import Client
from test_plugins import GARAGE, RULES, bridge, stand_in

from claude_voice import gitstatus, plugin_status, plugins

RAN = "1a2b3c4d" + "0" * 32
NEWER = "5d6e7f80" + "0" * 32


def running(commit=RAN, on_disk=RAN, rules=RULES, all_tools=None, offered=None, waiting=None):
    """A plugin as the bridge holds it once started, with only what the versions read."""
    return SimpleNamespace(
        spec=GARAGE,
        commit=commit,
        on_disk=on_disk,
        on_disk_at=None,
        rules=rules,
        all_tools=all_tools if all_tools is not None else ["garage_status", "garage_request", "garage_confirm"],
        offered=offered if offered is not None else ["garage_status", "garage_request"],
        waiting=waiting or {},
    )


def test_each_plugins_running_and_on_disk_commits_are_shown_short():
    shown = plugin_status.version_entry(running(on_disk=NEWER))["version"]
    assert shown == {"running": "1a2b3c4", "on_disk": "5d6e7f8"}


def test_a_checkout_moved_past_the_running_commit_is_flagged_with_a_restart():
    flags = plugin_status.version_entry(running(on_disk=NEWER, rules=None))["flags"]
    assert [f["kind"] for f in flags] == ["newer_on_disk"]
    assert "plugin_restart" in flags[0]["say"] and "garage" in flags[0]["say"]
    assert NEWER[:7] not in flags[0]["say"]  # a commit is never read aloud


def test_rules_naming_a_tool_the_bridge_did_not_load_are_flagged_with_the_tool_named():
    flags = plugin_status.version_entry(running())["flags"]
    assert [f["kind"] for f in flags] == ["rules_name_unloaded_tools"]
    assert flags[0]["tools"] == ["garage_confirm"]
    assert "garage_confirm" in flags[0]["say"] and "settings" in flags[0]["say"]


def test_a_tool_that_only_waits_for_approval_is_told_to_be_approved():
    plugin = running(
        rules="Call garage_request first.", offered=["garage_status"], waiting={"garage_request": "f" * 64}
    )
    (flag,) = plugin_status.version_entry(plugin)["flags"]
    assert flag["tools"] == ["garage_request"]
    assert "approve it" in flag["say"].lower() and "settings" not in flag["say"]


def test_a_plain_word_in_the_rules_is_never_flagged():
    plugin = running(rules="Never confirm without the owner's yes; the garage is closed at night.")
    assert plugin_status.version_entry(plugin)["flags"] == []


@pytest.mark.parametrize("name", ["Garage-Confirm", "garage confirm", "x" * 80])
def test_only_a_tool_name_the_plugin_lists_and_the_bridge_pattern_allows_is_said_aloud(name):
    plugin = running(rules=f"Call {name} after a yes.", all_tools=["garage_status", name])
    assert plugin_status.version_entry(plugin)["flags"] == []


def test_no_flag_when_running_and_on_disk_agree_and_every_named_tool_is_offered():
    plugin = running(rules="Call garage_request after a yes.")
    assert plugin_status.version_entry(plugin) == {"version": {"running": "1a2b3c4", "on_disk": "1a2b3c4"}, "flags": []}


def test_an_unreadable_checkout_is_unknown_and_not_flagged():
    plugin = running(on_disk=None, rules=None)
    assert plugin_status.version_entry(plugin) == {"version": {"running": "1a2b3c4", "on_disk": "unknown"}, "flags": []}


def test_a_plugin_checkout_is_read_at_most_once_in_its_interval_unless_asked_fresh():
    plugin, reads = running(), []

    def read(folder):
        reads.append(folder)
        return NEWER

    plugin_status.refresh_versions([plugin], read, now=100.0)
    plugin_status.refresh_versions([plugin], read, now=100.0 + plugin_status.REFRESH_SECONDS - 1)
    assert reads == [GARAGE.cwd] and plugin.on_disk == NEWER
    plugin_status.refresh_versions([plugin], read, now=101.0, fresh=True)
    assert reads == [GARAGE.cwd, GARAGE.cwd]


def test_a_listing_keeps_every_tool_the_plugin_lists_and_its_rules():
    fake, _ = stand_in()
    plugin = plugins.Plugin(GARAGE, lambda params: Client(fake))
    plugin.listing()
    assert set(plugin.all_tools) == {"garage_status", "garage_request", "garage_arm"}
    assert plugin.rules == RULES


@pytest.fixture
def heads(monkeypatch):
    """The plugin checkout's HEAD as gitstatus reads it; a test moves it by changing `now`."""
    found = {"now": RAN, "reads": 0}

    def read(folder):
        found["reads"] += 1
        return {"commit": {"hash": found["now"], "subject": "x"}}

    monkeypatch.setattr(gitstatus, "read", read)
    return found


async def test_plugins_status_reads_each_checkout_and_health_shows_what_it_read(tmp_path, heads):
    fake, _ = stand_in(rules="Call garage_request after a yes.")
    server = bridge(tmp_path, [GARAGE], factory=lambda params: Client(fake))
    async with Client(server) as c:
        await c.call_tool("garage_status", {})
        heads["now"] = NEWER
        status = (await c.call_tool("plugins_status", {})).structured_content
        health = (await c.call_tool("health", {})).structured_content
    (said,) = [v for v in status["versions"] if v["plugin"] == "garage"]
    assert said["version"] == {"running": "1a2b3c4", "on_disk": "5d6e7f8"}
    assert [f["kind"] for f in said["flags"]] == ["newer_on_disk"]
    assert "plugin_restart" in status["say"]
    garage = next(p for p in health["plugins"] if p["name"] == "garage")
    assert garage["version"] == said["version"] and garage["flags"] == said["flags"]


async def test_health_never_reads_a_plugins_checkout_or_starts_a_program(tmp_path, heads, monkeypatch):
    fake, _ = stand_in()
    server = bridge(tmp_path, [GARAGE], factory=lambda params: Client(fake))
    async with Client(server) as c:
        await c.call_tool("garage_status", {})
        before = heads["reads"]
        started = []
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append(a) or pytest.fail("a program"))
        health = (await c.call_tool("health", {})).structured_content
    assert heads["reads"] == before and started == []
    assert next(p for p in health["plugins"] if p["name"] == "garage")["version"]["running"] == "1a2b3c4"
