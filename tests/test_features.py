"""An owner switches groups of the bridge off in the settings, never a safeguard (ADR-CV-029).

`[features] off = [...]` names groups from `features.toml`. Only switching off can be written
there: an unknown name, a safeguard, another key or a value that is not a list of names stops
the bridge at start. A group that is off is gone whole, and no older key brings any of it back.
The groups so far are `plugins` and `chosen_session`; a route of a group that is off answers
that it is switched off, once the caller has signed in, and leaves one line in the call log.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fakes import FakeClaude
from mcp.client import Client
from test_oauth import consent, lock_out, pkce, register, start_authorize
from test_plugins import GARAGE, stand_in
from test_role_up import machine, place  # noqa: F401 - place is a fixture
from test_roles import ReadyHost, world  # noqa: F401 - world is a fixture
from test_worker_start import gap_bridge, looked

from claude_voice import calllog, config, features, mailbox, org, plugins, role_start, role_up, server, transcripts
from claude_voice.oauth import OAuthProvider
from claude_voice.serve.watches import stuck_watch
from claude_voice.server import build_app, build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store


def settings_with(tmp_path: Path, text: str) -> Path:
    file = tmp_path / "config.toml"
    file.write_text(text, encoding="utf-8", newline="")
    return file


def loaded(tmp_path: Path, text: str) -> config.Config:
    return config.load(settings_with(tmp_path, text), env={"HOME": str(tmp_path)})


def test_features_off_is_a_list_of_names(tmp_path):
    assert loaded(tmp_path, '[features]\noff = ["plugins"]\n').features_off == frozenset({"plugins"})
    assert loaded(tmp_path, "[features]\noff = []\n").features_off == frozenset()
    assert loaded(tmp_path, "").features_off == frozenset()
    for wrong in ('off = "plugins"', "off = [1]", "off = true"):
        with pytest.raises(config.ConfigError, match=r"\[features\] off = .* is not a list of group names"):
            loaded(tmp_path, f"[features]\n{wrong}\n")
    with pytest.raises(config.ConfigError, match=r"\[features\] is not a table"):
        loaded(tmp_path, 'features = ["plugins"]\n')


@pytest.mark.parametrize("key", ["on", "of", "enabled"])
def test_features_takes_only_the_key_off(tmp_path, key):
    """A later `on`, or a typo such as `of`, is never read as anything."""
    with pytest.raises(config.ConfigError, match=rf"\[features\] {key} is not a setting; the only key is off"):
        loaded(tmp_path, f'[features]\n{key} = ["plugins"]\n')


def test_an_unknown_group_in_features_off_stops_the_bridge_naming_the_known_ones(tmp_path):
    with pytest.raises(config.ConfigError) as refused:
        loaded(tmp_path, '[features]\noff = ["plugin"]\n')
    assert "'plugin', which is not a group" in str(refused.value)
    assert all(name in str(refused.value) for name in features.groups())


@pytest.mark.parametrize("name", sorted(features.SAFEGUARDS))
def test_a_safeguard_named_in_features_off_stops_the_bridge(tmp_path, name):
    with pytest.raises(config.ConfigError) as refused:
        loaded(tmp_path, f'[features]\noff = ["{name}"]\n')
    assert "is a safeguard and cannot be switched off" in str(refused.value)
    assert features.SAFEGUARDS[name] in str(refused.value)


def test_the_safeguards_are_one_closed_list_that_no_group_meets():
    """Each safeguard of the record, and nothing a group holds is one of their parts."""
    assert set(features.SAFEGUARDS) == {
        "sign_in",
        "spoken_yes",
        "hub_yes",
        "pairing",
        "plugin_approval",
        "billing",
        "permission_rules",
        "session_root",
        "call_log",
    }
    assert not set(features.SAFEGUARDS) & set(features.groups())
    for group in features.groups().values():
        parts = group.tools | group.rules | group.routes | group.sockets | group.watchers
        assert not parts & features.SAFEGUARD_PARTS, group.name
    assert "wait_for_yes" in features.SAFEGUARD_PARTS and "/api/v1/signin" in features.SAFEGUARD_PARTS


def test_a_tool_of_a_group_that_is_off_is_never_offered():
    registered: list[str] = []

    class Tools:
        def tool(self, **kwargs):
            return lambda fn: registered.append(kwargs.get("name") or fn.__name__) or fn

    tool = server.titles.titled(Tools(), {"health": "Health", "plugins_status": "Plugins"}, left_out={"plugins_status"})

    def health():
        return {}

    def plugins_status():
        return {}

    tool()(health)
    assert tool()(plugins_status) is plugins_status  # the function stays usable in the code
    assert registered == ["health"]


# --- the bridge itself -------------------------------------------------------------------------


def bridge(tmp_path, repo_config, started, behind=False, approve=True):
    """A bridge with the garage plugin approved, unless `approve` is false; `started` counts
    each plugin start."""
    fake, _ = stand_in()
    approvals = tmp_path / "approved.json"
    if approve:
        plugins.approve(GARAGE, plugins.Plugin(GARAGE, lambda p: Client(fake)).listing(), approvals)

    def client(params):
        started.append(params.cwd)
        return Client(fake)

    (tmp_path / "home").mkdir(parents=True, exist_ok=True)
    manager = SessionManager(Store(tmp_path / "b.db"), project_root=tmp_path / "home", client_factory=FakeClaude())
    return build_server(
        manager,
        conversations=lambda **k: [],
        live_dir=tmp_path / "live",
        repo_config=repo_config,
        plugin_approvals=approvals,
        plugin_client=client,
        plugins_behind=behind,
    )


def with_garage(**extra) -> config.Config:
    return config.Config(config.Repos(), config.Paths(None, None, None, None), None, **{"plugins": [GARAGE], **extra})


async def looked_at(server_, seconds=3.0):
    """The tool names, instructions, health and dependency report, once plugins had time to start."""
    async with Client(server_) as c:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            names = {t.name for t in (await c.list_tools()).tools}
            if "garage_status" in names:
                break
            await asyncio.sleep(0.05)
        instructions = c.instructions or ""
        health = (await c.call_tool("health", {})).structured_content
        deps = (await c.call_tool("check_dependencies", {})).structured_content
    return names, instructions, health, deps


async def test_every_tool_belongs_to_exactly_one_group_or_the_core(tmp_path):
    """A new tool fails here until features.toml puts it in a group or in the core."""
    names, *_ = await looked_at(bridge(tmp_path, with_garage(plugins=[]), []), seconds=0.1)
    groups = features.groups()
    owners = {name: [g for g, group in groups.items() if name in group.tools] for name in names}
    assert {n for n, g in owners.items() if not g and n not in features.core()} == set()
    assert {n for n, g in owners.items() if len(g) + (n in features.core()) > 1} == set()


@pytest.mark.parametrize("behind", [False, True])
async def test_with_plugins_off_no_plugin_is_started(tmp_path, behind):
    started: list[str] = []
    off = with_garage(features_off=frozenset({"plugins"}))
    names, instructions, health, deps = await looked_at(bridge(tmp_path, off, started, behind))
    group = features.groups()["plugins"]
    assert not started and "garage_status" not in names and health["plugins"] == []
    assert not names & group.tools  # plugins_status, use_read_tool, restart, developer mode, approving by voice
    assert not any(tool in instructions for tool in group.tools) and "garage_confirm" not in instructions


@pytest.mark.parametrize("behind", [False, True])
async def test_the_same_bridge_with_plugins_on_starts_them_in_that_time(tmp_path, behind):
    """The control: the wait above is long enough for a plugin to start, so its absence means something."""
    started: list[str] = []
    names, *_ = await looked_at(bridge(tmp_path, with_garage(), started, behind))
    assert started and "garage_status" in names and features.groups()["plugins"].tools <= names


async def test_off_wins_over_every_older_key(tmp_path, monkeypatch):
    """`[voice] dispatcher = true` and a plugin named in the settings file bring none of it back,
    not at start, nor when the settings are read again for a restart or a typed approval."""
    started: list[str] = []
    off = with_garage(features_off=frozenset({"plugins"}), voice=config.Voice(dispatcher=True))
    monkeypatch.setattr(config, "load", lambda *a, **k: off)  # read from the settings file, each time
    built = bridge(tmp_path, None, started, behind=True)
    await built.plugin_desk.restart("garage")
    await built.plugin_desk.pick_up()
    names, *_ = await looked_at(built)
    assert not started and "use_read_tool" not in names and "garage_status" not in names


async def test_health_and_the_dependency_check_name_the_groups_that_are_off(tmp_path):
    off = with_garage(plugins=[], features_off=frozenset({"plugins"}))
    _, _, health, deps = await looked_at(bridge(tmp_path, off, []), seconds=0.1)
    assert health["features_off"] == ["plugins"] and deps["features_off"] == ["plugins"]
    _, _, health, deps = await looked_at(bridge(tmp_path / "on", with_garage(plugins=[]), []), seconds=0.1)
    assert health["features_off"] == [] and deps["features_off"] == []


# --- the chosen session, a group with a route ---------------------------------------------------

SECRET = "a-secret-for-the-feature-tests"
HOST = "http://127.0.0.1:8811"
BEARER = {"Authorization": f"Bearer {SECRET}"}
CHOICE = {"id": "s-1", "number": 1, "name": "billing-ab", "kind": "terminal", "set_by": "page", "set_at": "x"}


def paged(tmp_path, off=frozenset(), **more):
    """A bridge with the phone page's routes, and a choice of session kept from an earlier run."""
    store = Store(tmp_path / "b.db")
    store.set_setting("active_session", CHOICE)
    oauth = OAuthProvider(store, SECRET, HOST, static_token=SECRET)
    (tmp_path / "home").mkdir(exist_ok=True)
    manager = SessionManager(store, project_root=tmp_path / "home", client_factory=FakeClaude())
    settings = config.Config(config.Repos(), config.Paths(None, None, None, None), None, features_off=off)
    built = build_server(
        manager, oauth=oauth, conversations=lambda **k: [], live_dir=tmp_path / "live", repo_config=settings, **more
    )
    return built, build_app(built)


