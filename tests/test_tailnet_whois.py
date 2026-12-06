"""Who is at a tailnet address, as Tailscale answers it."""

import json
import subprocess
import types

from claude_voice import tailnet


def answers(node):
    def run(argv, **how):
        assert argv == ["tailscale", "whois", "--json", "100.64.0.7"]
        return types.SimpleNamespace(stdout=json.dumps({"Node": node}))

    return run


def test_an_address_off_the_tailnet_is_never_asked_about(monkeypatch):
    def run(*args, **how):
        raise AssertionError("tailscale was asked")

    monkeypatch.setattr(tailnet.subprocess, "run", run)
    assert tailnet.whois("192.168.1.7") is None


def test_a_node_is_known_by_its_stable_id_and_its_machine_name(monkeypatch):
    monkeypatch.setattr(tailnet.subprocess, "run", answers({"StableID": "nABC", "ComputedName": "laptop"}))
    assert tailnet.whois("100.64.0.7") == ("nABC", "laptop")


def test_without_a_computed_name_the_first_label_of_its_dns_name_is_used(monkeypatch):
    monkeypatch.setattr(tailnet.subprocess, "run", answers({"StableID": "nABC", "Name": "phone-a.example.ts.net."}))
    assert tailnet.whois("100.64.0.7") == ("nABC", "phone-a")


def test_an_answer_tailscale_cannot_give_is_nobody(monkeypatch):
    def fails(*args, **how):
        raise subprocess.CalledProcessError(1, "tailscale")

    monkeypatch.setattr(tailnet.subprocess, "run", fails)
    assert tailnet.whois("100.64.0.7") is None
    monkeypatch.setattr(tailnet.subprocess, "run", answers({"Name": "no-id"}))
    assert tailnet.whois("100.64.0.7") is None
