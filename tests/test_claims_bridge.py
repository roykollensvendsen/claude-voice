"""The bridge opens the claims door as it starts, and closes it as it stops (issue claims v1, #614)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time

import pytest
from mcp.client import Client

from claude_voice import claims, claims_door, org, server
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store
from claude_voice.transcript_files import transcript_path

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


@pytest.mark.skipif(sys.platform != "linux", reason="the door needs SO_PEERCRED")
async def test_the_claims_door_looks_for_woken_roles_before_it_names_the_caller(tmp_path, monkeypatch):
    """A role woken by cv up is bound on its very first call, not on a later one."""
    store = Store(tmp_path / "b.db")
    steps: list[str] = []
    monkeypatch.setattr(claims_door, "identify", lambda pid, is_claude, roles: steps.append("named") or "b6")
    path = tmp_path / "run" / "claims.sock"
    door = await server._open_claims(store, path, dict, lambda: org.Chart([]), look=lambda: steps.append("looked"))
    assert door is not None
    try:
        said = await asyncio.to_thread(claims_door.ask, path, REQUEST)
    finally:
        door.close()
        await door.wait_closed()
    assert steps == ["looked", "named"] and said["ok"]


@pytest.mark.skipif(sys.platform != "linux", reason="the door needs SO_PEERCRED")
async def test_a_look_for_woken_roles_that_fails_is_logged_and_the_caller_still_answered(tmp_path, monkeypatch, caplog):
    store = Store(tmp_path / "b.db")
    monkeypatch.setattr(claims_door, "identify", lambda pid, is_claude, roles: "b6")

    def broken() -> None:
        raise RuntimeError("claude agents hung")

    path = tmp_path / "run" / "claims.sock"
    door = await server._open_claims(store, path, dict, lambda: org.Chart([]), look=broken)
    assert door is not None
    try:
        said = await asyncio.to_thread(claims_door.ask, path, REQUEST)
    finally:
        door.close()
        await door.wait_closed()
    assert said["ok"] and "claude agents hung" in caplog.text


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


NOW = 1_000_000.0


def session_with(tmp_path, sid, grew_ago, status_ago, last_turn=None):
    """A running session whose transcript last grew `grew_ago` seconds before NOW (None: none),
    and whose status last changed `status_ago` seconds before it (None: unknown)."""
    row = {"sessionId": sid, "cwd": str(tmp_path / "work")}
    if status_ago is not None:
        row["statusUpdatedAt"] = (NOW - status_ago) * 1000
    if grew_ago is not None:
        path = transcript_path(tmp_path / "projects", row["cwd"], sid)
        path.parent.mkdir(parents=True, exist_ok=True)
        turn = last_turn or {"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}}
        path.write_text(json.dumps(turn) + "\n", encoding="utf-8", newline="")
        os.utime(path, (NOW - grew_ago, NOW - grew_ago))
    return row


def test_a_claim_s_holder_is_still_only_from_its_sessions_last_growth_or_status_change(tmp_path):
    projects = tmp_path / "projects"
    assert server._still_for(session_with(tmp_path, "a", 100, 300), projects, NOW) == 100
    assert server._still_for(session_with(tmp_path, "b", 300, 50), projects, NOW) == 50
    assert server._still_for(session_with(tmp_path, "c", None, None), projects, NOW) == 0.0
    calling = {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash"}]}}
    assert server._still_for(session_with(tmp_path, "d", 9000, 9000, calling), projects, NOW) == 0.0
    launched = {"a": ("b5", None), "b": ("b5", None)}
    rows = [session_with(tmp_path, "a", 100, 300), session_with(tmp_path, "b", 300, 50)]
    assert server._role_still_for("b5", launched, rows, projects, NOW) == 50
    assert server._role_still_for("b6", launched, rows, projects, NOW) is None


@pytest.mark.skipif(sys.platform != "linux", reason="the door needs SO_PEERCRED")
async def test_a_claim_lapses_by_how_long_the_bridge_saw_its_holder_s_sessions_without_movement(tmp_path, monkeypatch):
    store = Store(tmp_path / "b.db")
    long_ago = time.time() - claims.LAPSE_SECONDS - 60
    claims.Claims(store, lambda _role: None, clock=lambda: long_ago).take("owner/repo", 7, "b5", [])
    monkeypatch.setattr(claims_door, "identify", lambda pid, is_claude, roles: "b6")
    path = tmp_path / "run" / "claims.sock"
    still = {"b5": claims.LAPSE_SECONDS - 1}
    door = await server._open_claims(store, path, dict, lambda: org.Chart([]), None, still.get)
    assert door is not None
    try:
        kept = await asyncio.to_thread(claims_door.ask, path, REQUEST)
        still["b5"] = claims.LAPSE_SECONDS
        taken = await asyncio.to_thread(claims_door.ask, path, REQUEST)
    finally:
        door.close()
        await door.wait_closed()
    assert kept == {"ok": False, "say": "owner/repo#7 is held by b5."}
    assert taken["ok"] and "lapsed from b5" in taken["say"]


@pytest.mark.skipif(sys.platform == "win32", reason="on Windows asking says the door is unavailable, before any place")
async def test_a_bridge_given_no_place_for_the_door_opens_none(tmp_path):
    async with Client(bridge(tmp_path, None)):
        said = await asyncio.to_thread(claims_door.ask, tmp_path / "run" / "claims.sock", REQUEST)
    assert said == {"ok": False, "say": claims_door.NO_BRIDGE}
