"""Workers start on demand through start_role, under the rules that keep two of them apart (#403)."""

from __future__ import annotations

import asyncio
import sys

import pytest
from live_files import live_session, session_pid
from mcp.client import Client
from test_role_up import CLI, ID, Claude, _state, machine, place  # noqa: F401 - place is a fixture
from test_roles import PID, FakeClaude, ReadyHost, Starter, Stopper, bridge, ready_clone, world  # noqa: F401

from claude_voice import claims, config, lineage, org, role_up
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

NAME = "claude-voice-contribute"


def chart(builder: bool) -> org.Chart:
    """An org chart that places the contribute role's session, as a builder or not."""
    role = org.Role("b9", "Builder nine", sessions=(NAME,), builder=builder)
    return org.Chart([org.Programme("cv", "cv", roles=(role,))])


def running(live, name=NAME, sid="sid-running"):
    """A session of that name running elsewhere, in a process of its own; its pid."""
    record = {"pid": session_pid(live, name), "sessionId": sid, "cwd": "/elsewhere", "name": name}
    live_session(live, {**record, "kind": "bg", "status": "idle"})
    return record["pid"]


@pytest.fixture
def placed(monkeypatch):
    def put(builder: bool) -> None:
        monkeypatch.setattr(org, "load", lambda folders: chart(builder))

    return put


async def test_a_builder_whose_name_is_taken_is_refused_never_given_a_suffix(tmp_path, world, placed):  # noqa: F811
    ready_clone(world)
    placed(builder=True)
    running(world[2])
    starter = Starter(world[2])
    async with Client(bridge(tmp_path, world, starter)) as c:
        out = await c.call_tool("start_role", {"role": "contribute"})
    assert out.is_error and f"{NAME} is running already" in out.content[0].text
    assert starter.calls == [] and Store(tmp_path / "b.db").get_setting("role:contribute") is None


async def test_a_role_that_is_not_a_builder_still_starts_under_a_new_name_when_its_own_is_taken(
    tmp_path,
    world,  # noqa: F811
    placed,
):
    ready_clone(world)
    placed(builder=False)
    running(world[2])
    starter = Starter(world[2])
    async with Client(bridge(tmp_path, world, starter)) as c:
        out = (await c.call_tool("start_role", {"role": "contribute"})).structured_content
    assert out["name"].startswith(f"{NAME}-") and starter.calls[0]["name"] == out["name"]


async def test_a_builder_whose_name_is_free_starts_under_its_own_name(tmp_path, world, placed):  # noqa: F811
    ready_clone(world)
    placed(builder=True)
    starter = Starter(world[2])
    async with Client(bridge(tmp_path, world, starter)) as c:
        out = (await c.call_tool("start_role", {"role": "contribute"})).structured_content
    assert out["name"] == NAME


# -- the cap on running workers --------------------------------------------------------------

OTHER = 4242  # a made-up process the kernel shows as Claude Code


def settings(tmp_path, body=""):
    f = tmp_path / "bridge.toml"
    f.write_text(body, encoding="utf-8", newline="")
    return config.load(f, env={"HOME": str(tmp_path)})


def capped(tmp_path, made, starter, cap, kernel):
    """A bridge whose settings cap the workers at `cap`, and whose kernel shows `kernel` as Claude Code."""
    home, _, live, table = made
    m = SessionManager(Store(tmp_path / "b.db"), project_root=home, client_factory=FakeClaude())
    return build_server(
        m,
        conversations=lambda **k: [],
        live_dir=live,
        start_background=starter,
        find_program=lambda name: None,
        stop_background=Stopper(live),
        start_seconds=1.0,
        roles_file=table,
        doctor_host=ReadyHost(),
        repo_config=settings(tmp_path, f"[sessions]\nmax_workers = {cap}\n"),
        claude_sessions=lambda: list(kernel),
    )


async def started(tmp_path, made, cap, kernel):
    starter = Starter(made[2])
    async with Client(capped(tmp_path, made, starter, cap, kernel)) as c:
        return starter, await c.call_tool("start_role", {"role": "contribute"})


