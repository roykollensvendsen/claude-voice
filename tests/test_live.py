"""Talking to Claude Code sessions that are open elsewhere (e.g. in a terminal)."""

import json
import os
from types import SimpleNamespace

import pytest
from fakes import FakeClaude, result
from mcp.client import Client

from claude_voice import config
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store
from claude_voice.transcripts import recent_turns


def msg(type_, content):
    return SimpleNamespace(type=type_, message={"role": type_, "content": content})


TRANSCRIPT = [
    msg("user", "Fix the invoice export"),
    msg("assistant", [{"type": "thinking", "thinking": "hmm"}]),
    msg("assistant", [{"type": "text", "text": "Looking at export.py."}]),
    msg("assistant", [{"type": "tool_use", "id": "t1", "name": "Read", "input": {}}]),
    msg("user", [{"type": "tool_result", "tool_use_id": "t1", "content": "..."}]),
    msg("assistant", [{"type": "text", "text": "Fixed; totals now include VAT."}]),
    msg("user", [{"type": "text", "text": "Run the tests too"}]),
    msg("assistant", [{"type": "text", "text": "All 12 tests pass."}]),
]


def test_recent_turns_keeps_what_a_person_would_read():
    turns = recent_turns(TRANSCRIPT, limit=10)
    assert turns == [
        {"role": "user", "text": "Fix the invoice export"},
        {"role": "assistant", "text": "Looking at export.py.", "tools": []},
        {"role": "assistant", "text": "Fixed; totals now include VAT.", "tools": ["Read"]},
        {"role": "user", "text": "Run the tests too"},
        {"role": "assistant", "text": "All 12 tests pass.", "tools": []},
    ]


def test_recent_turns_limit_keeps_the_newest():
    assert [t["text"] for t in recent_turns(TRANSCRIPT, limit=2)] == [
        "Run the tests too",
        "All 12 tests pass.",
    ]


# -- through the MCP tools ------------------------------------------------------


@pytest.fixture
def root(tmp_path):
    (tmp_path / "src" / "billing").mkdir(parents=True)
    return tmp_path / "src"


@pytest.fixture
def live(tmp_path, root):
    d = tmp_path / "live"
    d.mkdir()
    (d / f"{os.getpid()}.json").write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "sessionId": "current-id",
                "cwd": str(root / "billing"),
                "name": "billing-ab",
                "status": "idle",
                "updatedAt": 0,
            }
        ),
        encoding="utf-8",
        newline="",
    )
    return d


class Recorder:
    def __init__(self, ok=True):
        self.sent = []
        self.ok = ok

    async def __call__(self, name, text):
        self.sent.append((name, text))
        return {"delivered": self.ok, "detail": "queued" if self.ok else "no such session"}


def server_for(tmp_path, root, live, deliver=None, read=None, claude=None):
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=claude or FakeClaude())
    srv = build_server(
        m,
        conversations=lambda directory=None, limit=None: [],
        live_dir=live,
        deliver=deliver or Recorder(),
        read_transcript=read or (lambda sid, directory: TRANSCRIPT),
    )
    return m, srv


async def call(client, name, **args):
    res = await client.call_tool(name, args)
    assert not res.is_error, res.content
    return res.structured_content


async def test_message_goes_to_the_open_session_by_name(tmp_path, root, live):
    deliver = Recorder()
    _, srv = server_for(tmp_path, root, live, deliver=deliver)
    async with Client(srv) as c:
        out = await call(c, "message_active_session", session="billing-ab", message="status?")
    assert deliver.sent == [("billing-ab", "status?")]
    assert out["delivered"] is True


async def test_a_message_says_where_to_wait_for_its_reply(tmp_path, root, live):
    """The answer carries next_after, so wait_for_session can take it as `after` with no read first."""
    seen = list(TRANSCRIPT)
    manager = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    empty = config.Config(config.Repos(), config.Paths(None, None, None, None), None)
    srv = build_server(
        manager,
        conversations=lambda directory=None, limit=None: [],
        live_dir=live,
        repo_config=empty,
        deliver=Recorder(),
        read_transcript=lambda sid, directory: seen,
    )
    async with Client(srv) as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="and the docs?")
        seen += [msg("user", "and the docs?"), msg("assistant", [{"type": "text", "text": "Docs updated."}])]
        got = await call(c, "wait_for_session", session="billing-ab", after=sent["next_after"], wait_seconds=1)
    assert sent["next_after"] == len(recent_turns(TRANSCRIPT, None)) - 1
    assert got["reply"] == "Docs updated."


async def test_message_to_an_unknown_session_is_refused(tmp_path, root, live):
    deliver = Recorder()
    _, srv = server_for(tmp_path, root, live, deliver=deliver)
    async with Client(srv) as c:
        res = await c.call_tool("message_active_session", {"session": "nope", "message": "hi"})
    assert res.is_error and "list_active_sessions" in res.content[0].text
    assert deliver.sent == []


