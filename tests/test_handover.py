"""The three-line handover a role's old conversation leaves for a fresh start (#617, v1.0 c8).

It lives in a private file under the bridge's state folder, never in a public comment. It is
small, printable, written whole, never through a link, and read once.
"""

import os
import stat
import sys

import pytest

from claude_voice import handover

LINES = ["Branch feat/x is pushed; CI red on lint.", "Next: fix the import order.", "Claim #12 still held."]
#: Marks a line must not hide: a direction flip, and a line separator. Built from numbers, so this
#: file holds none of them itself.
FLIP = "flip" + chr(0x202E) + "abc"
SPLIT = "one" + chr(0x2028) + "two"


def test_a_handover_is_read_once(tmp_path):
    handover.write(tmp_path, "builder-voice", LINES)

    assert handover.take(tmp_path, "builder-voice") == LINES
    assert handover.take(tmp_path, "builder-voice") is None


def test_a_handover_is_written_with_a_bare_newline_on_every_system(tmp_path, monkeypatch):
    """The safe writer turns a text's newlines into the system's, so Windows is played here."""
    monkeypatch.setattr(os, "linesep", "\r\n")
    path = handover.write(tmp_path, "builder-voice", LINES)
    assert path.read_bytes() == "".join(f"{line}\n" for line in LINES).encode("utf-8")
    assert handover.take(tmp_path, "builder-voice") == LINES


def test_a_missing_handover_is_none(tmp_path):
    assert handover.take(tmp_path, "builder-voice") is None


@pytest.mark.skipif(sys.platform == "win32", reason="no owner-only modes on Windows")
def test_a_handover_is_private_to_the_owner(tmp_path):
    path = handover.write(tmp_path, "builder-voice", LINES)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_a_handover_is_kept_only_under_a_plain_role_name(tmp_path):
    for bad in ("../builder", "builder/x", "Builder", "", ".hidden", "b" * 65):
        with pytest.raises(handover.Refused):
            handover.write(tmp_path, bad, LINES)
        with pytest.raises(handover.Refused):
            handover.take(tmp_path, bad)


def test_a_handover_holds_at_most_three_lines(tmp_path):
    with pytest.raises(handover.Refused, match="three"):
        handover.write(tmp_path, "builder-voice", [*LINES, "a fourth"])
    with pytest.raises(handover.Refused, match="three"):
        handover.write(tmp_path, "builder-voice", [])


def test_a_handover_line_is_short_and_printable(tmp_path):
    handover.write(tmp_path, "builder-voice", ["x" * 200])
    for bad in ("x" * 201, "two\nlines", "bell\x07", "back\r", FLIP, SPLIT, "", "   "):
        with pytest.raises(handover.Refused):
            handover.write(tmp_path, "builder-voice", [bad])


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need rights on Windows")
def test_a_handover_is_never_written_through_a_link(tmp_path):
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("keep\n", encoding="utf-8", newline="")
    folder = tmp_path / handover.FOLDER
    folder.mkdir()
    os.symlink(elsewhere, folder / "builder-voice.txt")

    with pytest.raises(handover.Refused):
        handover.write(tmp_path, "builder-voice", LINES)
    assert elsewhere.read_text(encoding="utf-8") == "keep\n"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need rights on Windows")
def test_a_handover_that_is_not_a_plain_file_is_not_read(tmp_path):
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("planted\n", encoding="utf-8", newline="")
    folder = tmp_path / handover.FOLDER
    folder.mkdir()
    os.symlink(elsewhere, folder / "builder-voice.txt")

    assert handover.take(tmp_path, "builder-voice") is None
    assert elsewhere.read_text(encoding="utf-8") == "planted\n"


def test_a_handover_read_back_is_held_to_the_limits_it_was_written_with(tmp_path):
    folder = tmp_path / handover.FOLDER
    folder.mkdir()
    path = folder / "builder-voice.txt"
    for bad in ("one\ntwo\nthree\nfour\n", "x" * 201 + "\n", "bell\x07\n", "\n", FLIP + "\n", SPLIT + "\n"):
        path.write_bytes(bad.encode("utf-8"))
        assert handover.take(tmp_path, "builder-voice") is None
        assert not path.exists()


def test_a_handover_too_big_to_be_three_lines_is_not_read(tmp_path):
    folder = tmp_path / handover.FOLDER
    folder.mkdir()
    (folder / "builder-voice.txt").write_text("x" * 100_000, encoding="utf-8", newline="")

    assert handover.take(tmp_path, "builder-voice") is None