def test_no_worker_cap_is_set_unless_the_settings_name_one(tmp_path):
    assert settings(tmp_path).sessions.max_workers is None
    assert settings(tmp_path, "[sessions]\nmax_workers = 6\n").sessions.max_workers == 6


@pytest.mark.parametrize("value", ["0", "-1", "2.5", "true", '"6"'])
def test_a_worker_cap_that_is_not_a_positive_whole_number_is_refused(tmp_path, value):
    with pytest.raises(config.ConfigError, match="max_workers .* is not a positive whole number"):
        settings(tmp_path, f"[sessions]\nmax_workers = {value}\n")


async def test_at_the_worker_cap_a_builder_start_is_refused_naming_the_sessions_that_run(
    tmp_path,
    world,  # noqa: F811
    placed,
):
    ready_clone(world)
    placed(builder=True)
    b8 = running(world[2], name="b8")
    starter, out = await started(tmp_path, world, cap=2, kernel=[b8, OTHER])
    said = out.content[0].text
    assert out.is_error and "2 Claude Code sessions run, and the cap is 2" in said
    assert "b8" in said and f"process {OTHER}" in said and starter.calls == []


async def test_below_the_worker_cap_a_builder_starts(tmp_path, world, placed):  # noqa: F811
    ready_clone(world)
    placed(builder=True)
    starter, out = await started(tmp_path, world, cap=3, kernel=[PID, OTHER])
    assert not out.is_error and starter.calls[0]["name"] == NAME


async def test_the_worker_cap_never_counts_from_the_files_sessions_write(tmp_path, world, placed):  # noqa: F811
    """Sessions can write their own files; false ones must not block every start."""
    ready_clone(world)
    placed(builder=True)
    for n in range(5):
        running(world[2], name=f"made-up-{n}", sid=f"sid-{n}")
    starter, out = await started(tmp_path, world, cap=2, kernel=[OTHER])
    assert not out.is_error and starter.calls[0]["name"] == NAME


async def test_a_role_that_is_not_a_builder_starts_whatever_the_cap(tmp_path, world, placed):  # noqa: F811
    ready_clone(world)
    placed(builder=False)
    starter, out = await started(tmp_path, world, cap=1, kernel=[PID, OTHER])
    assert not out.is_error and starter.calls


async def test_the_worker_cap_leaves_out_the_coordinating_roles_the_bridge_launched(
    tmp_path,
    world,  # noqa: F811
    placed,
):
    ready_clone(world)
    placed(builder=True)
    home, clone, _, table = world
    table.write_text(
        f"[roles.contribute]\nfolder = '{clone}'\n[roles.lead]\nfolder = '{home}'\n", encoding="utf-8", newline=""
    )
    lead = {"name": "cv-lead", "id": "sid-lead", "pid": PID, "started": lineage.start_ticks(PID), "folder": str(home)}
    Store(tmp_path / "b.db").set_setting("role:lead", lead)
    starter, out = await started(tmp_path, world, cap=2, kernel=[PID, OTHER])
    assert not out.is_error and starter.calls[0]["name"] == NAME


def test_the_worker_cap_counts_a_claude_code_session_once_not_the_claude_code_processes_under_it():
    from claude_voice import worker_cap

    parents = {10: 1, 11: 10, 12: 1, 13: 99}
    counted = worker_cap.running(lambda pid: pid in {10, 11, 12}, pids=[10, 11, 12, 13], parent=parents.get)
    assert counted == [10, 12]


# -- claim, then launch ---------------------------------------------------------------------

REPO = "owner/repo"


def claims_now(tmp_path):
    return {
        (c["repo"], c["issue"]): c["holder"] for c in claims.Claims(Store(tmp_path / "b.db"), lambda r: None).live()
    }


class Watching(Starter):
    """The roles tests' starter, also noting which claims were held when the launch began."""

    def __init__(self, live, tmp_path, fail=False):
        super().__init__(live)
        self.tmp_path, self.fail, self.seen = tmp_path, fail, []

    async def __call__(self, cwd, name, **kw):
        self.seen.append(claims_now(self.tmp_path))
        if self.fail:
            raise RuntimeError("no terminal")
        await super().__call__(cwd, name, **kw)


