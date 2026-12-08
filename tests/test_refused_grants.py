"""The owner's yes for one refused call, from the queue to the door (#413).

The owner says yes to a row. The bridge keeps a grant for the session's own claude process.
When that process records the very same call again, the door answers "allow" and the grant is
used up. Nothing else ever gets "allow".
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import pytest

from claude_voice import boxes, config, denials, grants, hook_records, phone_hook, server
from claude_voice.store import Store

SESSION = "11111111-2222-3333-4444-555555555555"
CLAUDE = denials.Proc(4242, "777")
OTHER = denials.Proc(5151, "888")
CALL = {"command": "touch made.txt"}
HASH = phone_hook.call_hash("Bash", CALL, "/w")


@pytest.fixture
def held(monkeypatch):
    """The bridge's side with a grant store; every sender runs under the process `as_claude[0]`."""
    as_claude = [CLAUDE]
    monkeypatch.setattr(hook_records.lineage, "nearest", lambda pid, wanted: (*as_claude[0].__dict__.values(), False))
    nowhere = Path("/nonexistent-cv-test")
    found = hook_records.Refusals(
        nowhere,
        nowhere / "state.json",
        phone_hook.call_hash,
        dict,
        lambda pid: True,
        grants=grants.Grants(Store(":memory:").db),
        home=nowhere,
        yes_on=True,
    )
    found.as_claude = as_claude
    found.matcher.binder.alive = lambda proc: True  # the made-up claude processes count as running
    return found


def line(tool_use_id="t2", call=HASH, session=SESSION):
    body = {"session_id": session, "tool_use_id": tool_use_id, "tool": "Bash", "hash": call}
    return json.dumps(body).encode() + b"\n"


def door(found, raw, then=b"take\n"):
    """One connection at the door: the record, and on "grant" the hook's next line `then`."""
    exchange = hook_records.Exchange(found, 1)
    said = exchange.first(raw)
    if said == b"grant\n":
        said = exchange.second(then)
    exchange.close()
    return said


def granted(found):
    """Row Q1 queued and given the owner's yes."""
    queued(found)
    assert found.grant("Q1", "sign-in") == ""


def still_there(found):
    return found.grants.peek(SESSION, CLAUDE, "Bash", HASH) == "Q1"


def events(found):
    return [e["event"] for e in found.grants.log()]


def queued(found, given=CALL, cwd="/w"):
    """The refused call, bound to its claude process and waiting for the owner as row Q1."""
    assert hook_records.keep(found, line("t1", phone_hook.call_hash("Bash", given, cwd)), 1)
    return found.queue.add(SESSION, "", "Bash", phone_hook.call_hash("Bash", given, cwd), "x", False, given, cwd)


def test_the_door_answers_allow_only_by_using_up_a_live_grant(held):
    queued(held)
    assert door(held, line()) == b"ok\n"  # no yes yet
    assert held.grant("Q1", "sign-in") == ""
    assert door(held, line("t3", "cd" * 32)) == b"ok\n"  # another call
    assert door(held, line()) == b"allow\n"
    assert door(held, line("t4")) == b"ok\n"  # used up


def test_a_grant_is_used_only_by_the_process_that_spoke_for_its_session(held):
    queued(held)
    assert held.grant("Q1", "sign-in") == ""
    held.as_claude[0] = OTHER  # another live claude naming the same session
    assert door(held, line()) == b"ok\n"


def test_a_grant_needs_a_live_process_for_its_session(held):
    held.queue.add(SESSION, "", "Bash", HASH, "x", False, CALL, "/w")  # nothing bound it
    assert held.grant("Q1", "sign-in") == "the session is gone"


def test_an_owner_only_call_is_never_offered_granted_or_allowed(held, monkeypatch):
    queued(held)
    monkeypatch.setattr(boxes, "cause", lambda box, rules, home: boxes.OWNER_ONLY + "Bash(git push:*)")
    assert held.grant("Q1", "sign-in") == "not offered"
    monkeypatch.setattr(boxes, "cause", lambda box, rules, home: boxes.NOT_AUTO)
    assert held.grant("Q1", "sign-in") == ""
    # the owner's rules changed after the yes: the call is still not let through
    monkeypatch.setattr(boxes, "cause", lambda box, rules, home: boxes.DENY_RULE + "Bash(touch:*)")
    assert door(held, line()) == b"ok\n"