def page(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=HOST)


async def asked(app, headers=None):
    """The page's list of sessions, read first, and its three ways to reach the choice."""
    async with page(app) as c:
        listed = await c.get("/api/v1/sessions", headers=headers)
        answers = [
            await c.get("/api/v1/active", headers=headers),
            await c.put("/api/v1/active", json={"session": "billing-ab"}, headers=headers),
            await c.delete("/api/v1/active", headers=headers),
        ]
    return answers, listed


async def test_a_route_of_a_group_that_is_off_answers_that_it_is_switched_off(tmp_path):
    """The record's off test for the chosen session: no tool, no word in the instructions, and
    each of its routes refuses, saying why."""
    built, app = paged(tmp_path, frozenset({"chosen_session"}))
    names, instructions, *_ = await looked_at(built, seconds=0.1)
    group = features.groups()["chosen_session"]
    assert group.routes == {"/api/v1/active"}
    assert not names & group.tools and not any(tool in instructions for tool in group.tools)
    answers, _ = await asked(app, BEARER)
    assert [a.status_code for a in answers] == [404, 404, 404]
    assert all(a.json()["switched_off"] == "chosen_session" for a in answers)
    assert "switched off in the settings" in answers[0].json()["error"]
    # The control: with the group on, the same requests are answered.
    _, on = paged(tmp_path / "on")
    answers, _ = await asked(on, BEARER)
    assert [a.status_code for a in answers] == [200, 404, 204]  # no session by that name runs here


