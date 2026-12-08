"""The edges of the agent: its own address, a pairing body that is not JSON, and how it starts."""

import subprocess
import types

import pytest
from test_agent import app, clock, http, pairing  # noqa: F401  (fixtures)

from claude_voice import agent


def test_the_tailnet_address_is_asked_of_tailscale(monkeypatch):
    asked = []

    def run(argv, **how):
        asked.append(argv)
        return types.SimpleNamespace(stdout="100.64.0.2\n")

    monkeypatch.setattr(agent.subprocess, "run", run)
    assert agent._tailscale_ip() == "100.64.0.2\n"
    assert asked == [["tailscale", "ip", "-4"]]


async def test_a_pairing_body_that_is_not_json_is_a_wrong_code(pairing):  # noqa: F811
    application = app(pairing)
    pairing.start()
    async with http(application) as h:
        r = await h.post("/pair", content=b"not json", headers={"content-type": "application/json"})
    assert r.status_code == 403 and "agent pair" in r.json()["error"]


async def test_what_is_not_a_web_request_goes_straight_to_the_app(pairing):  # noqa: F811
    seen = []

    async def inner(scope, receive, send):
        seen.append(scope["type"])

    gate = agent.Gate(inner, pairing, whois=lambda address: None)
    await gate({"type": "lifespan"}, None, None)
    assert seen == ["lifespan"]


def test_the_agent_s_own_bridge_keeps_its_store_beside_the_agent(monkeypatch, tmp_path):
    from claude_voice import server

    built = {}

    def build_server(manager, **how):
        built.update(manager=manager, **how)
        return "the bridge"

    monkeypatch.setattr(agent, "DB", str(tmp_path / "agent.db"))
    monkeypatch.setattr(server, "build_server", build_server)
    settings = types.SimpleNamespace(agent_root=tmp_path / "work")
    assert agent.own_bridge(settings) == "the bridge"
    assert built["repo_config"] is settings and built["watch_interval"] == 5.0
    assert (tmp_path / "agent.db").exists()


@pytest.mark.parametrize("sessions", [True, False])
def test_the_agent_serves_on_its_tailnet_address_with_its_own_bridge_only_when_asked(monkeypatch, sessions):
    import uvicorn

    seen = types.SimpleNamespace(bridge=None, app=None, config=None)

    def build_agent(machine, gate, specs, address, bridge):
        seen.bridge = bridge
        return "the agent"

    def build_agent_app(server, gate, address):
        seen.app = (server, address)
        return "the app"

    class Server:
        def __init__(self, config):
            seen.config = config

        def run(self):
            seen.ran = True

    monkeypatch.setattr(agent, "listen_address", lambda: "100.64.0.2")
    monkeypatch.setattr(agent, "own_bridge", lambda settings: "its bridge")
    monkeypatch.setattr(agent, "build_agent", build_agent)
    monkeypatch.setattr(agent, "build_agent_app", build_agent_app)
    monkeypatch.setattr(uvicorn, "Server", Server)
    settings = types.SimpleNamespace(agent_sessions=sessions, plugins=[])
    agent.serve("laptop-host", settings, pairing=object())
    assert seen.bridge == ("its bridge" if sessions else None)
    assert seen.app == ("the agent", "100.64.0.2")
    assert (seen.config.host, seen.config.port) == ("100.64.0.2", agent.PORT) and seen.ran


def test_sessions_already_set_otherwise_are_left_for_the_owner(tmp_path):
    settings = tmp_path / "config.toml"
    settings.write_text("[agent]\nsessions = false\n", encoding="utf-8", newline="")
    said = []
    agent._turn_sessions_on(settings, said.append)
    assert settings.read_text(encoding="utf-8") == "[agent]\nsessions = false\n"
    assert said and "set sessions = true under [agent] yourself" in said[0]
    settings.write_text("[agent]\nsessions = true\n", encoding="utf-8", newline="")
    agent._turn_sessions_on(settings, said.append)
    assert len(said) == 1


def test_tailscale_that_cannot_answer_stops_the_agent(monkeypatch):
    def fails():
        raise subprocess.TimeoutExpired("tailscale", 5)

    with pytest.raises(agent.AgentError, match="Tailscale is not running here"):
        agent.listen_address(fails)
