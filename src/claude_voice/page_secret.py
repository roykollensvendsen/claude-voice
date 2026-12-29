"""The phone page's own secret (#623): a file of its own that no session can read or set.

The page and the OAuth consent form sign in with it, never with the bridge's login token,
so a session that learns the token still cannot sign the page in or approve an app.

The file is read again only when its inode, modification time, size, mode or owner changes.
A chmod or chown changes neither the time nor the size, so both are in the key too. Each change
the bridge sees is news for the voice and a line in the log, so a change the owner did not
make shows at once. The secret itself is never logged or said.

Known limit: the deny rules and the session hook read command text, so they guard against
slips rather than a determined session. Running each working session as a system user of its
own (#640) is the real fix.
"""

from __future__ import annotations

import base64
import errno
import hashlib
import hmac
import logging
import os
import secrets
import stat
import sys
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TextIO

log = logging.getLogger(__name__)

#: Where the page secret lives. Its parent folder is the bridge's own settings folder.
PAGE_SECRET = Path("~/.config/claude-voice/page-secret")
#: The one command that makes or rotates it, typed by the owner.
NEW = "claude-voice page-secret new"
#: How many hex characters of the secret's hash mark which secret a sign-in was made with.
MARK_CHARS = 16
#: The bridge database setting that keeps the mark the page sign-ins were made under (p8).
MARK_SETTING = "page_secret_mark"
#: Only POSIX has file owners and modes worth checking, and O_NOFOLLOW.
POSIX = os.name == "posix"
#: How long a sign-in link from `page-secret new` works, once (ADR-CV-028).
LINK_SECONDS = 600
#: What the key for sign-in links is drawn from the page secret under, and its version.
LINK_KEY_LABEL = b"qr-link-v1"
#: What a refused sign-in link says, whatever was wrong with it.
LINK_REFUSED = f"this sign-in link is used, out of date or not for this page; run `{NEW}` again"
#: Shown in place of the code when Tailscale gives no name for this machine.
NO_NAME = (
    "No code is drawn: Tailscale gave no name for this machine. Run `tailscale status` to see why. "
    "Type the secret below on the phone page instead."
)
#: Said before anything is shown inside tmux or GNU screen, whose scrollback it cannot wipe.
IN_TMUX = (
    "This terminal is inside tmux or screen, which keeps a scrollback this command cannot wipe. "
    "Here only the code is shown, never the secret. Run it in a plain terminal, or press Enter to go on here."
)
#: Said inside tmux or screen when there is no code to show, so no new secret is made.
IN_TMUX_NO_NAME = (
    "No new secret is made: inside tmux or screen only the code is shown, "
    "and Tailscale gave no name for this machine. "
    "Run `tailscale status` to see why, or run this command in a plain terminal."
)
#: Asked once the code and the secret are on the screen.
ENTER = "Press Enter once the phone is signed in. The screen and its scrollback are then wiped."
#: Moves to the top, clears the screen, then clears the scrollback.
WIPE = "\x1b[H\x1b[2J\x1b[3J"


def _now() -> str:
    return datetime.now().strftime("%H:%M")


def without_line_end(text: str) -> str:
    """The secret in a file's text: one line end taken off, "\\r\\n" or "\\n", and nothing more."""
    # A file written by hand on Windows ends in "\r\n"; that is the one newline too.
    # RULE: a page secret written with a windows line end matches without it
    if text.endswith("\r\n"):
        return text[:-2]
    # RULE: only one trailing newline is taken off the page secret
    return text[:-1] if text.endswith("\n") else text


