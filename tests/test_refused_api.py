"""The owner's yes or no for a refused call, from the signed-in page only (#413).

The page posts {"yes": true} or {"yes": false} for one row. Only the page itself may: signed in
with its cookie, sent from the bridge's own address, as JSON. A bearer token, which is what the
voice and every other client carry, is never enough, and no voice tool reaches this.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.applications import Starlette
from test_activity_api import Routes

from claude_voice import api
from claude_voice.store import Store

SECRET = "a-secret-for-the-refused-tests"
HOST = f"http://127.0.0.1:{api.LOCAL_PORT}"
OWN = {"Origin": HOST}
SRC = Path(__file__).resolve().parents[1] / "src" / "claude_voice"


@pytest.fixture
def web(tmp_path):
    asked: list[tuple[str, bool, str]] = []
    answers = {"Q1": (200, {"row": "Q1", "said": "yes"}), "Q2": (409, {"error": "not offered"})}

    def offers() -> list[dict[str, Any]]:
        return [{"row": "Q1", "tool": "Bash", "fields": [{"name": "command", "text": "ls"}], "minutes": 15}]

    def decide(row: str, yes: bool, signin: str) -> tuple[int, dict[str, Any]]:
        asked.append((row, yes, signin))
        return answers.get(row, (404, {"error": "gone"}))

    async def check(token: str) -> bool:
        return token == SECRET

    events = api.EventApi(
        Store(tmp_path / "web.db"),
        SECRET,
        HOST,
        check,
        sessions=lambda: {},
        get_active=lambda: None,
        set_active=lambda a, b: {},
        output=lambda *a: {},
        pending=lambda s: {},
        prs=None,  # type: ignore[arg-type]
        news=lambda c: {},
        refused=decide,
        offers=offers,
    )
    routes = Routes()
    events.routes(routes)
    app = Starlette(routes=routes.routes)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=HOST), asked


async def signed_in(client):
    assert (await client.post("/api/v1/signin", json={"secret": SECRET})).status_code == 204


async def test_only_the_signed_in_page_at_the_bridge_s_own_address_answers_a_refused_call(web):
    client, asked = web
    async with client:
        assert (await client.post("/api/v1/refused/Q1", json={"yes": True}, headers=OWN)).status_code == 401
        bearer = {**OWN, "Authorization": f"Bearer {SECRET}"}
        assert (await client.post("/api/v1/refused/Q1", json={"yes": True}, headers=bearer)).status_code == 401
        await signed_in(client)
        # a bearer beside the cookie still means a client other than the page
        assert (await client.post("/api/v1/refused/Q1", json={"yes": True}, headers=bearer)).status_code == 401
        assert (await client.post("/api/v1/refused/Q1", json={"yes": True})).status_code == 403
        away = {"Origin": "https://elsewhere.example"}
        assert (await client.post("/api/v1/refused/Q1", json={"yes": True}, headers=away)).status_code == 403
        assert asked == []
        said = await client.post("/api/v1/refused/Q1", json={"yes": True}, headers=OWN)
        assert said.status_code == 200
        assert said.json() == {"row": "Q1", "said": "yes"}
    [(row, yes, signin)] = asked
    assert (row, yes) == ("Q1", True)
    assert signin and len(signin) == 12  # which sign-in said it, never the cookie itself


async def test_a_yes_is_json_with_a_true_or_false_and_nothing_else(web):
    client, asked = web
    async with client:
        await signed_in(client)
        form = await client.post("/api/v1/refused/Q1", data={"yes": "true"}, headers=OWN)
        assert form.status_code == 415
        for body in ({"yes": "true"}, {"yes": 1}, {}, ["yes"]):
            assert (await client.post("/api/v1/refused/Q1", json=body, headers=OWN)).status_code == 400
        broken = {**OWN, "Content-Type": "application/json"}
        assert (await client.post("/api/v1/refused/Q1", content=b"{", headers=broken)).status_code == 400
        assert (await client.post("/api/v1/refused/Q9", json={"yes": False}, headers=OWN)).status_code == 404
    assert asked == [("Q9", False, asked[0][2])]


async def test_the_page_hears_why_a_row_is_not_offered(web):
    client, _ = web
    async with client:
        await signed_in(client)
        said = await client.post("/api/v1/refused/Q2", json={"yes": True}, headers=OWN)
    assert said.status_code == 409
    assert said.json() == {"error": "not offered"}


async def test_only_the_signed_in_page_reads_a_refused_call_whole(web):
    client, _ = web
    async with client:
        assert (await client.get("/api/v1/refused")).status_code == 401
        bearer = {"Authorization": f"Bearer {SECRET}"}
        assert (await client.get("/api/v1/refused", headers=bearer)).status_code == 401
        await signed_in(client)
        assert (await client.get("/api/v1/refused", headers=bearer)).status_code == 401
        seen = await client.get("/api/v1/refused")
    assert seen.status_code == 200
    assert seen.headers["cache-control"] == "no-store"
    assert seen.json()["rows"][0]["fields"] == [{"name": "command", "text": "ls"}]


def test_no_voice_tool_reaches_the_owner_s_yes():
    """Only the page's route asks the queue for a yes: no other part of the bridge calls it."""
    callers = []
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in ("decide", "grant", "refused"):
                    callers.append((path.name, node.func.attr))
    assert sorted(set(callers)) == [("api.py", "refused"), ("hook_records.py", "grant")]
