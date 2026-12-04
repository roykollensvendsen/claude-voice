"""The bridge opens the claims door as it starts, and closes it as it stops (issue claims v1, #614)."""

from __future__ import annotations

import asyncio
import sys

import pytest
from mcp.client import Client

from claude_voice import claims, claims_door, org, server
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

REQUEST = {"do": "claim", "repo": "owner/repo", "issue": 7}


def bridge(tmp_path, claims_socket):
    m = SessionManager(Store(tmp_path / "b.db"), project_root=tmp_path)
    return build_server(
        m,
        conversations=lambda **k: [],
        live_dir=tmp_path / "live",
        org_folders=[],
        projects_dir=tmp_path / "projects",
        proof=True,
        claims_socket=claims_socket,
    )


@pytest.mark.skipif(sys.platform != "linux", reason="the door needs SO_PEERCRED")
async def test_the_bridge_opens_the_claims_door_and_refuses_a_caller_it_did_not_start(tmp_path):
    path = tmp_path / "run" / "claims.sock"
    async with Client(bridge(tmp_path, path)):
        said = await asyncio.to_thread(claims_door.ask, path, REQUEST)
    assert said == {"ok": False, "say": claims_door.NOT_BOUND}
    assert await asyncio.to_thread(claims_door.ask, path, REQUEST) == {"ok": False, "say": claims_door.NO_BRIDGE}


@pytest.mark.skipif(sys.platform != "linux", reason="the door needs SO_PEERCRED")
async def test_the_bridge_lets_a_launched_role_free_claims_by_the_name_its_record_gives(tmp_path, monkeypatch):
    store = Store(tmp_path / "b.db")
    claims.Claims(store, lambda _role: None).take("owner/repo", 7, "b5", [])
    store.set_setting("role:lead", {"name": "cv-work", "id": "s1", "pid": 1, "started": "1"})
    chart = org.Chart([org.Programme("cv", "cv", roles=(org.Role("manager", "Manager", sessions=("cv-work",)),))])
    monkeypatch.setattr(claims_door, "identify", lambda pid, is_claude, roles: "lead")
    path = tmp_path / "run" / "claims.sock"
    door = await server._open_claims(store, path, dict, lambda: chart)
    assert door is not None
    try:
        free = {"do": "free", "repo": "owner/repo", "issue": 7, "reason": "b5 ended"}
        said = await asyncio.to_thread(claims_door.ask, path, free)
    finally:
        door.close()
        await door.wait_closed()
    assert said == {"ok": True, "say": "owner/repo#7 is free again."}


async def test_a_bridge_given_no_place_for_the_door_opens_none(tmp_path):
    async with Client(bridge(tmp_path, None)):
        said = await asyncio.to_thread(claims_door.ask, tmp_path / "run" / "claims.sock", REQUEST)
    assert said == {"ok": False, "say": claims_door.NO_BRIDGE}
