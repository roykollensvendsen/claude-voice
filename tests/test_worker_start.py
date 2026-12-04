"""Workers start on demand through start_role, under the rules that keep two of them apart (#403)."""

from __future__ import annotations

import json

import pytest
from mcp.client import Client
from test_roles import PID, Starter, bridge, ready_clone, world  # noqa: F401 - world is a fixture

from claude_voice import org
from claude_voice.store import Store

NAME = "claude-voice-contribute"


def chart(builder: bool) -> org.Chart:
    """An org chart that places the contribute role's session, as a builder or not."""
    role = org.Role("b9", "Builder nine", sessions=(NAME,), builder=builder)
    return org.Chart([org.Programme("cv", "cv", roles=(role,))])


def running(live, name=NAME, sid="sid-running"):
    (live / f"{name}.json").write_text(
        json.dumps({"pid": PID, "sessionId": sid, "cwd": "/elsewhere", "name": name, "kind": "bg", "status": "idle"}),
        encoding="utf-8",
    )


@pytest.fixture
def placed(monkeypatch):
    def place(builder: bool) -> None:
        monkeypatch.setattr(org, "load", lambda folders: chart(builder))

    return place


async def test_a_builder_whose_name_is_taken_is_refused_never_given_a_suffix(tmp_path, world, placed):  # noqa: F811
    ready_clone(world)
    placed(builder=True)
    running(world[2])
    starter = Starter(world[2])
    async with Client(bridge(tmp_path, world, starter)) as c:
        out = await c.call_tool("start_role", {"role": "contribute"})
    assert out.is_error and f"{NAME} is running already" in out.content[0].text
    assert starter.calls == [] and Store(tmp_path / "b.db").get_setting("role:contribute") is None


async def test_a_role_that_is_not_a_builder_still_starts_under_a_new_name_when_its_own_is_taken(
    tmp_path,
    world,  # noqa: F811
    placed,
):
    ready_clone(world)
    placed(builder=False)
    running(world[2])
    starter = Starter(world[2])
    async with Client(bridge(tmp_path, world, starter)) as c:
        out = (await c.call_tool("start_role", {"role": "contribute"})).structured_content
    assert out["name"].startswith(f"{NAME}-") and starter.calls[0]["name"] == out["name"]


async def test_a_builder_whose_name_is_free_starts_under_its_own_name(tmp_path, world, placed):  # noqa: F811
    ready_clone(world)
    placed(builder=True)
    starter = Starter(world[2])
    async with Client(bridge(tmp_path, world, starter)) as c:
        out = (await c.call_tool("start_role", {"role": "contribute"})).structured_content
    assert out["name"] == NAME
