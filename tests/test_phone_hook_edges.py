"""The phone hook's smaller doors, each on its own: the bridge's prompt calls when it refuses or
has nothing yet, the token's two sources, a settings file that is not JSON, the hook's start,
and a grant that comes too late. Every test runs with stand-ins and folders of its own, so
nothing reaches the owner's bridge, settings or state."""

from __future__ import annotations

import io
import json
import socket
import sys
import threading
import time

import pytest

from claude_voice import phone_hook


def _bridge(answers):
    """An HttpBridge whose requests are answered from a list, in order, and recorded."""
    bridge = phone_hook.HttpBridge("http://127.0.0.1:1", "t")
    asked = []

    def call(method, path, body, timeout):
        asked.append((method, path))
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    bridge._call = call
    return bridge, asked


@pytest.mark.parametrize("answer", [(500, None), (200, None), (200, ["not", "a", "dict"])])
def test_a_prompt_the_bridge_does_not_open_is_an_error(answer):
    bridge, _ = _bridge([answer])
    with pytest.raises(OSError, match="refused the prompt"):
        bridge.open({"kind": "question"})  # no encoding: opens a prompt on the bridge, not a file


def test_a_wait_with_no_answer_yet_asks_again_until_the_time_is_up():
    bridge, asked = _bridge([(204, None), (200, None)])
    assert bridge.wait_for("p1", 100) is None
    assert [path for _, path in asked] == ["/api/v1/prompts/p1/wait?seconds=50"] * 2


def test_a_wait_returns_the_answer_as_soon_as_it_comes():
    bridge, asked = _bridge([(204, None), (200, {"decision": "allow"})])
    assert bridge.wait_for("p1", 500) == {"decision": "allow"}
    assert len(asked) == 2


def test_closing_a_prompt_on_a_bridge_that_is_gone_is_no_error():
    bridge, asked = _bridge([OSError("connection refused")])
    bridge.close("p1", "screen")
    assert asked == [("POST", "/api/v1/prompts/p1/close")]


def test_the_hook_takes_the_bridge_s_token_from_its_file_first(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_VOICE_TOKEN", "from-env")
    env_file = tmp_path / "env"
    env_file.write_text('CLAUDE_VOICE_TOKEN=old\n CLAUDE_VOICE_TOKEN="from-file"\n', encoding="utf-8", newline="")
    monkeypatch.setattr(phone_hook, "ENV_FILE", env_file)
    assert phone_hook._token() == "from-file"
    env_file.write_bytes(b"\xff\xfe")
    assert phone_hook._token() == "from-env"
    env_file.unlink()
    assert phone_hook._token() == "from-env"


def test_without_one_in_the_environment_the_token_comes_from_the_env_file(monkeypatch, tmp_path):
    monkeypatch.delenv("CLAUDE_VOICE_TOKEN", raising=False)
    env_file = tmp_path / "env"
    env_file.write_text("OTHER=1\nCLAUDE_VOICE_TOKEN= from-file \n", encoding="utf-8", newline="")
    monkeypatch.setattr(phone_hook, "ENV_FILE", env_file)
    assert phone_hook._token() == "from-file"


def test_an_env_file_without_the_token_gives_none(monkeypatch, tmp_path):
    monkeypatch.delenv("CLAUDE_VOICE_TOKEN", raising=False)
    env_file = tmp_path / "env"
    env_file.write_text("OTHER=1\n", encoding="utf-8", newline="")
    monkeypatch.setattr(phone_hook, "ENV_FILE", env_file)
    assert phone_hook._token() == ""


def test_installing_into_settings_that_are_not_json_stops_and_changes_nothing(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text("{not json", encoding="utf-8", newline="")
    with pytest.raises(SystemExit, match="is not valid JSON; fix it first"):
        phone_hook.install(settings, "python3")
    assert settings.read_text(encoding="utf-8") == "{not json"
    assert not (tmp_path / "settings.json.bak").exists()


def test_a_process_that_is_gone_has_no_start_time():
    assert phone_hook._process(2**31 - 1) is None


def test_without_unix_sockets_there_is_no_runtime_folder_and_no_grant(monkeypatch):
    monkeypatch.setattr(phone_hook.sys, "platform", "win32")
    assert phone_hook.runtime_dir() is None
    assert phone_hook._exchange({"session_id": "s", "tool": "Bash"}, phone_hook.Path("/nowhere"), 0.0) is False


def _start(monkeypatch, tmp_path, stdin):
    monkeypatch.setattr(sys, "argv", ["phone_hook"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))


def test_a_hook_input_that_is_not_json_is_left_to_claude_code(monkeypatch, tmp_path, capsys):
    _start(monkeypatch, tmp_path, "{not json")
    assert phone_hook.main() == 0
    assert capsys.readouterr().out == ""


def test_the_hook_asks_the_bridge_on_its_port_and_prints_the_answer(monkeypatch, tmp_path, capsys):
    _start(monkeypatch, tmp_path, json.dumps({"hook_event_name": "PermissionRequest", "tool_name": "Bash"}))
    monkeypatch.setenv("CLAUDE_VOICE_TOKEN", "t")
    monkeypatch.setenv("CLAUDE_VOICE_PORT", "9911")
    seen = {}

    def handle(hook_input, bridge, spoken_to, missed):
        seen["base"] = bridge.base
        return {"hookSpecificOutput": {"hookEventName": "PermissionRequest"}}

    monkeypatch.setattr(phone_hook, "handle", handle)
    assert phone_hook.main() == 0
    assert seen["base"] == "http://127.0.0.1:9911"
    assert json.loads(capsys.readouterr().out) == {"hookSpecificOutput": {"hookEventName": "PermissionRequest"}}


def test_a_hook_with_nothing_to_say_prints_nothing(monkeypatch, tmp_path, capsys):
    _start(monkeypatch, tmp_path, json.dumps({"hook_event_name": "PermissionRequest", "tool_name": "Bash"}))
    monkeypatch.setenv("CLAUDE_VOICE_TOKEN", "t")
    monkeypatch.setattr(phone_hook, "handle", lambda *args, **kwargs: None)
    assert phone_hook.main() == 0
    assert capsys.readouterr().out == ""


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="needs Unix socket peer credentials")
def test_a_grant_that_arrives_after_the_deadline_is_never_taken(monkeypatch, tmp_path):
    path = tmp_path / "r.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(1)
    heard = []

    def serve():
        conn, _ = server.accept()
        with conn:
            conn.settimeout(5)
            heard.append(conn.recv(4096))
            conn.sendall(b"grant\n")
            heard.append(conn.recv(16))

    thread = threading.Thread(target=serve)
    thread.start()
    monkeypatch.setattr(phone_hook, "from_bridge", lambda pid, deadline: True)
    try:
        record = {"session_id": "s", "tool": "Bash"}
        assert phone_hook._exchange(record, path, time.monotonic() - 1) is False
    finally:
        thread.join(5)
        server.close()
    assert json.loads(heard[0]) == {"session_id": "s", "tool": "Bash"}
    assert heard[1] == b""  # the line closed with no "take"
