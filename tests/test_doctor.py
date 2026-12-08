"""The doctor: which dependencies are missing for full use of the bridge, and how to fix each."""

import json
import os
import shlex
import sys
from pathlib import Path

import pytest
from homes import point_home

from claude_voice import doctor, permissions


class Host:
    """A computer with exactly the tools and answers a test gives it."""

    def __init__(self, tools=("git", "gh", "uv", "tailscale", "python3"), answers=None, trusted=(), signed_in=True):
        self.tools = set(tools)
        self.answers = answers or {}
        self.trusted_folders = set(trusted)
        self.signed_in = signed_in

    def which(self, name):
        if name == "python3" and name in self.tools:
            return sys.executable  # the session hook is really run, with this Python
        return f"/usr/bin/{name}" if name in self.tools else None

    def run(self, *command):
        return self.answers.get(command[:3], (0, ""))

    def login(self):
        return (True, "Claude Code is signed in") if self.signed_in else (False, "Claude Code is not signed in")

    def trusted(self, folder):
        return str(folder) in self.trusted_folders


SERVE = json.dumps(
    {
        "Web": {
            "box.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8811"}}},
            "box.ts.net:8814": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8811"}}},
        },
        "AllowFunnel": {"box.ts.net:443": True},
    }
)


def healthy(tmp_path):
    clone = Path(os.path.realpath(tmp_path)) / "claude-voice"  # a real folder, wherever tmp lies
    (clone / ".git").mkdir(parents=True)
    # the clone's session hook starts the bridge's own start file, here in a plain checkout
    start = shlex.quote(str(clone / "src" / "claude_voice" / "hook_entry.py"))
    hook = {"type": "command", "command": f"python3 -I {start} session --repos o/r"}
    (clone / ".claude").mkdir()
    (clone / permissions.SETTINGS).write_text(
        json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [hook]}]}}), encoding="utf-8", newline=""
    )
    state = tmp_path / "state"
    state.mkdir()
    (state / "statusline").mkdir()
    (state / "statusline" / "s1.json").write_text("{}", encoding="utf-8", newline="")
    host = Host(
        answers={
            ("gh", "auth", "status"): (0, ""),
            ("tailscale", "status", "--json"): (0, json.dumps({"BackendState": "Running"})),
            ("tailscale", "serve", "status"): (0, SERVE),
        },
        trusted={str(clone)},
    )
    return host, clone, state


def by_id(report):
    return {c["id"]: c for c in report["checks"]}


def test_a_complete_computer_passes_every_check(tmp_path):
    host, clone, state = healthy(tmp_path)
    report = doctor.examine(host, {"folder": str(clone)}, state_dir=state, port=8811)
    assert report["ready"] is True
    assert [c["id"] for c in report["checks"] if not c["ok"]] == []
    for c in report["checks"]:
        assert set(c) >= {"id", "title", "ok", "required", "affects", "detail", "fix", "fix_url"}


@pytest.mark.skipif(sys.platform == "win32", reason="a folder link needs extra rights on Windows")
def test_a_start_file_the_settings_name_under_a_link_fails_its_check(tmp_path):
    host, clone, state = healthy(tmp_path)
    (clone.parent / "link").symlink_to(clone, target_is_directory=True)
    settings = clone / permissions.SETTINGS
    real = str(clone / "src")
    linked = settings.read_text(encoding="utf-8").replace(real, str(clone.parent / "link" / "src"))
    settings.write_text(linked, encoding="utf-8", newline="")
    found = by_id(doctor.examine(host, {"folder": str(clone)}, state_dir=state, port=8811))["start_file_place"]
    assert found["ok"] is False and f"symlink at {clone.parent / 'link'}" in found["detail"]


def test_what_is_left_of_the_retired_approver_is_named_for_the_owner(tmp_path):
    host, clone, state = healthy(tmp_path)
    (state / "approver").mkdir()
    left = by_id(doctor.examine(host, {"folder": str(clone)}, state_dir=state, roles=["approver", "builder"]))
    found = left["approver_left"]
    assert not found["ok"] and not found["required"]
    assert str(state / "approver") in found["detail"] and "[roles.approver]" in found["detail"]
    assert "role:approver" in found["fix"]


def test_a_running_builder_the_bridge_did_not_start_as_its_role_is_named_for_the_owner():
    running = [("s5", "Builder B5"), ("s6", "Builder B6"), ("s6b", "Builder B6")]
    found = doctor.unrecorded_builders(running, launched={"s5"})
    assert not found["ok"] and not found["required"]
    assert found["detail"] == "builder role Builder B6 runs with no role record"
    assert "start_role" in found["fix"]
    assert doctor.unrecorded_builders(running[:1], launched={"s5"})["ok"]


def test_every_missing_piece_says_what_is_lost_and_how_to_fix_it(tmp_path):
    host = Host(tools=(), signed_in=False)
    report = doctor.examine(host, {"folder": str(tmp_path / "nowhere")}, state_dir=tmp_path, port=8811)
    checks = by_id(report)
    assert report["ready"] is False  # Claude Code not signed in is required
    assert checks["claude_signed_in"]["required"] and "/login" in checks["claude_signed_in"]["fix"]
    assert "gh auth login" in checks["gh"]["fix"] and not checks["gh"]["required"]
    for c in report["checks"]:
        if not c["ok"]:
            assert c["fix"].strip() and c["affects"].strip(), c["id"]


