"""The commit the owner approved a plugin at, and a flag when it is newer than what runs (#626).

The approval keeps the commit and when it was given, beside its fingerprints. Nothing that
decides whether a plugin runs ever reads them: they only add a flag, never a right.
"""

import json
from types import SimpleNamespace

import pytest
from test_plugin_versions import NEWER, RAN, running
from test_plugins import GARAGE, LISTING

from claude_voice import plugin_status, plugins


def test_an_approval_keeps_the_commit_it_was_given_at(tmp_path):
    approvals = tmp_path / "approved.json"
    plugins.approve(GARAGE, LISTING, approvals, commit=NEWER)
    found = plugins.approval_of(GARAGE, approvals)
    assert found["commit"] == NEWER and isinstance(found["approved_at"], float)


def test_an_approval_given_no_commit_keeps_neither(tmp_path):
    approvals = tmp_path / "approved.json"
    plugins.approve(GARAGE, LISTING, approvals)
    assert plugins.approval_of(GARAGE, approvals) == {"commit": None, "approved_at": None}
    assert {"commit", "approved_at"}.isdisjoint(plugins.read_approvals(approvals)["garage"])


@pytest.mark.parametrize(
    "kept", [{}, {"commit": RAN}, {"commit": NEWER}, {"commit": 123, "approved_at": "noon"}, {"commit": "not hex!"}]
)
def test_the_approved_commit_changes_nothing_about_what_runs(tmp_path, kept):
    approvals = tmp_path / "approved.json"
    plugins.approve(GARAGE, LISTING, approvals)
    before = (plugins.approved(GARAGE, approvals), plugins.ready_and_waiting(GARAGE, LISTING, approvals))
    body = plugins.read_approvals(approvals)
    body["garage"].update({"approved_at": 2e9, **kept})
    approvals.write_text(json.dumps(body), encoding="utf-8", newline="")
    assert (plugins.approved(GARAGE, approvals), plugins.ready_and_waiting(GARAGE, LISTING, approvals)) == before


@pytest.mark.parametrize("kept", [{"commit": 123, "approved_at": 2e9}, {"commit": "not hex!", "approved_at": 2e9}])
def test_an_approval_commit_that_is_not_a_commit_is_never_read(tmp_path, kept):
    approvals = tmp_path / "approved.json"
    plugins.approve(GARAGE, LISTING, approvals)
    body = plugins.read_approvals(approvals)
    body["garage"].update(kept)
    approvals.write_text(json.dumps(body), encoding="utf-8", newline="")
    assert plugins.approval_of(GARAGE, approvals) == {"commit": None, "approved_at": None}


def approved(plugin, commit=NEWER, at=200.0, started=100.0):
    plugin.started_at, plugin.approval = started, {"commit": commit, "approved_at": at}
    return plugin


def test_an_approval_newer_than_the_running_plugin_is_flagged_with_a_restart():
    entry = plugin_status.version_entry(approved(running(rules=None)))
    assert entry["version"]["approved"] == "5d6e7f8"
    assert [f["kind"] for f in entry["flags"]] == ["newer_approved"]
    assert "plugin_restart" in entry["flags"][0]["say"]


@pytest.mark.parametrize(
    "plugin",
    [
        approved(running(rules=None), at=50.0),  # approved before it started
        approved(running(rules=None), commit=RAN),  # approved at the commit it runs
        approved(running(rules=None), at=None),  # an approval from before commits were kept
        approved(running(rules=None), commit=None),
        running(rules=None),  # nothing read yet
    ],
)
def test_an_approval_from_before_commits_were_kept_is_not_flagged(plugin):
    assert plugin_status.version_entry(plugin)["flags"] == []


def test_all_three_agree_gives_no_flag():
    plugin = approved(running(rules="Call garage_request after a yes."), commit=RAN)
    assert plugin_status.version_entry(plugin) == {
        "version": {"running": "1a2b3c4", "on_disk": "1a2b3c4", "approved": "1a2b3c4"},
        "flags": [],
    }


def test_a_refresh_reads_each_plugins_approval_with_its_checkout():
    plugin = running()
    plugin_status.refresh_versions(
        [plugin], lambda folder: RAN, now=1.0, approval=lambda spec: {"commit": NEWER, "approved_at": 5.0}
    )
    assert plugin.approval == {"commit": NEWER, "approved_at": 5.0}


def test_a_plugin_keeps_the_wall_clock_time_it_was_offered(monkeypatch):
    monkeypatch.setattr(plugins.time, "time", lambda: 1234.5)
    plugin = SimpleNamespace(spec=GARAGE, offered=[], commit=None, on_disk=None, started_at=None)
    monkeypatch.setattr(plugins, "offer", lambda server, p, listing: [])
    plugins.present(None, plugin, LISTING, RAN)
    assert plugin.started_at == 1234.5 and plugin.commit == RAN