async def test_read_session_output_uses_the_current_transcript(tmp_path, root, live):
    seen = []

    def read(sid, directory):
        seen.append((sid, directory))
        return TRANSCRIPT

    _, srv = server_for(tmp_path, root, live, read=read)
    async with Client(srv) as c:
        out = await call(c, "read_session_output", session="billing-ab", limit=2)
    assert seen == [("current-id", str(root / "billing"))]
    assert out["turns"][-1]["text"] == "All 12 tests pass."
    assert out["status"] == "idle"


def quiet_bridge(tmp_path, root, live, transcript):
    """A test bridge with an empty config, reading `transcript` for the idle session."""
    manager = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    empty = config.Config(config.Repos(), config.Paths(None, None, None, None), None)
    return build_server(
        manager,
        conversations=lambda directory=None, limit=None: [],
        live_dir=live,
        repo_config=empty,
        deliver=Recorder(),
        read_transcript=lambda sid, directory: transcript,
    )


def ends_with(text):
    """TRANSCRIPT, then one more question and `text` as the finished turn's last reply."""
    return [*TRANSCRIPT, msg("user", "Explain it all"), msg("assistant", [{"type": "text", "text": text}])]


FINAL_WORDS = " ".join(f"word{i}" for i in range(400))  # about 3,000 characters, far past max_chars


async def test_a_finished_turns_last_reply_comes_back_whole(tmp_path, root, live):
    before = len(recent_turns(TRANSCRIPT, None)) - 1
    async with Client(quiet_bridge(tmp_path, root, live, ends_with(FINAL_WORDS))) as c:
        got = await call(c, "wait_for_session", session="billing-ab", after=before, wait_seconds=1, max_chars=600)
    assert got["reply_final"] and got["reply"] == FINAL_WORDS
    assert "reply_cut" not in got


async def test_a_finished_turns_last_reply_is_read_whole(tmp_path, root, live):
    async with Client(quiet_bridge(tmp_path, root, live, ends_with(FINAL_WORDS))) as c:
        out = await call(c, "read_session_output", session="billing-ab", limit=2, max_chars=600)
    last = out["turns"][-1]
    assert (last["text"], last["cut"]) == (FINAL_WORDS, False)
    assert out["turns"][0]["text"] == "Explain it all"


async def test_a_reply_cut_at_the_bound_says_so(tmp_path, root, live):
    huge = "x" * 50_000
    before = len(recent_turns(TRANSCRIPT, None)) - 1
    async with Client(quiet_bridge(tmp_path, root, live, ends_with(huge))) as c:
        got = await call(c, "wait_for_session", session="billing-ab", after=before, wait_seconds=1)
        rest = await call(
            c,
            "read_session_output",
            session="billing-ab",
            turn=got["reply_cut"]["turn"],
            offset=got["reply_cut"]["next_offset"],
        )
    assert got["reply_cut"]["length"] == 50_000 and len(got["reply"]) < 50_000
    assert got["reply"].endswith("…") and rest["text"].startswith("x")


LONGER_THAN_THE_BOUND = "y" * 25_000


async def test_a_finished_reply_is_never_cut_below_max_chars(tmp_path, root, live):
    before = len(recent_turns(TRANSCRIPT, None)) - 1
    async with Client(quiet_bridge(tmp_path, root, live, ends_with(LONGER_THAN_THE_BOUND))) as c:
        got = await call(c, "wait_for_session", session="billing-ab", after=before, wait_seconds=1, max_chars=30_000)
    assert got["reply"] == LONGER_THAN_THE_BOUND and "reply_cut" not in got


async def test_a_finished_reply_is_read_at_max_chars_when_that_is_larger(tmp_path, root, live):
    async with Client(quiet_bridge(tmp_path, root, live, ends_with(LONGER_THAN_THE_BOUND))) as c:
        out = await call(c, "read_session_output", session="billing-ab", limit=1, max_chars=30_000)
    assert (out["turns"][-1]["text"], out["turns"][-1]["cut"]) == (LONGER_THAN_THE_BOUND, False)


async def test_attaching_backfills_recent_history(tmp_path, root, live):
    m, srv = server_for(tmp_path, root, live)
    async with Client(srv) as c:
        s = await call(c, "attach_conversation", claude_session_id="current-id")
        recap = await call(c, "session_recap", session_id=s["id"])
    assert recap["latest_text"] == "All 12 tests pass."
    assert recap["last_prompt"] == "Run the tests too"
    assert "history" in {e["kind"] for e in m.store.events(s["id"])}


