"""The event API's smaller doors, each on its own: what a part that is off answers, what a
caller who has not signed in gets, and how a failure behind a door is said. The API is built
from its class with stand-ins, so no bridge, session or add-on starts."""

from __future__ import annotations

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Route

from claude_voice import api

TOKEN = "t0ken-for-the-edge-tests"
SIGNED = {"Authorization": f"Bearer {TOKEN}"}
HOST = "http://127.0.0.1:8811"


class Routes:
    """Stands in for the MCP server's custom_route, collecting the routes the API adds."""

    def __init__(self) -> None:
        self.routes: list[Route] = []

    def custom_route(self, path, methods):
        def add(endpoint):
            self.routes.append(Route(path, endpoint, methods=methods))
            return endpoint

        return add


async def _token(given: str) -> bool:
    return given == TOKEN


async def _prs(session):
    return {"prs": []}


def build(**parts) -> api.EventApi:
    return api.EventApi(
        store=None,
        login_secret="unused",
        public_url=HOST,
        check_token=_token,
        sessions=lambda: {"sessions": []},
        get_active=lambda: None,
        set_active=lambda name, by: {"name": name},
        output=lambda s, limit, after: {"lines": []},
        pending=lambda s: {"pending": []},
        prs=_prs,
        news=lambda cursor: {"cursor": 0, "events": []},
        **parts,
    )


def client(event_api: api.EventApi) -> httpx.AsyncClient:
    routes = Routes()
    event_api.routes(routes)
    app = Starlette(routes=routes.routes)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=HOST)


READS = [
    "/api/v1/doctor",
    "/api/v1/usage",
    "/api/v1/update",
    "/api/v1/health/software",
    "/api/v1/work",
    "/api/v1/update/changes",
    "/api/v1/bridge",
    "/api/v1/settings",
    "/api/v1/calls/recent",
    "/api/v1/roles",
    "/api/v1/org",
    "/api/v1/activity/now",
]


@pytest.mark.parametrize("path", READS)
async def test_a_caller_who_has_not_signed_in_reads_nothing(path):
    parts = {
        "doctor": dict,
        "usage": dict,
        "update_state": dict,
        "start_update": dict,
        "software": dict,
        "work": dict,
        "update_changes": dict,
        "bridge": dict,
        "settings": object(),
        "activity": object(),
    }
    async with client(build(**parts)) as c:
        answer = await c.get(path)
    assert answer.status_code == 401


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/doctor"),
        ("GET", "/api/v1/usage"),
        ("GET", "/api/v1/update"),
        ("POST", "/api/v1/update"),
        ("GET", "/api/v1/health/software"),
        ("GET", "/api/v1/work"),
        ("GET", "/api/v1/update/changes"),
        ("GET", "/api/v1/bridge"),
        ("GET", "/api/v1/settings"),
        ("GET", "/api/v1/sessions/billing/detail"),
        ("POST", "/api/v1/sessions/billing/summary"),
        ("GET", "/api/v1/calls/recent"),
        ("POST", "/api/v1/roles/builder/start"),
        ("GET", "/api/v1/activity/now"),
    ],
)
async def test_a_part_that_is_off_here_answers_not_found(method, path):
    async with client(build()) as c:
        answer = await c.request(method, path, headers=SIGNED, json={})
    assert answer.status_code == 404


async def test_each_part_that_is_on_answers_what_it_reads():
    parts = {
        "doctor": lambda: {"doctor": "ok"},
        "usage": lambda: {"usage": 3},
        "software": lambda: {"software": "fine"},
        "work": lambda: {"work": []},
        "bridge": lambda: {"bridge": "up"},
        "update_changes": lambda: {"changes": []},
        "update_state": lambda: {"state": "idle"},
        "start_update": dict,
    }
    async with client(build(**parts)) as c:
        got = {
            path: (await c.get(path, headers=SIGNED)).json()
            for path in (
                "/api/v1/doctor",
                "/api/v1/usage",
                "/api/v1/health/software",
                "/api/v1/work",
                "/api/v1/bridge",
                "/api/v1/update/changes",
                "/api/v1/update",
            )
        }
    assert got == {
        "/api/v1/doctor": {"doctor": "ok"},
        "/api/v1/usage": {"usage": 3},
        "/api/v1/health/software": {"software": "fine"},
        "/api/v1/work": {"work": []},
        "/api/v1/bridge": {"bridge": "up"},
        "/api/v1/update/changes": {"changes": []},
        "/api/v1/update": {"state": "idle"},
    }


def _raises(error):
    def fail(*args, **kwargs):
        raise error

    return fail


