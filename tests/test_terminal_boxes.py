"""A terminal session's approval box stays on the voice's list once it shows on the screen (#628).

The phone hook hands a box to the screen when the owner is at the laptop, or when its hold
for the phone runs out. From then on the box is answered only at the keyboard. The bridge
keeps it listed, marked as on the screen, and no phone, page, voice or courier answer can
reach it, since no hook is left to carry one.
"""

import asyncio
import threading

import httpx
from fakes import FakeClaude
from mcp.client import Client
from test_prompts import APPROVAL, AT_THE_DESK, BEARER, HOST, SECRET, bridge, client

from claude_voice import answers, api, fleet, presence, prompts
from claude_voice.oauth import OAuthProvider
from claude_voice.server import build_app, build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

ASKED = "2026-11-13T10:00:00+00:00"
SWITCH_MS = 1794564060000.0  # one minute after the box was asked, by the wall clock


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


def book_with(kind="approval"):
    clock, wall, seen = Clock(1000.0), Clock(SWITCH_MS / 1000), []
    book = prompts.Book(lambda what, data: seen.append((what, data)), clock, wall=wall)
    prompt = {"id": "p1", "session": "s1", "kind": kind, "asked_at": ASKED, "answer": None, "done": asyncio.Event()}
    if kind == "approval":
        prompt.update(tool="Bash", input="ls -la")
    else:
        prompt["question"] = {"text": "Which?", "header": "", "options": [{"label": "a"}], "multi": False}
    book.add(prompt)
    return book, clock, seen


def row(status, updated_ms):
    return {"sessionId": "s1", "name": "billing", "status": status, "statusUpdatedAt": updated_ms}


def test_a_box_left_to_the_timeout_stays_on_the_list_as_on_the_screen():
    book, _, _ = book_with()
    book.close("p1", "timeout")
    listed = answers.boxes_waiting(book, [row("waiting", SWITCH_MS)])
    assert [b["id"] for b in listed] == ["p1"]
    assert listed[0]["on_screen"] is True and listed[0]["say"] == answers.ON_SCREEN_SAY


def test_a_box_handed_to_the_screen_at_once_is_listed_as_on_the_screen():
    book, _, _ = book_with()
    book.close("p1", "screen")
    assert [b["on_screen"] for b in answers.boxes_waiting(book, [])] == [True]


def test_a_question_left_to_the_screen_is_closed_as_today():
    book, _, seen = book_with("question")
    book.close("p1", "screen")
    assert book.items == {} and seen == [("prompt_closed", {"id": "p1", "how": "screen"})]


def test_an_unknown_close_reason_closes_the_box_as_today():
    book, _, _ = book_with()
    book.close("p1", "elsewhere")
    assert book.items == {}


def test_the_open_page_hears_the_box_closed_at_the_switch():
    book, _, seen = book_with()
    book.close("p1", "timeout")
    assert seen == [("prompt_closed", {"id": "p1", "how": "timeout"})]


def test_the_sweep_keeps_a_box_on_the_screen_past_the_grace_time():
    book, clock, seen = book_with()
    book.close("p1", "screen")
    clock.now += prompts.GRACE * 10
    assert book.sweep([row("waiting", SWITCH_MS + 1)]) == []
    assert "p1" in book.items and len(seen) == 1


def test_a_box_on_the_screen_leaves_when_its_session_moves_on():
    book, _, seen = book_with()
    book.close("p1", "screen")
    assert book.sweep([row("busy", SWITCH_MS + 1)]) == [("p1", "answered_on_screen")]
    assert book.items == {} and len(seen) == 1  # the page heard of it at the switch, not again


def test_a_busy_row_updated_before_the_switch_keeps_the_box_listed():
    book, _, _ = book_with()
    book.close("p1", "screen")
    assert book.sweep([row("busy", SWITCH_MS - 1)]) == []
    assert "p1" in book.items


def test_a_box_on_the_screen_leaves_when_its_session_ends():
    book, _, _ = book_with()
    book.close("p1", "timeout")
    assert book.sweep([]) == [("p1", "ended")]


def test_a_box_on_the_screen_leaves_after_thirty_minutes():
    book, clock, _ = book_with()
    book.close("p1", "screen")
    clock.now += prompts.ON_SCREEN_CAP - 1
    assert book.sweep([row("waiting", SWITCH_MS)]) == []
    clock.now += 1
    assert book.sweep([row("waiting", SWITCH_MS)]) == [("p1", "on_screen_cap")]


def test_nothing_turns_a_box_on_the_screen_back_into_waiting():
    book, _, _ = book_with()
    book.close("p1", "screen")
    book.close("p1", "timeout")  # a second close, as a hook that failed late would send
    with book.waiting(book.items["p1"]):
        pass
    assert book.items["p1"]["state"] == "on_screen"
    assert not book.answerable(book.items["p1"])


def test_a_box_on_the_screen_is_never_answered():
    book, _, _ = book_with()
    prompt = book.items["p1"]
    book.close("p1", "screen")
    assert answers.settle(book, prompt, {"decision": "allow"}, "page", book.publish) is False
    assert prompt["answer"] is None and not prompt["done"].is_set()