async def start_for(tmp_path, made, starter, issue=7):
    async with Client(bridge(tmp_path, made, starter)) as c:
        return await c.call_tool("start_role", {"role": "contribute", "issue": issue, "repo": REPO})


async def test_a_start_for_an_issue_claims_it_before_anything_is_launched(tmp_path, world):  # noqa: F811
    ready_clone(world)
    starter = Watching(world[2], tmp_path)
    out = await start_for(tmp_path, world, starter)
    assert not out.is_error and starter.seen == [{(REPO, 7): "contribute"}]
    assert claims_now(tmp_path) == {(REPO, 7): "contribute"}


async def test_a_start_for_an_issue_another_role_holds_starts_nothing(tmp_path, world):  # noqa: F811
    ready_clone(world)
    claims.Claims(Store(tmp_path / "b.db"), lambda r: None).take(REPO, 7, "b5", [])
    starter = Watching(world[2], tmp_path)
    out = await start_for(tmp_path, world, starter)
    assert out.is_error and "held by b5" in out.content[0].text and "Nothing was started" in out.content[0].text
    assert starter.seen == [] and claims_now(tmp_path) == {(REPO, 7): "b5"}


async def test_a_failed_start_frees_only_the_claim_it_just_wrote(tmp_path, world):  # noqa: F811
    ready_clone(world)
    record = claims.Claims(Store(tmp_path / "b.db"), lambda r: None)
    record.take(REPO, 8, "contribute", [])  # the same role's claim on another issue stays
    record.take(REPO, 9, "b5", [])  # and so does another role's
    out = await start_for(tmp_path, world, Watching(world[2], tmp_path, fail=True))
    assert out.is_error and claims_now(tmp_path) == {(REPO, 8): "contribute", (REPO, 9): "b5"}
    freed = [e for e in record.log() if e["event"] == "released"]
    assert [(e["issue"], e["detail"]) for e in freed] == [(7, "the start that took it failed")]


async def test_a_failed_start_keeps_a_claim_the_role_already_held(tmp_path, world):  # noqa: F811
    ready_clone(world)
    claims.Claims(Store(tmp_path / "b.db"), lambda r: None).take(REPO, 7, "contribute", [])
    out = await start_for(tmp_path, world, Watching(world[2], tmp_path, fail=True))
    assert out.is_error and claims_now(tmp_path) == {(REPO, 7): "contribute"}


def test_a_failed_start_never_frees_a_claim_taken_at_another_time(tmp_path):
    record = claims.Claims(Store(tmp_path / "b.db"), lambda r: None, clock=lambda: 100.0)
    took = record.take(REPO, 7, "contribute", [])
    assert took.taken_at == 100.0
    assert not record.release_own(REPO, 7, "contribute", 99.0)
    assert not record.release_own(REPO, 7, "b5", 100.0)
    assert record.release_own(REPO, 7, "contribute", 100.0) and record.live() == []


def test_a_renewed_claim_was_not_written_by_this_call(tmp_path):
    record = claims.Claims(Store(tmp_path / "b.db"), lambda r: None)
    record.take(REPO, 7, "contribute", [])
    assert record.take(REPO, 7, "contribute", []).taken_at is None


# -- the manager hears of every start ---------------------------------------------------------

LEAD = "cv-lead"


def led(programme: str = "cv") -> org.Chart:
    """The contribute role as a builder in programme cv, with a manager in `programme`."""
    builder = org.Programme("cv", "cv", roles=(org.Role("b9", "Builder nine", sessions=(NAME,), builder=True),))
    if programme == "cv":
        lead = org.Role("manager", "Manager", sessions=(LEAD,))
        return org.Chart([org.Programme("cv", "cv", roles=(*builder.roles, lead))])
    other = org.Programme(programme, programme, roles=(org.Role("manager", "Manager", sessions=(LEAD,)),))
    return org.Chart([builder, other])


