"""An update reads a real clone of the bridge as clean when it was checked out with CRLF endings.

Git for Windows turns CRLF checkout on in its system settings. The update's own git leaves
system settings out, so it compares what is on disk with the committed files as they are. The
repository's own line-ending rules must make both the same, whatever the checkout setting was.
"""

import json
import os
import subprocess
import time
from pathlib import Path

from claude_voice import updater

ROOT = Path(__file__).resolve().parents[1]


def git(*args: str) -> str:
    """Run git with no system or global settings, as the update does, and give back what it printed."""
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    done = subprocess.run(["git", *args], capture_output=True, text=True, check=True, env=env)
    return done.stdout.strip()


def test_an_update_reads_a_clone_checked_out_with_crlf_endings_as_clean(tmp_path, monkeypatch):
    """The repository's own tree, checked out with CRLF for that one checkout, then touched so git
    must read every file again rather than trust what it saw at checkout.

    Some paths in the tree, under a test's deep temporary folder, pass Windows' old limit of 260
    characters. Git there reads them only with core.longpaths, given here in the environment so
    the update's git sees it too. Elsewhere the setting changes nothing."""
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.longpaths")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "true")
    head = git("-C", str(ROOT), "rev-parse", "HEAD")
    clone = tmp_path / "clone"
    git("clone", "--quiet", "--no-checkout", str(ROOT), str(clone))
    # The setting is given for the checkout alone, as a system setting would be; the clone's own
    # settings never hold it, so the update's git does not see it either.
    git("-c", "core.autocrlf=true", "-C", str(clone), "checkout", "--quiet", "--detach", head)
    later = time.time() + 60
    for path in clone.rglob("*"):
        if ".git" not in path.relative_to(clone).parts and path.is_file() and not path.is_symlink():
            os.utime(path, (later, later))
    log = tmp_path / "update.json"
    updater.run(
        clone,
        log,
        install=lambda folder: (True, "installed"),
        tests=lambda folder: (True, "1 passed"),
        restart=lambda: None,
        healthy=lambda: True,
    )
    first = json.loads(log.read_text(encoding="utf-8"))["steps"][0]
    assert (first["step"], first["ok"]) == ("check", True), first["detail"]