async def test_with_the_chosen_session_off_no_choice_is_read(tmp_path):
    """A choice kept from before the group went off is never used: the page names none, and a
    summary with no session named asks for one."""
    built, app = paged(tmp_path, frozenset({"chosen_session"}))
    _, listed = await asked(app, BEARER)
    assert listed.status_code == 200 and listed.json()["active"] is None
    async with Client(built) as c:
        summary = await c.call_tool("refresh_session_summary", {})
    assert summary.is_error and "No session is chosen" in summary.content[0].text
    _, on = paged(tmp_path / "on")
    _, listed = await asked(on, BEARER)
    assert listed.json()["active"]["name"] == "billing-ab"


async def test_a_switched_off_route_answers_only_after_sign_in(tmp_path):
    """A caller who has not signed in learns nothing about the settings."""
    _, app = paged(tmp_path, frozenset({"chosen_session"}))
    answers, _ = await asked(app)
    assert [a.status_code for a in answers] == [401, 401, 401]
    assert not any("switched" in a.text or "chosen_session" in a.text for a in answers)
    answers, _ = await asked(app, {"Authorization": "Bearer nope"})
    assert [a.status_code for a in answers] == [401, 401, 401]


async def test_a_refused_route_of_an_off_group_leaves_one_line_in_the_call_log(tmp_path, monkeypatch):
    log = calllog.CallLog(tmp_path / "calls.jsonl", Store(tmp_path / "totals.db"), later=lambda f: None)
    monkeypatch.setattr(server, "CALLS", [log])
    _, app = paged(tmp_path, frozenset({"chosen_session"}))
    await asked(app)  # not signed in: refused before the group is looked at, so no line
    assert log.read() == []
    async with page(app) as c:
        await c.put("/api/v1/active", json={"session": "billing-ab"}, headers=BEARER)
    lines = log.read()
    assert [(row["tool"], row["source"], row["outcome"]) for row in lines] == [
        ("PUT /api/v1/active", "page", "refused")
    ]
    assert lines[0]["error_class"] == "switched_off"