async def heard_after_start(tmp_path, made, monkeypatch, chart):
    monkeypatch.setattr(org, "load", lambda folders: chart)
    ready_clone(made)
    lead = {"pid": session_pid(made[2], LEAD), "sessionId": "sid-lead", "cwd": str(made[0]), "name": LEAD}
    live_session(made[2], {**lead, "kind": "bg", "status": "idle"})
    heard: list[tuple[str, str]] = []

    async def deliver(name, line):
        heard.append((name, line))
        return {"delivered": True}

    home, _, live, table = made
    m = SessionManager(Store(tmp_path / "b.db"), project_root=home, client_factory=FakeClaude())
    server = build_server(
        m,
        conversations=lambda **k: [],
        live_dir=live,
        start_background=Starter(live),
        find_program=lambda name: None,
        stop_background=Stopper(live),
        start_seconds=1.0,
        roles_file=table,
        doctor_host=ReadyHost(),
        deliver=deliver,
    )
    async with Client(server) as c:
        out = await c.call_tool("start_role", {"role": "contribute", "issue": 7, "repo": REPO})
        for _ in range(100):  # the line goes on a task of its own
            if heard:
                break
            await asyncio.sleep(0.01)
    assert not out.is_error
    return heard


async def test_every_role_start_is_told_to_its_programme_s_manager_with_the_route_it_came_by(
    tmp_path,
    world,  # noqa: F811
    monkeypatch,
):
    heard = await heard_after_start(tmp_path, world, monkeypatch, led())
    assert heard == [(LEAD, f"{NAME} started as role contribute for {REPO}#7, over MCP, caller unknown.")]


async def test_a_start_for_an_issue_names_its_number_and_the_caller_s_words_in_the_first_message(
    tmp_path,
    world,  # noqa: F811
):
    ready_clone(world)
    starter = Starter(world[2])
    async with Client(bridge(tmp_path, world, starter)) as c:
        args = {"role": "contribute", "issue": 7, "repo": REPO, "task": "  Fix the cap  "}
        out = await c.call_tool("start_role", args)
    assert not out.is_error and f"Issue {REPO}#7. Fix the cap" in starter.calls[0]["prompt"]


def test_a_start_for_an_issue_with_no_words_still_names_the_issue():
    from claude_voice import roles

    assert roles.issue_task(f"{REPO}#7", None) == f"Issue {REPO}#7."


async def test_another_programme_s_manager_hears_nothing_of_a_role_start(tmp_path, world, monkeypatch):  # noqa: F811
    assert await heard_after_start(tmp_path, world, monkeypatch, led("food")) == []


# -- builders with no record from the bridge ---------------------------------------------------


def gap_bridge(tmp_path, made, monkeypatch, launched=False, **extra):
    """A bridge whose chart has builder NAME and manager LEAD, both running, and what LEAD hears."""
    monkeypatch.setattr(org, "load", lambda folders: led())
    home, _, live, table = made
    for name in (NAME, LEAD):
        row = {"pid": session_pid(live, name), "sessionId": f"sid-{name}", "cwd": str(home), "name": name}
        live_session(live, {**row, "kind": "bg", "status": "idle"})
    store = Store(tmp_path / "b.db")
    if launched:
        held = {"name": NAME, "id": f"sid-{NAME}", "pid": session_pid(live, NAME), "started": "1"}
        store.set_setting("role:contribute", held)
    heard: list[tuple[str, str]] = []

    async def deliver(name, line):
        heard.append((name, line))
        return {"delivered": True}

    m = SessionManager(store, project_root=home, client_factory=FakeClaude())
    server = build_server(
        m,
        conversations=lambda **k: [],
        live_dir=live,
        start_background=Starter(live),
        find_program=lambda name: None,
        stop_background=Stopper(live),
        start_seconds=1.0,
        roles_file=table,
        doctor_host=ReadyHost(),
        deliver=deliver,
        **extra,
    )
    return server, store, heard


async def looked(server, times=2):
    for _ in range(times):
        await server.unbound_check()
        for task in list(server.deliveries_in_flight):
            await task


