"""Install the phone hook from the clone the owner's settings name, and from nowhere else.

The hook runs as the owner on every tool call, so the copy it runs from must be one no session
may change. It is installed only from the clone named in [paths] claude_voice, when that clone is
a main checkout on main with the hook as committed. It goes only into the owner's own Claude
Code settings, or that clone's local settings. Each refusal writes nothing.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

from . import phone_hook, safe_git

#: The hook, within the clone.
HOOK = Path("src/claude_voice/phone_hook.py")
#: The bridge's settings file, within the owner's home.
CONFIG = Path(".config/claude-voice/config.toml")


class Refused(Exception):
    """Why the hook was not installed; nothing was written."""


def owner_home() -> Path:
    """The owner's home from the account itself, never from a variable a session could set."""
    if sys.platform != "win32":
        import pwd

        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    return Path.home()


def _expand(value: str, home: Path) -> str:
    """`~` and `~/...` under `home`, expanded here and nowhere else."""
    return str(home) + value[1:] if value == "~" or value.startswith("~/") else value


def configured_checkout(home: Path) -> Path:
    """The clone in [paths] claude_voice, read from the settings file itself, with no fallback."""
    file = home / CONFIG
    try:
        with file.open("rb") as f:
            raw = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise Refused(f"{file} could not be read ({exc})") from None
    value = (raw.get("paths") or {}).get("claude_voice")
    # RULE: the phone hook is installed only from the clone the settings name
    if not isinstance(value, str) or not value.strip():
        raise Refused(f"[paths] claude_voice is not set in {file}; set it to your clone of claude-voice")
    folder = Path(_expand(value, home))
    if not folder.is_absolute():
        raise Refused(f"[paths] claude_voice = {value!r} is not a whole path; write it from / or ~/")
    return folder


def not_a_main_checkout(folder: Path) -> str | None:
    """Why the clone may not hold the hook the owner runs, or None for a main checkout.

    The owner's rules guard the hook in a clone's own folder, not in a linked worktree, which a
    session may change; the hook then runs as the owner."""
    git = folder / ".git"
    if git.is_dir():
        return None
    if git.is_file():
        line = git.read_text(encoding="utf-8").strip()
        if line.startswith("gitdir:"):
            main = Path(line.removeprefix("gitdir:").strip()).parents[2]
            return f"{folder} is a linked worktree, which a session may change; set [paths] claude_voice to {main}"
    return f"{folder} is not a git checkout; set [paths] claude_voice to your clone of claude-voice"


def checked_hook(folder: Path) -> Path:
    """The hook in `folder`, once it is shown to lie there both as written and with links followed."""
    hook = folder / HOOK
    real = Path(os.path.realpath(hook))
    # RULE: the phone hook lies in the clone as written and with links followed
    if os.path.normpath(folder) != str(folder) or real != Path(os.path.realpath(folder)) / HOOK:
        raise Refused(f"{hook} does not lie inside {folder} once its links are followed")
    try:
        mode = hook.lstat().st_mode
    except OSError:
        mode = 0
    # RULE: the phone hook installed is a plain file never a link
    if not stat.S_ISREG(mode):
        raise Refused(f"{hook} is not a plain file in the clone")
    return hook


def _git(folder: Path, *args: str) -> str | None:
    """What git printed in `folder`, or None when it failed."""
    try:
        done = safe_git.run(
            "-C", str(folder), *args, capture_output=True, text=True, encoding="utf-8", timeout=30, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def committed_on_main(folder: Path) -> None:
    """Refuse a clone whose HEAD is not main, or whose hook differs from what is committed."""
    branch = (_git(folder, "symbolic-ref", "--short", "HEAD") or "").strip()
    # RULE: the phone hook is installed only from a clone on main
    if branch != "main":
        raise Refused(f"{folder} is on {branch or 'no branch'}, not main; switch it to main first")
    # RULE: the phone hook is installed only as it is committed
    if not _same_as_committed(folder):
        raise Refused(f"{folder / HOOK} differs from what is committed; restore it first")


def _committed_bytes(folder: Path) -> bytes | None:
    """The hook as HEAD holds it, byte for byte, or None when HEAD holds no hook or git failed."""
    try:
        done = safe_git.run(
            "-C",
            str(folder),
            "show",
            "--no-textconv",
            f"HEAD:{HOOK.as_posix()}",
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _same_as_committed(folder: Path) -> bool:
    """Whether the hook's bytes are the committed bytes.

    A carriage return just before a line's end is not a change. A Windows clone checks text out
    with CRLF, and this check reads no system config to learn that. Any other change counts.
    A hook that is a link, that cannot be read, or that HEAD does not hold is never the same."""
    hook = folder / HOOK
    # RULE: a phone hook that is a link is refused before it is read
    if hook.is_symlink():
        return False
    committed = _committed_bytes(folder)
    # RULE: the phone hook installed has a committed copy to match
    if committed is None:
        return False
    try:
        written: bytes | None = hook.read_bytes()
    except OSError:
        # RULE: a phone hook that cannot be read is refused
        written = None
    if written is None:
        return False
    return written.replace(b"\r\n", b"\n") == committed.replace(b"\r\n", b"\n")


#: Why a settings file is refused: it is neither of the two the hook may go into.
NEITHER = "{given} is neither ~/.claude/settings.json nor <clone>/.claude/settings.local.json"


def _settings_path(given: str, home: Path) -> Path:
    return Path(os.path.normpath(os.path.abspath(_expand(given, home))))


def settings_file(given: str | None, folder: Path, home: Path) -> Path:
    """Where the hook goes: the owner's own settings, or the clone's local settings, and no other."""
    owners = home / ".claude" / "settings.json"
    if given is None:
        return owners
    path = _settings_path(given, home)
    # RULE: the phone hook goes only into the owner's settings or the clone's local settings
    if path not in (owners, folder / ".claude" / "settings.local.json"):
        raise Refused(NEITHER.format(given=given))
    return path


def _could_be_allowed(given: str | None, home: Path) -> bool:
    """Whether `given` has the shape of either allowed file, so it is worth reading the settings."""
    if given is None:
        return True
    path = _settings_path(given, home)
    local = (path.parent.name, path.name) == (".claude", "settings.local.json")
    return local or path == home / ".claude" / "settings.json"


def install(given: str | None, home: Path, python: str = "python3") -> Path:
    """Install the hook from the configured clone, once every check has passed; the settings file."""
    if not _could_be_allowed(given, home):
        raise Refused(NEITHER.format(given=given))  # before anything on this machine is read
    folder = configured_checkout(home)
    settings = settings_file(given, folder, home)
    # RULE: the phone hook is installed only from a main checkout
    if why := not_a_main_checkout(folder):
        raise Refused(why)
    hook = checked_hook(folder)
    committed_on_main(folder)
    phone_hook.install(settings, python, hook)
    return settings
