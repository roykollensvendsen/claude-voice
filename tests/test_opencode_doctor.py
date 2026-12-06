"""The doctor's checks on OpenCode: its server refuses a call without the password, and no
machine of OpenCode's own reaches the owner's sessions (harness layer v1.2, k2 and f3)."""

import pytest

from claude_voice import opencode_doctor

URL = "http://127.0.0.1:49374"


class Host:
    def __init__(self, installed=True, answers=None):
        self.installed = installed
        self.answers = answers or {}
        self.ran = []

    def which(self, name):
        return f"/usr/bin/{name}" if self.installed and name == "opencode" else None

    def run(self, *command):
        self.ran.append(command)
        return self.answers.get(command, (1, ""))


def running(machines=(1, "Machines are experimental and disabled on this server.")):
    return Host(answers={("opencode", "service", "status"): (0, URL + "\n"), ("opencode", "machine", "list"): machines})


def asked_for(seen):
    def status(url):
        seen.append(url)
        return 401

    return status


def test_a_server_that_answers_a_call_without_the_password_with_401_passes():
    seen = []
    found = opencode_doctor.login(running(), asked_for(seen))
    assert found["ok"] and found["id"] == "opencode_login"
    assert seen == [URL + "/api/session"]


@pytest.mark.parametrize("code", [200, 204, 302, 403, 500])
def test_a_server_that_lets_a_call_without_the_password_through_is_named_with_the_fix(code):
    found = opencode_doctor.login(running(), lambda url: code)
    assert not found["ok"]
    assert "OPENCODE_PASSWORD" in found["fix"] and "secret-box" in found["fix"]
    assert "opencode service restart" in found["fix"]
    assert str(code) in found["detail"]


def test_with_no_server_up_it_says_not_running():
    host = Host(answers={("opencode", "service", "status"): (1, "")})
    found = opencode_doctor.login(host, lambda url: pytest.fail("nothing to call"))
    assert found["ok"] and "not running" in found["detail"]


def test_a_server_that_does_not_answer_is_not_running():
    found = opencode_doctor.login(running(), lambda url: None)
    assert found["ok"] and "not running" in found["detail"]


def test_without_opencode_installed_there_is_nothing_to_check():
    host = Host(installed=False)
    found = opencode_doctor.login(host, lambda url: pytest.fail("nothing to call"))
    assert found["ok"] and host.ran == []


@pytest.mark.parametrize("address", ["http://example.com:49374", "http://10.0.0.5:49374", "file:///etc/x", "nonsense"])
def test_the_server_is_called_only_on_this_computer(address):
    host = Host(answers={("opencode", "service", "status"): (0, address)})
    found = opencode_doctor.login(host, lambda url: pytest.fail(f"called {url}"))
    assert not found["ok"] and "this computer" in found["detail"]


def test_the_call_reads_the_status_and_never_the_body(monkeypatch):
    """The answer's body could hold session text, so only its status line is taken."""
    read = []

    class Answer:
        status = 401

        def read(self, *args):
            read.append(args)
            return b""

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(opencode_doctor, "_open", lambda request, timeout: Answer())
    assert opencode_doctor.http_status(URL + "/api/session") == 401
    assert read == []


def test_a_refused_call_gives_its_status_without_its_body(monkeypatch):
    import urllib.error

    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(opencode_doctor, "_open", refuse)
    assert opencode_doctor.http_status(URL + "/api/session") == 401


def test_a_call_that_reaches_nothing_gives_no_status(monkeypatch):
    def down(request, timeout):
        raise OSError("connection refused")

    monkeypatch.setattr(opencode_doctor, "_open", down)
    assert opencode_doctor.http_status(URL + "/api/session") is None


def test_a_redirect_from_the_server_is_never_followed():
    """A server on this computer that sends the call elsewhere gets its own status back, and
    the place it points to is never called, so the call stays local."""
    import http.server
    import threading

    called = []

    class Elsewhere(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            called.append(self.path)
            self.send_response(401)
            self.end_headers()

        def log_message(self, *args):
            pass

    elsewhere = http.server.HTTPServer(("127.0.0.1", 0), Elsewhere)

    class Sender(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{elsewhere.server_port}/x")
            self.end_headers()

        def log_message(self, *args):
            pass

    sender = http.server.HTTPServer(("127.0.0.1", 0), Sender)
    threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in (sender, elsewhere)]
    for thread in threads:
        thread.start()
    try:
        assert opencode_doctor.http_status(f"http://127.0.0.1:{sender.server_port}/api/session") == 302
    finally:
        for server in (sender, elsewhere):
            server.shutdown()
            server.server_close()
    assert called == []


def test_machines_switched_off_pass():
    assert opencode_doctor.machines(running())["ok"]


def test_a_machine_of_opencodes_own_is_named_as_a_second_way_in():
    found = opencode_doctor.machines(running(machines=(0, "phone-x  online\nlaptop-y  offline\n")))
    assert not found["ok"] and "2 machines" in found["detail"]
    assert "opencode machine remove" in found["fix"]


@pytest.mark.parametrize("answer", [(1, ""), (1, "error: connection refused"), (127, "")])
def test_a_machine_list_that_fails_is_named_as_unchecked(answer):
    """Only OpenCode's own word that machines are switched off passes a failed list."""
    found = opencode_doctor.machines(running(machines=answer))
    assert not found["ok"] and "could not check" in found["detail"]
    assert "opencode machine list" in found["fix"]


def test_pair_links_are_named_as_unseen():
    """OpenCode has no read-only list of its pair links, so the doctor says it can't see them."""
    found = opencode_doctor.machines(running())
    assert "opencode pair" in found["affects"]


def test_the_doctor_runs_both_opencode_checks():
    found = {c["id"]: c for c in opencode_doctor.checks(running(), lambda url: 200)}
    assert not found["opencode_login"]["ok"] and found["opencode_machines"]["ok"]


def test_the_bridges_doctor_report_holds_the_opencode_checks():
    """The bridge's own report adds them, the way it adds its other checks past examine."""
    import inspect

    from claude_voice import server

    assert "opencode_doctor.checks(host)" in inspect.getsource(server)


def test_a_bridge_in_the_suite_never_reaches_the_owners_opencode():
    from claude_voice import server

    assert server.opencode_doctor is not opencode_doctor