async def test_a_builder_with_no_record_from_the_bridge_is_told_to_its_manager_once_per_name(
    tmp_path,
    world,  # noqa: F811
    monkeypatch,
):
    server, store, heard = gap_bridge(tmp_path, world, monkeypatch)
    await looked(server)
    assert [(who, line.split(" ")[0]) for who, line in heard] == [(LEAD, NAME)]
    assert "start_role" in heard[0][1]


async def test_one_watch_pass_tells_the_manager_of_a_builder_with_no_record(
    tmp_path,
    world,  # noqa: F811
    monkeypatch,
    caplog,
):
    """One real pass of the watch loop (test_watch_passes.py); it lives here for this file's world."""
    from test_watch_passes import one_pass

    server, _, heard = gap_bridge(tmp_path, world, monkeypatch, watch_interval=0.05)
    await one_pass(server, caplog, lambda: bool(heard))
    assert [(who, line.split(" ")[0]) for who, line in heard] == [(LEAD, NAME)]


async def test_a_builder_the_bridge_launched_is_not_told_as_one_with_no_record(
    tmp_path,
    world,  # noqa: F811
    monkeypatch,
):
    server, _, heard = gap_bridge(tmp_path, world, monkeypatch, launched=True)
    await looked(server)
    assert heard == []


async def test_naming_a_builder_with_no_record_never_binds_resumes_or_claims_it(
    tmp_path,
    world,  # noqa: F811
    monkeypatch,
):
    server, store, heard = gap_bridge(tmp_path, world, monkeypatch)
    await looked(server)
    assert heard and store.get_setting("role:contribute") is None
    assert claims.Claims(store, lambda r: None).live() == []


def test_a_builder_that_leaves_and_comes_back_with_no_record_is_told_again():
    from claude_voice import binding_gap

    gap = binding_gap.Gap()
    assert gap.new(["b6"]) == ["b6"] and gap.new(["b6"]) == []
    assert gap.new([]) == [] and gap.new(["b6"]) == ["b6"]


# -- a resume goes through cv up's checks ------------------------------------------------------


def waking_bridge(tmp_path, folder, claude, live, deliver=None, fresh=None, **more):
    """A bridge whose records are cv up's, and whose resume runs `claude` on `folder`."""
    table = tmp_path / "roles.toml"
    table.write_text(f"[roles.builder]\nfolder = '{folder}'\n", encoding="utf-8", newline="")  # literal: a \ stays a \
    fresh = fresh or Starter(tmp_path)
    m = SessionManager(Store(_state() / "bridge.db"), project_root=tmp_path, client_factory=FakeClaude())
    server = build_server(
        m,
        conversations=lambda **k: [],
        live_dir=tmp_path,
        start_background=fresh,
        find_program=lambda name: None,
        stop_background=Stopper(tmp_path),
        start_seconds=1.0,
        roles_file=table,
        doctor_host=ReadyHost(),
        resume_machine=lambda: machine(folder, claude=claude, live=live),
        **({"deliver": deliver} if deliver else {}),
        **more,
    )
    return server, fresh


async def resumed(tmp_path, folder, claude=None, live=None, deliver=None, **args):
    live = [] if live is None else live
    claude = claude or Claude(live)
    server, fresh = waking_bridge(tmp_path, folder, claude, live, deliver)
    async with Client(server) as c:
        out = await c.call_tool("start_role", {"role": "builder", "resume": True, **args})
    return out, claude, fresh


async def test_a_resume_through_start_role_passes_every_check_cv_up_makes_and_never_starts_fresh(tmp_path, place):  # noqa: F811
    out, claude, fresh = await resumed(tmp_path, place)
    assert not out.is_error and out.structured_content["resumed"] is True
    assert [argv for argv, _ in claude.starts] == [[CLI, "--bg", "--resume", ID]] and fresh.calls == []


async def test_a_refused_resume_starts_nothing_fresh(tmp_path, place):  # noqa: F811
    live = [{"sessionId": ID, "name": "builder", "cwd": place}]  # the conversation runs already
    out, claude, fresh = await resumed(tmp_path, place, claude=Claude(live), live=live)
    assert out.is_error and "Nothing was started" in out.content[0].text
    assert claude.starts == [] and fresh.calls == []