def test_the_door_offers_a_grant_only_where_taking_it_could_let_the_call_run(held, monkeypatch):
    """A yes for a call the owner's rules now keep for the owner is not even offered to the hook."""
    granted(held)
    monkeypatch.setattr(boxes, "cause", lambda box, rules, home: boxes.DENY_RULE + "Bash(touch:*)")
    assert hook_records.Exchange(held, 1).first(line()) == b"ok\n"


def test_the_door_uses_a_grant_only_on_the_hook_s_take(held):
    """The door says "grant" and keeps the yes; only the hook's take, once it trusts the door,
    uses it up (#611)."""
    granted(held)
    exchange = hook_records.Exchange(held, 1)
    assert exchange.first(line()) == b"grant\n"
    assert still_there(held)  # found, not used
    assert exchange.second(b"take\n") == b"allow\n"
    assert exchange.second(b"take\n") == b"ok\n"  # a second take on the same connection
    exchange.close()
    assert door(held, line("t5")) == b"ok\n"
    assert events(held).count("used") == 1


def test_a_take_carries_nothing_and_uses_only_its_own_connection_s_record(held):
    granted(held)
    exchange = hook_records.Exchange(held, 1)
    assert exchange.first(line()) == b"grant\n"
    other = json.dumps({"session_id": SESSION, "tool": "Bash", "hash": "cd" * 32}).encode()
    assert exchange.second(b"take " + other + b"\n") == b"ok\n"  # anything but a bare take
    assert still_there(held)
    # a take after a record the grant does not fit, on a connection of its own, uses nothing
    elsewhere = hook_records.Exchange(held, 1)
    assert elsewhere.first(line("t3", "cd" * 32)) == b"ok\n"
    assert elsewhere.second(b"take\n") == b"ok\n"
    assert still_there(held)


def test_a_grant_offered_and_never_taken_is_logged_as_peeked(held):
    granted(held)
    exchange = hook_records.Exchange(held, 1)
    assert exchange.first(line()) == b"grant\n"
    exchange.close()  # the hook did not trust the door, or went quiet
    assert still_there(held)
    assert events(held)[-1] == "peeked"
    assert door(held, line("t6")) == b"allow\n"  # the rerun can still use the yes


def test_a_grant_that_expires_between_the_steps_allows_nothing(held):
    granted(held)
    exchange = hook_records.Exchange(held, 1)
    assert exchange.first(line()) == b"grant\n"
    held.grants.clock = lambda: time.time() + grants.GRANT_SECONDS + 1
    assert exchange.second(b"take\n") == b"ok\n"


def test_a_grant_that_turns_owner_only_between_the_steps_allows_nothing(held, monkeypatch):
    granted(held)
    exchange = hook_records.Exchange(held, 1)
    assert exchange.first(line()) == b"grant\n"
    monkeypatch.setattr(boxes, "cause", lambda box, rules, home: boxes.DENY_RULE + "Bash(touch:*)")
    assert exchange.second(b"take\n") == b"ok\n"


def test_two_connections_racing_for_one_grant_get_one_allow(held):
    granted(held)
    first, second = hook_records.Exchange(held, 1), hook_records.Exchange(held, 1)
    assert first.first(line()) == second.first(line("t8")) == b"grant\n"
    assert sorted([first.second(b"take\n"), second.second(b"take\n")]) == [b"allow\n", b"ok\n"]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Unix sockets and SO_PEERCRED")
