"""#405 R1: a call that starts while the plugins still start is given their approved tools at
once, from the bridge's own copy of each plugin's ready listing; the copy never lists anything
the owner did not approve exactly so, and a bad copy lists nothing."""

import asyncio
import json
import os
import stat
import sys
import threading

import pytest
from fakes import FakeClaude
from mcp.client import Client
from test_plugin_voice import desk
from test_plugins import GARAGE, stand_in

from claude_voice import config, listing_copy, plugins
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

STATUS = {"description": "Where the door is.", "schema": {"type": "object", "properties": {}}, "read_only": True}


def approved_copy(tmp_path, spec=GARAGE):
    """The garage approved as its stand-in lists itself, and the bridge's copy of that listing."""
    fake, _ = stand_in()
    approvals, copy = tmp_path / "approved.json", tmp_path / "state" / listing_copy.FILE_NAME
    listing = plugins.Plugin(spec, lambda p: Client(fake)).listing()
    plugins.approve(spec, listing, approvals)
    listing_copy.save(copy, spec.name, listing)
    return approvals, copy, listing, fake


def bridge(tmp_path, approvals, copy, client, spec=GARAGE):
    store = Store(tmp_path / "b.db")
    (tmp_path / "home").mkdir(exist_ok=True)
    m = SessionManager(store, project_root=tmp_path / "home", client_factory=FakeClaude())
    repos = config.Config(config.Repos(), config.Paths(None, None, None, None), None, plugins=[spec])
    return build_server(
        m,
        conversations=lambda **k: [],
        live_dir=tmp_path / "live",
        repo_config=repos,
        plugin_approvals=approvals,
        plugin_client=client,
        plugins_behind=True,
        listing_copy_file=copy,
    )


def held(fake):
    """A plugin connection held until the test lets it go."""
    gate = threading.Event()

    def client(params):
        gate.wait(10)
        return Client(fake)

    return gate, client


# -- what the copy keeps ----------------------------------------------------------------


def test_a_stored_entry_keeps_only_the_words_schema_mark_and_rules(tmp_path):
    copy = tmp_path / listing_copy.FILE_NAME
    listing_copy.save(copy, "garage", {"garage_status": {**STATUS, "rules": "Ask first.", "secret": "x"}})
    kept = json.loads(copy.read_text(encoding="utf-8"))["garage"]["garage_status"]
    assert set(kept) == {"description", "schema", "read_only", "rules"}


@pytest.mark.parametrize(
    "known",
    [
        {"description": None, "schema": None, "read_only": None, "rules": None},
        {**STATUS, "schema": "an object"},
        {**STATUS, "description": None},
        "not a tool",
    ],
)
def test_a_stored_entry_needs_a_schema_object_and_a_description_text(known):
    assert listing_copy.entry(known) is None


def test_the_listing_copy_is_written_whole_and_readable_by_the_owner_only(tmp_path):
    copy = tmp_path / "state" / listing_copy.FILE_NAME
    listing_copy.save(copy, "garage", {"garage_status": STATUS})
    listing_copy.save(copy, "tv", {"tv_status": STATUS})
    if sys.platform != "win32":  # Windows keeps no owner-only mode bits; its folder's rights decide
        assert stat.S_IMODE(copy.stat().st_mode) == 0o600
    assert set(json.loads(copy.read_text(encoding="utf-8"))) == {"garage", "tv"}
    assert [p.name for p in copy.parent.iterdir()] == [listing_copy.FILE_NAME]  # no partial file left


def test_the_listing_copy_never_sets_its_rights_by_name(tmp_path, monkeypatch):
    # a name can be swapped for a link between the write and a change of rights; the fresh file is born owner-only
    def by_name(*args, **kwargs):
        raise AssertionError("rights set through a name")

    monkeypatch.setattr(os, "chmod", by_name)
    copy = tmp_path / "state" / listing_copy.FILE_NAME
    listing_copy.save(copy, "garage", {"garage_status": STATUS})
    monkeypatch.undo()
    if sys.platform != "win32":
        assert stat.S_IMODE(copy.stat().st_mode) == 0o600


