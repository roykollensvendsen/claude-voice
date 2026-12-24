"""The edges of reading and reaching sessions: broken lines, missing files, failed starts and stops."""

import dataclasses
import json
import logging
import signal
import subprocess
import types

import pytest
from claude_agent_sdk import ResultMessage, ToolResultBlock, project_key_for_directory

from claude_voice import transcripts
from claude_voice.transcripts import (
    REFUSED,
    Courier,
    SideReader,
    _send_answer,
    _sent_outcome,
    continued_in,
    doing_line,
    pending_tool,
    read_raw_transcript,
)
from claude_voice.transcripts import (
    summarize as the_real_summarize,  # the suite swaps transcripts.summarize
)

CWD = "/home/someone/project"


def transcript(tmp_path, *lines, sid="sid-1"):
    """Write a transcript whose lines are JSON entries, or raw text kept as it is."""
    path = tmp_path / project_key_for_directory(CWD) / f"{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join((x if isinstance(x, str) else json.dumps(x)) + "\n" for x in lines), encoding="utf-8", newline=""
    )
    return path


def said(text):
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def tool(kind, name_or_id, **more):
    block = {"type": kind, **more}
    block["name" if kind == "tool_use" else "tool_use_id"] = name_or_id
    return {"type": "assistant" if kind == "tool_use" else "user", "message": {"content": [block]}}


# --- reading a transcript's tail ---


def test_a_hand_over_is_found_past_broken_lines_and_none_without_one(tmp_path):
    transcript(tmp_path, said("Moving on."), {"type": "continued-in", "continuedInSessionId": "new-1"}, "{broken")
    assert continued_in("sid-1", CWD, tmp_path) == "new-1"
    transcript(tmp_path, {"type": "queue-operation"}, "{broken", sid="sid-2")
    assert continued_in("sid-2", CWD, tmp_path) is None


def test_a_tool_still_waiting_is_named_and_one_answered_or_in_a_subagent_is_not(tmp_path):
    transcript(
        tmp_path,
        tool("tool_use", "Bash", id="a"),
        tool("tool_result", "a"),
        "{broken",
        {
            "type": "assistant",
            "isSidechain": True,
            "message": {"content": [{"type": "tool_use", "id": "s", "name": "Grep"}]},
        },
        {"type": "assistant", "message": {"content": ["not a block", {"type": "tool_use", "id": "b", "name": "Edit"}]}},
        tool("tool_use", "AskUserQuestion", id="q"),
    )
    assert pending_tool("sid-1", CWD, tmp_path) == "Edit"


def test_no_tool_is_waiting_in_a_transcript_that_is_missing_or_all_answered(tmp_path):
    assert pending_tool("missing", CWD, tmp_path) is None
    transcript(tmp_path, tool("tool_use", "Bash", id="a"), tool("tool_result", "a"))
    assert pending_tool("sid-1", CWD, tmp_path) is None


def test_what_a_session_is_doing_is_read_past_a_broken_line_at_the_end(tmp_path):
    transcript(tmp_path, said("Tests pass now. More follows."), "{broken")
    assert doing_line("sid-1", CWD, tmp_path) == "Tests pass now."


# --- reading a whole transcript, from where it left off ---


@pytest.fixture
def fresh_reads(monkeypatch):
    monkeypatch.setattr(transcripts, "_read_so_far", {})
    return transcripts._read_so_far


def test_a_transcript_written_again_from_the_start_is_read_again_from_the_start(tmp_path, fresh_reads):
    path = transcript(tmp_path, said("First, a long answer that takes room."), said("Second."))
    assert len(read_raw_transcript("sid-1", CWD, tmp_path)) == 2
    path.write_text(json.dumps(said("New.")) + "\n", encoding="utf-8", newline="")
    assert [m.message["content"][0]["text"] for m in read_raw_transcript("sid-1", CWD, tmp_path)] == ["New."]


def test_a_line_that_is_not_json_is_left_out_of_a_transcript(tmp_path, fresh_reads):
    transcript(tmp_path, "not json", said("Kept."))
    assert len(read_raw_transcript("sid-1", CWD, tmp_path)) == 1


