"""How worn a role's conversation is, read from its own transcript (#617, sessions-live v1.0 c9).

The manager wakes a role in its old conversation, or starts it fresh. A conversation compacted
twice, or more than a day old, is started fresh. Both facts come from the transcript Claude Code
wrote, read as a plain file, never from what the session says of itself.
"""

import json
import os
from datetime import UTC, datetime

from claude_voice import conversation_wear, transcript_files

CONVERSATION = "0b7e2c55-1111-4222-8333-944455556666"
STARTED = "2026-12-05T08:00:00.000Z"
AT_START = datetime(2026, 12, 5, 8, 0, tzinfo=UTC).timestamp()
HOUR = 3600.0


def transcript(tmp_path, folder, lines):
    """Write the conversation's transcript where Claude Code keeps it; return the projects folder."""
    projects = tmp_path / "projects"
    path = transcript_files.transcript_path(projects, folder, CONVERSATION)
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8", newline="")
    return projects


def turn(at=STARTED):
    return {"type": "user", "timestamp": at, "message": {"role": "user", "content": "go on"}}


def boundary():
    return {"type": "system", "subtype": "compact_boundary", "timestamp": "2026-12-05T09:00:00.000Z"}


def test_compactions_and_start_are_read_from_the_transcript(tmp_path):
    folder = str(tmp_path / "work")
    projects = transcript(tmp_path, folder, [turn(), boundary(), turn("2026-12-05T10:00:00.000Z")])

    wear = conversation_wear.read(projects, folder, CONVERSATION)

    assert wear == conversation_wear.Wear(compactions=1, started=AT_START)


def test_only_compact_boundaries_are_counted(tmp_path):
    folder = str(tmp_path / "work")
    other = {"type": "system", "subtype": "informational", "content": "compact_boundary"}
    summary = {"type": "user", "isCompactSummary": True, "timestamp": STARTED}
    projects = transcript(tmp_path, folder, [turn(), other, summary, boundary()])

    assert conversation_wear.read(projects, folder, CONVERSATION).compactions == 1


def test_a_transcript_that_is_not_a_plain_file_is_not_read(tmp_path):
    folder = str(tmp_path / "work")
    elsewhere = tmp_path / "elsewhere.jsonl"
    elsewhere.write_text(json.dumps(turn()) + "\n", encoding="utf-8", newline="")
    projects = tmp_path / "projects"
    path = transcript_files.transcript_path(projects, folder, CONVERSATION)
    path.parent.mkdir(parents=True)
    os.symlink(elsewhere, path)

    assert conversation_wear.read(projects, folder, CONVERSATION) is None


def test_a_missing_transcript_is_not_read(tmp_path):
    assert conversation_wear.read(tmp_path / "projects", str(tmp_path / "work"), CONVERSATION) is None


def test_a_broken_line_is_skipped_and_the_rest_still_count(tmp_path):
    folder = str(tmp_path / "work")
    projects = transcript(tmp_path, folder, [turn(), boundary()])
    path = transcript_files.transcript_path(projects, folder, CONVERSATION)
    with path.open("a", encoding="utf-8", newline="") as more:
        more.write("{not json\n[1, 2]\n")
        more.write(json.dumps(boundary()) + "\n")

    assert conversation_wear.read(projects, folder, CONVERSATION).compactions == 2


def test_a_young_conversation_compacted_once_is_woken():
    wear = conversation_wear.Wear(compactions=1, started=AT_START)

    assert wear.fresh_start(now=AT_START + 2 * HOUR) is None


def test_a_conversation_compacted_twice_is_started_fresh():
    wear = conversation_wear.Wear(compactions=2, started=AT_START)

    assert "compacted 2 times" in wear.fresh_start(now=AT_START + HOUR)


def test_a_conversation_more_than_a_day_old_is_started_fresh():
    wear = conversation_wear.Wear(compactions=0, started=AT_START)

    assert wear.fresh_start(now=AT_START + 24 * HOUR) is None
    assert "more than a day old" in wear.fresh_start(now=AT_START + 24 * HOUR + 1)


def test_a_conversation_whose_start_cannot_be_read_is_started_fresh(tmp_path):
    folder = str(tmp_path / "work")
    projects = transcript(tmp_path, folder, [{"type": "user", "timestamp": "yesterday"}, boundary()])

    wear = conversation_wear.read(projects, folder, CONVERSATION)

    assert wear == conversation_wear.Wear(compactions=1, started=None)
    assert "age cannot be read" in wear.fresh_start(now=AT_START)