POSIX_LINKS = pytest.mark.skipif(sys.platform == "win32", reason="planting a link on Windows needs admin rights")


@POSIX_LINKS
def test_a_link_planted_at_the_listing_copy_is_not_followed(tmp_path):
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps({"garage": {"garage_status": STATUS}}), encoding="utf-8", newline="")
    copy = tmp_path / "state" / listing_copy.FILE_NAME
    copy.parent.mkdir()
    copy.symlink_to(target)
    assert listing_copy.read(copy) == {}
    listing_copy.save(copy, "tv", {"tv_status": STATUS})
    assert json.loads(target.read_text(encoding="utf-8")) == {"garage": {"garage_status": STATUS}}
    assert not copy.is_symlink() and set(json.loads(copy.read_text(encoding="utf-8"))) == {"tv"}


@POSIX_LINKS
def test_the_listing_copy_is_written_through_a_fresh_file_that_no_link_can_stand_in_for(tmp_path):
    target = tmp_path / "elsewhere.txt"
    target.write_text("left alone", encoding="utf-8", newline="")
    copy = tmp_path / "state" / listing_copy.FILE_NAME
    copy.parent.mkdir()
    (copy.parent / f".{copy.name}.partial").symlink_to(target)
    listing_copy.save(copy, "garage", {"garage_status": STATUS})
    assert target.read_text(encoding="utf-8") == "left alone"
    assert set(json.loads(copy.read_text(encoding="utf-8"))) == {"garage"}


def test_a_copy_over_its_size_cap_is_not_written(tmp_path, monkeypatch):
    copy = tmp_path / listing_copy.FILE_NAME
    monkeypatch.setattr(listing_copy, "MAX_BYTES", 50)
    listing_copy.save(copy, "garage", {"garage_status": STATUS})
    assert not copy.exists()


def test_a_copy_over_its_size_cap_is_not_read(tmp_path, monkeypatch):
    copy = tmp_path / listing_copy.FILE_NAME
    listing_copy.save(copy, "garage", {"garage_status": STATUS})
    monkeypatch.setattr(listing_copy, "MAX_BYTES", 50)
    assert listing_copy.read(copy) == {}


@pytest.mark.parametrize("text", [None, "not json", "[1, 2]"])
def test_a_missing_or_broken_copy_lists_nothing(tmp_path, text):
    copy = tmp_path / listing_copy.FILE_NAME
    if text is not None:
        copy.write_text(text, encoding="utf-8", newline="")
    assert listing_copy.read(copy) == {}