def test_a_late_approve_from_a_thread_before_and_after_the_switch():
    before, _, _ = book_with()
    prompt = before.items["p1"]
    settled = []
    worker = threading.Thread(
        target=lambda: settled.append(answers.settle(before, prompt, {"decision": "allow"}, "page", before.publish))
    )
    worker.start()
    worker.join()
    before.close("p1", "timeout")
    assert settled == [True] and prompt["answer"] == {"decision": "allow"} and before.items == {}

    after, _, _ = book_with()
    late = after.items["p1"]
    after.close("p1", "timeout")
    worker = threading.Thread(
        target=lambda: settled.append(answers.settle(after, late, {"decision": "allow"}, "page", after.publish))
    )
    worker.start()
    worker.join()
    assert settled == [True, False] and late["answer"] is None and after.items["p1"]["state"] == "on_screen"


def test_the_voice_question_tool_refuses_a_box_on_the_screen_before_its_kind_check():
    book, _, _ = book_with()
    book.close("p1", "screen")
    status, said = answers.answer(book, "p1", "1", None)
    assert status == 410 and said["say"] == answers.ON_SCREEN_SAY and said["answered"] is False


def test_an_answered_question_is_refused_as_on_the_screen_before_its_choice_is_read():
    book, _, _ = book_with(kind="question")
    asked = book.items["p1"]
    asked["hook"]["waiting"] = True  # a hook still holds it, so only the answer itself refuses
    asked["answer"] = {"answer": "a"}
    status, said = answers.answer(book, "p1", "not an option", None)
    assert status == 410 and said == {"answered": False, "status": 410, "say": answers.ON_THE_SCREEN}


async def _on_screen(c):
    made = (await c.post("/api/v1/prompts", json=APPROVAL, headers=BEARER)).json()
    await c.post(f"/api/v1/prompts/{made['id']}/close", json={"how": "screen"}, headers=BEARER)
    return made["id"]


async def test_answering_a_box_on_the_screen_gives_410_and_never_answered_true(tmp_path):
    app, _ = bridge(tmp_path)
    async with client(app) as c:
        pid = await _on_screen(c)
        late = await c.post(f"/api/v1/prompts/{pid}", json={"decision": "allow"}, headers=BEARER)
    assert late.status_code == 410
    assert late.json() == {"answered": False, "say": answers.ON_SCREEN_SAY}


async def test_the_phone_page_never_lists_a_box_on_the_screen(tmp_path):
    app, _ = bridge(tmp_path)
    async with client(app) as c:
        await _on_screen(c)
        listed = (await c.get("/api/v1/prompts", headers=BEARER)).json()["prompts"]
    assert listed == []


def hub(tmp_path):
    """The prompt tests' bridge, with its server kept for the voice's tools and the book."""
    (tmp_path / "home").mkdir(exist_ok=True)
    store = Store(tmp_path / "b.db")
    oauth = OAuthProvider(store, SECRET, HOST, static_token=SECRET)
    m = SessionManager(store, project_root=tmp_path / "home", client_factory=FakeClaude())
    seen = presence.Presence(desktop=lambda: AT_THE_DESK)
    server = build_server(m, oauth=oauth, conversations=lambda **k: [], live_dir=tmp_path / "live", presence=seen)
    return server, build_app(server)


async def test_a_wait_on_a_box_on_the_screen_is_refused_and_does_not_list_it_as_waiting(tmp_path):
    server, app = hub(tmp_path)
    async with client(app) as c:
        pid = await _on_screen(c)
        waited = await c.get(f"/api/v1/prompts/{pid}/wait?seconds=1", headers=BEARER)
    book = server.prompt_book
    assert waited.status_code == 410
    assert book.items[pid]["state"] == "on_screen" and not book.hook_waits(book.items[pid])


async def test_a_remote_box_on_the_screen_gives_the_page_the_other_bridges_410_and_say():
    said = {"answered": False, "say": answers.ON_SCREEN_SAY}

    async def other_bridge(prompt_id, body):
        return 410, said

    page = api.EventApi.__new__(api.EventApi)
    page.prompts, page.answer_remote = {}, other_bridge

    async def allowed(request):
        return None

    page._change_allowed = allowed
    transport = httpx.ASGITransport(app=_one_route(page))
    async with httpx.AsyncClient(transport=transport, base_url="http://bridge") as c:
        got = await c.post("/api/v1/prompts/laptop-a/p1", json={"decision": "allow"})
    assert got.status_code == 410 and got.json() == said


def _one_route(page):
    from starlette.applications import Starlette
    from starlette.routing import Route

    return Starlette(routes=[Route("/api/v1/prompts/{prompt:path}", page.answer_prompt, methods=["POST"])])


def test_another_bridges_box_on_the_screen_is_never_offered_as_answerable():
    across = fleet.Fleet()
    seen = {
        "state": "online",
        "approvals": [
            {"id": "p1", "session_id": "s1", "tool": "Bash", "input": "ls", "on_screen": True},
            {"id": "p2", "session_id": "s1", "tool": "Bash", "input": "pwd"},
        ],
    }
    assert [p["id"] for p in across._prompts_of("laptop-a", seen)] == ["laptop-a/p2"]


async def test_a_box_on_the_screen_has_nothing_an_older_hub_reads_as_answerable(tmp_path):
    """An older hub reads only 'approvals' from list_pending_approvals; a box never goes there."""
    server, app = hub(tmp_path)
    async with client(app) as c:
        await _on_screen(c)
    async with Client(server) as voice:
        listed = (await voice.call_tool("list_pending_approvals", {})).structured_content
    assert listed["approvals"] == [] and [b["on_screen"] for b in listed["boxes"]] == [True]
    assert listed["boxes"][0]["say"] == answers.ON_SCREEN_SAY
