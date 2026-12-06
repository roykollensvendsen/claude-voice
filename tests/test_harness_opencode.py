"""OpenCode's adapter, step 2 of the harness layer: list, read and alive, read-only.

Every test uses a stand-in for `opencode api`: no test runs the owner's OpenCode. The JSON
shapes here are the adapter's reading of OpenCode's API; step 0's recorded fixtures pin them.
"""

import json
import subprocess

import pytest

from claude_voice.harness import opencode

SESSIONS = [
    {"id": "ses_a1", "title": "billing tests", "directory": "/work/billing", "time": {"created": 1_700_000_000_000}},
    {"id": "ses_b2", "title": "docs", "directory": "/work/docs", "time": {"created": 1_700_000_100_000}},
    {"id": "ses_c3", "title": "old", "directory": "/work/old", "time": {"created": 1}, "time_archived": 2},
]
MESSAGES = [
    {"info": {"id": "msg_1", "role": "user"}, "parts": [{"type": "text", "text": "run the tests"}]},
    {
        "info": {"id": "msg_2", "role": "assistant"},
        "parts": [{"type": "tool", "tool": "bash"}, {"type": "text", "text": "All 12 pass."}],
    },
    {"info": {"id": "msg_3", "role": "user"}, "parts": [{"type": "text", "text": "thanks"}]},
]


class Api:
    """A stand-in for `opencode api`, answering by operation and noting each call."""

    def __init__(self, active=("ses_a1",)):
        self.calls = []
        self.answers = {
            "session.list": SESSIONS,
            "session.active": list(active),
            "session.message.list": MESSAGES,
        }

    def __call__(self, operation, body):
        self.calls.append((operation, body))
        return self.answers[operation]


def test_the_owners_opencode_sessions_are_listed_with_their_state():
    found = {s.id: s for s in opencode.OpenCode(run=Api()).list()}
    assert found["ses_a1"].state == "working" and found["ses_a1"].name == "billing tests"
    assert found["ses_a1"].folder == "/work/billing" and found["ses_a1"].harness == "opencode"
    assert found["ses_a1"].started == 1_700_000_000.0 and found["ses_a1"].pid is None
    assert found["ses_b2"].state == "idle"
    assert found["ses_c3"].state == "ended"


def test_a_sessions_turns_are_read_as_plain_role_and_text():
    turns = opencode.OpenCode(run=Api()).read("ses_a1")
    assert [(t.role, t.text) for t in turns] == [
        ("user", "run the tests"),
        ("assistant", "All 12 pass."),
        ("user", "thanks"),
    ]


def test_only_the_turns_after_a_mark_are_read():
    adapter = opencode.OpenCode(run=Api())
    mark = adapter.read("ses_a1")[0].mark
    assert [t.text for t in adapter.read("ses_a1", since=mark)] == ["All 12 pass.", "thanks"]


def test_a_session_the_server_lists_as_active_is_alive():
    adapter = opencode.OpenCode(run=Api())
    assert adapter.alive("ses_a1")
    assert not adapter.alive("ses_b2")


@pytest.mark.parametrize("session", ["", "../x", "-s", "ses_a1 --help", "ses_/x", "ses_" + "a" * 200])
def test_an_id_that_is_not_opencodes_is_refused_before_opencode_is_called(session):
    api = Api()
    adapter = opencode.OpenCode(run=api)
    with pytest.raises(ValueError):
        adapter.read(session)
    with pytest.raises(ValueError):
        adapter.alive(session)
    assert api.calls == []


def test_the_reads_never_ask_opencode_to_change_anything():
    api = Api()
    adapter = opencode.OpenCode(run=api)
    adapter.list()
    adapter.read("ses_a1")
    adapter.alive("ses_a1")
    assert {operation for operation, _ in api.calls} <= opencode.READ_ONLY


@pytest.mark.parametrize("method", ["start", "send", "stop"])
def test_start_send_and_stop_wait_for_step_3(method):
    adapter = opencode.OpenCode(run=pytest.fail)
    with pytest.raises(NotImplementedError):
        getattr(adapter, method)()


class Runner:
    def __init__(self, out="[]", code=0):
        self.out, self.code, self.seen = out, code, None

    def __call__(self, argv, **kwargs):
        self.seen = (argv, kwargs)
        return subprocess.CompletedProcess(argv, self.code, stdout=self.out, stderr="no server")


def test_opencode_runs_with_only_path_home_xdg_and_lang():
    runner = Runner()
    env = {
        "PATH": "/usr/bin",
        "HOME": "/home/someone",
        "LANG": "C.UTF-8",
        "XDG_STATE_HOME": "/s",
        "CLAUDE_VOICE_TOKEN": "secret",
        "OPENCODE_PASSWORD": "pw",
        "GH_TOKEN": "t",
    }
    opencode.api("session.list", {}, env=env, runner=runner)
    assert runner.seen[1]["env"] == {
        "PATH": "/usr/bin",
        "HOME": "/home/someone",
        "LANG": "C.UTF-8",
        "XDG_STATE_HOME": "/s",
    }


def test_the_request_goes_in_as_one_json_value_never_as_argv_words():
    runner = Runner()
    opencode.api("session.message.list", {"sessionID": "--help -x"}, env={}, runner=runner)
    argv, kwargs = runner.seen
    assert argv == ["opencode", "api", "session.message.list"]
    assert json.loads(kwargs["input"]) == {"sessionID": "--help -x"}


def test_an_operation_outside_the_known_shape_is_refused():
    with pytest.raises(ValueError):
        opencode.api("--help", {}, env={}, runner=pytest.fail)


def test_a_failed_call_says_so_without_its_output():
    with pytest.raises(opencode.Unavailable) as said:
        opencode.api("session.list", {}, env={}, runner=Runner(code=1))
    assert "no server" not in str(said.value)


def test_an_answer_that_is_not_json_is_a_failed_call():
    with pytest.raises(opencode.Unavailable):
        opencode.api("session.list", {}, env={}, runner=Runner(out="<html>"))