async def test_an_attached_terminal_session_takes_its_folder_and_its_name(tmp_path, root, live):
    _, srv = server_for(tmp_path, root, live)
    async with Client(srv) as c:
        s = await call(c, "attach_conversation", claude_session_id="current-id")
    assert (s["project_path"], s["label"]) == (str(root / "billing"), "billing-ab")


async def test_a_turn_that_does_nothing_is_an_error(tmp_path, root, live):
    claude = FakeClaude([result("", "c-1", num_turns=0)])
    m, srv = server_for(tmp_path, root, live, claude=claude)
    async with Client(srv) as c:
        s = await call(c, "create_session", project="billing")
        await call(c, "send_task", session_id=s["id"], prompt="go")
        await m.wait(s["id"])
        recap = await call(c, "session_recap", session_id=s["id"])
    assert recap["status"] == "error"
    assert "open in another" in recap["last_error"]


# -- searching a long transcript ---------------------------------------------------

from claude_voice.transcripts import search_turns  # noqa: E402

LONG = [
    msg("user", "Set up the OAuth login for ChatGPT"),
    msg("assistant", [{"type": "text", "text": "OAuth works; tokens are stored hashed."}]),
    msg("user", "Now move Funnel to port 443"),
    msg("assistant", [{"type": "text", "text": "Funnel is on 443; port 10000 is closed."}]),
    msg("user", "What about the invoice export?"),
    msg(
        "assistant",
        [{"type": "text", "text": "x" * 500 + " The invoice export rounds VAT down. " + "y" * 500}],
    ),
]


def test_search_returns_only_matching_turns_best_first():
    hits = search_turns(recent_turns(LONG, limit=None), "funnel 443", limit=5)
    assert [h["turn"] for h in hits] == [3, 2]
    assert hits[0]["text"] == "Funnel is on 443; port 10000 is closed."
    assert hits[0]["role"] == "assistant"


def test_search_is_case_insensitive_and_ignores_unmatched_words():
    hits = search_turns(recent_turns(LONG, limit=None), "OAUTH banana", limit=5)
    assert [h["turn"] for h in hits] == [1, 0]  # equal relevance: newest first


def test_long_turns_are_cut_to_a_snippet_around_the_match():
    hits = search_turns(recent_turns(LONG, limit=None), "VAT", limit=1, context_chars=40)
    snippet = hits[0]["text"]
    assert "rounds VAT down" in snippet
    assert len(snippet) < 140
    assert snippet.startswith("…") and snippet.endswith("…")


def test_no_match_gives_nothing():
    assert search_turns(recent_turns(LONG, limit=None), "kubernetes", limit=5) == []


async def test_search_tool_reads_the_whole_transcript(tmp_path, root, live):
    _, srv = server_for(tmp_path, root, live, read=lambda sid, directory: LONG)
    async with Client(srv) as c:
        out = await call(c, "search_session_history", session="billing-ab", query="invoice")
    assert out["total_turns"] == 6
    assert [h["turn"] for h in out["matches"]] == [4, 5] or [h["turn"] for h in out["matches"]] == [
        5,
        4,
    ]


def test_words_match_at_word_starts_only():
    turns = [
        {"role": "user", "text": "Skriv en rapport"},
        {"role": "user", "text": "Porten er 443"},
    ]
    assert [h["turn"] for h in search_turns(turns, "port")] == [1]


# -- ids: bridge session ids and Claude session ids --------------------------------


async def test_session_tools_accept_the_claude_session_id(tmp_path, root, live):
    _, srv = server_for(tmp_path, root, live)
    async with Client(srv) as c:
        s = await call(c, "attach_conversation", claude_session_id="current-id")
        recap = await call(c, "session_recap", session_id="current-id")
        closed = await call(c, "close_session", session_id="current-id")
    assert recap["session_id"] == s["id"]
    assert closed["id"] == s["id"] and closed["status"] == "closed"


async def test_a_terminal_session_unknown_to_the_bridge_gets_a_clear_error(tmp_path, root, live):
    _, srv = server_for(tmp_path, root, live)
    async with Client(srv) as c:
        by_id = await c.call_tool("close_session", {"session_id": "current-id"})
        by_name = await c.call_tool("session_recap", {"session_id": "billing-ab"})
        missing = await c.call_tool("close_session", {"session_id": "nope"})
    assert by_id.is_error and "terminal" in by_id.content[0].text
    assert "message_active_session" in by_id.content[0].text
    assert by_name.is_error and "terminal" in by_name.content[0].text
    assert missing.is_error and "no session" in missing.content[0].text.lower()


async def test_active_sessions_say_whether_the_bridge_manages_them(tmp_path, root, live):
    _, srv = server_for(tmp_path, root, live)
    async with Client(srv) as c:
        before = await call(c, "list_active_sessions")
        await call(c, "attach_conversation", claude_session_id="current-id")
        after = await call(c, "list_active_sessions")
    assert before["sessions"][0]["managed_by_bridge"] is False
    assert after["sessions"][0]["managed_by_bridge"] is True


