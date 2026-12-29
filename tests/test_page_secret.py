"""The phone page's own secret (#623): a file of its own, which no session can read or set.

The page and the OAuth consent form sign in with it, never with the bridge's login token.
Rotating it ends every page sign-in at once, and the voice stays connected.
"""

from __future__ import annotations

import io
import logging
import os
import sqlite3
import string
import sys
from pathlib import Path

import httpx
import pytest
from fakes import FakeClaude
from test_live import TRANSCRIPT, live, root  # noqa: F401  (fixtures)
from test_session_hook import decide, tmp_root  # noqa: F401  (fixture)

from claude_voice import page_secret, permissions
from claude_voice.oauth import OAuthProvider
from claude_voice.server import build_app, build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

TOKEN = "the-bridges-own-login-token-0123456789"
PAGE = "the-pages-own-secret-0123456789abcdef"
HOST = "http://127.0.0.1:8811"
BEARER = {"Authorization": f"Bearer {TOKEN}"}
NEW = "claude-voice page-secret new"

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="file modes and links are POSIX")


def write(path: Path, text: str) -> Path:
    path.write_bytes((text + "\n").encode("utf-8"))  # bytes, so Windows adds no carriage return
    path.chmod(0o600)
    return path


@pytest.fixture
def secret_file(tmp_path: Path) -> Path:
    return write(tmp_path / "page-secret", PAGE)


@pytest.fixture
def bridge(tmp_path, root, live, secret_file):  # noqa: F811
    store = Store(tmp_path / "b.db")
    secret = page_secret.PageSecret(secret_file)
    oauth = OAuthProvider(store, TOKEN, HOST, static_token=TOKEN, page_secret=secret)
    m = SessionManager(store, project_root=root, client_factory=FakeClaude())
    server = build_server(
        m, oauth=oauth, conversations=lambda **k: [], live_dir=live, read_transcript=lambda sid, d: TRANSCRIPT
    )
    return build_app(server)


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=HOST)


# -- signing the page in --------------------------------------------------------------


async def test_the_page_signs_in_with_its_own_secret_and_never_with_the_bridges_token(bridge):
    async with client(bridge) as c:
        token = await c.post("/api/v1/signin", json={"secret": TOKEN})
        page = await c.post("/api/v1/signin", json={"secret": PAGE})
    assert token.status_code == 401 and page.status_code == 204


@posix_only
async def test_a_new_page_secret_ends_every_page_sign_in_and_the_bearer_still_works(bridge, secret_file):
    async with client(bridge) as c:
        await c.post("/api/v1/signin", json={"secret": PAGE})
        before = await c.get("/api/v1/sessions")
        write(secret_file, "a-rotated-page-secret-0123456789abcdef")
        after = await c.get("/api/v1/sessions")
        bearer = await c.get("/api/v1/sessions", headers=BEARER)
    assert before.status_code == 200 and after.status_code == 401 and bearer.status_code == 200


async def test_without_a_page_secret_the_page_says_which_command_makes_one(bridge, secret_file):
    secret_file.unlink()
    async with client(bridge) as c:
        tried = await c.post("/api/v1/signin", json={"secret": TOKEN})
    assert tried.status_code == 503 and NEW in tried.json()["error"]


# -- page sign-ins and the stored mark (p8) ----------------------------------------------


def test_the_mark_a_page_sign_in_was_made_with_is_kept_in_the_bridges_database(tmp_path):
    """p8a: a restart still knows which secret the sign-ins were made with."""
    store = Store(tmp_path / "b.db")
    assert not store.web_session_valid("nobody", "mark-one")
    store.add_web_session("h1", 3600, mark="mark-one")
    assert Store(tmp_path / "b.db").get_setting(page_secret.MARK_SETTING) == "mark-one"
    assert Store(tmp_path / "b.db").web_session_valid("h1", "mark-one")


def test_a_changed_page_secret_mark_ends_every_page_sign_in_at_once(tmp_path):
    """p8b and p8c: the first check under a new mark drops every row and keeps the new mark."""
    store = Store(tmp_path / "b.db")
    assert not store.web_session_valid("nobody", "mark-one")
    store.add_web_session("h1", 3600, mark="mark-one")
    store.add_web_session("h2", 3600, mark="mark-one")
    assert store.web_session_valid("h1", "mark-one")
    assert not store.web_session_valid("h1", "mark-two") and not store.web_session_valid("h2", "mark-two")
    assert store.get_setting(page_secret.MARK_SETTING) == "mark-two"
    rows = sqlite3.connect(tmp_path / "b.db").execute("SELECT count(*) FROM web_sessions").fetchone()
    assert rows == (0,)