def test_a_signed_out_github_cli_is_named_with_the_command_that_signs_in(tmp_path):
    host, clone, state = healthy(tmp_path)
    host.answers[("gh", "auth", "status")] = (1, "You are not logged into any GitHub hosts.")
    gh = by_id(doctor.examine(host, {"folder": str(clone)}, state_dir=state, port=8811))["gh"]
    assert gh["ok"] is False and gh["fix"] == "gh auth login"


def test_the_tailnet_port_must_be_one_funnel_does_not_serve(tmp_path):
    host, clone, state = healthy(tmp_path)
    only_funnel = json.dumps(
        {
            "Web": {"box.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8811"}}}},
            "AllowFunnel": {"box.ts.net:443": True},
        }
    )
    host.answers[("tailscale", "serve", "status")] = (0, only_funnel)
    serve = by_id(doctor.examine(host, {"folder": str(clone)}, state_dir=state, port=8811))["tailnet_port"]
    assert serve["ok"] is False and "tailscale serve --bg" in serve["fix"]


@pytest.mark.parametrize("missing", ["git", "gh", "uv"])
def test_a_contribute_session_does_not_start_while_a_tool_it_needs_is_missing(tmp_path, missing):
    host, clone, state = healthy(tmp_path)
    host.tools.discard(missing)
    blockers = doctor.before_role(host, {"folder": str(clone), "upstream": "o/r"})
    assert [b["id"] for b in blockers] == [missing]


def test_a_contribute_session_needs_a_clone_claude_code_trusts(tmp_path):
    host, clone, state = healthy(tmp_path)
    host.trusted_folders.clear()
    blockers = doctor.before_role(host, {"folder": str(clone), "upstream": "o/r"})
    assert [b["id"] for b in blockers] == ["role_trust"] and str(clone) in blockers[0]["fix"]
    assert doctor.before_role(host, {"folder": str(tmp_path / "gone"), "upstream": "o/r"})[0]["id"] == "role_clone"


def test_tools_in_the_users_own_folders_are_found_when_the_service_path_leaves_them_out(tmp_path, monkeypatch):
    import os

    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    tool = home / ".local" / "bin" / "uv"
    tool.write_text("#!/bin/sh\necho uv 1.0\n", encoding="utf-8", newline="")
    tool.chmod(0o755)
    point_home(monkeypatch, home)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")  # as a systemd user service gets it
    if os.name == "nt":
        pytest.skip("Windows finds tools by extension; the user folders are a Unix habit")
    host = doctor.RealHost()
    assert host.which("uv") == str(tool)
    assert host.run("uv")[0] == 0


def test_a_tcp_forward_on_the_tailnet_counts_as_the_tailnet_port(tmp_path):
    host, clone, state = healthy(tmp_path)
    tcp_only = json.dumps(
        {
            "TCP": {"8813": {"TCPForward": "127.0.0.1:8811"}},
            "Web": {"box.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8811"}}}},
            "AllowFunnel": {"box.ts.net:443": True},
        }
    )
    host.answers[("tailscale", "serve", "status")] = (0, tcp_only)
    serve = by_id(doctor.examine(host, {"folder": str(clone)}, state_dir=state, port=8811))["tailnet_port"]
    assert serve["ok"] is True and "8813" in serve["detail"]


def test_the_fix_for_a_missing_tailnet_port_offers_both_the_name_and_the_address(tmp_path):
    host, clone, state = healthy(tmp_path)
    host.answers[("tailscale", "serve", "status")] = (0, "{}")
    serve = by_id(doctor.examine(host, {"folder": str(clone)}, state_dir=state, port=8811))["tailnet_port"]
    assert "--https=8814" in serve["fix"] and "--tcp=8813" in serve["fix"]


@pytest.mark.parametrize("answer", [(1, SERVE), (0, "not json"), (0, "  ")])
def test_a_serve_status_that_cannot_be_read_counts_as_no_tailnet_port(tmp_path, answer):
    host, clone, state = healthy(tmp_path)
    host.answers[("tailscale", "serve", "status")] = answer
    serve = by_id(doctor.examine(host, {"folder": str(clone)}, state_dir=state, port=8811))["tailnet_port"]
    assert serve["ok"] is False and "no tailnet-only" in serve["detail"]


def test_a_tailnet_port_that_leads_somewhere_else_does_not_count(tmp_path):
    host, clone, state = healthy(tmp_path)
    elsewhere = json.dumps(
        {
            "TCP": {"8813": {"TCPForward": "127.0.0.1:9999"}},
            "Web": {"box.ts.net:8814": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:9999"}}}},
        }
    )
    host.answers[("tailscale", "serve", "status")] = (0, elsewhere)
    serve = by_id(doctor.examine(host, {"folder": str(clone)}, state_dir=state, port=8811))["tailnet_port"]
    assert serve["ok"] is False


def test_a_tcp_forward_on_a_port_funnel_opens_does_not_count(tmp_path):
    host, clone, state = healthy(tmp_path)
    funnel_tcp = json.dumps(
        {
            "TCP": {"443": {"TCPForward": "127.0.0.1:8811"}},
            "AllowFunnel": {"box.ts.net:443": True},
        }
    )
    host.answers[("tailscale", "serve", "status")] = (0, funnel_tcp)
    serve = by_id(doctor.examine(host, {"folder": str(clone)}, state_dir=state, port=8811))["tailnet_port"]
    assert serve["ok"] is False
