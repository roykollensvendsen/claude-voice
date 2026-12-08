"""A role woken by cv up is bound again by the bridge alone (issue claims v1.1, #622)."""

from __future__ import annotations

import json
import os
import sys

import pytest

from claude_voice import claims, claims_door, lineage, rebind, role_up
from claude_voice.store import Store

ID = "1b2c3d4e-0000-4000-8000-00000000abcd"
OTHER_ID = "9f8e7d6c-0000-4000-8000-00000000dcba"
FOLDER = "/work/the clone"
CLI = "/home/someone/.local/bin/claude"
HZ = 100.0
BOOT = 1_700_000_000.0
BOOT_ID, NEXT_BOOT_ID = "boot-one", "boot-two"
OLD_PID, NEW_PID, TWIN_PID = 4100, 5200, 5300
WOKEN = (CLI, "--bg", "--resume", ID)
REPO = "owner/repo"


def record(**more):
    """The record launch_role wrote: an old process, started 1000 seconds after boot."""
    held = {"name": "builder", "id": ID, "pid": OLD_PID, "started": "100000", "folder": FOLDER}
    held = {**held, "boot": BOOT, "boot_id": BOOT_ID}
    return {**held, "settings_sha256": "abc", "model": "opus", "permission_mode": None, **more}


def seen(pid=NEW_PID, argv=WOKEN, cwd=FOLDER, ticks="200000"):
    return rebind.Seen(pid=pid, argv=tuple(argv), cwd=cwd, ticks=ticks)


class World:
    """The kernel and Claude Code's list as the bridge sees them, and the bridge's store."""

    def __init__(self, tmp_path, procs, alive=None, boot=BOOT, kept=True, claude=None, boot_id=BOOT_ID):
        self.store = Store(tmp_path / "bridge.db")
        self.store.set_setting("role:builder", record())
        self.alive = alive or {}
        self.kernel = rebind.Kernel(
            seen=lambda: procs, ticks=self.alive.get, boot=lambda: boot, boot_id=lambda: boot_id, hz=HZ
        )
        self.told: list[tuple[str, str]] = []
        self.asked: list[tuple[str, ...]] = []
        self.kept, self.claude = kept, claude

    def keeps(self, *rec):
        self.asked.append(rec)
        return self.kept

    def is_claude(self, pid):
        return self.claude is None or pid in self.claude

    def binder(self, clock=lambda: 42.0):
        return rebind.Rebinder(
            self.store,
            lambda: {"builder": {}},
            self.is_claude,
            self.keeps,
            lambda role, line: self.told.append((role, line)),
            kernel=self.kernel,
            clock=clock,
        )

    def held(self):
        return self.store.get_setting("role:builder")


def bound_to(world):
    return world.held()["pid"]


def test_a_role_woken_by_cv_up_is_bound_again_on_a_look(tmp_path):
    world = World(tmp_path, [seen()])
    world.binder().look()
    assert bound_to(world) == NEW_PID and world.held()["started"] == "200000"
    assert world.asked == [("builder", ID, FOLDER)]


def test_the_shape_rebound_is_the_command_cv_up_builds():
    built = role_up.command(CLI, role_up.Record("builder", ID, FOLDER))
    assert tuple(built[1:]) in rebind.shapes(record())


@pytest.mark.skipif(sys.platform != "linux", reason="the door names its caller from /proc")
def test_a_rebound_role_renews_and_releases_its_own_claim(tmp_path):
    me = os.getpid()
    ticks = lineage.start_ticks(me)
    world = World(tmp_path, [seen(pid=me, ticks=ticks)], boot=lineage_boot())
    world.store.set_setting("role:builder", record(started="1", boot=1.0))
    book = claims.Claims(world.store, lambda _role: None)
    book.take(REPO, 7, "builder", [])
    world.binder().look()
    held = world.held()

    def roles():
        return [("builder", claims_door.denials.Proc(int(held["pid"]), str(held["started"])))]

    role = claims_door.identify(me, lambda pid: pid == me, roles)
    renew = claims_door.answer(book, role, json.dumps({"do": "claim", "repo": REPO, "issue": 7}).encode())
    gone = claims_door.answer(book, role, json.dumps({"do": "release", "repo": REPO, "issue": 7}).encode())
    assert role == "builder" and renew["ok"] and gone == {"ok": True, "say": f"{REPO}#7 released."}


def lineage_boot():
    return rebind.boot_time()


def test_a_live_bound_process_is_never_rebound(tmp_path):
    world = World(tmp_path, [seen()], alive={OLD_PID: "100000"})
    world.binder().look()
    assert bound_to(world) == OLD_PID and world.asked == []


def test_only_the_command_cv_up_builds_is_rebound(tmp_path):
    """A process in the role's folder resuming another id is not bound."""
    world = World(tmp_path, [seen(argv=(CLI, "--bg", "--resume", OTHER_ID))])
    world.binder().look()
    assert bound_to(world) == OLD_PID


def test_a_resume_with_an_extra_flag_is_a_copy_and_is_not_bound(tmp_path):
    world = World(tmp_path, [seen(argv=(*WOKEN, "--model", "opus"))])
    world.binder().look()
    assert bound_to(world) == OLD_PID


def test_the_tmux_shape_cv_up_all_builds_is_not_rebound(tmp_path):
    """Only the one command #622 covers is rebound; Claude Code is not even asked about another."""
    world = World(tmp_path, [seen(argv=(CLI, "--resume", ID, "-n", "builder", "--model", "opus"))])
    world.binder().look()
    assert bound_to(world) == OLD_PID and world.asked == []