async def test_a_refused_resume_says_whether_a_fresh_start_would_pass(tmp_path, place):  # noqa: F811
    live = [{"sessionId": ID, "name": "builder", "cwd": place}]
    out, _, fresh = await resumed(tmp_path, place, claude=Claude(live), live=live)
    said = out.content[0].text
    assert "A fresh start would pass its checks: call start_role for builder without resume." in said
    assert fresh.calls == []


def test_a_refused_resume_says_why_a_fresh_start_would_not_pass_either(place):  # noqa: F811
    from test_roles import NoGitHubHost

    live = []
    claude = Claude(live)
    table = {"builder": {"folder": place, "guard": True}}
    up = machine(place, claude=claude, live=live, host=NoGitHubHost(), table=table)
    assert "A fresh start would not pass either: Not started; first:" in role_up.fresh_start("builder", up)
    assert claude.starts == [] and live == []


async def test_a_resume_of_a_role_with_no_record_is_refused_naming_the_next_step(tmp_path, place):  # noqa: F811
    Store(_state() / "bridge.db").set_setting("role:builder", None)
    out, claude, fresh = await resumed(tmp_path, place)
    said = out.content[0].text
    assert out.is_error and "no record of starting builder; start it with start_role instead" in said
    assert claude.starts == [] and fresh.calls == []


async def test_a_resume_claims_nothing_new_so_its_role_must_already_hold_the_issue(tmp_path, place):  # noqa: F811
    out, claude, _ = await resumed(tmp_path, place, issue=7, repo=REPO)
    assert out.is_error and f"does not hold {REPO}#7" in out.content[0].text
    assert claude.starts == [] and claims.Claims(Store(_state() / "bridge.db"), lambda r: None).live() == []


async def test_a_resume_for_an_issue_its_role_holds_wakes_it(tmp_path, place):  # noqa: F811
    claims.Claims(Store(_state() / "bridge.db"), lambda r: None).take(REPO, 7, "builder", [])
    out, claude, _ = await resumed(tmp_path, place, issue=7, repo=REPO)
    assert not out.is_error and len(claude.starts) == 1


def builder_chart(monkeypatch):
    """An org chart that makes the session named builder a builder."""
    role = org.Role("b9", "Builder nine", sessions=("builder",), builder=True)
    monkeypatch.setattr(org, "load", lambda folders: org.Chart([org.Programme("cv", "cv", roles=(role,))]))


async def test_a_resume_at_the_worker_cap_is_refused(tmp_path, place, monkeypatch):  # noqa: F811
    """A woken builder takes memory like a started one, so the bridge's cap holds it back too."""
    builder_chart(monkeypatch)
    live: list[dict] = []
    claude = Claude(live)
    server, fresh = waking_bridge(
        tmp_path,
        place,
        claude,
        live,
        repo_config=settings(tmp_path, "[sessions]\nmax_workers = 2\n"),
        claude_sessions=lambda: [PID, OTHER],
    )
    async with Client(server) as c:
        out = await c.call_tool("start_role", {"role": "builder", "resume": True})
    assert out.is_error and "2 Claude Code sessions run, and the cap is 2" in out.content[0].text
    assert claude.starts == [] and fresh.calls == []


async def test_a_resume_below_the_worker_cap_wakes_the_builder(tmp_path, place, monkeypatch):  # noqa: F811
    builder_chart(monkeypatch)
    live: list[dict] = []
    claude = Claude(live)
    server, _ = waking_bridge(
        tmp_path,
        place,
        claude,
        live,
        repo_config=settings(tmp_path, "[sessions]\nmax_workers = 3\n"),
        claude_sessions=lambda: [PID, OTHER],
    )
    async with Client(server) as c:
        out = await c.call_tool("start_role", {"role": "builder", "resume": True})
    assert not out.is_error and len(claude.starts) == 1


# -- two starts at once: exactly one wins ------------------------------------------------------


class Gated(Starter):
    """A starter whose first start waits at a gate, so another start can come while it holds the lock."""

    def __init__(self, live):
        super().__init__(live)
        self.inside, self.gate = asyncio.Event(), asyncio.Event()

    async def __call__(self, cwd, name, **kw):
        first = not self.calls
        self.calls.append({"cwd": cwd, "name": name})
        if first:
            self.inside.set()
            await self.gate.wait()
        self.calls.pop()
        await super().__call__(cwd, name, **kw)


