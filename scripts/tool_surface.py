"""What the voice is offered by a bridge built from the code here, and a check that a move keeps it.

    python scripts/tool_surface.py dump               # the surface as JSON, then its sum
    python scripts/tool_surface.py check BASE HEAD    # each move commit's sum against its parent's

The surface is every tool, resource, prompt and web route of a bridge built in this process from
the made-up settings in tests/fixtures/tool_surface, and the name of each background step its
code runs. Its home and state folders are a fresh
temporary folder, it binds no port, and its one plugin is answered in memory, so no plugin
process starts. A dump goes to standard output only and is never written to a file.

`check` takes each commit between BASE and HEAD whose message holds the line MARK, and compares
the surface of its code with its parent's. CI runs it, so the sums a reviewer reads come from
the CI log and not from a session. Both sides are built with this script and the fixtures of
the checkout it runs from, so a commit that changes neither still compares like with like.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "tool_surface"
#: The line a commit message holds when the commit only moves code, so the surface must not change.
MARK = "Tool-surface: unchanged"
SUM = "tool surface sum: "
MADE_UP_SECRET = "made-up-only-for-the-tool-surface-bridge-0000"


# -- the surface -------------------------------------------------------------------------------


def guarded(plugin_commands: set[str]) -> None:
    """Make binding any socket, or starting a plugin's command, fail the dump at once."""

    def no_bind(self: socket.socket, address: Any) -> None:
        # RULE: the surface bridge binds no port
        raise RuntimeError(f"the surface bridge tried to bind {address!r}")

    real_popen = subprocess.Popen.__init__

    def no_plugin(self: Any, args: Any, *rest: Any, **kw: Any) -> None:
        program = Path(str(args[0] if isinstance(args, (list, tuple)) else args).split()[0]).name
        # RULE: the surface bridge starts no plugin process
        if program in plugin_commands:
            raise RuntimeError(f"the surface bridge tried to start the plugin {program}")
        real_popen(self, args, *rest, **kw)

    socket.socket.bind = no_bind  # type: ignore[method-assign,assignment]
    subprocess.Popen.__init__ = no_plugin  # type: ignore[method-assign]


def approve_all(repos: Any, home: Path, stand_ins: Any) -> tuple[Path, Path]:
    """Approve the fixture's plugin and machine as the owner would; the two approval places."""
    from claude_voice import plugins

    approvals = home / "plugins-approved.json"
    for spec in repos.plugins:
        plugins.approve(spec, plugins.Plugin(spec, stand_ins.plugin_client).listing(), approvals)
    folder = home / "machines-folder"
    approved = {}
    for spec in repos.machines:
        key = folder / "machines" / spec.name / "key"
        key.parent.mkdir(parents=True)
        key.write_text("made-up-key\n", encoding="utf-8", newline="")
        approved[spec.name] = {"address": spec.address, "listing": stand_ins.MACHINE_LISTING}
    (folder / "machines-approved.json").write_text(json.dumps(approved), encoding="utf-8", newline="")
    return approvals, folder


def bridge(fixtures: Path, home: Path) -> Any:
    """The bridge built from the fixture settings, with every place it keeps things under `home`."""
    sys.path.insert(0, str(fixtures))
    import stand_ins  # type: ignore[import-not-found]  # the fixture's own module

    from claude_voice import config
    from claude_voice.oauth import OAuthProvider
    from claude_voice.server import build_server
    from claude_voice.sessions import SessionManager
    from claude_voice.store import Store

    repos = config.load(fixtures / "settings.toml", env={"HOME": str(home)})
    guarded({spec.command for spec in repos.plugins})
    approvals, folder = approve_all(repos, home, stand_ins)

    def unreached(*_: Any) -> Any:
        raise RuntimeError("the surface bridge never reaches a machine")

    store = Store(home / "bridge.db")
    # A provider is what makes the bridge add its consent page and the page API's routes.
    # Its secret and token are made up for this bridge, which no one can reach.
    oauth = OAuthProvider(store, MADE_UP_SECRET, "http://127.0.0.1:8811", static_token=MADE_UP_SECRET)
    return build_server(
        SessionManager(store, project_root=home),
        oauth=oauth,
        conversations=lambda **_: [],
        live_dir=home / "live",
        repo_config=repos,
        plugin_approvals=approvals,
        plugin_client=stand_ins.plugin_client,
        listing_copy_file=home / "listing-copy.json",
        machine_folder=folder,
        machine_http=unreached,
        machine_whois=lambda _address: None,
        projects_dir=home / "projects",
        roles_file=None,
        org_folders=[],
    )


def _plain(items: list[Any]) -> list[dict[str, Any]]:
    return sorted((i.model_dump(mode="json", by_alias=True, exclude_none=True) for i in items), key=json.dumps)


async def listed(server: Any) -> dict[str, Any]:
    """What a client of the bridge is offered, in an order that never depends on the run."""
    from mcp.client import Client

    async with Client(server) as c:
        offered = {
            "tools": _plain((await c.list_tools()).tools),
            "resources": _plain((await c.list_resources()).resources),
            "resource_templates": _plain((await c.list_resource_templates()).resource_templates),
            "prompts": _plain((await c.list_prompts()).prompts),
        }
    import claude_voice

    steps = background_steps(Path(claude_voice.__file__).parent)
    return {"instructions": server.instructions, "routes": web_routes(server), "background_steps": steps, **offered}


