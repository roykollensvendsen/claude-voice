"""The edges of sorting approvals: shapes it refuses, and what it does when git or a folder fails."""

import subprocess
from datetime import UTC, datetime

import pytest

from claude_voice import routing

DAY = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)


@pytest.fixture
def place(tmp_path):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "a.py").write_text("x = 1\n", encoding="utf-8", newline="")
    return routing.Place(repo=repo, scratchpad=None, home=tmp_path / "home", owner="owner-user")


def ask(place):
    return routing.Ask("Bash", {}, place, DAY, [], [], None)


def git_fails(*args, **how):
    raise subprocess.TimeoutExpired("git", 5)


def test_a_home_with_no_config_folder_still_has_its_secret_files_searched(tmp_path):
    (tmp_path / ".netrc").write_text("machine x\n", encoding="utf-8", newline="")
    assert len(routing._search_inodes(tmp_path)) == 1


def test_publishing_a_site_through_the_api_is_making_something_public(place):
    found = routing.sort("Bash", {"command": "gh api repos/owner-user/x/pages/"}, place=place, now=DAY)
    assert 17 in found.lines


def test_a_recursive_read_skips_what_it_cannot_open(place):
    assert routing._walk_clean("src/a.py", place, ask(place)) is True


def test_uv_run_with_nothing_to_run_is_no_shape(place):
    assert routing.sort("Bash", {"command": "uv run"}, place=place, now=DAY).shape is False


@pytest.mark.parametrize("pattern", ["/etc/*", "../*"])
def test_a_glob_reaching_out_of_its_folder_is_no_shape(place, pattern):
    given = {"path": str(place.repo / "src"), "pattern": pattern}
    assert routing.sort("Glob", given, place=place, now=DAY).shape is False


def test_an_mcp_tool_is_a_shape_only_by_a_full_name_on_the_read_only_list(place):
    assert routing.sort("mcp__weather__now", {}, place=place, now=DAY, read_only=["now"]).shape is True
    assert routing.sort("mcp__weather", {}, place=place, now=DAY, read_only=["weather"]).shape is False


def test_a_git_that_cannot_run_knows_no_checkout(monkeypatch, tmp_path):
    monkeypatch.setattr(routing.safe_git, "run", git_fails)
    assert routing.toplevel(str(tmp_path)) is None


def test_a_file_is_tracked_only_when_git_says_so_in_a_known_place(monkeypatch, place):
    assert routing._git_tracked(place.repo / "src" / "a.py", None) is False
    monkeypatch.setattr(routing.safe_git, "run", git_fails)
    assert routing._git_tracked(place.repo / "src" / "a.py", place) is False