def test_a_transcript_that_cannot_be_opened_reads_as_empty(tmp_path, fresh_reads):
    (tmp_path / project_key_for_directory(CWD) / "sid-1.jsonl").mkdir(parents=True)
    assert read_raw_transcript("sid-1", CWD, tmp_path) == []


def test_only_the_most_recently_read_transcripts_are_kept(tmp_path, fresh_reads, monkeypatch):
    monkeypatch.setattr(transcripts, "READ_CACHE", 2)
    for sid in ("a", "b", "c"):
        transcript(tmp_path, said(sid), sid=sid)
        read_raw_transcript(sid, CWD, tmp_path)
    assert [p.stem for p in fresh_reads] == ["b", "c"]


def test_the_sdk_reader_is_asked_for_the_session_in_its_folder(monkeypatch):
    asked = []
    monkeypatch.setattr(transcripts, "get_session_messages", lambda sid, directory: asked.append((sid, directory)))
    transcripts.read_transcript("sid-1", CWD)
    assert asked == [("sid-1", CWD)]


# --- what Claude Code answers about a send ---


def answer(content, is_error=False):
    return ToolResultBlock(tool_use_id="t", content=content, is_error=is_error)


def test_a_send_claude_code_stopped_or_answered_in_words_is_not_delivered():
    assert _send_answer(answer("stopped by a hook", is_error=True)) == (False, "stopped by a hook")
    assert _send_answer(answer("plain words")) == (False, "plain words")
    assert _send_answer(answer([{"type": "text", "text": "[1, 2]"}])) == (False, "[1, 2]")
    assert _send_answer(answer(None)) == (False, "")


def test_a_session_that_does_not_want_the_message_is_reported_as_refused():
    assert _sent_outcome("worker", (False, "The session doesn't want messages now.")) == (False, REFUSED)


# --- the courier ---


def test_a_reply_that_cannot_be_passed_on_is_logged_and_the_courier_goes_on(caplog):
    def breaks(sender, body):
        raise RuntimeError("no listener")

    courier = Courier(client_factory=lambda options: None, on_reply=breaks)
    with caplog.at_level(logging.ERROR, logger="claude_voice"):
        courier._heard("worker", "done")
    assert "could not be passed on" in caplog.text


async def test_a_helper_that_broke_between_messages_fails_the_next_carry():
    courier = Courier(client_factory=lambda options: None)
    courier._client = object()
    courier._said.put_nowait(RuntimeError("helper gone"))
    with pytest.raises(RuntimeError, match="helper gone"):
        await courier._carry("worker", "hello")


# --- one-shot summaries and side questions ---


def done(text):
    return ResultMessage(
        subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1, session_id="r", result=text
    )


def test_a_transcript_s_line_ends_at_a_newline_only(tmp_path):
    """A command's output holding U+2028 cut its own line in two, so its result went unseen: the session
    read as waiting for a permission to run the command, and its later words as cut."""
    ran = {
        "type": "user",
        "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "a\u2028b"}]},
    }
    call = tool("tool_use", "Bash", id="t1", input={})
    lines = [{"type": "assistant", "message": {"content": [call]}}, ran, said("All\u2028done.")]
    transcript(tmp_path, *(json.dumps(line, ensure_ascii=False) for line in lines))
    assert pending_tool("sid-1", CWD, tmp_path) is None
    assert "done" in doing_line("sid-1", CWD, tmp_path)


class OneShot:
    prompts: list[str] = []

    def __init__(self, options):
        self.options = options

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def query(self, prompt):
        OneShot.prompts.append(prompt)

    async def receive_response(self):
        yield done("  Kort svar.  ")


async def test_a_summary_is_asked_in_the_language_given_whatever_the_conversation_is_in(monkeypatch):
    OneShot.prompts = []
    monkeypatch.setattr(transcripts, "ClaudeSDKClient", OneShot)
    assert await the_real_summarize("Owner: hi", None, "norsk") == "Kort svar."
    assert OneShot.prompts[0].startswith("Answer in norsk, whatever language the conversation is in.")


