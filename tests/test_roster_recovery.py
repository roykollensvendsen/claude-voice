"""How each row in the sessions file left, and whether the bridge itself checked it (#627).

A row is brought back after a crash only when the bridge saw for itself that a Claude Code
program worked in a known folder. The live file and the transcript can both be written by a
session, so neither is taken on its word.
"""

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from claude_voice import roster

NOW = "2026-12-06T10:00+00:00"
LATER = "2026-12-06T10:05+00:00"
BOOT = "boot-a"
SERVER = "/tmp/tmux-1000/default,4242"
OTHER = "/tmp/tmux-1000/work,4242"


def live(name, sid, cwd="/work/shop", pid=101):
    return {"name": name, "sessionId": sid, "cwd": cwd, "kind": "interactive", "pid": pid, "procStart": "77"}


def solo(d):
    return None


def vouched(server=SERVER, why=""):
    return lambda d: roster.Vouched(why, str(d["pid"]), "77", server)


def look(boot=BOOT, up=(SERVER,), server=SERVER, why=""):
    return roster.Look(boot=boot, server_up=lambda key: key in up, vouch=vouched(server, why))


def running(*found, at=None):
    return roster.seen([], list(found), solo, NOW, at or look())


def test_a_running_checked_session_is_written_with_how_the_bridge_saw_it():
    (row,) = running(live("shop", "id-1"))
    assert (row.state, row.kind, row.checked, row.pid, row.started, row.server, row.boot) == (
        "running",
        "tmux",
        "yes",
        "101",
        "77",
        SERVER,
        BOOT,
    )


def test_a_changed_boot_id_marks_every_running_row_lost():
    before = running(live("shop", "id-1"), live("store", "id-2", pid=102))
    after = roster.seen(before, [], solo, LATER, look(boot="boot-b"))
    assert [r.state for r in after] == ["lost", "lost"]


def test_a_session_that_exits_while_tmux_runs_is_ended():
    before = running(live("shop", "id-1"))
    assert [r.state for r in roster.seen(before, [], solo, LATER, look())] == ["ended"]


def test_a_session_whose_tmux_server_is_gone_is_lost():
    before = running(live("shop", "id-1"))
    assert [r.state for r in roster.seen(before, [], solo, LATER, look(up=()))] == ["lost"]


def test_a_second_tmux_server_by_socket_is_told_apart():
    before = running(live("shop", "id-1"), at=look(server=OTHER, up=(SERVER, OTHER)))
    assert [r.state for r in roster.seen(before, [], solo, LATER, look(up=(SERVER,)))] == ["lost"]


def test_a_window_session_that_goes_away_is_ended_never_lost():
    before = running(live("shop", "id-1"), at=look(server=""))
    assert before[0].kind == "window"
    assert [r.state for r in roster.seen(before, [], solo, LATER, look(up=()))] == ["ended"]


def test_a_row_that_has_ended_stays_ended():
    before = roster.seen(running(live("shop", "id-1")), [], solo, LATER, look())
    assert [r.state for r in roster.seen(before, [], solo, LATER, look(boot="boot-b"))] == ["ended"]


def test_a_live_file_rewritten_with_another_conversation_clears_checked():
    before = running(live("shop", "id-1"))
    rewritten = roster.seen(before, [live("shop", "id-2")], solo, LATER, look())
    assert [(r.conversation, r.checked) for r in rewritten] == [("id-2", "")]
    again = roster.seen(rewritten, [live("shop", "id-2")], solo, LATER, look())
    assert [r.checked for r in again] == [""]  # the process stays bound to its first conversation


def test_a_process_stays_bound_to_its_first_conversation_under_any_name():
    before = running(live("shop", "id-1"))
    planted = roster.seen(before, [live("new-lane", "id-2")], solo, LATER, look())
    assert {r.role: (r.conversation, r.checked) for r in planted}["new-lane"] == ("id-2", "")
    again = roster.seen(planted, [live("new-lane", "id-2")], solo, LATER, look())
    assert {r.role: r.checked for r in again}["new-lane"] == ""


def test_a_new_process_with_the_same_pid_starts_its_own_binding():
    before = running(live("shop", "id-1"))
    restarted = roster.Look(
        boot=BOOT, server_up=lambda key: True, vouch=lambda d: roster.Vouched("", "101", "88", SERVER)
    )
    after = roster.seen(before, [live("shop", "id-2")], solo, LATER, restarted)
    assert [(r.conversation, r.checked) for r in after] == [("id-2", "yes")]