async def test_a_list_of_changes_that_cannot_be_read_is_not_found_with_its_reason():
    async with client(build(update_changes=_raises(LookupError("no upstream")))) as c:
        answer = await c.get("/api/v1/update/changes", headers=SIGNED)
    assert (answer.status_code, answer.json()) == (404, {"error": "no upstream"})


@pytest.mark.parametrize(
    ("start", "status", "body"),
    [
        (lambda: {"started": True}, 202, {"started": True}),
        (_raises(RuntimeError("an update runs already")), 409, {"error": "an update runs already"}),
        (_raises(LookupError("nothing to update")), 404, {"error": "nothing to update"}),
    ],
)
async def test_starting_an_update_says_started_busy_or_nothing_to_do(start, status, body):
    async with client(build(update_state=dict, start_update=start)) as c:
        answer = await c.post("/api/v1/update", headers=SIGNED)
    assert (answer.status_code, answer.json()) == (status, body)


class Summaries:
    def __init__(self, error: Exception | None = None) -> None:
        self.asked: list[tuple[str, str | None]] = []
        self.error = error

    async def __call__(self, session, language):
        self.asked.append((session, language))
        if self.error is not None:
            raise self.error
        return {"asked": session}


@pytest.mark.parametrize(
    ("body", "language"),
    [({"language": "nb"}, "nb"), ({}, None), (["nb"], None), (b"not json", None)],
)
async def test_a_fresh_summary_is_asked_for_at_once_in_the_language_given(body, language):
    summaries = Summaries()
    async with client(build(summary=summaries)) as c:
        if isinstance(body, bytes):
            answer = await c.post("/api/v1/sessions/billing/summary", headers=SIGNED, content=body)
        else:
            answer = await c.post("/api/v1/sessions/billing/summary", headers=SIGNED, json=body)
    assert (answer.status_code, answer.json()) == (202, {"asked": "billing"})
    assert summaries.asked == [("billing", language)]


async def test_a_summary_for_a_session_that_is_gone_is_not_found():
    async with client(build(summary=Summaries(LookupError("no session billing")))) as c:
        answer = await c.post("/api/v1/sessions/billing/summary", headers=SIGNED, json={})
    assert (answer.status_code, answer.json()) == (404, {"error": "no session billing"})


class Settings:
    def __init__(self) -> None:
        self.now = {"remote_control": False, "start_in": "tmux"}

    def get(self):
        return dict(self.now)

    def change(self, body):
        if not isinstance(body, dict) or set(body) - set(self.now):
            raise ValueError("no such setting")
        self.now.update(body)
        return dict(self.now)


async def test_a_setting_is_read_and_changed_and_a_wrong_one_is_refused():
    settings = Settings()
    async with client(build(settings=settings)) as c:
        before = (await c.get("/api/v1/settings", headers=SIGNED)).json()
        changed = await c.put("/api/v1/settings", headers=SIGNED, json={"remote_control": True})
        wrong = await c.put("/api/v1/settings", headers=SIGNED, json={"colour": "red"})
        broken = await c.put("/api/v1/settings", headers=SIGNED, content=b"not json")
    assert before == {"remote_control": False, "start_in": "tmux"}
    assert (changed.status_code, changed.json()["remote_control"]) == (200, True)
    assert (wrong.status_code, broken.status_code) == (400, 400)


class Calls:
    def recent(self, limit):
        return {"calls": list(range(limit))}

    def day_calls(self, day, tool, offered):
        raise ValueError(f"no day {day}")


@pytest.mark.parametrize("limit", ["0", "101", "x", "-1", "2.5"])
async def test_the_recent_calls_limit_outside_one_to_a_hundred_is_refused(limit):
    async with client(build(calls=lambda: Calls())) as c:
        answer = await c.get("/api/v1/calls/recent", headers=SIGNED, params={"limit": limit})
    assert answer.status_code == 400


async def test_the_recent_calls_are_read_and_a_bad_day_is_refused():
    async with client(build(calls=lambda: Calls())) as c:
        recent = await c.get("/api/v1/calls/recent", headers=SIGNED, params={"limit": "3"})
        bad = await c.get("/api/v1/calls/day/someday/ls", headers=SIGNED)
    assert recent.json() == {"calls": [0, 1, 2]}
    assert (bad.status_code, bad.json()) == (400, {"error": "no day someday"})


async def test_the_call_log_that_is_off_answers_not_found():
    async with client(build()) as c:
        answer = await c.get("/api/v1/calls/recent", headers=SIGNED)
    assert answer.status_code == 404


@pytest.mark.parametrize(
    ("tool", "given", "shown"),
    [
        ("Bash", {"command": "ls -l"}, ("ls -l", False)),
        ("Edit", {"file_path": "/x/y.py", "old_string": "a"}, ("/x/y.py", False)),
        ("Agent", {"prompt": "go"}, ('{"prompt": "go"}', False)),
        ("Bash", "plain text", ("plain text", False)),
        ("Bash", {"command": "x" * 301}, ("x" * 300, True)),
    ],
)
def test_an_approval_shows_what_it_would_run_cut_at_three_hundred_characters(tool, given, shown):
    assert api.EventApi._readable(tool, given) == shown