@pytest.mark.skipif(sys.platform == "win32", reason="no role lock on Windows")
async def test_two_start_role_calls_at_once_start_one_builder(tmp_path, world, placed):  # noqa: F811
    ready_clone(world)
    placed(builder=True)
    starter = Gated(world[2])
    async with Client(bridge(tmp_path, world, starter)) as c:
        first = asyncio.ensure_future(c.call_tool("start_role", {"role": "contribute"}))
        await asyncio.wait_for(starter.inside.wait(), 10)
        second = asyncio.ensure_future(c.call_tool("start_role", {"role": "contribute"}))
        await asyncio.wait({second}, timeout=5)
        starter.gate.set()
        outs = [await first, await second]
    won = [o for o in outs if not o.is_error]
    assert len(won) == 1 and len(starter.calls) == 1
    lost = next(o for o in outs if o.is_error)
    assert "another start of contribute is under way" in lost.content[0].text


@pytest.mark.skipif(sys.platform == "win32", reason="no role lock on Windows")
async def test_cv_up_while_start_role_holds_the_role_is_refused(tmp_path, place):  # noqa: F811
    live: list[dict] = []
    claude = Claude(live)
    fresh = Gated(tmp_path)
    server, _ = waking_bridge(tmp_path, place, claude, live, fresh=fresh)
    async with Client(server) as c:
        started = asyncio.ensure_future(c.call_tool("start_role", {"role": "builder"}))
        await asyncio.wait_for(fresh.inside.wait(), 10)
        with pytest.raises(role_up.Refused, match="another start of builder is under way"):
            await asyncio.to_thread(role_up.up, "builder", machine(place, claude=claude, live=live))
        fresh.gate.set()
        out = await started
    assert not out.is_error and len(fresh.calls) == 1 and claude.starts == []


class Courier:
    """Stands in for the bridge's courier: records each line, and answers `answer`."""

    def __init__(self, answer=None):
        self.sent, self.answer = [], answer or {"delivered": True}

    async def __call__(self, name, line):
        self.sent.append((name, line))
        return self.answer


class ElsewhereToo(Claude):
    """A wake after which only another conversation of the role's name runs, in another folder."""

    def __call__(self, argv, cwd, timeout):
        if argv[1:2] == ["--bg"]:
            self.starts.append((argv, cwd))
            self.live.append({"sessionId": "other-conversation", "name": "builder", "cwd": "/elsewhere"})
            return 0, "", ""
        return super().__call__(argv, cwd, timeout)


async def test_a_resumed_task_goes_to_the_woken_conversation(tmp_path, place):  # noqa: F811
    courier = Courier()
    out, _, fresh = await resumed(tmp_path, place, deliver=courier, task="Carry on with #7")
    assert out.structured_content["task"] == "delivered"
    assert courier.sent == [("builder", "Carry on with #7")] and fresh.calls == []


async def test_a_resumed_task_goes_only_to_the_recorded_conversation_never_to_a_name_match(tmp_path, place):  # noqa: F811
    live, courier = [], Courier()
    out, _, _ = await resumed(tmp_path, place, claude=ElsewhereToo(live), live=live, deliver=courier, task="go")
    assert out.structured_content["task"].startswith(f"not delivered: conversation {ID} is not seen running")
    assert courier.sent == []


async def test_a_resumed_task_that_was_not_delivered_is_said_so(tmp_path, place):  # noqa: F811
    """And the claim the role holds stays."""
    held = claims.Claims(Store(_state() / "bridge.db"), lambda r: None)
    held.take(REPO, 7, "builder", [])
    courier = Courier({"delivered": False, "detail": "the session did not answer"})
    out, _, _ = await resumed(tmp_path, place, deliver=courier, task="go", issue=7, repo=REPO)
    assert out.structured_content["task"] == "not delivered: the session did not answer. Any claim stays."
    assert [c["holder"] for c in held.live()] == ["builder"]