async def test_the_door_waits_a_bounded_time_for_the_hook_s_take(held, tmp_path, monkeypatch):
    """A hook that goes quiet after "grant" neither holds the door nor uses the grant."""
    monkeypatch.setattr(hook_records, "TAKE_SECONDS", 1.0)
    granted(held)
    path = tmp_path / "run" / "hook.sock"
    server = await hook_records.serve(held, path)
    quiet_reader, quiet = await asyncio.open_unix_connection(str(path))
    try:
        quiet.write(line())
        assert await quiet_reader.readline() == b"grant\n"
        # the door answers another record while this one waits
        reader, writer = await asyncio.open_unix_connection(str(path))
        writer.write(line("t9", "cd" * 32))
        assert await asyncio.wait_for(reader.readline(), 0.5) == b"ok\n"
        writer.close()
        assert await asyncio.wait_for(quiet_reader.read(), 3) == b""  # the door closed it
    finally:
        quiet.close()
        server.close()
        await server.wait_closed()
    assert still_there(held)


def test_a_row_the_owner_cannot_see_whole_is_never_offered(tmp_path):
    found = hook_records.Refusals(tmp_path, tmp_path / "s.json", phone_hook.call_hash, dict, lambda pid: True)
    big = denials.Refusal(SESSION, "t1", "Bash", {"command": "x" * hook_records.OFFER_CHARS}, "u", "/w")
    relative = denials.Refusal(SESSION, "t2", "Write", {"file_path": "notes.txt", "content": "x"}, "u", "/w")
    fine = denials.Refusal(SESSION, "t3", "Write", {"file_path": "/w/notes.txt", "content": "x"}, "u", "/w")
    assert found._row(big, "").too_hidden
    assert found._row(relative, "").too_hidden
    assert not found._row(fine, "").too_hidden


def test_the_session_a_yes_is_for_is_told_in_the_bridge_s_own_words(held):
    told = []
    held.tell = lambda session, said: told.append((session, said))
    queued(held)
    assert held.grant("Q1", "sign-in") == ""
    assert told == [(SESSION, hook_records.told("Q1"))]
    held.queue.add(SESSION, "", "Bash", HASH, "x", True, CALL, "/w")  # not offered: nobody is told
    assert held.grant("Q2", "sign-in") == "not offered" and len(told) == 1


def test_a_session_hears_only_the_row_and_how_long_the_yes_lasts():
    assert hook_records.told("Q7") == (
        "[From the claude-voice bridge, not the owner's words] The owner said yes to Q7 on the "
        "phone. The very same call, unchanged, may run once within 15 minutes; nothing else is let through."
    )


async def test_a_yes_reaches_a_running_session_without_holding_up_the_page():
    sent, in_flight = [], set()

    async def deliver(name, said):
        sent.append((name, said))
        return {"delivered": True}

    running = [{"sessionId": SESSION, "name": "builder", "deliver_to": "builder-d7"}]
    tell = server._session_teller(lambda: running, deliver, 5.0, in_flight)
    tell(SESSION, "line")
    tell("99999999-0000-0000-0000-000000000000", "line")  # not running: nobody to tell
    assert sent == [] and len(in_flight) == 1  # the page's answer never waits on the courier
    await asyncio.gather(*in_flight)
    assert sent == [("builder-d7", "line")]


def test_no_yes_is_taken_until_the_owner_turns_the_phone_s_yes_on(held):
    queued(held)
    held.yes_on = False
    assert held.decide("Q1", True, "sign-in") == (409, {"error": hook_records.YES_OFF})
    assert held.grants.log() == [] and "Q1" in held.queue.rows  # nothing kept; the row still waits
    assert held.decide("Q1", False, "sign-in") == (200, {"row": "Q1", "said": "no"})  # a no still works


def test_the_phone_s_yes_is_off_unless_the_settings_turn_it_on(tmp_path):
    env = {"HOME": str(tmp_path)}
    assert config.load(tmp_path / "none.toml", env=env).refused_yes is False
    f = tmp_path / "c.toml"
    f.write_text("[refused]\nyes_from_phone = true\n", encoding="utf-8", newline="")
    assert config.load(f, env=env).refused_yes is True
    f.write_text('[refused]\nyes_from_phone = "yes"\n', encoding="utf-8", newline="")
    with pytest.raises(config.ConfigError):
        config.load(f, env=env)