def test_the_first_start_with_a_page_secret_drops_sign_ins_the_token_made(tmp_path):
    """p8d: a sign-in from before the page secret was made with the bridge's token."""
    store = Store(tmp_path / "b.db")
    store.add_web_session("made-with-the-token", 3600)
    assert store.get_setting(page_secret.MARK_SETTING) is None
    assert not store.web_session_valid("made-with-the-token", "mark-one")


def test_a_sign_in_racing_a_rotation_leaves_no_row(tmp_path):
    """f3: the secret was typed against mark-one, but the rotation stored mark-two first."""
    store = Store(tmp_path / "b.db")
    assert not store.web_session_valid("nobody", "mark-two")  # the rotation is seen and stored
    assert store.add_web_session("late", 3600, mark="mark-one") is False
    assert store.add_web_session("fresh", 3600, mark="mark-two") is True
    rows = sqlite3.connect(tmp_path / "b.db").execute("SELECT token_hash FROM web_sessions").fetchall()
    assert rows == [("fresh",)]


def test_checking_a_page_sign_in_writes_nothing_while_the_mark_is_unchanged(tmp_path):
    """Each page request checks its cookie; a write there would queue behind every other write."""
    store = Store(tmp_path / "b.db")
    store.add_web_session("h1", 3600, mark="mark-one")
    said: list[str] = []
    store.db.set_trace_callback(said.append)
    assert store.web_session_valid("h1", "mark-one") and store.web_session_valid("h1", "mark-one")
    assert [s for s in said if not s.lstrip().upper().startswith("SELECT")] == []
    assert not store.web_session_valid("h1", "mark-two")  # a new mark still ends every sign-in


def test_no_page_sign_in_is_valid_while_the_page_secret_is_missing_or_refused(tmp_path):
    """p8d: no mark means no usable secret, so no cookie passes, and none is dropped for it."""
    store = Store(tmp_path / "b.db")
    assert not store.web_session_valid("nobody", "mark-one")
    store.add_web_session("h1", 3600, mark="mark-one")
    assert store.web_session_valid("h1", "mark-one")
    assert not store.web_session_valid("h1", None)
    assert store.web_session_valid("h1", "mark-one")


# -- the file itself ------------------------------------------------------------------


@posix_only
def test_the_page_secret_is_opened_without_following_a_link(tmp_path, secret_file):
    link = tmp_path / "linked"
    link.symlink_to(secret_file)
    held = page_secret.PageSecret(link)
    assert not held.matches(PAGE)
    assert "link" in held.problem() and NEW in held.problem()


@posix_only
def test_a_page_secret_others_may_read_is_refused(secret_file):
    secret_file.chmod(0o644)
    held = page_secret.PageSecret(secret_file)
    assert not held.matches(PAGE)
    assert "0600" in held.problem()


@posix_only
def test_a_page_secret_made_readable_after_it_was_read_is_refused_at_once(secret_file):
    """A chmod changes neither the content, the time it was written, nor the size."""
    held = page_secret.PageSecret(secret_file)
    assert held.matches(PAGE)
    secret_file.chmod(0o644)
    assert not held.matches(PAGE)
    assert "0600" in held.problem()
    secret_file.chmod(0o600)
    assert held.matches(PAGE)


@posix_only
@pytest.mark.skipif(os.name != "posix" or os.geteuid() != 0, reason="only root can give a file away")
def test_a_page_secret_given_to_another_user_by_root_is_refused_and_named(secret_file):
    os.chown(secret_file, 65534, 65534)
    held = page_secret.PageSecret(secret_file)
    assert not held.matches(PAGE)
    assert "owner" in held.problem()


@posix_only
def test_a_page_secret_owned_by_someone_else_is_refused(secret_file, monkeypatch):
    other = os.geteuid() + 1
    monkeypatch.setattr(os, "geteuid", lambda: other)  # the bridge runs as someone else
    held = page_secret.PageSecret(secret_file)
    assert not held.matches(PAGE)
    assert "owner" in held.problem()


def test_a_missing_page_secret_names_the_command_that_makes_one(tmp_path):
    assert NEW in page_secret.PageSecret(tmp_path / "none").problem()


def test_a_good_page_secret_has_no_problem(secret_file):
    assert page_secret.PageSecret(secret_file).problem() is None


@posix_only
def test_a_page_secret_put_in_place_by_a_rename_is_seen_at_the_next_sign_in(tmp_path, secret_file):
    held = page_secret.PageSecret(secret_file)
    assert held.matches(PAGE)
    write(tmp_path / "next", "a-renamed-page-secret-0123456789abcdef").replace(secret_file)
    assert not held.matches(PAGE) and held.matches("a-renamed-page-secret-0123456789abcdef")