def _link_mac(secret: str, number: str, end: int) -> str:
    # The secret signs in by itself too, so links get a key of their own drawn from it.
    # RULE: a sign in link is keyed by a key made from the page secret for links alone
    key = hmac.new(secret.encode(), LINK_KEY_LABEL, hashlib.sha256).digest()
    mac = hmac.new(key, f"page sign-in link {number} {end}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


def link_code(secret: str, *, now: float) -> str:
    """A sign-in link for the page: a random number, an end time ten minutes ahead, and a keyed
    hash of both under `secret`. Only URL-safe characters, so it stands after `#link=` as it is."""
    number, end = secrets.token_urlsafe(16), int(now) + LINK_SECONDS
    return f"{number}.{end}.{_link_mac(secret, number, end)}"


def _link_parts(code: str) -> tuple[str, int, str] | None:
    """A link's number, end time and keyed hash, or None when it is not in that form. The end
    time must be ASCII digits: str.isdigit alone takes '²', which int() can't read."""
    parts = code.split(".")
    if len(parts) != 3 or not (parts[1].isascii() and parts[1].isdigit()):
        return None
    return parts[0], int(parts[1]), parts[2]


def link_number(secret: str | None, code: str, *, now: float) -> tuple[str, int] | None:
    """The link's number and end time when `code` was made under `secret` and its time holds;
    None otherwise. Whether the number was used already is the store's to say."""
    parts = _link_parts(code)
    if secret is None or parts is None:
        return None
    number, end, mac = parts
    # RULE: a sign in link works only under the secret it was made from
    if not hmac.compare_digest(mac.encode(), _link_mac(secret, number, end).encode()):
        return None
    # RULE: a sign in link works for ten minutes and no longer
    if not now <= end <= now + LINK_SECONDS:
        return None
    return number, end


class PageSecret:
    """The page secret as the file holds it now, checked each time it is asked for."""

    def __init__(self, path: Path, on_change: Callable[[str], None] | None = None, clock: Callable[[], str] = _now):
        self.path = Path(path)
        self.on_change = on_change
        self.clock = clock
        self._key: tuple[int, ...] | None = None
        self._secret: str | None = None
        self._problem: str | None = None
        self._mark: str | None = None

    # -- reading ------------------------------------------------------------------------

    def _open(self) -> int | None:
        """A descriptor for the file itself, or None after noting why there is none."""
        flags = os.O_RDONLY | (getattr(os, "O_NOFOLLOW", 0) if POSIX else 0)
        try:
            # RULE: the page secret is opened without following a link
            return os.open(self.path, flags)
        except FileNotFoundError:
            self._forget(f"no page secret yet; run `{NEW}`")
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                self._forget(f"the page secret is a link, which the bridge never follows; run `{NEW}`")
            else:
                self._forget(f"the page secret could not be read ({exc.strerror}); run `{NEW}`")
        return None

    def _forget(self, problem: str) -> None:
        self._key, self._secret, self._problem = None, None, problem

    @staticmethod
    def _wrong(st: os.stat_result) -> str | None:
        """Why a file of this owner and mode is refused, or None when it may be used."""
        if sys.platform == "win32" or not POSIX:  # the platform test is what mypy narrows on
            return None
        # RULE: a page secret owned by someone else is refused
        if st.st_uid != os.geteuid():
            return f"the page secret's owner is not the user the bridge runs as; run `{NEW}`"
        # RULE: a page secret others may read is refused
        if stat.S_IMODE(st.st_mode) != 0o600:
            return f"the page secret must be mode 0600, readable by its owner alone; run `{NEW}`"
        return None

    def _read(self) -> None:
        fd = self._open()
        if fd is None:
            return
        with os.fdopen(fd, "rb") as file:
            st = os.fstat(file.fileno())
            # RULE: a page secret made readable after it was read is refused at once
            key = (st.st_ino, st.st_mtime_ns, st.st_size, st.st_mode, st.st_uid)
            if key == self._key:
                return
            wrong = self._wrong(st)
            if wrong:
                self._forget(wrong)
                return
            raw = file.read()
        secret = without_line_end(raw.decode("utf-8", errors="replace"))
        if not secret:
            self._forget(f"the page secret is empty; run `{NEW}`")
            return
        self._key, self._secret, self._problem = key, secret, None
        self._marked(hashlib.sha256(secret.encode()).hexdigest()[:MARK_CHARS])

    def _marked(self, mark: str) -> None:
        before, self._mark = self._mark, mark
        if before is None or hmac.compare_digest(before, mark):
            return
        # RULE: each change of the page secret is news once and never names it
        said = f"the page secret changed at {self.clock()}; if you did not run `{NEW}`, run it now"
        log.warning(said)
        if self.on_change is not None:
            self.on_change(said)

    # -- asking -------------------------------------------------------------------------

    def matches(self, typed: str) -> bool:
        """Whether `typed` is the page secret, compared whole and in constant time."""
        self._read()
        # RULE: the page signs in with its own secret and never with the bridges token
        return self._secret is not None and hmac.compare_digest(typed.encode(), self._secret.encode())

    def link(self, code: str, *, now: float) -> tuple[str, int] | None:
        """The number and end time of a sign-in link made under the secret the file holds now."""
        self._read()
        return link_number(self._secret, code, now=now)

    def mark(self) -> str | None:
        """Which secret the file holds now, as a short hash; None when there is none to use."""
        self._read()
        return self._mark if self._secret is not None else None

    def problem(self) -> str | None:
        """Why no sign-in can pass, with the command that fixes it; None when all is well."""
        self._read()
        return self._problem


def phone_yes(setting: bool, secret: PageSecret) -> bool:
    """Whether the page's yes for a refused call is taken: never without a usable page secret."""
    # RULE: without a page secret the pages yes stays off whatever the setting
    return setting and secret.problem() is None


def link_address(name: str, code: str) -> str:
    """The phone page's tailnet address with a sign-in link after `#`, which no request carries."""
    return f"https://{name}/ui/#link={code}"


def qr(text: str) -> str:
    """`text` as a QR code in block characters, two rows to a line, with no colour codes."""
    import io

    import segno

    drawn = io.StringIO()
    segno.make(text, error="m").terminal(out=drawn, compact=True)
    return drawn.getvalue()


def sign_in_code(made: str, name: str | None, *, now: float) -> str:
    """What `page-secret new` shows above the secret: a code of a fresh link, or why there is none."""
    # RULE: without a tailnet name no code is drawn
    if not name:
        return NO_NAME + "\n"
    # RULE: a sign in code holds a link made under the new secret
    return qr(link_address(name, link_code(made, now=now)))


def new(
    path: Path,
    *,
    typed: bool,
    out: TextIO,
    above: Callable[[str], str] | None = None,
    show_secret: bool = True,
) -> str:
    """Make a fresh page secret, private from its first byte, and show it once on `out`.
    `above` gives what to show before it, from the new secret. With `show_secret` off only
    that is shown."""
    # RULE: a new page secret is refused without a typed terminal
    if not typed:
        raise SystemExit(f"`{NEW}` runs only in a terminal the owner types in, and shows the secret there")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    made = secrets.token_urlsafe(32)
    # RULE: a new page secret is for the owner alone from its first byte
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".page-secret-")
    try:
        # newline="" keeps the bare newline on Windows too; the reader takes off one "\n" or "\r\n".
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as file:
            file.write(made + "\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    if above is not None:
        out.write(above(made))
    # RULE: inside tmux only the code is shown never the secret
    if show_secret:
        out.write(f"The page secret, shown this once. Type it on the phone page:\n{made}\n")
    out.flush()
    return made