def test_the_live_file_read_is_the_one_named_after_the_pid(tmp_path):
    (tmp_path / "101.json").write_text('{"pid": 101, "sessionId": "a"}', encoding="utf-8", newline="")
    (tmp_path / "planted.json").write_text('{"pid": 102, "sessionId": "b"}', encoding="utf-8", newline="")
    (tmp_path / "103.json").write_text('{"pid": 104, "sessionId": "c"}', encoding="utf-8", newline="")
    kernel = roster._Kernel(tmp_path)
    assert (kernel.own(101), kernel.own(102), kernel.own(104), kernel.own(103)) == ("a", None, None, None)


def test_a_live_file_not_named_after_its_pid_is_not_checked(place):
    versions, repo = place
    proc = Proc(str(versions / "2.1.337"), repo, own="id-9")
    assert judge(live("shop", "id-1", cwd=repo), proc, versions).why == "its live file is not its own"


def test_a_checked_row_keeps_checked_only_while_every_look_agrees():
    before = running(live("shop", "id-1"))
    doubted = roster.seen(before, [live("shop", "id-1")], solo, LATER, look(why="its program is not Claude Code"))
    assert [(r.checked, r.why) for r in doubted] == [("", "its program is not Claude Code")]


def test_an_old_file_without_the_new_fields_still_reads(tmp_path):
    path = tmp_path / "sessions.toml"
    path.write_text(
        '[[session]]\norganisation = "solo"\nrole = "shop"\nfolder = "/w"\nconversation = "c"\n'
        'tmux = ""\nlast_seen = "x"\n',
        encoding="utf-8",
        newline="",
    )
    (row,) = roster.read(path)
    assert (row.role, row.state, row.checked) == ("shop", "", "")


def test_the_new_fields_are_read_back_as_written(tmp_path):
    path = tmp_path / "sessions.toml"
    rows = running(live("shop", "id-1"))
    roster.write(path, rows)
    assert roster.read(path) == rows


# -- the bridge's own look at one live session ---------------------------------------------


class Proc:
    """A stand-in for /proc, holding one process."""

    def __init__(self, exe, cwd, start="77", tmux=SERVER, pid=101, own="id-1", owned=True):
        self.pid, self.held = pid, {"exe": exe, "cwd": cwd, "start": start, "tmux": tmux, "own": own}
        self.owned, self.sockets_asked = owned, []

    def socket_owned(self, path):
        self.sockets_asked.append(path)
        return self.owned

    def own(self, pid):
        return self._get(pid, "own")

    def _get(self, pid, key):
        return self.held[key] if pid == self.pid else None

    def exe(self, pid):
        return self._get(pid, "exe")

    def cwd(self, pid):
        return self._get(pid, "cwd")

    def start(self, pid):
        return self._get(pid, "start")

    def tmux(self, pid):
        return self._get(pid, "tmux")


@pytest.fixture
def place(tmp_path):
    versions = tmp_path / "share" / "claude" / "versions"
    versions.mkdir(parents=True)
    (versions / "2.1.337").write_text("", encoding="utf-8", newline="")
    repo = tmp_path / "repo"
    repo.mkdir()
    return versions, str(repo.resolve())


def judge(d, proc, versions, known=True, home="/nowhere", home_allowed=False):
    return roster.vouch(d, proc, lambda d: known, home, home_allowed, versions)


def test_a_session_the_bridge_sees_running_claude_in_a_known_folder_is_checked(place):
    versions, repo = place
    found = judge(live("shop", "id-1", cwd=repo), Proc(str(versions / "2.1.337"), repo), versions)
    assert found == roster.Vouched("", "101", "77", SERVER)


def test_a_planted_live_file_with_a_dead_pid_is_never_restorable(place):
    versions, repo = place
    gone = subprocess.Popen([sys.executable, "-c", "pass"])  # noqa: S603
    gone.wait()
    d = {**live("shop", "id-1", cwd=repo), "pid": gone.pid}
    assert judge(d, roster.PROC, versions).why == "its process is not running"


#: The bridge reads a session's process from Linux's /proc, so these run on Linux only.
linux_proc = pytest.mark.skipif(sys.platform == "win32", reason="reads a process through /proc")