# --- the refused-call queue, a group with routes and a socket -------------------------------------


def queued(tmp_path, off=frozenset()):
    """A page bridge that keeps the owner's queue of refused calls, unless the settings say not."""
    (tmp_path / "projects").mkdir(parents=True)
    return paged(
        tmp_path,
        off,
        projects_dir=tmp_path / "projects",
        refusals_state=tmp_path / "denials.json",
        record_socket=tmp_path / "records" / "s",
    )


async def test_with_refused_calls_off_no_queue_is_kept(tmp_path, monkeypatch):
    """The record's off test for `refused`: no queue, its socket never opens, its routes refuse,
    and a yes sent to the page lets nothing through, so a refused call stays refused."""
    served: list[object] = []

    async def serve(refusals, path):
        served.append(path)

    monkeypatch.setattr(server.hook_records, "serve", serve)
    built, app = queued(tmp_path, frozenset({"refused"}))
    async with Client(built):
        pass  # the bridge starts, and with it the sockets it opens
    assert built.refusals is None and served == []
    async with page(app) as c:
        listed = await c.get("/api/v1/refused", headers=BEARER)
        yes = await c.post("/api/v1/refused/1", json={"yes": True}, headers=BEARER)
    assert [listed.status_code, yes.status_code] == [404, 404]
    assert listed.json()["switched_off"] == yes.json()["switched_off"] == "refused"
    # The control: with the group on, the same bridge keeps the queue and opens its socket.
    built, app = queued(tmp_path / "on")
    async with Client(built):
        pass
    assert built.refusals is not None and len(served) == 1
    async with page(app) as c:
        await c.post("/api/v1/signin", json={"secret": SECRET})  # the queue is the page's alone
        assert (await c.get("/api/v1/refused")).status_code == 200


# --- the mailbox, a group that keeps replies ---------------------------------------------------


