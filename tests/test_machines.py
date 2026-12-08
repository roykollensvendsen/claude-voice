"""The hub's side of another machine: pairing with its agent, and offering what the owner approved.

The other machine here is a real agent app, reached in memory; each side has its own
stand-in for what Tailscale says about the other.
"""

import asyncio
import subprocess
import time

import httpx
import pytest
from mcp.client import Client
from mcp.server import MCPServer
from test_agent import private

from claude_voice import agent, machines, tailnet
from claude_voice.config import ConfigError, MachineSpec, PluginSpec, load

HUB = "100.64.0.1"
LAPTOP = "100.64.0.2"
NODES = {HUB: ("nHUB", "hub-host"), LAPTOP: ("nLAPTOP", "laptop-host")}
SPEC = MachineSpec(name="laptop-a", address=LAPTOP)


class Laptop:
    """a second laptop: its agent, and what the hub's Tailscale says is at its address."""

    def __init__(self, tmp_path, specs=(), approvals=None, client=None, bridge=None):
        self.pairing = agent.Pairing(tmp_path / "agent")
        server = agent.build_agent(
            "laptop-host",
            self.pairing,
            specs=list(specs),
            plugin_approvals=approvals,
            plugin_client=client,
            address=LAPTOP,
            bridge=bridge,
        )
        self.app = agent.build_agent_app(server, self.pairing, whois=NODES.get, address=LAPTOP)
        self.seen_as = dict(NODES)

    def http(self, spec, headers):
        transport = httpx.ASGITransport(app=self.app, client=(HUB, 4321))
        return httpx.AsyncClient(transport=transport, base_url=machines.url(spec), headers=headers)

    def whois(self, address):
        return self.seen_as.get(address)

    async def __aenter__(self):
        self._running = self.app.server.session_manager.run()
        await self._running.__aenter__()
        return self

    async def __aexit__(self, *exc):
        return await self._running.__aexit__(*exc)


@pytest.fixture
def laptop(tmp_path):
    return Laptop(tmp_path)


def typed(*answers):
    """The owner at the keyboard: each prompt gets the next answer."""
    queue = list(answers)
    return lambda prompt: queue.pop(0)


async def approve(laptop, folder, name="laptop-a", code=None):
    lines = []
    out = await machines.pair(
        SPEC,
        ask=typed(code or laptop.pairing.start(), name),
        say=lines.append,
        http=laptop.http,
        whois=laptop.whois,
        folder=folder,
    )
    return out, "\n".join(lines)


def hub(laptop, folder):
    server = MCPServer("hub")
    started = machines.start_approved(server, [SPEC], folder, http=laptop.http, whois=laptop.whois)
    return server, started


async def call(server, tool, **args):
    async with Client(server) as c:
        return await c.call_tool(tool, args)


# -- pairing --------------------------------------------------------------------


async def test_a_machine_is_approved_by_typing_its_pairing_code_and_then_its_name(laptop, tmp_path):
    async with laptop:
        folder = tmp_path / "hub"
        key = folder / "machines" / "laptop-a" / "key"
        out, _ = await approve(laptop, folder, name="yes")
        assert not out["approved"] and not key.exists()
        out, shown = await approve(laptop, folder)
        assert out["approved"] and "laptop-host" in shown and "agent_info" in shown
        assert private(key)
        server, started = hub(laptop, folder)
        assert [m.offered for m in started] == [["laptop-a_agent_info", "laptop-a_permissions"]]
        res = await call(server, "laptop-a_agent_info")
        assert not res.is_error and res.structured_content["machine"] == "laptop-host"
        res = await call(server, "laptop-a_permissions")
        assert res.structured_content["say"] == "Everything laptop-a's plugins use is on."


async def test_typing_another_name_approves_nothing(laptop, tmp_path):
    async with laptop:
        folder = tmp_path / "hub"
        out, shown = await approve(laptop, folder, name="yes")
        assert not out["approved"] and "Not approved" in shown
        assert not (folder / "machines" / "laptop-a" / "key").exists()
        assert hub(laptop, folder)[1] == []


async def test_a_wrong_pairing_code_approves_nothing(laptop, tmp_path):
    async with laptop:
        laptop.pairing.start()
        out, shown = await approve(laptop, tmp_path / "hub", code="WRONGCOD")
        assert not out["approved"] and "agent pair" in shown


async def test_pairing_with_an_address_off_the_tailnet_is_refused(laptop, tmp_path):
    async with laptop:
        laptop.seen_as.pop(LAPTOP)
        out, shown = await approve(laptop, tmp_path / "hub")
        assert not out["approved"] and "tailnet" in shown