def test_a_wrong_or_empty_secret_never_matches(secret_file):
    held = page_secret.PageSecret(secret_file)
    assert not held.matches("") and not held.matches(PAGE + "x") and not held.matches(TOKEN)


def test_only_one_trailing_newline_is_taken_off_the_page_secret(tmp_path):
    """k3: what the owner typed is compared whole, so a second blank line is part of it."""
    twice = tmp_path / "twice"
    twice.write_bytes((PAGE + "\n\n").encode("utf-8"))
    twice.chmod(0o600)
    held = page_secret.PageSecret(twice)
    assert not held.matches(PAGE) and held.matches(PAGE + "\n")


def test_a_page_secret_written_with_a_windows_line_end_matches_without_it(tmp_path):
    """A file written by hand in a Windows editor ends in "\\r\\n"; only that one newline goes."""
    windows = tmp_path / "windows"
    windows.write_bytes((PAGE + "\r\n").encode("utf-8"))
    windows.chmod(0o600)
    assert page_secret.PageSecret(windows).matches(PAGE)
    twice = tmp_path / "twice"
    twice.write_bytes((PAGE + "\r\n\r\n").encode("utf-8"))
    twice.chmod(0o600)
    held = page_secret.PageSecret(twice)
    assert not held.matches(PAGE) and held.matches(PAGE + "\r\n")


def test_an_empty_page_secret_file_is_a_problem_and_matches_nothing(tmp_path):
    empty = write(tmp_path / "empty", "")
    held = page_secret.PageSecret(empty)
    assert not held.matches("") and not held.matches("\n") and "empty" in held.problem()


@posix_only
def test_each_change_of_the_page_secret_is_news_once_and_never_names_it(tmp_path, secret_file, caplog):
    """k1: a change the owner did not make shows at once, on the voice and in the log."""
    told: list[str] = []
    held = page_secret.PageSecret(secret_file, on_change=told.append)
    held.matches(PAGE)
    held.matches(PAGE)
    assert told == []
    rotated = "a-third-page-secret-0123456789abcdefgh"
    write(tmp_path / "next", rotated).replace(secret_file)
    held.matches(PAGE)
    held.matches(rotated)
    held.problem()
    assert len(told) == 1 and NEW in told[0] and "page secret changed" in told[0]
    assert rotated not in told[0] and PAGE not in told[0] and rotated not in caplog.text
    assert "page secret changed" in caplog.text


# -- making one ------------------------------------------------------------------------


@posix_only
def test_a_new_page_secret_is_written_for_the_owner_alone_and_shown_once(tmp_path):
    shown = io.StringIO()
    made = page_secret.new(tmp_path / "page-secret", typed=True, out=shown)
    assert (tmp_path / "page-secret").stat().st_mode & 0o777 == 0o600
    assert len(made) >= 43 and set(made) <= set(string.ascii_letters + string.digits + "-_")
    assert shown.getvalue().count(made) == 1
    assert page_secret.PageSecret(tmp_path / "page-secret").matches(made)


def test_a_new_page_secret_is_refused_without_a_typed_terminal(tmp_path):
    with pytest.raises(SystemExit) as stopped:
        page_secret.new(tmp_path / "page-secret", typed=False, out=io.StringIO())
    assert not (tmp_path / "page-secret").exists() and "terminal" in str(stopped.value)


@posix_only
def test_a_new_page_secret_is_for_the_owner_alone_from_its_first_byte(tmp_path, monkeypatch):
    """k4: written to a private temporary file and renamed into place, never chmod-ed after."""
    seen = []
    real = os.replace

    def replace(src, dst):
        seen.append(os.stat(src).st_mode & 0o777)
        real(src, dst)

    monkeypatch.setattr(page_secret.os, "replace", replace)
    write(tmp_path / "page-secret", PAGE)
    page_secret.new(tmp_path / "page-secret", typed=True, out=io.StringIO())
    assert seen == [0o600] and not page_secret.PageSecret(tmp_path / "page-secret").matches(PAGE)


def test_a_new_page_secret_ends_in_a_bare_newline_on_every_system(tmp_path):
    made = page_secret.new(tmp_path / "page-secret", typed=True, out=io.StringIO())
    assert (tmp_path / "page-secret").read_bytes() == made.encode("utf-8") + b"\n"
    assert page_secret.PageSecret(tmp_path / "page-secret").matches(made)


