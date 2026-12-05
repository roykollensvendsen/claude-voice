"""#405 R3: asking a session answers within the caller's budget counted from the start of the
call, delivery included, and asking the same again while the first still works sends nothing."""

import asyncio
import time

import pytest
from fakes import FakeClaude
from mcp.client import Client
from test_ask import Target, call

from claude_voice import config
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store


@pytest.fixture
def root(tmp_path):
    (tmp_path / "src" / "billing").mkdir(parents=True)
    return tmp_path / "src"


@pytest.fixture
def live(tmp_path):
    folder = tmp_path / "live"
    folder.mkdir()
    return folder


def bridge(tmp_path, root, live, target, deliver, budget):
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    repos = config.Config(
        config.Repos(), config.Paths(None, None, None, None), None, budgets=config.Budgets({"default": budget})
    )
    return build_server(
        m,
        conversations=lambda directory=None, limit=None: [],
        live_dir=live,
        deliver=deliver,
        read_transcript=lambda sid, directory: list(target.transcript),
        poll_seconds=0.01,
        projects_dir=tmp_path / "projects",
        repo_config=repos,
    )


def a_session_that_never_answers(live, root, sent, delivery_seconds):
    target = Target(live, str(root / "billing"))

    async def deliver(name, text):
        sent.append(text)
        await asyncio.sleep(delivery_seconds)
        target.set("busy")
        return {"delivered": True, "detail": "DELIVERED"}

    return target, deliver


async def test_an_asks_wait_counts_from_the_start_of_the_call_delivery_included(tmp_path, root, live):
    """A courier taking most of the budget leaves the wait only what is left of it."""
    target, deliver = a_session_that_never_answers(live, root, [], delivery_seconds=0.8)
    async with Client(bridge(tmp_path, root, live, target, deliver, budget=1.0)) as c:
        started = time.monotonic()
        out = await call(c, "ask_active_session", session="billing-ab", message="go", wait_seconds=60)
        took = time.monotonic() - started
    assert out["status"] == "still_working"
    assert took < 1.5, took


async def test_an_ask_whose_delivery_outlasts_the_callers_budget_is_answered_as_sending(tmp_path, root, live):
    target, deliver = a_session_that_never_answers(live, root, [], delivery_seconds=3)
    async with Client(bridge(tmp_path, root, live, target, deliver, budget=0.5)) as c:
        started = time.monotonic()
        out = await call(c, "ask_active_session", session="billing-ab", message="go", wait_seconds=60)
        took = time.monotonic() - started
    assert out["status"] == "sending" and out["delivered"] is None
    assert took < 2, took


async def test_an_ask_repeated_while_the_first_still_works_sends_nothing(tmp_path, root, live):
    sent = []
    target, deliver = a_session_that_never_answers(live, root, sent, delivery_seconds=0)
    async with Client(bridge(tmp_path, root, live, target, deliver, budget=0.3)) as c:
        first = await call(c, "ask_active_session", session="billing-ab", message="Is it done?", wait_seconds=60)
        again = await call(c, "ask_active_session", session="billing-ab", message="Is it done?", wait_seconds=60)
    assert sent == ["Is it done?"]
    assert first["status"] == again["status"] == "still_working"
    assert again["next_after"] == first["next_after"]


async def test_an_ask_repeated_while_the_first_is_still_sending_is_not_sent_again(tmp_path, root, live):
    sent = []
    target, deliver = a_session_that_never_answers(live, root, sent, delivery_seconds=3)
    async with Client(bridge(tmp_path, root, live, target, deliver, budget=0.3)) as c:
        first = await call(c, "ask_active_session", session="billing-ab", message="Is it done?", wait_seconds=60)
        again = await call(c, "ask_active_session", session="billing-ab", message="Is it done?", wait_seconds=60)
    assert first["status"] == "sending"
    assert again["status"] != "sending"
    assert sent == ["Is it done?"]


async def test_an_ask_that_could_not_be_delivered_is_sent_again_when_asked_again(tmp_path, root, live):
    target = Target(live, str(root / "billing"))
    sent = []

    async def deliver(name, text):
        sent.append(text)
        return {"delivered": False, "detail": "socket gone"}

    async with Client(bridge(tmp_path, root, live, target, deliver, budget=0.3)) as c:
        for _ in range(2):
            args = {"session": "billing-ab", "message": "go", "wait_seconds": 1}
            assert (await c.call_tool("ask_active_session", args)).is_error
    assert sent == ["go", "go"]


async def test_an_ask_whose_delivery_fails_after_answering_sending_is_sent_again_when_asked_again(tmp_path, root, live):
    target = Target(live, str(root / "billing"))
    sent = []

    async def deliver(name, text):
        sent.append(text)
        await asyncio.sleep(0.5)
        return {"delivered": False, "detail": "socket gone"}

    async with Client(bridge(tmp_path, root, live, target, deliver, budget=0.2)) as c:
        first = await call(c, "ask_active_session", session="billing-ab", message="go", wait_seconds=60)
        await asyncio.sleep(0.6)
        again = await call(c, "ask_active_session", session="billing-ab", message="go", wait_seconds=60)
    assert first["status"] == again["status"] == "sending"
    assert sent == ["go", "go"]


async def test_an_ask_clears_the_record_of_asks_older_than_the_repeat_window(tmp_path, root, live, monkeypatch):
    from claude_voice import server

    monkeypatch.setattr(server, "ASK_REPEAT_SECONDS", 0.05)
    target, deliver = a_session_that_never_answers(live, root, [], delivery_seconds=0)
    mcp = bridge(tmp_path, root, live, target, deliver, budget=0.3)
    async with Client(mcp) as c:
        await call(c, "ask_active_session", session="billing-ab", message="Is it done?", wait_seconds=60)
        await asyncio.sleep(0.1)
        await call(c, "ask_active_session", session="billing-ab", message="And the tests?", wait_seconds=60)
    assert [words for _, words in mcp.asks_open] == ["And the tests?"]


async def test_a_different_ask_to_a_session_still_working_is_sent(tmp_path, root, live):
    sent = []
    target, deliver = a_session_that_never_answers(live, root, sent, delivery_seconds=0)
    async with Client(bridge(tmp_path, root, live, target, deliver, budget=0.3)) as c:
        await call(c, "ask_active_session", session="billing-ab", message="Is it done?", wait_seconds=60)
        await call(c, "ask_active_session", session="billing-ab", message="And the tests?", wait_seconds=60)
    assert sent == ["Is it done?", "And the tests?"]
