"""The Bridge record build_server makes (ADR-CV-026, step 0): it holds the server's own shared
parts, the very objects the server uses, and the keyword arguments as they were passed."""

import dataclasses

import pytest

from claude_voice import config
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store


def _empty():
    """Settings with nothing in them, so no test bridge reads the machine's own."""
    return config.Config(config.Repos(), config.Paths(None, None, None, None), None)


def _server(tmp_path):
    store = Store(tmp_path / "bridge.db")
    manager = SessionManager(store, project_root=tmp_path)
    server = build_server(
        manager,
        conversations=lambda **_: [],
        live_dir=tmp_path / "live",
        repo_config=_empty(),
        machine_folder=tmp_path / "machines",
        machine_whois=lambda _address: None,
        projects_dir=tmp_path / "projects",
        roles_file=None,
        org_folders=[],
        proof=True,
    )
    return server, manager


def test_the_bridge_record_holds_the_servers_own_shared_parts(tmp_path):
    server, manager = _server(tmp_path)
    shared = server.bridge
    assert shared.manager is manager
    # the same set the server's deliveries are counted in, not a copy
    assert shared.in_flight is server.deliveries_in_flight
    assert shared.claude.rows() == []  # no session runs under this test's live folder
    assert not shared.repos.plugins  # a proof bridge's settings start no plugin


def test_the_bridge_record_keeps_the_arguments_as_they_were_passed(tmp_path):
    server, _ = _server(tmp_path)
    arguments = server.bridge.arguments
    assert arguments["live_dir"] == tmp_path / "live"
    assert arguments["roles_file"] is None
    assert arguments["proof"] is True
    # a default build_server fills in later is kept as it was passed
    assert arguments["read_transcript"] is None
    with pytest.raises(TypeError):
        arguments["proof"] = False  # type: ignore[index]


def test_the_bridge_record_cannot_be_changed_once_built(tmp_path):
    server, _ = _server(tmp_path)
    with pytest.raises(dataclasses.FrozenInstanceError):
        server.bridge.manager = None