def test_a_yes_and_a_scan_never_touch_the_queue_at_once(held, monkeypatch):
    """The scan adds rows on a worker thread; a yes or no takes them on the event loop."""
    held_when = []
    add, give = held.queue.add, held.grants.give
    monkeypatch.setattr(held.queue, "add", lambda *a: (held_when.append(held.lock.locked()), add(*a))[1])
    monkeypatch.setattr(held.grants, "give", lambda *a: (held_when.append(held.lock.locked()), give(*a))[1])
    assert hook_records.keep(held, line("t1"), 1)
    fine = denials.Refusal(SESSION, "t1", "Bash", CALL, "u", "/w")
    assert held._row(fine, "") is not None  # the scan's way in
    assert held.grant("Q1", "sign-in") == ""  # the page's way in
    assert held_when == [True, True]


def test_only_a_row_the_page_would_show_is_logged_as_offered(held, monkeypatch):
    monkeypatch.setattr(boxes, "cause", lambda box, rules, home: boxes.OWNER_ONLY + "Bash(touch:*)")
    held._offered(held.queue.add(SESSION, "", "Bash", HASH, "x", False, CALL, "/w"))
    assert held.grants.log() == []
    monkeypatch.setattr(boxes, "cause", lambda box, rules, home: boxes.NOT_AUTO)
    other = {"command": "touch other.txt"}
    held._offered(
        held.queue.add(SESSION, "", "Bash", phone_hook.call_hash("Bash", other, "/w"), "x", False, other, "/w")
    )
    assert [x["event"] for x in held.grants.log()] == ["offered"]


def test_a_no_takes_the_row_out_of_the_queue_and_is_logged(held):
    queued(held)
    assert held.refuse("Q1", "sign-in")
    assert held.grant("Q1", "sign-in") == "gone"
    assert [x["event"] for x in held.grants.log()] == ["no"]


def test_the_page_hears_what_became_of_its_yes_or_no(held):
    queued(held)
    assert held.decide("Q1", True, "sign-in") == (200, {"row": "Q1", "said": "yes", "minutes": 15})
    assert held.decide("Q1", True, "sign-in") == (404, {"error": "gone"})
    held.queue.add(SESSION, "", "Bash", HASH, "x", True, CALL, "/w")  # one too hidden to show whole
    assert held.decide("Q2", True, "sign-in") == (409, {"error": "not offered"})
    assert held.decide("Q2", False, "sign-in") == (200, {"row": "Q2", "said": "no"})
    assert held.decide("Q2", False, "sign-in") == (404, {"error": "gone"})


def test_the_page_sees_every_field_of_a_call_s_hash_whole_before_a_yes(held):
    long = {"command": "echo " + "x" * 7000}
    queued(held, long)
    [offer] = held.offers()
    assert offer["row"] == "Q1" and offer["tool"] == "Bash" and offer["minutes"] == 15
    assert offer["fields"] == [
        {"name": "command", "text": long["command"]},
        {"name": "sandbox off", "text": "no"},
        {"name": "folder", "text": "/w"},
    ]


def test_a_call_not_offered_is_not_listed_for_a_yes(held, monkeypatch):
    queued(held)
    held.queue.add(SESSION, "", "Bash", HASH, "x", True, CALL, "/w")  # too hidden to show whole
    assert [o["row"] for o in held.offers()] == ["Q1"]
    monkeypatch.setattr(boxes, "cause", lambda box, rules, home: boxes.OWNER_ONLY + "Bash(touch:*)")
    assert held.offers() == []


def test_every_hashed_field_is_named_for_the_owner():
    edit = {"file_path": "/a", "old_string": "OLD", "new_string": "NEW", "replace_all": True}
    assert denials.hashed("Edit", edit, "/w") == [
        ("file", "/a"),
        ("replaces", "OLD"),
        ("with", "NEW"),
        ("every match", "yes"),
    ]
    bash = denials.hashed("Bash", {"command": "ls", "dangerouslyDisableSandbox": True}, "/w")
    assert bash == [("command", "ls"), ("sandbox off", "yes"), ("folder", "/w")]
    assert denials.hashed("Write", {"file_path": "/a", "content": "C"}, "") == [("file", "/a"), ("content", "C")]
    assert "deep" in denials.hashed("Grep", {"pattern": "deep"}, "")[0][1]