class Broken:
    made = 0

    def __init__(self, options):
        Broken.made += 1

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def query(self, prompt):
        raise ConnectionError("helper died")


async def test_a_side_question_whose_helper_breaks_twice_raises_after_a_fresh_try():
    Broken.made = 0
    reader = SideReader(client_factory=Broken)
    with pytest.raises(ConnectionError):
        await reader("Owner: hi", "What now?")
    assert Broken.made == 2 and reader._client is None


@pytest.mark.parametrize(("said", "failed"), [("You've hit your limit", True), (None, False)])
async def test_a_small_model_s_error_is_not_told_as_its_answer(monkeypatch, said, failed):
    """At the usage limit, peek_session and digest_session answered with the limit's own message."""

    class Failing(OneShot):
        async def receive_response(self):
            yield dataclasses.replace(done(said), is_error=failed)

    monkeypatch.setattr(transcripts, "ClaudeSDKClient", Failing)
    with pytest.raises(RuntimeError, match="hit your limit" if said else "gave no answer"):
        await the_real_summarize("Owner: hi", None)
    with pytest.raises(RuntimeError, match="hit your limit" if said else "gave no answer"):
        await SideReader(client_factory=Failing)("Owner: hi", "What now?")


def test_the_shared_reader_is_made_once_and_then_kept(monkeypatch):
    monkeypatch.setattr(transcripts, "_reader", None)
    first = transcripts.shared_reader()
    assert transcripts.shared_reader() is first


# --- starting and stopping sessions ---


class Proc:
    def __init__(self, out=b"", err=b"", code=0, hangs=False):
        self.out, self.err, self.returncode, self.hangs = out, err, code, hangs

    async def communicate(self):
        if self.hangs:
            raise TimeoutError
        return self.out, self.err


@pytest.fixture
def started(monkeypatch):
    """Every process the code under test starts, and the next ones it gets back, in order."""
    calls, procs = [], []

    async def exec_(*argv, **how):
        calls.append((argv, how))
        return procs.pop(0)

    monkeypatch.setattr(transcripts.procs, "claude_or_fail", lambda: "/bin/claude")
    monkeypatch.setattr(transcripts.asyncio, "create_subprocess_exec", exec_)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "the-starting-session")
    return types.SimpleNamespace(calls=calls, procs=procs)


async def test_a_background_start_runs_claude_without_the_starting_session_s_identity(started):
    started.procs.append(Proc())
    await transcripts.start_background("/work", "worker")
    argv, how = started.calls[0]
    assert argv[:2] == ("/bin/claude", "--bg") and how["cwd"] == "/work"
    assert "CLAUDE_CODE_SESSION_ID" not in how["env"]


async def test_a_background_start_claude_refuses_says_why(started):
    started.procs.append(Proc(out=b"no such model\n", code=1))
    with pytest.raises(RuntimeError, match="no such model"):
        await transcripts.start_background("/work", "worker")
    started.procs.append(Proc(code=2))
    with pytest.raises(RuntimeError, match="claude --bg exited 2"):
        await transcripts.start_background("/work", "worker")


async def test_a_window_that_stays_open_holds_the_session_and_one_that_fails_says_why(started, monkeypatch):
    monkeypatch.setattr(transcripts, "login_shell", lambda: "/bin/bash")
    monkeypatch.setattr(transcripts.procs, "find", lambda name: f"/usr/bin/{name}")
    started.procs.append(Proc(hangs=True))
    await transcripts.start_background("/work", "worker", terminal=["kitty", "--"])
    assert started.calls[0][0][0] == "/usr/bin/kitty"
    assert started.calls[0][1]["start_new_session"] is True
    started.procs.append(Proc())
    await transcripts.start_background("/work", "worker", terminal=["kitty", "--"])
    started.procs.append(Proc(err=b"cannot open display\n", code=1))
    with pytest.raises(RuntimeError, match="cannot open display"):
        await transcripts.start_background("/work", "worker", terminal=["kitty", "--"])
    started.procs.append(Proc(code=3))
    with pytest.raises(RuntimeError, match="kitty exited 3"):
        await transcripts.start_background("/work", "worker", terminal=["kitty", "--"])


