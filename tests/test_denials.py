"""Refusals read from a session's transcript (never-blocked-v1, N2's transcript path, #410).

In dontAsk mode Claude Code refuses a call that would prompt, and no hook hears it: the refusal
is written into the session's transcript as an error result to the refused call. The reader
finds those, from where it stopped, and gives each refused call once. Turning one into a row
for the owner waits on the design's v1.3, which matches it to the hook's own record.
"""

from __future__ import annotations

import json
from pathlib import Path

from claude_voice import denials

SESSION = "11111111-2222-3333-4444-555555555555"
REFUSAL = (
    "Permission to use Bash has been denied because Claude Code is running in don't ask mode. "
    "IMPORTANT: You *may* attempt to accomplish this action using other tools."
)


def call(tool_use_id: str, command: str, session: str = SESSION, tool: str = "Bash") -> dict:
    block = {"type": "tool_use", "id": tool_use_id, "name": tool, "input": {"command": command}}
    return {"type": "assistant", "uuid": f"a-{tool_use_id}", "sessionId": session, "message": {"content": [block]}}


def result(tool_use_id: str, text: str = REFUSAL, session: str = SESSION, error: bool = True) -> dict:
    block = {"type": "tool_result", "tool_use_id": tool_use_id, "is_error": error, "content": text}
    return {"type": "user", "uuid": f"u-{tool_use_id}", "sessionId": session, "message": {"content": [block]}}


def transcript(folder: Path, *lines: dict, session: str = SESSION) -> Path:
    path = folder / f"{session}.jsonl"
    with path.open("a", encoding="utf-8") as f:
        for line in lines:
            f.write(json.dumps(line) + "\n")
    return path


def reader(tmp_path: Path) -> denials.Reader:
    return denials.Reader(tmp_path / "state" / "denials.json")


def test_a_refusal_in_a_transcript_is_found_with_the_call_it_refused(tmp_path):
    path = transcript(tmp_path, call("t1", "touch made.txt"), result("t1"))
    (found,) = reader(tmp_path).read(path)
    assert (found.session, found.tool_use_id, found.tool) == (SESSION, "t1", "Bash")
    assert found.input == {"command": "touch made.txt"} and found.uuid == "u-t1"


def test_a_tool_result_that_is_not_a_refusal_is_no_refusal(tmp_path):
    ran = transcript(tmp_path, call("t1", "ls"), result("t1", "a.txt", error=False))
    failed = transcript(tmp_path, call("t2", "false"), result("t2", "Exit code 1"))
    assert reader(tmp_path).read(ran) == [] and reader(tmp_path).read(failed) == []


def test_each_refused_call_is_given_once_by_its_tool_use_id(tmp_path):
    path = transcript(tmp_path, call("t1", "touch made.txt"), result("t1"))
    once = reader(tmp_path)
    assert len(once.read(path)) == 1
    transcript(tmp_path, call("t1", "touch made.txt"), result("t1"))  # the same call and refusal again
    assert once.read(path) == []


def test_a_reader_started_again_gives_nothing_twice(tmp_path):
    path = transcript(tmp_path, call("t1", "touch a"), result("t1"))
    assert len(reader(tmp_path).read(path)) == 1
    assert reader(tmp_path).read(path) == []  # a new reader, the same kept state
    transcript(tmp_path, call("t2", "touch b"), result("t2"))
    assert [r.tool_use_id for r in reader(tmp_path).read(path)] == ["t2"]


def test_the_reader_reads_only_lines_added_since_it_last_stopped(tmp_path, monkeypatch):
    path = transcript(tmp_path, call("t1", "touch a"), result("t1"))
    kept = reader(tmp_path)
    kept.read(path)
    seen = []
    real = denials._lines
    monkeypatch.setattr(denials, "_lines", lambda raw: seen.append(raw) or real(raw))
    transcript(tmp_path, call("t2", "touch b"), result("t2"))
    kept.read(path)
    assert b"touch a" not in b"".join(seen) and b"touch b" in b"".join(seen)


def test_a_half_written_last_line_waits_for_its_end(tmp_path):
    path = transcript(tmp_path, call("t1", "touch a"))
    whole = json.dumps(result("t1")) + "\n"
    with path.open("a", encoding="utf-8") as f:
        f.write(whole[:40])
    kept = reader(tmp_path)
    assert kept.read(path) == []
    with path.open("a", encoding="utf-8") as f:
        f.write(whole[40:])
    assert [r.tool_use_id for r in kept.read(path)] == ["t1"]


def test_a_line_whose_session_differs_from_its_file_is_dropped(tmp_path):
    other = "99999999-2222-3333-4444-555555555555"
    path = transcript(tmp_path, call("t1", "touch a", session=other), result("t1", session=other))
    assert reader(tmp_path).read(path) == []


def test_a_transcript_that_was_cut_or_replaced_is_read_from_its_start(tmp_path):
    path = transcript(tmp_path, call("t1", "touch a"), result("t1"), call("t2", "touch b"), result("t2"))
    kept = reader(tmp_path)
    kept.read(path)
    path.write_text("", encoding="utf-8")
    transcript(tmp_path, call("t3", "touch c"), result("t3"))
    assert [r.tool_use_id for r in kept.read(path)] == ["t3"]


def test_a_subagents_refusal_belongs_to_the_session_that_started_it(tmp_path):
    folder = tmp_path / SESSION / "subagents"
    folder.mkdir(parents=True)
    path = folder / "agent-a1.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in (call("t1", "touch a"), result("t1"))) + "\n", encoding="utf-8")
    (found,) = reader(tmp_path).read(path)
    assert found.session == SESSION


def test_the_readers_kept_state_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(denials, "KEPT", 3)
    kept = reader(tmp_path)
    for i in range(6):
        sid = f"{i}" * 8 + SESSION[8:]
        path = transcript(tmp_path, call(f"t{i}", "touch a", session=sid), result(f"t{i}", session=sid), session=sid)
        assert len(kept.read(path)) == 1
    state = json.loads((tmp_path / "state" / "denials.json").read_text(encoding="utf-8"))
    assert len(state["seen"]) == 3 and len(state["offsets"]) == 3
