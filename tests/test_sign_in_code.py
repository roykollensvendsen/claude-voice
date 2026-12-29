"""`page-secret new` draws the sign-in link as a code the phone scans (ADR-CV-028).

The code goes to the terminal device and nothing else. It holds the phone page's tailnet address
with a link made under the new secret after `#`. The text secret is shown beneath it, except
inside tmux, which keeps a scrollback of its own. After Enter, the screen and its scrollback
are wiped.
"""

from __future__ import annotations

import io
import json
import subprocess
import time
from pathlib import Path

import pytest
from test_page_secret import posix_only

from claude_voice import cli, page_secret, tailnet

#: A made-up tailnet name; no real machine is named in a test.
NAME = "bridge.tailnet-example.ts.net"
SECRET_FILE = ".config/claude-voice/page-secret"


@pytest.fixture
def drawn(monkeypatch):
    """Each text drawn as a code, with a marker in its place on the terminal."""
    seen: list[str] = []

    def qr(text: str) -> str:
        seen.append(text)
        return "<the code>\n"

    monkeypatch.setattr(page_secret, "qr", qr)
    return seen


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Run `page-secret new` with what the owner types given apart from what is shown,
    as on a real terminal, where nothing shown is read back as typed."""

    def run(*, name: str | None = NAME, typed: str = "", **env: str) -> tuple[int, str]:
        shown = tmp_path / "tty"
        monkeypatch.setattr(
            cli, "_open_terminal", lambda place: (open(place, "w", encoding="utf-8", newline=""), io.StringIO(typed))
        )
        home = {"HOME": str(tmp_path), **env}
        code = cli.page_secret_command("new", home, terminal=str(shown), tailnet_name=lambda: name)
        return code, shown.read_text(encoding="utf-8")

    return run


def made(tmp_path: Path) -> str:
    return (tmp_path / SECRET_FILE).read_text(encoding="utf-8").rstrip("\n")


@posix_only
def test_a_sign_in_code_holds_a_link_made_under_the_new_secret(tmp_path, drawn, run):
    code, shown = run(typed="\n")
    secret = made(tmp_path)
    start = f"https://{NAME}/ui/#link="
    assert code == 0 and len(drawn) == 1 and drawn[0].startswith(start)
    assert page_secret.link_number(secret, drawn[0].removeprefix(start), now=time.time()) is not None
    assert shown.index("<the code>") < shown.index(secret)


@posix_only
def test_without_a_tailnet_name_no_code_is_drawn(tmp_path, drawn, run):
    code, shown = run(name=None, typed="\n")
    assert code == 0 and drawn == []
    assert page_secret.NO_NAME in shown and "tailscale status" in shown
    assert shown.index(page_secret.NO_NAME) < shown.index(made(tmp_path))


@posix_only
def test_the_screen_and_its_scrollback_are_wiped_after_enter(tmp_path, drawn, run):
    code, shown = run(typed="\n")
    assert code == 0 and shown.endswith(page_secret.WIPE)
    assert shown.index(made(tmp_path)) < shown.index(page_secret.ENTER) < shown.rindex(page_secret.WIPE)


@posix_only
def test_under_tmux_the_command_warns_before_it_shows_anything(tmp_path, drawn, run):
    """Nothing typed at the warning (here the end of input) stops the command with no new secret."""
    code, shown = run(TMUX="/run/tmux-example/default,1,0")
    assert code == 1 and shown == page_secret.IN_TMUX + "\n" and "tmux" in page_secret.IN_TMUX
    assert drawn == [] and not (tmp_path / SECRET_FILE).exists()


@posix_only
def test_inside_tmux_only_the_code_is_shown_never_the_secret(tmp_path, drawn, run):
    """tmux keeps a scrollback of its own, so the long-lived secret never reaches it. The code
    holds only a link that works once, for ten minutes."""
    code, shown = run(TMUX="/run/tmux-example/default,1,0", typed="\n\n")
    secret = made(tmp_path)
    assert code == 0 and shown.startswith(page_secret.IN_TMUX) and "<the code>" in shown
    assert secret not in shown and shown.endswith(page_secret.WIPE)
    link = drawn[0].removeprefix(f"https://{NAME}/ui/#link=")
    assert page_secret.link_number(secret, link, now=time.time()) is not None


@posix_only
def test_inside_gnu_screen_the_command_acts_as_inside_tmux(tmp_path, drawn, run):
    """GNU screen keeps a scrollback of its own too, and names its session in STY."""
    code, shown = run(STY="12345.pts-0.example", typed="\n\n")
    assert code == 0 and shown.startswith(page_secret.IN_TMUX) and "screen" in page_secret.IN_TMUX
    assert "<the code>" in shown and made(tmp_path) not in shown


@posix_only
def test_inside_tmux_without_a_tailnet_name_no_new_secret_is_made(tmp_path, drawn, run):
    """With neither a code nor the secret to show, a new secret would lock the owner out."""
    code, shown = run(name=None, TMUX="/run/tmux-example/default,1,0", typed="\n\n")
    assert code == 1 and drawn == [] and not (tmp_path / SECRET_FILE).exists()
    assert shown == page_secret.IN_TMUX + "\n" + page_secret.IN_TMUX_NO_NAME + "\n"
    assert "tailscale status" in page_secret.IN_TMUX_NO_NAME


def test_the_drawn_code_is_block_characters_with_no_colour_codes():
    lines = page_secret.qr(f"https://{NAME}/ui/#link=a.1800000600.b").splitlines()
    assert len(lines) > 10 and len({len(line) for line in lines}) == 1
    assert all("\x1b" not in line for line in lines)


class Ran:
    def __init__(self, stdout: str) -> None:
        self.stdout = stdout


def test_the_machines_tailnet_name_comes_from_tailscale(monkeypatch):
    asked: list[list[str]] = []

    def answer(command, **kwargs):
        asked.append(command)
        return Ran(json.dumps({"Self": {"DNSName": NAME + "."}}))

    monkeypatch.setattr(tailnet.subprocess, "run", answer)
    assert tailnet.own_name() == NAME and asked == [["tailscale", "status", "--json"]]


@pytest.mark.parametrize(
    "fails",
    [
        OSError("no tailscale"),
        subprocess.TimeoutExpired("tailscale", 5),
        "not json",
        json.dumps({"BackendState": "Stopped"}),
        json.dumps({"Self": {"DNSName": ""}}),
    ],
)
def test_without_tailscale_the_machine_has_no_tailnet_name(monkeypatch, fails):
    def answer(command, **kwargs):
        if isinstance(fails, BaseException):
            raise fails
        return Ran(fails)

    monkeypatch.setattr(tailnet.subprocess, "run", answer)
    assert tailnet.own_name() is None
