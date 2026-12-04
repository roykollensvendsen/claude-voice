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


def test_the_takeover_line_reaches_only_the_sessions_the_bridge_launched_as_the_old_holder():
    launched = {"s5": ("b5", None), "s6": ("b6", None), "s5b": ("b5", None)}
    rows = [{"sessionId": s, "name": f"n-{s}"} for s in ("s5", "s6", "s5b", "stranger")]
    assert [d["name"] for d in server._sessions_of("b5", launched, rows)] == ["n-s5", "n-s5b"]
    assert server._sessions_of("b9", launched, rows) == []


@pytest.mark.skipif(sys.platform != "linux", reason="the door needs SO_PEERCRED")
async def test_the_bridge_hands_the_takeover_line_to_its_teller(tmp_path, monkeypatch):
    store = Store(tmp_path / "b.db")
    monkeypatch.setattr(claims_door, "identify", lambda pid, is_claude, roles: "b6")

    def lapsed_take(self, repo, issue, holder, files):
        return claims.Answer(True, holder, "yours", ("b5", "Your claim lapsed."))

    monkeypatch.setattr(claims.Claims, "take", lapsed_take)
    heard: list[tuple[str, str]] = []

    async def tell(old: str, said: str) -> None:
        heard.append((old, said))

    path = tmp_path / "run" / "claims.sock"
    door = await server._open_claims(store, path, dict, lambda: org.Chart([]), tell)
    assert door is not None
    try:
        await asyncio.to_thread(claims_door.ask, path, REQUEST)
        for _ in range(50):
            if heard:
                break
            await asyncio.sleep(0.01)
    finally:
        door.close()
        await door.wait_closed()
    assert heard == [("b5", "Your claim lapsed.")]


async def test_a_bridge_given_no_place_for_the_door_opens_none(tmp_path):
    async with Client(bridge(tmp_path, None)):
        said = await asyncio.to_thread(claims_door.ask, tmp_path / "run" / "claims.sock", REQUEST)
    assert said == {"ok": False, "say": claims_door.NO_BRIDGE}