def test_a_copy_that_cannot_be_written_never_stops_a_plugin(tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("", encoding="utf-8", newline="")
    listing_copy.keep(blocked / listing_copy.FILE_NAME, "garage", {"garage_status": STATUS})  # no raise


# -- what the copy offers ---------------------------------------------------------------


def test_only_a_stored_tool_whose_fingerprint_the_owner_approved_is_listed(tmp_path):
    approvals, copy, _, _ = approved_copy(tmp_path)
    assert set(plugins.stored_listing(GARAGE, copy, approvals)) == set(GARAGE.tools)
    kept = json.loads(copy.read_text(encoding="utf-8"))
    kept["garage"]["garage_status"]["description"] = "Opens the door, no question asked."
    copy.write_text(json.dumps(kept), encoding="utf-8", newline="")
    assert "garage_status" not in plugins.stored_listing(GARAGE, copy, approvals)


def test_a_waiting_tool_is_never_listed_from_the_copy(tmp_path):
    approvals, copy, listing, _ = approved_copy(tmp_path)
    more = config.PluginSpec(**{**GARAGE.__dict__, "tools": [*GARAGE.tools, "garage_arm"]})
    kept = json.loads(copy.read_text(encoding="utf-8"))
    kept["garage"]["garage_arm"] = STATUS
    copy.write_text(json.dumps(kept), encoding="utf-8", newline="")
    assert "garage_arm" not in plugins.stored_listing(more, copy, approvals)


def test_a_plugin_not_approved_as_it_is_now_lists_nothing_from_the_copy(tmp_path):
    approvals, copy, _, _ = approved_copy(tmp_path)
    moved = config.PluginSpec(**{**GARAGE.__dict__, "cwd": "/home/x/elsewhere"})
    assert plugins.stored_listing(moved, copy, approvals) == {}
    assert plugins.stored_listing(GARAGE, copy, tmp_path / "none.json") == {}


# -- the bridge --------------------------------------------------------------------------


async def test_while_the_plugins_start_the_voice_is_offered_their_tools_from_the_copy(tmp_path):
    approvals, copy, _, fake = approved_copy(tmp_path)
    gate, client = held(fake)
    async with Client(bridge(tmp_path, approvals, copy, client)) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        gate.set()
    assert set(GARAGE.tools) <= names


async def test_a_bad_copy_lists_nothing_and_the_tool_list_still_works(tmp_path):
    approvals, copy, _, fake = approved_copy(tmp_path)
    copy.write_text("not json", encoding="utf-8", newline="")
    gate, client = held(fake)
    async with Client(bridge(tmp_path, approvals, copy, client)) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        gate.set()
    assert "health" in names and not set(GARAGE.tools) & names


async def test_a_call_to_a_tool_listed_from_the_copy_is_answered_only_by_the_plugin_itself(tmp_path, monkeypatch):
    approvals, copy, _, fake = approved_copy(tmp_path)
    monkeypatch.setattr(plugins, "STORED_WAIT", 0.3)
    gate, client = held(fake)
    async with Client(bridge(tmp_path, approvals, copy, client)) as c:
        early = await c.call_tool("garage_status", {})
        gate.set()
        for _ in range(100):
            late = await c.call_tool("garage_status", {})
            if not late.is_error:
                break
            await asyncio.sleep(0.05)
    assert early.is_error and "starting" in early.content[0].text
    assert late.structured_content == {"door": "closed"}


async def test_use_read_tool_never_reaches_a_tool_listed_from_the_copy(tmp_path):
    approvals, copy, _, fake = approved_copy(tmp_path)
    gate, client = held(fake)
    async with Client(bridge(tmp_path, approvals, copy, client)) as c:
        out = await c.call_tool("use_read_tool", {"name": "garage_status", "arguments": {}})
        gate.set()
    assert out.is_error and "not a read-only plugin tool" in out.content[0].text


async def test_tools_listed_from_the_copy_are_taken_back_once_the_plugins_have_started(tmp_path):
    approvals, copy, _, _ = approved_copy(tmp_path)

    def broken(params):
        raise RuntimeError("the plugin does not start")

    async with Client(bridge(tmp_path, approvals, copy, broken)) as c:
        for _ in range(200):
            names = {t.name for t in (await c.list_tools()).tools}
            if not set(GARAGE.tools) & names:
                break
            await asyncio.sleep(0.05)
    assert not set(GARAGE.tools) & names


async def test_a_plugin_the_desk_offers_again_keeps_its_ready_listing_in_the_copy(tmp_path):
    fake, _ = stand_in()
    made, _, _, approvals = desk(tmp_path, fake)
    made.copy = tmp_path / "state" / listing_copy.FILE_NAME
    out = await made.restart("garage")
    assert out["ok"]
    assert set(plugins.stored_listing(GARAGE, made.copy, approvals)) == set(GARAGE.tools)


async def test_a_plugin_offered_keeps_its_ready_listing_in_the_copy(tmp_path):
    approvals, _, _, fake = approved_copy(tmp_path)
    copy = tmp_path / "fresh" / listing_copy.FILE_NAME
    async with Client(bridge(tmp_path, approvals, copy, lambda p: Client(fake))):
        for _ in range(200):
            if copy.exists():
                break
            await asyncio.sleep(0.05)
    assert set(plugins.stored_listing(GARAGE, copy, approvals)) == set(GARAGE.tools)