def test_the_only_shape_rebound_is_cv_up_s_own_whatever_the_record_holds():
    held = record(settings='{"permissions": {}}')
    assert rebind.shapes(held) == [("--bg", "--resume", ID)]


def test_a_forged_live_file_naming_the_id_with_another_command_line_is_not_bound(tmp_path):
    live = tmp_path / "sessions"
    live.mkdir()
    forged = json.dumps({"pid": NEW_PID, "sessionId": ID, "cwd": FOLDER})
    (live / f"{NEW_PID}.json").write_text(forged, encoding="utf-8", newline="")
    world = World(tmp_path, [seen(argv=(CLI, "--remote-control"))])
    world.binder().look()
    assert bound_to(world) == OLD_PID and world.asked == []


def test_a_process_that_is_not_claude_is_never_rebound(tmp_path):
    world = World(tmp_path, [seen()], claude={TWIN_PID})
    world.binder().look()
    assert bound_to(world) == OLD_PID


def test_only_a_process_in_the_role_s_own_folder_is_rebound(tmp_path):
    world = World(tmp_path, [seen(cwd="/work/elsewhere")])
    world.binder().look()
    assert bound_to(world) == OLD_PID


def test_only_a_process_claude_code_keeps_as_the_role_is_rebound(tmp_path):
    world = World(tmp_path, [seen()], kept=False)
    world.binder().look()
    assert bound_to(world) == OLD_PID


def test_claude_code_is_asked_about_one_record_at_most_once_in_thirty_seconds(tmp_path):
    """Each claim call looks, and asking Claude Code starts a program, so its answer is kept a while."""
    world = World(tmp_path, [seen()], kept=False)
    now = [1000.0]
    binder = world.binder(clock=lambda: now[0])
    binder.look()
    now[0] += 29
    binder.look()
    assert len(world.asked) == 1
    now[0] += 2
    world.kept = True
    binder.look()
    assert len(world.asked) == 2 and bound_to(world) == NEW_PID


def test_a_rebind_writes_nothing_when_the_record_changed_since_the_look(tmp_path):
    """cv up may write the role's record while the bridge asks Claude Code; that write must survive."""
    world = World(tmp_path, [seen()])
    fresh = record(pid=6400, started="300000", model="sonnet")

    def keeps_while_cv_up_writes(*rec):
        world.store.set_setting("role:builder", fresh)
        return True

    world.keeps = keeps_while_cv_up_writes
    world.binder().look()
    assert world.held() == fresh


def test_only_a_process_that_started_after_the_last_binding_is_rebound(tmp_path):
    world = World(tmp_path, [seen(ticks="50000")])
    world.binder().look()
    assert bound_to(world) == OLD_PID


def test_a_role_woken_after_a_reboot_is_rebound_by_its_wall_clock_start(tmp_path):
    """Large ticks under an old boot, then small ticks under a new one."""
    world = World(tmp_path, [seen(ticks="500")], boot=BOOT + 200_000, boot_id=NEXT_BOOT_ID)
    world.store.set_setting("role:builder", record(started="9000000"))  # 90 000 s after the old boot
    world.binder().look()
    assert bound_to(world) == NEW_PID and world.held()["boot_id"] == NEXT_BOOT_ID


def test_a_bound_process_from_another_boot_is_dead_even_when_its_pid_and_ticks_return(tmp_path):
    world = World(tmp_path, [seen(ticks="500")], alive={OLD_PID: "100000"}, boot=BOOT + 86_400, boot_id=NEXT_BOOT_ID)
    world.binder().look()
    assert bound_to(world) == NEW_PID


def test_a_candidate_from_a_later_boot_that_started_before_the_record_is_not_rebound(tmp_path):
    """The wall clock decides across boots: here the record's process started later."""
    world = World(tmp_path, [seen(ticks="100")], boot=BOOT + 10, boot_id=NEXT_BOOT_ID)
    world.binder().look()
    assert bound_to(world) == OLD_PID


def test_across_boots_a_start_within_two_seconds_of_the_record_is_not_later(tmp_path):
    """The record's process started at BOOT + 1000 s; this one 0.5 s after it, on a new boot."""
    world = World(tmp_path, [seen(ticks="150")], boot=BOOT + 999, boot_id=NEXT_BOOT_ID)
    world.binder().look()
    assert bound_to(world) == OLD_PID


def test_a_record_from_before_boot_ids_is_never_rebound(tmp_path):
    world = World(tmp_path, [seen()])
    held = record()
    del held["boot_id"]
    world.store.set_setting("role:builder", held)
    world.binder().look()
    assert bound_to(world) == OLD_PID


def test_two_matching_processes_bind_nobody_and_the_manager_hears_once(tmp_path):
    world = World(tmp_path, [seen(), seen(pid=TWIN_PID)])
    binder = world.binder()
    binder.look()
    binder.look()
    assert bound_to(world) == OLD_PID
    assert len(world.told) == 1 and world.told[0][0] == "builder"
    assert str(NEW_PID) in world.told[0][1] and str(TWIN_PID) in world.told[0][1]


def test_a_rebind_writes_only_the_pid_start_ticks_boot_and_rebound_time(tmp_path):
    world = World(tmp_path, [seen()], boot=BOOT + 5, boot_id=NEXT_BOOT_ID)
    before = world.held()
    world.binder().look()
    after = world.held()
    changed = {k for k in after if after.get(k) != before.get(k)}
    assert changed == {"pid", "started", "boot", "boot_id", "rebound_at"}
    assert after["boot"] == BOOT + 5 and after["rebound_at"] == 42.0
