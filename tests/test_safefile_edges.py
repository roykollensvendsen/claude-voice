"""Writing the owner's files, at the edges: a folder in place of a file, a backup that fails or has
no free name, Windows owners, and a path shown outside the home folder."""

import shlex
from datetime import datetime
from types import SimpleNamespace

import pytest

from claude_voice import safefile
from claude_voice.safefile import Unsafe

NOW = datetime(2026, 12, 7, 2, 0, 0)


def test_a_folder_where_a_file_should_be_is_refused(tmp_path):
    (tmp_path / "config.toml").mkdir()
    with pytest.raises(Unsafe, match="not a regular file"):
        safefile.replace(tmp_path / "config.toml", "x")


def test_on_windows_every_file_counts_as_the_owners(tmp_path, monkeypatch):
    file = tmp_path / "f"
    file.write_text("x", encoding="utf-8", newline="")
    monkeypatch.setattr(safefile, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(safefile.os, "getuid", lambda: -1, raising=False)  # never asked there
    assert safefile._owned(file) is True


def test_a_backup_that_fails_while_written_leaves_no_partial_copy(tmp_path, monkeypatch):
    file = tmp_path / "config.toml"
    file.write_text("old", encoding="utf-8", newline="")

    def full(fd):
        raise OSError("no space left on device")

    monkeypatch.setattr(safefile.os, "fsync", full)
    with pytest.raises(OSError, match="no space"):
        safefile.backup(file, NOW)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["config.toml"]
    assert file.read_text(encoding="utf-8") == "old"


def test_a_hundred_backups_from_the_same_second_stop_the_next(tmp_path):
    file = tmp_path / "config.toml"
    file.write_text("x", encoding="utf-8", newline="")
    stamp = NOW.strftime("%Y%m%d-%H%M%S")
    for n in range(100):
        (tmp_path / f"config.toml.{stamp}{f'-{n}' if n else ''}.bak").write_text("", encoding="utf-8", newline="")
    with pytest.raises(Unsafe, match="a hundred backups"):
        safefile.backup(file, NOW)


def test_a_path_outside_the_home_folder_is_shown_whole_and_quoted(tmp_path):
    file = tmp_path / "shared space" / "config.toml"
    assert safefile.shown(file, tmp_path / "home") == shlex.quote(file.as_posix())
    assert safefile.shown(file, tmp_path / "home").startswith("'")