def test_a_new_page_secret_never_reaches_the_log(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    made = page_secret.new(tmp_path / "page-secret", typed=True, out=io.StringIO())
    assert made not in caplog.text


def test_the_command_refuses_to_make_a_secret_without_a_terminal(tmp_path, capsys):
    from claude_voice import cli

    code = cli.page_secret_command("new", {"HOME": str(tmp_path)}, terminal=str(tmp_path / "no" / "tty"))
    assert code == 1 and NEW in capsys.readouterr().err
    assert not (tmp_path / ".config/claude-voice/page-secret").exists()


@posix_only
def test_the_command_shows_the_new_secret_on_the_terminal_only(tmp_path, capsys):
    from claude_voice import cli

    shown = tmp_path / "tty"
    assert cli.page_secret_command("new", {"HOME": str(tmp_path)}, terminal=str(shown), tailnet_name=lambda: None) == 0
    made = (tmp_path / ".config/claude-voice/page-secret").read_text(encoding="utf-8").rstrip("\n")
    printed = capsys.readouterr()
    assert made in shown.read_text(encoding="utf-8") and made not in printed.out + printed.err


def test_health_and_check_name_the_command_that_makes_the_page_secret(tmp_path):
    from claude_voice import cli

    env = {"HOME": str(tmp_path), "CLAUDE_VOICE_TOKEN": "x" * 40, "CLAUDE_VOICE_ROOT": str(tmp_path)}
    _, found = cli.checks(env, "http", lambda: (True, "signed in"), env_file=lambda e: [])
    line = next(c for c in found if c["name"] == "page_secret")
    assert not line["ok"] and not line["required"] and line["fix"] == NEW


# -- the page's yes for a refused call -------------------------------------------------


def test_without_a_page_secret_the_pages_yes_stays_off_whatever_the_setting(tmp_path, secret_file):
    assert page_secret.phone_yes(True, page_secret.PageSecret(tmp_path / "none")) is False
    assert page_secret.phone_yes(True, page_secret.PageSecret(secret_file)) is True
    assert page_secret.phone_yes(False, page_secret.PageSecret(secret_file)) is False


# -- the consent form ------------------------------------------------------------------


def test_the_consent_form_takes_the_page_secret_and_refuses_the_bridges_token(tmp_path, secret_file):
    store = Store(tmp_path / "b.db")
    oauth = OAuthProvider(store, TOKEN, HOST, page_secret=page_secret.PageSecret(secret_file))
    assert oauth.consent_secret_ok(PAGE) and not oauth.consent_secret_ok(TOKEN)


# -- sessions can neither read nor set it ----------------------------------------------


def test_no_session_may_read_the_page_secret():
    deny = permissions.load().deny
    assert "Read(~/.config/claude-voice/page-secret*)" in deny
    assert "Bash(cat *.config/claude-voice/page-secret*)" in deny


def test_no_session_may_write_the_page_secret():
    deny = permissions.load().deny
    assert "Edit(~/.config/claude-voice/page-secret)" in deny
    assert "Bash(tee $HOME/.config/claude-voice/page-secret)" in deny


@pytest.mark.parametrize(
    "command",
    [
        "claude-voice page-secret new",
        "uv run claude-voice page-secret new",
        "uv run --project /home/x/claude-voice claude-voice page-secret new",
        "python -m claude_voice page-secret new",
        "python3 -m claude_voice page-secret new",
        ".venv/bin/claude-voice page-secret new",
        "/home/x/claude-voice/.venv/bin/python -m claude_voice page-secret new",
        "env -u HOME claude-voice page-secret new",
        "env A=b claude-voice page-secret new",
        "A=b claude-voice page-secret new",
        "bash -c 'claude-voice page-secret new'",
        "sh -c 'uv run claude-voice page-secret new'",
        "cd /home/x/claude-voice && claude-voice page-secret new",
        "cd /home/x/claude-voice; uv run claude-voice page-secret new",
        "uvx claude-voice page-secret new",
        "pipx run claude-voice page-secret new",
        "python3 -m claude_voice.cli page-secret new",
        "nohup claude-voice page-secret new",
        "script -q -c 'claude-voice page-secret new' /dev/null",
        "echo x | xargs claude-voice page-secret new",
        "eval claude-voice page-secret new",
    ],
)
def test_the_session_hook_refuses_making_a_page_secret_in_every_form(tmp_root, command):  # noqa: F811
    """A session that made the secret would learn it; the typed terminal is only a second layer.

    Known limit (design p6): Python that imports claude_voice and calls the maker directly
    is not a command the hook can read. Sessions running as users of their own (#44) close it."""
    assert decide(command, tmp_root) == "deny"


@pytest.mark.parametrize(
    "command", ["claude-voice page-secret status", "claude-voice check", "git log --grep new -- page-secret.md"]
)
def test_the_session_hook_leaves_other_commands_alone(tmp_root, command):  # noqa: F811
    assert decide(command, tmp_root) is None