async def voice_after_a_reply(tmp_path, off=frozenset()):
    """What the voice is offered and hears after a session sends a reply back to the courier."""
    built, _ = paged(tmp_path, off)
    transcripts._courier.on_reply("fuel-mcp", "Diesel is 21.90 today.")
    async with Client(built) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        heard = (await c.call_tool("whats_new", {})).structured_content
    kept = mailbox.Mailbox(Store(tmp_path / "b.db").db).unread()
    return names, [(e["session"], e["kind"]) for e in heard["events"]], heard, kept


async def test_with_the_mailbox_off_no_reply_is_kept(tmp_path, monkeypatch):
    """The record's off test for `mailbox`: list_replies is gone, the reply is not kept, and the
    voice's whats_new carries none of it."""
    monkeypatch.setattr(transcripts._courier, "on_reply", None)  # put back after the test
    names, events, heard, kept = await voice_after_a_reply(tmp_path, frozenset({"mailbox"}))
    assert not names & features.groups()["mailbox"].tools
    assert kept == [] and events == [] and "replies_waiting" not in heard
    # The control: with the group on, the same reply waits for the voice and is heard.
    names, events, _, kept = await voice_after_a_reply(tmp_path / "on")
    assert "list_replies" in names and events == [("fuel-mcp", "reply")]


# --- the questions, a group with a rule line and a hook that steps aside ---------------------

QUESTION = {
    "session_id": "s-1",
    "kind": "question",
    "question": {"questions": [{"question": "Which branch?", "header": "Branch", "options": [{"label": "main"}]}]},
}
APPROVAL = {"session_id": "s-1", "kind": "approval", "tool": "Bash", "input": {"command": "ls"}, "cwd": "/w"}


async def hook_asks(app):
    """What the bridge tells the phone hook for a question and for an approval, in that order."""
    async with page(app) as c:
        return [(await c.post("/api/v1/prompts", json=body, headers=BEARER)).json() for body in (QUESTION, APPROVAL)]


async def test_with_questions_off_a_question_stays_at_the_terminal(tmp_path):
    """The record's off test for `questions`: neither tool is offered, the voice is not told how
    to answer, and the bridge holds no question, so the hook steps aside and the terminal asks."""
    built, app = paged(tmp_path, frozenset({"questions"}))
    names, instructions, *_ = await looked_at(built, seconds=0.1)
    group = features.groups()["questions"]
    assert not names & group.tools and not any(tool in instructions for tool in group.tools)
    question, approval = await hook_asks(app)
    assert question == {"wait": False, "switched_off": "questions"}
    kinds = [p["kind"] for p in built.prompt_book.items.values()]
    assert kinds == ["approval"] and "id" in approval  # an approval is not a question, and is held
    # The control: with the group on, the same question is held for the phone and the voice.
    built, app = paged(tmp_path / "on")
    question, _ = await hook_asks(app)
    assert "id" in question and [p["kind"] for p in built.prompt_book.items.values()] == ["question", "approval"]


def test_a_rule_of_a_group_that_is_off_never_reaches_the_voice():
    """Only the off group's own rule line goes; the spoken yes rule, a safeguard, stays."""
    rule = server.DEFAULT_RULES["answer_questions"]
    assert features.rules_off(frozenset({"questions"})) == {"answer_questions"}
    assert rule not in server.voice_instructions(None, frozenset({"answer_questions"}))
    assert server.DEFAULT_RULES["wait_for_yes"] in server.voice_instructions(None, frozenset({"answer_questions"}))
    assert rule in server.voice_instructions(None)


ROLES_OFF = '[features]\noff = ["roles"]\n'


def test_with_roles_off_the_role_table_is_empty(tmp_path):
    """Every path that starts a role reads this table, so none finds a role to start."""
    assert role_start.table(loaded(tmp_path, ROLES_OFF), None) == {}
    assert "contribute" in role_start.table(loaded(tmp_path, ""), None)