#: The helpers each background step is named through, by the text it passes first.
STEP_NAMERS = ("background_step", "log_failure")


def _namer(call: ast.Call) -> str | None:
    func = call.func
    name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
    return name if name in STEP_NAMERS else None


def background_steps(package: Path) -> list[str]:
    """Each background step the bridge's code names, read from its source and never run.

    Running the start-up step would start the bridge's real work, so the names are read from
    every call to a helper in STEP_NAMERS. Each file in the package is read, so a step keeps its
    place in the surface wherever a later move puts it. Two steps of one name are both kept, so
    losing one of them still changes the surface.
    """
    found = []
    for path in sorted(package.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            if not isinstance(node, ast.Call) or not (namer := _namer(node)):
                continue
            first = node.args[0] if node.args else None
            # RULE: a background step named by anything but plain text is refused
            if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                raise RuntimeError(f"{path.name}:{node.lineno} names a background step by other than plain text")
            found.append(f"{namer}: {first.value}")
    return sorted(found)


def web_routes(server: Any) -> list[list[Any]]:
    """Each web route of the app the bridge serves, as build_app makes it: path, methods, kind."""
    from claude_voice.server import build_app

    app: Any = build_app(server)
    while not hasattr(app, "routes") and hasattr(app, "app"):  # the app inside each wrapper
        app = app.app
    found = [[r.path, sorted(getattr(r, "methods", None) or []), type(r).__name__] for r in app.routes]
    return sorted(found)


def surface(fixtures: Path = FIXTURES) -> str:
    """The surface as JSON text, from a bridge whose home is a fresh temporary folder."""
    with tempfile.TemporaryDirectory(prefix="tool-surface-") as tmp:
        home = Path(tmp)
        for name in ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME"):
            os.environ[name] = str(home if name == "HOME" else home / name.lower())
        os.environ.pop("CLAUDE_VOICE_CONFIG", None)
        shown = asyncio.run(listed(bridge(fixtures, home)))
        text = json.dumps(shown, indent=1, sort_keys=True, ensure_ascii=False)
        # The temporary folder differs each run, so a surface that named it could never match.
        # RULE: a surface that names its own home folder is refused
        if tmp in text:
            raise RuntimeError("the surface names the bridge's home folder")
    return text


def total(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


# -- the check ---------------------------------------------------------------------------------


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def marked(message: str) -> bool:
    # RULE: only a commit whose message holds the move line on a line of its own is checked
    return any(line.strip() == MARK for line in message.splitlines())


def moves(base: str, head: str) -> list[str]:
    """The move commits from `base` to `head`, oldest first."""
    shas = git("rev-list", "--reverse", f"{base}..{head}").split()
    return [sha for sha in shas if marked(git("log", "-1", "--format=%B", sha))]


def sum_at(sha: str) -> str:
    """The surface sum of the code at `sha`, built by this script with this checkout's fixtures."""
    with tempfile.TemporaryDirectory(prefix="tool-surface-src-") as tmp:
        archive = subprocess.run(["git", "archive", sha, "src"], cwd=ROOT, check=True, capture_output=True).stdout
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:  # no encoding: a tar archive, read as bytes
            tar.extractall(tmp, filter="data")
        out = subprocess.run(
            [sys.executable, __file__, "dump", "--fixtures", str(FIXTURES), "--src", str(Path(tmp) / "src")],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    return out.rsplit(SUM, 1)[1].strip()


def check(base: str, head: str, sum_of: Any = sum_at, say: Any = print) -> int:
    """0 when every move commit has its parent's surface; each sum is printed for the reviewer."""
    found = moves(base, head)
    if not found:
        say(f"no commit from {base} to {head} holds the line {MARK!r}; nothing to compare")
        return 0
    failed = 0
    for sha in found:
        before, after = sum_of(f"{sha}^"), sum_of(sha)
        say(f"{sha[:12]}: parent {before}, commit {after}")
        # RULE: a move commit whose surface differs from its parents fails the check
        if before != after:
            say(f"{sha[:12]} is marked as a move but changes what the voice is offered")
            failed += 1
    return 1 if failed else 0


def from_source(src: Path) -> None:
    """Import the bridge from `src`, or fail: an installed copy found first would give its own sum."""
    sys.path.insert(0, str(src))
    import claude_voice

    # RULE: a sum is taken only from the code it names
    if not Path(claude_voice.__file__).resolve().is_relative_to(src.resolve()):
        raise RuntimeError(f"claude_voice came from {claude_voice.__file__}, not from {src}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    dump = commands.add_parser("dump", help="print the surface and its sum")
    dump.add_argument("--fixtures", type=Path, default=FIXTURES)
    dump.add_argument("--src", type=Path, help="the folder to import claude_voice from")
    compare = commands.add_parser("check", help="compare each move commit with its parent")
    compare.add_argument("base")
    compare.add_argument("head")
    args = parser.parse_args(argv)
    if args.command == "dump":
        if args.src:
            from_source(args.src)
        text = surface(args.fixtures)
        print(text)
        print(f"{SUM}{total(text)}")
        return 0
    return check(args.base, args.head)


if __name__ == "__main__":
    sys.exit(main())
