"""The bridge's own measurements at their edges: no samples, memory it cannot read, and the
version of a copy installed without git."""

from __future__ import annotations

import json
from importlib import metadata
from types import SimpleNamespace

import psutil

from claude_voice import metrics


def test_a_percentile_of_no_samples_is_zero():
    assert metrics._percentile([], 0.95) == 0


def test_memory_the_system_will_not_report_reads_as_zero(monkeypatch):
    def denied(*args, **kwargs):
        raise psutil.AccessDenied()

    monkeypatch.setattr(metrics.psutil, "Process", denied)
    assert metrics.memory_rss_mb() == 0


def test_a_copy_that_is_not_installed_has_an_unknown_version(monkeypatch):
    def missing(name):
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(metadata, "distribution", missing)
    assert metrics.installed_version() == "unknown"


def test_an_installed_copy_names_the_commit_pip_recorded(monkeypatch):
    recorded = json.dumps({"vcs_info": {"commit_id": "0123456789abcdef"}})
    dist = SimpleNamespace(version="1.2.3", read_text=lambda name: recorded)
    monkeypatch.setattr(metadata, "distribution", lambda name: dist)
    assert metrics.installed_version() == "0123456"


def test_an_installed_copy_without_a_recorded_commit_gives_its_version(monkeypatch):
    dist = SimpleNamespace(version="1.2.3", read_text=lambda name: None)
    monkeypatch.setattr(metadata, "distribution", lambda name: dist)
    assert metrics.installed_version() == "1.2.3"