def test_with_roles_off_no_role_starts_by_any_path(place):  # noqa: F811
    """start_role, the page's start, a resume and cv up all pass role_start.checked."""
    with pytest.raises(role_start.Refused, match="switch roles off"):
        role_start.checked("builder", {}, ReadyHost())
    off = replace(machine(place), table={})
    with pytest.raises(role_up.Refused, match="switch roles off"):
        role_up.up("builder", off)  # cv up, and a resume through start_role
    assert "switch roles off" in role_up.fresh_start("builder", off)


def test_with_the_org_chart_off_the_roles_are_off_too(tmp_path):
    """A role is placed by the org chart, so with it off no role starts, no claims door opens and
    no manager is told; with roles off alone the chart stays."""
    (tmp_path / "org").mkdir()
    (tmp_path / "roles").mkdir()
    org_off = loaded(tmp_path / "org", '[features]\noff = ["org"]\n')
    assert org_off.features_off == frozenset({"org", "roles"})
    assert role_start.table(org_off, None) == {}
    assert server._door_path(tmp_path / "claims.sock", org_off.features_off) is None
    # A Config built in code, not read from a file, takes the roles off with the chart too.
    built = replace(loaded(tmp_path / "org", ""), features_off=frozenset({"org"}))
    assert built.features_off == frozenset({"org", "roles"})
    assert role_start.table(built, None) == {}
    # The control: roles off alone keeps the org chart on.
    assert loaded(tmp_path / "roles", ROLES_OFF).features_off == frozenset({"roles"})
    assert replace(built, features_off=frozenset({"roles"})).features_off == frozenset({"roles"})


async def test_with_roles_off_the_claims_door_never_opens(tmp_path):
    path = tmp_path / "run" / "claims.sock"
    assert server._door_path(path, frozenset({"roles"})) is None
    assert server._door_path(path, frozenset({"mailbox"})) == path
    door = await server._open_claims(
        Store(tmp_path / "b.db"), server._door_path(path, frozenset({"roles"})), dict, org.Chart
    )
    assert door is None and not path.exists()


async def test_with_roles_off_the_watchers_of_roles_tell_no_one(tmp_path, world, monkeypatch):  # noqa: F811
    """A builder running with no record from the bridge is told to its manager only with roles on."""
    (tmp_path / "on").mkdir()
    (tmp_path / "off").mkdir()
    on, _, heard_on = gap_bridge(tmp_path / "on", world, monkeypatch, repo_config=loaded(tmp_path, ""))
    await looked(on)
    assert heard_on
    off, _, heard = gap_bridge(tmp_path / "off", world, monkeypatch, repo_config=loaded(tmp_path, ROLES_OFF))
    await looked(off)
    assert heard == []
    # No manager is told with roles off anyway, so the watchers are checked to look at nothing.
    assert off.unbound_check is off.role_stall_check is stuck_watch._quiet
    assert on.unbound_check is not stuck_watch._quiet and on.role_stall_check is not stuck_watch._quiet


async def test_with_roles_off_a_session_that_is_no_role_still_starts(tmp_path):
    (tmp_path / "home" / "app").mkdir(parents=True)
    async with Client(bridge(tmp_path, with_garage(features_off=frozenset({"roles"})), [])) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        made = await c.call_tool("create_session", {"project": "app", "label": "helper"})
        told = c.instructions or ""
    assert "start_role" not in names and "create_session" in names
    assert "org_chart" in names and server.DEFAULT_RULES["who_handles_what"] in told  # the chart is its own group
    assert not made.is_error