@linux_proc
def test_a_planted_live_file_with_a_foreign_pid_is_never_restorable(place):
    versions, repo = place
    d = {**live("shop", "id-1", cwd=os.getcwd()), "pid": os.getpid(), "procStart": roster.PROC.start(os.getpid())}
    assert judge(d, roster.PROC, versions).why == "its program is not Claude Code"


def test_a_live_file_whose_start_time_is_not_the_process_s_is_never_restorable(place):
    versions, repo = place
    proc = Proc(str(versions / "2.1.337"), repo, start="78")
    assert judge(live("shop", "id-1", cwd=repo), proc, versions).why == "its process is not running"


def test_a_row_in_a_folder_the_org_chart_does_not_know_is_not_restorable(place):
    versions, repo = place
    proc = Proc(str(versions / "2.1.337"), repo)
    found = judge(live("shop", "id-1", cwd=repo), proc, versions, known=False)
    assert found.why == "its folder is not a repository the org chart knows"


def test_a_home_folder_row_is_restorable_only_when_the_owner_allows_it(place):
    versions, repo = place
    proc = Proc(str(versions / "2.1.337"), repo)
    d = live("shop", "id-1", cwd=repo)
    assert judge(d, proc, versions, known=False, home=repo).why
    assert judge(d, proc, versions, known=False, home=repo, home_allowed=True).why == ""


def test_a_session_working_outside_its_live_file_folder_is_not_checked(place, tmp_path):
    versions, repo = place
    proc = Proc(str(versions / "2.1.337"), str(tmp_path))
    assert judge(live("shop", "id-1", cwd=repo), proc, versions).why == "it does not work in its folder"


def test_a_folder_reached_through_a_link_is_not_checked(place, tmp_path):
    versions, repo = place
    link = tmp_path / "linked"
    link.symlink_to(repo)
    proc = Proc(str(versions / "2.1.337"), repo)
    assert judge(live("shop", "id-1", cwd=str(link)), proc, versions).why == "it does not work in its folder"


def test_a_copied_program_named_claude_is_not_checked(place, tmp_path):
    versions, repo = place
    copy = tmp_path / "bin" / "claude"
    copy.parent.mkdir()
    copy.write_text("", encoding="utf-8", newline="")
    assert roster.exe_outside(str(copy), versions) == "its program is not Claude Code"


def test_a_sibling_folder_sharing_the_name_s_start_is_not_checked(place):
    versions, _ = place
    sibling = versions.parent / "versions-x"
    sibling.mkdir()
    (sibling / "claude").write_text("", encoding="utf-8", newline="")
    assert roster.exe_outside(str(sibling / "claude"), versions) == "its program is not Claude Code"


def test_an_exe_path_that_leaves_the_folder_by_dotdot_is_not_checked(place, tmp_path):
    versions, _ = place
    (tmp_path / "claude").write_text("", encoding="utf-8", newline="")
    climbing = f"{versions}/../../../claude"
    assert roster.exe_outside(climbing, versions) == "its program is not Claude Code"


def test_an_exe_link_that_leads_out_of_the_folder_is_not_checked(place, tmp_path):
    versions, _ = place
    (tmp_path / "claude").write_text("", encoding="utf-8", newline="")
    (versions / "9.9.9").symlink_to(tmp_path / "claude")
    assert roster.exe_outside(str(versions / "9.9.9"), versions) == "its program is not Claude Code"


def test_an_older_version_left_behind_by_an_update_is_still_checked(place):
    versions, _ = place
    (versions / "2.1.300").write_text("", encoding="utf-8", newline="")
    assert roster.exe_outside(str(versions / "2.1.300"), versions) == ""


def test_a_replaced_program_fails_closed_and_says_so(place):
    versions, repo = place
    proc = Proc(f"{versions / '2.1.300'} (deleted)", repo)
    assert judge(live("shop", "id-1", cwd=repo), proc, versions).why == "its program was replaced"


def test_the_folder_trusted_for_claude_is_one_sessions_may_not_write():
    """The exe rule trusts Claude Code's versions folder. A session that could write there could
    plant a program the rule accepts, so the runs-as-owner deny list must cover it."""
    rules = json.loads(Path(roster.__file__).with_name("permissions.json").read_text(encoding="utf-8"))
    # the list itself, so the same text elsewhere in the file, such as under an ask, never counts
    assert roster.CLAUDE_HOME + "/**" in rules["what later runs as the owner"]["home"]
    assert roster.VERSIONS.as_posix().startswith(roster.CLAUDE_HOME + "/")