async def test_a_prompt_of_an_unknown_kind_is_refused():
    async with client(build()) as c:
        answer = await c.post("/api/v1/prompts", headers=SIGNED, json={"kind": "wish"})
    assert answer.status_code == 400


async def test_only_the_hook_opens_a_prompt():
    async with client(build()) as c:
        answer = await c.post("/api/v1/prompts", json={"kind": "question"})
    assert answer.status_code == 401


async def test_starting_a_role_that_fails_says_why():
    async def start(role, task):
        if role == "nobody":
            raise LookupError("no role nobody")
        raise RuntimeError("tmux is not running")

    async with client(build(start_role=start)) as c:
        unknown = await c.post("/api/v1/roles/nobody/start", headers=SIGNED, json={})
        failed = await c.post("/api/v1/roles/builder/start", headers=SIGNED, content=b"not json")
    assert (unknown.status_code, unknown.json()) == (404, {"error": "no role nobody"})
    assert (failed.status_code, failed.json()) == (502, {"error": "tmux is not running"})


async def test_a_programme_not_in_the_org_chart_is_not_found():
    async with client(build()) as c:
        whole = await c.get("/api/v1/org", headers=SIGNED)
        missing = await c.get("/api/v1/org/nope", headers=SIGNED)
    assert whole.json() == {"programmes": []}
    assert (missing.status_code, missing.json()) == (404, {"error": "no programme 'nope'"})


class Seen:
    """Each part behind the six change doors, noting what it was handed."""

    def __init__(self) -> None:
        self.handed: list = []

    def set_active(self, name, by):
        self.handed.append(name)
        return {"name": name}

    async def summary(self, session, language):
        self.handed.append(language)
        return {"asked": session}

    def get(self):
        return {}

    def change(self, body):
        self.handed.append(body)
        raise ValueError("no such setting")

    async def start_role(self, role, task):
        self.handed.append(task)
        return {"started": role}

    def switch(self, body):
        self.handed.append(body)
        raise ValueError("send on or off")

    def state(self, here):
        return {"on": False}


NULL_BODIES = [
    ("POST", "/api/v1/signin", 401, {"error": "wrong secret"}, []),
    ("PUT", "/api/v1/active", 200, {"name": ""}, [""]),
    ("POST", "/api/v1/sessions/billing/summary", 202, {"asked": "billing"}, [None]),
    ("PUT", "/api/v1/settings", 400, {"error": "no such setting"}, [None]),
    ("POST", "/api/v1/roles/builder/start", 200, {"started": "builder"}, [None]),
    ("POST", "/api/v1/activity", 400, {"error": "send on or off"}, [None]),
]


@pytest.mark.parametrize(("method", "path", "status", "answer", "handed"), NULL_BODIES)
async def test_a_change_whose_body_is_a_json_null_answers_as_it_always_has(method, path, status, answer, handed):
    seen = Seen()
    parts = {"summary": seen.summary, "settings": seen, "start_role": seen.start_role, "activity": seen}
    event_api = build(**parts)
    event_api.set_active = seen.set_active
    async with client(event_api) as c:
        got = await c.request(method, path, headers={**SIGNED, "Content-Type": "application/json"}, content=b"null")
    assert (got.status_code, got.json(), seen.handed) == (status, answer, handed)


@pytest.mark.parametrize("body", [b"not json", b"null", b"[]", b'"yes"'])
@pytest.mark.parametrize("door", ["open", "answer", "answer elsewhere", "close"])
async def test_a_prompt_door_sent_anything_but_a_json_object_refuses_it(door, body):
    handed = []

    async def elsewhere(prompt, given):
        handed.append(given)
        return 200, {"ok": True}

    routes = Routes()
    build(answer_remote=elsewhere).routes(routes)
    transport = httpx.ASGITransport(app=Starlette(routes=routes.routes), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url=HOST) as c:
        opened = await c.post("/api/v1/prompts", headers=SIGNED, json={"kind": "question", "session_id": "s"})
        path = {
            "open": "/api/v1/prompts",
            "answer": f"/api/v1/prompts/{opened.json()['id']}",
            "answer elsewhere": "/api/v1/prompts/laptop-a/3",
            "close": "/api/v1/prompts/x/close",
        }[door]
        got = await c.post(path, headers={**SIGNED, "Content-Type": "application/json"}, content=body)
    assert (got.status_code, got.json(), handed) == (400, {"error": "send a JSON object"}, [])