async def test_pairing_with_a_machine_that_does_not_answer_says_so(laptop, tmp_path):
    def unreachable(spec, headers):
        def refuse(request):
            raise httpx.ConnectError("All connection attempts failed")

        return httpx.AsyncClient(transport=httpx.MockTransport(refuse), base_url=machines.url(spec), headers=headers)

    lines = []
    out = await machines.pair(
        SPEC,
        ask=typed("ABCDEFGH", "laptop-a"),
        say=lines.append,
        http=unreachable,
        whois=laptop.whois,
        folder=tmp_path / "hub",
    )
    assert not out["approved"] and "Could not reach" in "\n".join(lines)


# -- calling --------------------------------------------------------------------


async def test_the_hub_talks_only_to_the_machine_tailscale_says_it_approved(laptop, tmp_path):
    async with laptop:
        folder = tmp_path / "hub"
        await approve(laptop, folder)
        server, _ = hub(laptop, folder)
        laptop.seen_as[LAPTOP] = ("nSTRANGER", "laptop-host")  # another node took the address
        res = await call(server, "laptop-a_agent_info")
        assert res.is_error and "not the machine" in res.content[0].text


async def test_a_machine_whose_tools_changed_is_not_called_until_approved_again(tmp_path):
    from test_agent import FakePlugin

    from claude_voice import plugins

    folder = tmp_path / "hub"
    async with Laptop(tmp_path / "before") as before:
        await approve(before, folder)
    door = PluginSpec(name="door", command="door-mcp", args=[], cwd=str(tmp_path), tools=["status"])
    own = tmp_path / "laptop-approved.json"
    plugins.approve(door, plugins.Plugin(door, FakePlugin).listing(), own)
    async with Laptop(tmp_path / "before", [door], own, FakePlugin) as after:  # same pairing, one tool more
        server, _ = hub(after, folder)
        res = await call(server, "laptop-a_agent_info")
    assert res.is_error and "machines approve laptop-a" in res.content[0].text


async def test_a_machine_that_does_not_answer_in_two_seconds_is_reported_not_waited_for(laptop, tmp_path):
    async with laptop:
        folder = tmp_path / "hub"
        await approve(laptop, folder)

        async def silent(request):
            await asyncio.sleep(30)

        def asleep(spec, headers):
            return httpx.AsyncClient(
                transport=httpx.MockTransport(silent), base_url=machines.url(spec), headers=headers
            )

        server = MCPServer("hub")
        machines.start_approved(server, [SPEC], folder, http=asleep, whois=laptop.whois, ping=lambda address: True)
        started = time.monotonic()
        res = await call(server, "laptop-a_agent_info")
        assert time.monotonic() - started < 4
        assert res.is_error and "laptop-a did not answer" in res.content[0].text  # any other failure: as before


def refusing(spec, headers):
    """The device is there, but nothing listens on the agent's port."""

    def refuse(request):
        raise httpx.ConnectError("[Errno 111] Connection refused") from ConnectionRefusedError(111, "refused")

    return httpx.AsyncClient(transport=httpx.MockTransport(refuse), base_url=machines.url(spec), headers=headers)


async def said_on_failure(laptop, folder, answers_ping):
    pinged = []

    def ping(address):
        pinged.append(address)
        return answers_ping

    server = MCPServer("hub")
    machines.start_approved(server, [SPEC], folder, http=refusing, whois=laptop.whois, ping=ping)
    res = await call(server, "laptop-a_agent_info")
    assert res.is_error and pinged == [LAPTOP]
    return res.content[0].text


async def test_a_device_whose_app_is_closed_is_told_apart_from_one_that_is_offline(laptop, tmp_path):
    async with laptop:
        folder = tmp_path / "hub"
        await approve(laptop, folder)
        closed = await said_on_failure(laptop, folder, answers_ping=True)
        offline = await said_on_failure(laptop, folder, answers_ping=False)
    assert "laptop-a is on the network, but the claude-voice app is not running" in closed
    assert "open the claude-voice app on laptop-a" in closed
    assert "laptop-a is offline" in offline and "app" not in offline


