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


# -- the hook's record, the one-to-one map of sessions and processes, and the match (v1.3) ---

OTHER = "99999999-2222-3333-4444-555555555555"
A = denials.Proc(100, "5000")
B = denials.Proc(200, "6000")


class Alive:
    def __init__(self, *procs):
        self.procs = set(procs)

    def __call__(self, proc):
        return proc in self.procs


def matcher(*alive):
    return denials.Matcher(denials.Binder(Alive(*alive) if alive else Alive(A, B)))


def refused(tool_use_id="t1", command="touch made.txt", session=SESSION, tool="Bash"):
    return denials.Refusal(session, tool_use_id, tool, {"command": command}, f"u-{tool_use_id}")


def record_of(refusal):
    return denials.Record(
        refusal.session, refusal.tool_use_id, refusal.tool, denials.canonical(refusal.tool, refusal.input)
    )


def test_a_matched_pair_gives_exactly_one_row():
    m = matcher()
    found = refused()
    assert m.record(record_of(found), A, nested=False)
    assert m.row(found) == found
    assert m.row(found) is None  # the record made its one row


def test_a_refusal_with_no_matching_record_gives_no_row():
    m = matcher()
    found = refused()
    assert m.row(found) is None
    m.record(record_of(refused(command="touch other")), A, nested=False)  # the same call id, another command
    assert m.row(found) is None
    m.record(record_of(refused(tool_use_id="t2")), A, nested=False)  # the same command, another call
    assert m.row(found) is None


def test_a_refusal_line_appended_to_another_sessions_transcript_gives_no_row():
    """Session B writes a refusal into A's transcript; B's hook can only record B's own calls."""
    m = matcher()
    assert m.record(record_of(refused("t9", session=OTHER)), B, nested=False)  # B's own record binds B
    forged = refused("t9", session=SESSION)  # the same call, written into A's transcript
    assert not m.record(record_of(forged), B, nested=False)  # B can't speak for A
    assert m.row(forged) is None


def test_a_record_from_outside_the_sessions_own_process_gives_no_row():
    m = matcher()
    m.binder.pin(SESSION, A)  # a role the bridge launched
    found = refused()
    assert not m.record(record_of(found), B, nested=False)
    assert m.row(found) is None


def test_a_socket_peer_with_no_claude_ancestor_is_dropped_and_never_bound():
    m = matcher()
    assert not m.record(record_of(refused()), None, nested=False)
    assert SESSION not in m.binder.bound


def test_two_processes_claiming_one_id_give_no_row():
    m = matcher()
    assert m.record(record_of(refused("t1")), A, nested=False)
    assert not m.record(record_of(refused("t2")), B, nested=False)  # e.g. claude --resume <id> elsewhere
    assert not m.record(record_of(refused("t3")), A, nested=False)  # the id stays in conflict
    assert m.binder.bound[SESSION] == A


def test_a_bound_process_naming_a_second_id_is_dropped():
    m = matcher()
    assert m.record(record_of(refused("t1")), A, nested=False)
    assert not m.record(record_of(refused("t2", session=OTHER)), A, nested=False)
    assert OTHER not in m.binder.bound


def test_a_claude_under_a_claude_ancestor_is_never_bound():
    m = matcher()
    assert not m.record(record_of(refused()), A, nested=True)
    assert SESSION not in m.binder.bound


def test_after_the_bound_process_exits_a_new_one_binds():
    alive = Alive(A, B)
    m = denials.Matcher(denials.Binder(alive))
    m.record(record_of(refused("t1")), A, nested=False)
    assert not m.record(record_of(refused("t2")), B, nested=False)  # conflict while A lives
    alive.procs.discard(A)
    assert m.record(record_of(refused("t3")), B, nested=False)
    assert m.binder.bound[SESSION] == B


def test_after_a_restart_a_forged_record_for_an_unbound_id_from_another_tree_binds_nothing():
    """The forging command is itself a call of B's, so B's own record binds B first."""
    m = matcher()  # a fresh bridge: nothing bound
    assert m.record(record_of(refused("t1", session=OTHER)), B, nested=False)  # B's hook, for B's Bash call
    assert not m.record(record_of(refused("t2", session=SESSION)), B, nested=False)  # what that call posts
    assert SESSION not in m.binder.bound


def test_a_subagents_refusal_makes_one_row_under_the_parent(tmp_path):
    folder = tmp_path / SESSION / "subagents"
    folder.mkdir(parents=True)
    path = folder / "agent-a1.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in (call("t1", "touch a"), result("t1"))) + "\n", encoding="utf-8")
    (found,) = reader(tmp_path).read(path)
    m = matcher()
    assert m.record(record_of(found), A, nested=False)  # the subagent's hook names the parent's id
    assert m.row(found) == found and found.session == SESSION


def test_a_call_is_hashed_by_what_it_would_do():
    bash = denials.canonical("Bash", {"command": "ls", "description": "list"})
    assert bash == denials.canonical("Bash", {"command": "ls", "description": "other words"})
    assert bash != denials.canonical("Bash", {"command": "ls", "dangerouslyDisableSandbox": True})
    edit = denials.canonical("Edit", {"file_path": "/a", "old_string": "x", "new_string": "y"})
    assert edit == denials.canonical("Edit", {"file_path": "/a", "old_string": "z", "new_string": "y"})
    assert edit != denials.canonical("Edit", {"file_path": "/a", "old_string": "x", "new_string": "q"})
    assert denials.canonical("Grep", {"a": 1, "b": 2}) == denials.canonical("Grep", {"b": 2, "a": 1})