async def test_with_the_org_chart_off_the_voice_and_the_page_have_no_chart(tmp_path):
    """The org chart is a group of its own: off, it has no tool, no rule and no route, and the
    roles it places go off with it."""
    group = features.groups()["org"]
    assert group.tools == {"org_chart"} and group.rules == {"who_handles_what"}
    built, app = paged(tmp_path, frozenset({"org"}))
    names, instructions, *_ = await looked_at(built, seconds=0.1)
    assert "org_chart" not in names and "start_role" not in names
    assert server.DEFAULT_RULES["who_handles_what"] not in instructions
    async with page(app) as c:
        chart = await c.get("/api/v1/org", headers=BEARER)
    assert chart.status_code == 404 and chart.json()["switched_off"] == "org"
    # The control: with the group on, the chart is offered and answered.
    on, on_app = paged(tmp_path / "on")
    names, instructions, *_ = await looked_at(on, seconds=0.1)
    assert "org_chart" in names and server.DEFAULT_RULES["who_handles_what"] in instructions
    async with page(on_app) as c:
        assert (await c.get("/api/v1/org", headers=BEARER)).status_code == 200


INNER_OFF = frozenset({"inner_sessions"})


async def test_with_inner_sessions_off_no_session_runs_inside_the_bridge(tmp_path):
    """No tool starts, attaches, tasks, recaps, approves or closes a session the bridge runs, and
    the voice is not told the flow for one. Sessions in a terminal are still listed and messaged."""
    group = features.groups()["inner_sessions"]
    built = bridge(tmp_path, with_garage(plugins=[], features_off=INNER_OFF), [])
    names, instructions, *_ = await looked_at(built, seconds=0.1)
    async with Client(built) as c:
        made = await c.call_tool("create_session", {"project": "app"})
    assert not names & group.tools and made.is_error
    assert not any(server.DEFAULT_RULES[rule] in instructions for rule in group.rules)
    assert not any(tool in instructions for tool in group.tools)
    assert {"list_active_sessions", "message_active_session", "whats_new"} <= names
    # The control: with the group on, every tool and rule of it is there.
    on, told, *_ = await looked_at(bridge(tmp_path / "on", with_garage(plugins=[]), []), seconds=0.1)
    assert group.tools <= on and all(server.DEFAULT_RULES[rule] in told for rule in group.rules)


async def signing_in(app):
    """What a caller meets at the door: a page route before sign-in, one wrong secret, and the
    right secret after five more wrong ones."""
    async with page(app) as c:
        client_id = await register(c)
        _, challenge = pkce()
        unsigned = await c.get("/api/v1/sessions")
        wrong = await consent(c, await start_authorize(c, client_id, challenge), secret="guess")
        await lock_out(c, client_id, challenge)
        locked = await consent(c, await start_authorize(c, client_id, challenge), secret=SECRET)
    return [unsigned.status_code, wrong.status_code, locked.status_code]


async def test_with_every_group_off_the_safeguards_still_hold(tmp_path):
    """Switching every group off leaves the spoken yes rule, the sign-in check, its lockout and
    the typed approval of a plugin as they are."""
    every = frozenset(features.groups())
    off = with_garage(features_off=every)
    _, instructions, _, _ = await looked_at(bridge(tmp_path, off, []), seconds=0.2)
    assert server.DEFAULT_RULES["wait_for_yes"] in instructions
    all_on = await looked_at(bridge(tmp_path / "on", replace(off, features_off=frozenset()), []), seconds=0.2)
    assert all_on[1].count(server.DEFAULT_RULES["wait_for_yes"]) == instructions.count(
        server.DEFAULT_RULES["wait_for_yes"]
    )
    # Sign-in: refused before it, a wrong secret refused, and five more lock the page.
    _, app = paged(tmp_path / "door", every)
    _, on = paged(tmp_path / "door-on")
    assert await signing_in(app) == await signing_in(on) == [401, 401, 429]
    # A plugin starts only once its name was typed to approve it, with every other group off.
    but_plugins = with_garage(features_off=every - {"plugins"})
    started: list[str] = []
    names, *_ = await looked_at(bridge(tmp_path / "unapproved", but_plugins, started, approve=False), seconds=1.0)
    assert not started and "garage_status" not in names
    names, *_ = await looked_at(bridge(tmp_path / "approved", but_plugins, started))
    assert started and "garage_status" in names