async def test_a_machine_that_turns_away_the_hub_s_key_is_said_to_need_pairing_again(tmp_path, capsys, monkeypatch):
    """A fresh install of the app has a new pairing, and answers the hub's old key with 401."""
    from claude_voice import invocation
    from claude_voice.cli import main

    monkeypatch.setattr(invocation, "command", lambda: "claude-voice")
    home = tmp_path / "home"
    folder = home / ".config/claude-voice"
    async with Laptop(tmp_path / "first") as first:
        await approve(first, folder)
    pinged = []
    async with Laptop(tmp_path / "reinstalled") as reinstalled:
        server = MCPServer("hub")
        machines.start_approved(
            server, [SPEC], folder, http=reinstalled.http, whois=reinstalled.whois, ping=pinged.append
        )
        res = await call(server, "laptop-a_agent_info")
    said = res.content[0].text
    assert res.is_error and "laptop-a refused this hub's key; it was probably reinstalled" in said
    assert "tap 'Show a pairing code', then run `claude-voice machines approve laptop-a`" in said
    assert "did not answer" not in said and pinged == []
    settings = home / "settings.toml"
    settings.write_text('[machines.laptop-a]\naddress = "100.64.0.2"\n', encoding="utf-8", newline="")
    env = {"HOME": str(home), "CLAUDE_VOICE_CONFIG": str(settings)}
    assert main(["machines"], env=env) == 0
    assert "laptop-a refused this hub's key" in capsys.readouterr().out


async def test_pairing_again_clears_the_turned_away_key(tmp_path):
    folder = tmp_path / "hub"
    async with Laptop(tmp_path / "first") as first:
        await approve(first, folder)
    async with Laptop(tmp_path / "reinstalled") as reinstalled:
        server = MCPServer("hub")
        machines.start_approved(server, [SPEC], folder, http=reinstalled.http, whois=reinstalled.whois)
        await call(server, "laptop-a_agent_info")
        assert "refused this hub's key" in machines.state(SPEC, folder)
        out, _ = await approve(reinstalled, folder)
    assert out["approved"] and machines.state(SPEC, folder).startswith("approved, as laptop-host")


def test_the_ping_of_a_device_has_a_short_time_limit(monkeypatch):
    seen = {}

    def run(command, **kw):
        seen.update(command=command, **kw)
        raise subprocess.TimeoutExpired(command, kw["timeout"])

    monkeypatch.setattr(tailnet.subprocess, "run", run)
    assert tailnet.ping("100.64.0.2") is False
    assert seen["timeout"] <= 5 and "--timeout" in seen["command"]
    assert tailnet.ping("192.168.1.2") is False  # off the tailnet: never asked


# -- settings -------------------------------------------------------------------


def test_a_machine_is_named_in_the_settings_with_its_tailnet_address(tmp_path):
    f = tmp_path / "settings.toml"
    f.write_text('[machines.laptop-a]\naddress = "100.64.0.2"\n', encoding="utf-8", newline="")
    assert load(f, env={"HOME": str(tmp_path)}).machines == [SPEC]


@pytest.mark.parametrize(
    "body", ['address = "192.168.10.198"', 'address = "laptop-host"', "", 'address = "100.64.0.2"\nport = "x"']
)
def test_a_machine_without_a_tailnet_address_is_refused(tmp_path, body):
    f = tmp_path / "settings.toml"
    f.write_text(f"[machines.laptop-a]\n{body}\n", encoding="utf-8", newline="")
    with pytest.raises(ConfigError, match="tailnet"):
        load(f, env={"HOME": str(tmp_path)})


async def test_the_bridge_offers_an_approved_machines_tools(laptop, tmp_path):
    from test_plugins import bridge_with

    async with laptop:
        folder = tmp_path / "hub"
        await approve(laptop, folder)
        server = bridge_with(tmp_path, machines=[SPEC], machine_folder=folder, http=laptop.http, whois=laptop.whois)
        res = await call(server, "laptop-a_agent_info")
    assert not res.is_error and res.structured_content["machine"] == "laptop-host"


async def test_machines_list_says_which_are_approved(laptop, tmp_path, capsys, monkeypatch):
    from claude_voice import invocation
    from claude_voice.cli import main

    # How the hint names the program depends on the shell's search path; fix it so the test reads the same everywhere.
    monkeypatch.setattr(invocation, "command", lambda: "claude-voice")

    home = tmp_path / "home"
    (home / ".config/claude-voice").mkdir(parents=True)
    settings = home / "settings.toml"
    settings.write_text('[machines.laptop-a]\naddress = "100.64.0.2"\n', encoding="utf-8", newline="")
    env = {"HOME": str(home), "CLAUDE_VOICE_CONFIG": str(settings)}
    assert main(["machines"], env=env) == 0
    assert "not approved; run: claude-voice machines approve laptop-a" in capsys.readouterr().out
    async with laptop:
        await approve(laptop, home / ".config/claude-voice")
    assert main(["machines"], env=env) == 0
    assert "approved, as laptop-host; tools laptop-a_agent_info" in capsys.readouterr().out