async def test_a_background_session_is_stopped_by_the_job_id_claude_lists_for_it(started):
    jobs = [{"id": "other", "sessionId": "x"}, {"id": "job-7", "sessionId": "session-long-id"}]
    started.procs += [Proc(out=json.dumps(jobs).encode()), Proc()]
    await transcripts.stop_background("session-long-id")
    assert started.calls[1][0] == ("/bin/claude", "stop", "job-7")


async def test_an_unreadable_job_list_stops_by_the_session_s_short_id(started):
    started.procs += [Proc(out=b"not json"), Proc()]
    await transcripts.stop_background("session-long-id")
    assert started.calls[1][0] == ("/bin/claude", "stop", "session-")


async def test_a_stop_claude_refuses_says_why(started):
    started.procs += [Proc(out=b"[]"), Proc(out=b"no such job\n", code=1)]
    with pytest.raises(RuntimeError, match="no such job"):
        await transcripts.stop_background("session-long-id")
    started.procs += [Proc(out=b"[]"), Proc(code=4)]
    with pytest.raises(RuntimeError, match="claude stop exited 4"):
        await transcripts.stop_background("session-long-id")


def test_a_window_is_stopped_by_ending_its_process_and_never_without_one(monkeypatch):
    killed = []
    monkeypatch.setattr(transcripts.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    transcripts.stop_window(4242)
    assert killed == [(4242, signal.SIGTERM)]
    for pid in (0, 1):
        with pytest.raises(RuntimeError, match="did not say which process"):
            transcripts.stop_window(pid)
    assert len(killed) == 1


# --- the owner's login shell ---


def test_no_login_shell_is_used_on_windows(monkeypatch):
    monkeypatch.setattr(transcripts.sys, "platform", "win32")
    assert transcripts.login_shell({"SHELL": "/bin/bash"}) is None


def test_without_a_shell_set_the_password_database_names_it(monkeypatch):
    pwd = pytest.importorskip("pwd")
    monkeypatch.setattr(transcripts.sys, "platform", "linux")
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: types.SimpleNamespace(pw_shell="/usr/bin/zsh"))
    assert transcripts.login_shell({}) == "/usr/bin/zsh"


def test_a_user_unknown_to_the_password_database_or_an_odd_shell_gets_none(monkeypatch):
    pwd = pytest.importorskip("pwd")
    monkeypatch.setattr(transcripts.sys, "platform", "linux")

    def unknown(uid):
        raise KeyError(uid)

    monkeypatch.setattr(pwd, "getpwuid", unknown)
    assert transcripts.login_shell({}) is None
    assert transcripts.login_shell({"SHELL": "/usr/bin/fish"}) is None


# --- open pull requests ---


@pytest.fixture
def gh(monkeypatch):
    monkeypatch.setattr(transcripts.procs, "find", lambda name: "/usr/bin/gh" if name == "gh" else None)


def test_the_open_pull_requests_are_listed_with_their_draft_state(gh, monkeypatch):
    rows = [{"number": 7, "title": "Fix", "url": "https://example.invalid/7", "isDraft": True}]

    def run(argv, **how):
        assert argv[:3] == ["/usr/bin/gh", "pr", "list"] and how["cwd"] == "/work"
        return types.SimpleNamespace(stdout=json.dumps(rows))

    monkeypatch.setattr(subprocess, "run", run)
    assert transcripts.open_pull_requests("/work") == [
        {"number": 7, "title": "Fix", "url": "https://example.invalid/7", "draft": True}
    ]


def test_no_pull_requests_without_gh_or_when_gh_fails(gh, monkeypatch):
    def fails(argv, **how):
        raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(subprocess, "run", fails)
    assert transcripts.open_pull_requests("/work") == []
    monkeypatch.setattr(transcripts.procs, "find", lambda name: None)
    assert transcripts.open_pull_requests("/work") == []