# -- answers sized for speech ------------------------------------------------------------

from claude_voice.transcripts import clip  # noqa: E402


def test_clip_cuts_at_a_word_and_marks_the_cut():
    assert clip("short", 20) == "short"
    assert clip("one two three four five", 12) == "one two…"
    assert len(clip("x" * 1000, 50)) <= 50


async def test_read_session_output_is_cut_to_max_chars(tmp_path, root, live):
    # a turn before the finished turn's last reply; that last reply itself comes back whole
    long = [
        msg("assistant", [{"type": "text", "text": "word " * 400}]),
        msg("assistant", [{"type": "text", "text": "Done."}]),
    ]
    _, srv = server_for(tmp_path, root, live, read=lambda sid, directory: long)
    async with Client(srv) as c:
        out = await call(c, "read_session_output", session="billing-ab", max_chars=100)
        default = await call(c, "read_session_output", session="billing-ab")
    assert len(out["turns"][0]["text"]) <= 100
    assert len(default["turns"][0]["text"]) <= 600


async def test_search_excerpts_follow_max_chars(tmp_path, root, live):
    long = [msg("assistant", [{"type": "text", "text": "a " * 300 + "needle " + "b " * 300}])]
    _, srv = server_for(tmp_path, root, live, read=lambda sid, directory: long)
    async with Client(srv) as c:
        out = await call(c, "search_session_history", session="billing-ab", query="needle", max_chars=80)
    assert "needle" in out["matches"][0]["text"]
    assert len(out["matches"][0]["text"]) <= 80


async def test_recap_texts_are_cut_to_max_chars(tmp_path, root, live):
    claude = FakeClaude([result("z " * 500, "c-1")])
    m, srv = server_for(tmp_path, root, live, claude=claude)
    async with Client(srv) as c:
        s = await call(c, "create_session", project="billing")
        await call(c, "send_task", session_id=s["id"], prompt="go")
        await m.wait(s["id"])
        recap = await call(c, "session_recap", session_id=s["id"], max_chars=60)
    assert len(recap["last_result"]) <= 60


async def test_cancel_says_plainly_that_a_terminal_session_cannot_be_stopped_from_here(tmp_path, root, live):
    _, srv = server_for(tmp_path, root, live)
    async with Client(srv) as c:
        out = await call(c, "cancel", session_id="billing-ab")
    assert out["status"] == "not_supported" and out["cancelled"] is False
    assert "screen" in out["reason"]


async def test_cancel_stops_only_the_turn_of_a_bridge_session_and_says_how(tmp_path, root, live):
    from fakes import Pause

    pause = Pause()
    m, srv = server_for(tmp_path, root, live, claude=FakeClaude([pause]))
    async with Client(srv) as c:
        s = await call(c, "create_session", project="billing")
        await call(c, "send_task", session_id=s["id"], prompt="go")
        await pause.reached.wait()
        out = await call(c, "cancel", session_id=s["id"])
        again = await call(c, "cancel", session_id=s["id"])
    assert out["status"] == "interrupted" and out["how"] == "sdk" and out["cancelled"] is True
    assert again["status"] == "not_running"


async def test_a_read_from_a_point_says_how_many_turns_it_left_for_later(tmp_path, root, live):
    turns = [
        msg("user", f"turn {i}") if i % 2 == 0 else msg("assistant", [{"type": "text", "text": f"turn {i}"}])
        for i in range(10)
    ]
    _, srv = server_for(tmp_path, root, live, read=lambda sid, directory: turns)
    async with Client(srv) as c:
        first = await call(c, "read_session_output", session="billing-ab", after=1, limit=3)
        rest = await call(c, "read_session_output", session="billing-ab", after=first["next_after"], limit=30)
    assert [t["index"] for t in first["turns"]] == [2, 3, 4]
    assert first["turns_left"] == 5
    assert rest["turns_left"] == 0


async def test_a_read_that_leaves_turns_for_later_still_shows_the_newest_reply(tmp_path, root, live):
    """A caller many turns behind must not miss what the session said last."""
    turns = [
        msg("user", f"turn {i}") if i % 2 == 0 else msg("assistant", [{"type": "text", "text": f"turn {i}"}])
        for i in range(10)
    ]
    _, srv = server_for(tmp_path, root, live, read=lambda sid, directory: turns)
    async with Client(srv) as c:
        behind = await call(c, "read_session_output", session="billing-ab", after=1, limit=3)
        caught_up = await call(c, "read_session_output", session="billing-ab", after=6, limit=30)
    assert behind["latest"] == {"index": 9, "role": "assistant", "text": "turn 9"}
    assert "latest" not in caught_up  # nothing left to read: the turns already end with it
