"""The fleet's smaller doors, each on its own: a machine that answers as another, a
session or question the hub cannot place, and a machine that fails or says no mid-call.

Every machine here is a stand-in object that answers in-process. No HTTP client is built,
and a guard fails any test that opens a network connection."""

import json
import socket
from types import SimpleNamespace

import pytest

from claude_voice import fleet, machines
from claude_voice.config import MachineSpec


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Refuse every connection, and fail the test if one was tried."""
    tried: list[object] = []

    def refuse(self, address):
        tried.append(address)
        raise OSError("these tests reach no network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    yield
    assert tried == []


class Answer:
    def __init__(self, body, error=False):
        self.structured_content, self.is_error = body, error
        self.content = [SimpleNamespace(text=json.dumps(body))]


class Machine:
    """A machine whose agent answers from `answers`: a reply, or an error raised in its place."""

    def __init__(self, sessions=(), approvals=(), tools=("list_active_sessions",)):
        self.machine = MachineSpec(name="laptop-a", address="100.64.0.2")
        self.approval, self.last_failure = {"seen_as": "laptop-host"}, None
        self.spec = SimpleNamespace(tools=list(tools))
        self.answers = {
            "fleet_recap": Answer({"sessions": list(sessions)}),
            "list_pending_approvals": Answer({"approvals": list(approvals)}),
        }
        self.asked: list[tuple[str, dict]] = []

    def turned_away(self):
        return None

    def shown(self, body):
        return machines.without_numbers(body)

    async def call(self, tool, arguments):
        self.asked.append((tool, arguments))
        answer = self.answers.get(tool, Answer({}))
        if isinstance(answer, Exception):
            raise answer
        return answer


MOD = {"id": "840ab631", "name": "mod", "kind": "background", "state": "idle"}
OWN = {"id": "s-7", "name": "fix", "kind": "bridge-session", "state": "approval"}
ASK = {"id": "3", "session_id": "s-7", "tool": "Bash", "input": "touch a"}


async def a_fleet(machine):
    across = fleet.Fleet(clock=lambda: 1000.0)
    across.machines = [machine]
    await across.refresh()
    return across


@pytest.mark.parametrize(
    ("refusal", "error"),
    [
        ("laptop-a at 100.64.0.2 is not the machine you approved", "not the machine you approved"),
        ("laptop-a now offers other tools than you approved", "other tools than approved"),
    ],
)
async def test_a_machine_that_answers_as_another_shows_as_not_approved_with_how(refusal, error):
    laptop = Machine()
    laptop.answers["fleet_recap"] = RuntimeError("laptop-a did not answer")
    laptop.last_failure = ExceptionGroup("wrapped", [machines.Refused(refusal)])
    across = await a_fleet(laptop)
    row = across.rows()[0]
    assert (row["state"], row["error"], row["reachable"]) == ("not_approved", error, False)


async def test_a_name_without_a_machine_in_front_names_no_session_elsewhere():
    across = await a_fleet(Machine(sessions=[MOD]))
    assert [across.split(given) for given in (None, 7, "mod", "laptop-b/mod", "laptop-a/")] == [None] * 5
    with pytest.raises(LookupError, match="no session mod"):
        await across.output("mod", 6, None)


async def test_a_question_on_a_machine_that_stopped_answering_is_not_offered():
    laptop = Machine(sessions=[OWN], approvals=[ASK])
    across = await a_fleet(laptop)
    assert [p["id"] for p in across.prompts()] == ["laptop-a/3"]
    laptop.answers["fleet_recap"] = RuntimeError("laptop-a did not answer")
    across.clock = lambda: 2000.0
    await across.refresh()
    assert across.prompts() == []
    assert await across.answer("laptop-a/3", {"decision": "allow"}) == (404, {"error": "this prompt is gone"})


async def test_reading_a_session_elsewhere_passes_the_place_to_start_and_says_why_it_failed():
    laptop = Machine(sessions=[MOD])
    across = await a_fleet(laptop)
    laptop.answers["read_session_output"] = Answer({"status": "idle", "turns": [], "next_after": 9, "turns_left": 0})
    assert (await across.output("laptop-a/mod", 6, 4))["next_after"] == 9
    assert laptop.asked[-1] == ("read_session_output", {"session": "mod", "limit": 6, "after": 4})
    laptop.answers["read_session_output"] = RuntimeError("laptop-a did not answer")
    with pytest.raises(LookupError, match="^laptop-a did not answer$"):
        await across.output("laptop-a/mod", 6, None)
    laptop.answers["read_session_output"] = Answer({"error": "no session mod here"}, error=True)
    with pytest.raises(LookupError, match="^no session mod here$"):
        await across.output("laptop-a/mod", 6, None)
    laptop.answers["read_session_output"] = Answer({}, error=True)
    with pytest.raises(LookupError, match="^no session laptop-a/mod$"):
        await across.output("laptop-a/mod", 6, None)


async def test_a_session_elsewhere_waits_only_on_the_approvals_its_machine_holds_for_it():
    across = await a_fleet(Machine(sessions=[MOD, OWN], approvals=[ASK]))
    assert across.pending("laptop-a/s-7") == {
        "waiting": True,
        "question": None,
        "approvals": [{"id": "laptop-a/3", "number": None, "tool": "Bash", "summary": "touch a"}],
    }
    assert across.pending("laptop-a/840ab631") == {"waiting": False, "question": None, "approvals": []}
    with pytest.raises(LookupError):
        across.pending("nowhere")


@pytest.mark.parametrize("body", [{}, {"decision": "maybe"}, {"decision": "ALLOW"}])
async def test_an_answer_that_is_neither_allow_nor_deny_is_refused_and_never_sent(body):
    laptop = Machine(sessions=[OWN], approvals=[ASK])
    across = await a_fleet(laptop)
    asked = len(laptop.asked)
    assert await across.answer("laptop-a/3", body) == (
        409,
        {"error": "an approval is answered with decision allow or deny"},
    )
    assert len(laptop.asked) == asked and [p["id"] for p in across.prompts()] == ["laptop-a/3"]


async def test_an_answer_the_machine_turns_down_is_gone_and_the_question_stays_listed():
    laptop = Machine(sessions=[OWN], approvals=[ASK])
    across = await a_fleet(laptop)
    told = []
    across.publish = lambda event, data: told.append(event)
    laptop.answers["approve"] = Answer({"error": "no approval 3"}, error=True)
    assert await across.answer("laptop-a/3", {"decision": "allow"}) == (404, {"error": "this prompt is gone"})
    assert laptop.asked[-1] == ("approve", {"approval_id": "3"})
    assert told == [] and [p["id"] for p in across.prompts()] == ["laptop-a/3"]


def call(tool, **arguments):
    return SimpleNamespace(method="tools/call", params={"name": tool, "arguments": arguments})


async def test_a_call_to_a_machine_that_fails_is_an_error_naming_why():
    laptop = Machine(sessions=[MOD], tools=("list_active_sessions", "read_session_output"))
    across = await a_fleet(laptop)
    laptop.answers["read_session_output"] = RuntimeError("laptop-a did not answer")

    async def here(ctx):
        raise AssertionError("a call for another machine is not answered here")

    result = await fleet.middleware(across)(call("read_session_output", session="laptop-a/mod"), here)
    assert result.is_error is True and result.content[0].text == "laptop-a did not answer"


async def test_an_error_from_the_machine_is_passed_on_as_it_came():
    laptop = Machine(sessions=[MOD], tools=("list_active_sessions", "read_session_output"))
    across = await a_fleet(laptop)
    refused = Answer({"error": "no session mod"}, error=True)
    laptop.answers["read_session_output"] = refused

    async def here(ctx):
        raise AssertionError("a call for another machine is not answered here")

    assert await fleet.middleware(across)(call("read_session_output", session="laptop-a/mod"), here) is refused


async def test_a_list_answered_as_a_result_object_gets_the_machines_sessions_added():
    across = await a_fleet(Machine(sessions=[MOD]))

    async def here(ctx):
        return Answer({"sessions": [{"id": "here-1", "name": "billing"}]})

    result = await fleet.middleware(across)(call("list_active_sessions"), here)
    names = [row["name"] for row in result.structured_content["sessions"]]
    assert names == ["billing", "laptop-a/mod"]
    assert [m["name"] for m in result.structured_content["machines"]] == ["laptop-a"]


@pytest.mark.parametrize("body", [None, "plain words", ["a", "b"]])
def test_an_answer_that_is_not_a_mapping_is_passed_back_unchanged(body):
    assert fleet._named_back(body, "laptop-a", "mod") is body
