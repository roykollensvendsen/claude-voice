"""The permission mode a role starts in: checked once, kept in the role's record, compared by cv up."""

from __future__ import annotations

import os

import pytest
from mcp.client import Client
from test_role_up import Claude, keep, machine, place, refused  # noqa: F401 - place is a fixture
from test_roles import ReadyHost, Starter, bridge, ready_clone, world  # noqa: F401 - world is a fixture

from claude_voice import role_start, role_up
from claude_voice.store import Store


def test_the_checked_start_carries_the_permission_mode():
    here = os.getcwd()
    start = role_start.checked("builder", {"builder": {"folder": here, "permission_mode": "dontAsk"}}, ReadyHost())
    assert start.mode == "dontAsk"
    assert role_start.checked("builder", {"builder": {"folder": here}}, ReadyHost()).mode is None
    with pytest.raises(role_start.Refused, match="permission_mode"):
        role_start.checked("builder", {"builder": {"folder": here, "permission_mode": "acceptEdits"}}, ReadyHost())


@pytest.mark.parametrize("mode", ["dontAsk", None])
async def test_a_launched_role_record_keeps_the_permission_mode_it_started_in(tmp_path, world, mode):  # noqa: F811
    _, clone, live, table = world
    line = "permission_mode = 'dontAsk'\n" if mode else ""
    table.write_text(f"[roles.contribute]\nfolder = '{clone}'\n{line}", encoding="utf-8", newline="")
    ready_clone(world)
    starter = Starter(live)
    async with Client(bridge(tmp_path, world, starter)) as c:
        await c.call_tool("start_role", {"role": "contribute"})
    held = Store(tmp_path / "b.db").get_setting("role:contribute")
    assert "permission_mode" in held and held["permission_mode"] == mode
    assert starter.calls[0]["how"].get("permission_mode") == mode


def test_cv_up_wakes_a_role_only_in_the_permission_mode_it_was_started_in(place):  # noqa: F811
    keep(place, permission_mode="dontAsk")
    live = []
    claude = Claude(live)
    said = refused(place, claude=claude, live=live)
    assert "permission mode changed since it started" in said
    assert claude.starts == []
    m = machine(place, claude=claude, live=live, table={"builder": {"folder": place, "permission_mode": "dontAsk"}})
    role_up.up("builder", m)
    assert len(claude.starts) == 1


def test_a_role_started_before_mode_pins_is_not_woken(place):  # noqa: F811
    state = Store(os.path.expanduser(f"~/{role_up.STATE}/bridge.db"))
    held = state.get_setting("role:builder")
    held.pop("permission_mode")
    state.set_setting("role:builder", held)
    live = []
    claude = Claude(live)
    said = refused(place, claude=claude, live=live)
    assert "started before permission mode pins; start it fresh with start_role" in said
    assert claude.starts == []