def test_the_tmux_server_is_read_from_the_session_s_own_environment(tmp_path):
    held = {"TMUX": "/tmp/tmux-1000/default,4242,3", "HOME": "/h"}
    env = b"\0".join(f"{k}={v}".encode() for k, v in held.items()) + b"\0"
    assert roster.tmux_server(env) == SERVER
    assert roster.tmux_server(b"HOME=/h\0") == ""


# -- which tmux sockets are trusted (#627 v3.5 k8) -----------------------------------------
#
# A session can start tmux on a socket of its own choosing. Only a socket the owner owns, in a
# folder only the owner can use, is recorded; any other leaves the row with no server and not
# checked, so nothing is ever restored onto it.


@pytest.fixture
def tmux_folder(tmp_path, monkeypatch):
    """A folder holding a real socket named "default", the way tmux lays out its own."""
    folder = tmp_path / "tmux-1"
    folder.mkdir(mode=0o700)
    folder.chmod(0o700)
    monkeypatch.chdir(folder)  # a socket's path is short when bound from its own folder
    listener = socket.socket(socket.AF_UNIX)
    listener.bind("default")
    yield folder
    listener.close()


@linux_proc
def test_a_socket_the_owner_owns_in_a_folder_only_the_owner_can_use_is_trusted(tmux_folder):
    assert roster.owners_socket(str(tmux_folder / "default")) is True


@linux_proc
@pytest.mark.parametrize("mode", [0o777, 0o770, 0o755, 0o711])
def test_a_socket_in_a_folder_others_can_write_is_ignored(tmux_folder, mode):
    tmux_folder.chmod(mode)
    try:
        assert roster.owners_socket(str(tmux_folder / "default")) is False
    finally:
        tmux_folder.chmod(0o700)


@linux_proc
def test_a_socket_owned_by_another_user_is_ignored(tmux_folder):
    """A test can't give a file away, so the socket alone is reported as another user's,
    while its folder stays the owner's."""

    def lstat(path):
        found = os.lstat(path)
        if os.path.basename(path) != "default":
            return found
        return os.stat_result(
            (found.st_mode, found.st_ino, found.st_dev, found.st_nlink, found.st_uid + 1, *found[5:10])
        )

    assert roster.owners_socket(str(tmux_folder / "default"), lstat=lstat) is False


@linux_proc
@pytest.mark.parametrize("name", ["plain-file", "linked", "missing"])
def test_a_path_that_is_not_a_socket_is_ignored(tmux_folder, name):
    (tmux_folder / "plain-file").write_text("", encoding="utf-8", newline="")
    (tmux_folder / "linked").symlink_to(tmux_folder / "default")
    assert roster.owners_socket(str(tmux_folder / name)) is False


@linux_proc
def test_a_socket_in_a_linked_folder_is_ignored(tmux_folder, tmp_path):
    (tmp_path / "via").symlink_to(tmux_folder)
    assert roster.owners_socket(str(tmp_path / "via" / "default")) is False


def test_a_relative_socket_path_is_ignored():
    assert roster.owners_socket("default") is False


def test_a_session_whose_tmux_socket_is_not_the_owner_s_is_not_checked(place):
    versions, repo = place
    proc = Proc(str(versions / "2.1.337"), repo, owned=False)
    found = judge(live("shop", "id-1", cwd=repo), proc, versions)
    assert found == roster.Vouched("its tmux socket is not the owner's", "101", "77", "")


def test_only_the_part_before_the_first_comma_is_the_socket(place):
    versions, repo = place
    proc = Proc(str(versions / "2.1.337"), repo, tmux="/tmp/a,b/default,4242")
    judge(live("shop", "id-1", cwd=repo), proc, versions)
    assert proc.sockets_asked == ["/tmp/a"]


def test_a_reused_pid_gives_no_socket(place):
    versions, repo = place
    proc = Proc(str(versions / "2.1.337"), repo, start="78")
    found = judge(live("shop", "id-1", cwd=repo), proc, versions)
    assert (found.server, proc.sockets_asked) == ("", [])


def test_a_session_out_of_tmux_is_still_checked_with_no_socket_to_judge(place):
    versions, repo = place
    proc = Proc(str(versions / "2.1.337"), repo, tmux="")
    found = judge(live("shop", "id-1", cwd=repo), proc, versions)
    assert (found, proc.sockets_asked) == (roster.Vouched("", "101", "77", ""), [])
