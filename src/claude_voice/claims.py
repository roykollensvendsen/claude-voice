"""Which role holds which issue, so no two builders build one issue at once (issue claims v1, #614).

Builders share one GitHub user, so an issue's assignee cannot say which builder holds it. The
bridge keeps the record instead, in its own database, and is its only writer. A claim names a
repository and an issue, the role that holds it, and the files it expects to touch.

Taking a claim is one insert that wins for exactly one caller. The holder taking it again wins
again and renews it. Anyone else is refused and told who holds it. A claim lapses only once its
holder role has shown no movement for two hours and has not renewed it in that time; then the
next role may take it over, and the old holder is told. Movement is the role-stall measure
(#414, #433): a growing transcript or a status change, and an open tool call is never still.

Expected files are advice for the manager: overlaps are listed and refuse nothing. Who calls is
proven outside this module, at the door, so here a holder is a role name already proven.
"""

from __future__ import annotations

import fnmatch
import json
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from .store import Store

#: The tables live in the store's own schema, made when the store opens, so opening this
#: record runs no script on the shared connection.

#: One insert that wins only where no claim is held: two callers never both win.
TAKE = "INSERT INTO claims VALUES (?,?,?,?,?,?) ON CONFLICT(repo, issue) DO NOTHING"
RENEW = "UPDATE claims SET renewed_at=?, files=? WHERE repo=? AND issue=?"

LAPSE_SECONDS = 2 * 3600
MAX_FILES = 50
MAX_FILE = 200
REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

#: The one line an old holder is told when its lapsed claim is taken over.
TAKEN_OVER = "Your claim on {repo}#{issue} lapsed and was taken over by {holder}."


@dataclass(frozen=True)
class Answer:
    won: bool
    holder: str
    say: str
    told: tuple[str, str] | None = None  # (old holder, the line it is told)
    taken_at: float | None = None  # when this call wrote the claim; None when it only renewed one


def _checked(repo: str, issue: int, files: Iterable[str]) -> list[str]:
    """The expected files, once the repository, issue and files are well formed."""
    if not REPO.match(repo):
        raise ValueError(f"a repository is owner/name, not {repo!r}")
    if not isinstance(issue, int) or isinstance(issue, bool) or issue <= 0:
        raise ValueError(f"an issue is a positive number, not {issue!r}")
    out = list(files)
    if len(out) > MAX_FILES:
        raise ValueError(f"at most {MAX_FILES} expected files")
    for f in out:
        if not isinstance(f, str) or not f or len(f) > MAX_FILE or any(c in f for c in "\r\n\0"):
            raise ValueError("an expected file is one line of at most 200 characters")
    return out


class Claims:
    def __init__(
        self,
        store: Store,
        idle_seconds: Callable[[str], float | None],
        clock: Callable[[], float] = time.time,
    ) -> None:
        """`idle_seconds(role)` is how long the role has shown no movement, or None if unknown."""
        # RULE: opening the claims record never commits another writer's half-done write
        self.db = store.db
        self.idle_seconds, self.clock = idle_seconds, clock

    def _log(self, now: float, repo: str, issue: int, holder: str, event: str, detail: str | None = None) -> None:
        self.db.execute("INSERT INTO claim_log VALUES (?,?,?,?,?,?)", (now, repo, issue, holder, event, detail))

    def _lapsed(self, holder: str, renewed_at: float, now: float) -> bool:
        idle = self.idle_seconds(holder)
        # RULE: a claim lapses only after two hours with no movement and no renewal
        return idle is not None and idle >= LAPSE_SECONDS and now - renewed_at >= LAPSE_SECONDS

    def take(self, repo: str, issue: int, holder: str, files: Iterable[str]) -> Answer:
        """Claim `repo`#`issue` for `holder`, renew it if `holder` holds it, or say who does."""
        wanted = _checked(repo, issue, files)
        now = self.clock()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")  # the read and the write below are one step
            won = self.db.execute(TAKE, (repo, issue, holder, now, now, json.dumps(wanted))).rowcount
            # RULE: a free issue is won by the first role that claims it
            if won:
                self._log(now, repo, issue, holder, "taken")
                return Answer(True, holder, f"{repo}#{issue} is yours.", taken_at=now)
            row = self.db.execute(
                "SELECT holder, renewed_at, files FROM claims WHERE repo=? AND issue=?", (repo, issue)
            ).fetchone()
            if row["holder"] == holder:
                return self._renew(now, repo, issue, holder, json.loads(row["files"]), wanted)
            if self._lapsed(row["holder"], row["renewed_at"], now):
                return self._take_over(now, repo, issue, holder, row["holder"], wanted)
        # RULE: a claim held by another role is refused and names its holder
        return Answer(False, row["holder"], f"{repo}#{issue} is held by {row['holder']}.")

    def _renew(self, now: float, repo: str, issue: int, holder: str, had: list[str], wanted: list[str]) -> Answer:
        grown = had + [f for f in wanted if f not in had]
        # RULE: the holder's own retry wins again and renews the claim
        self.db.execute(RENEW, (now, json.dumps(grown), repo, issue))
        if grown != had:
            # RULE: a claim's expected files grow and each change is logged
            self._log(now, repo, issue, holder, "files", json.dumps(grown))
        return Answer(True, holder, f"{repo}#{issue} is still yours.")

    def _take_over(self, now: float, repo: str, issue: int, holder: str, old: str, wanted: list[str]) -> Answer:
        self.db.execute(
            "UPDATE claims SET holder=?, taken_at=?, renewed_at=?, files=? WHERE repo=? AND issue=?",
            (holder, now, now, json.dumps(wanted), repo, issue),
        )
        # RULE: a lapsed claim is taken over, logged, and its old holder told
        self._log(now, repo, issue, holder, "taken over", old)
        told = (old, TAKEN_OVER.format(repo=repo, issue=issue, holder=holder))
        return Answer(True, holder, f"{repo}#{issue} had lapsed from {old} and is yours.", told, taken_at=now)

    def release(self, repo: str, issue: int, holder: str) -> bool:
        """Let go of a claim. Only its holder can."""
        now = self.clock()
        with self.db:
            # RULE: only the holder releases its claim
            gone = self.db.execute(
                "DELETE FROM claims WHERE repo=? AND issue=? AND holder=?", (repo, issue, holder)
            ).rowcount
            if gone:
                self._log(now, repo, issue, holder, "released")
        return bool(gone)

    def release_own(self, repo: str, issue: int, holder: str, taken_at: float) -> bool:
        """Let go of the claim one start just wrote, after that start failed. A claim another
        start or role holds, or one this holder took at another time, stays."""
        now = self.clock()
        with self.db:
            # RULE: a failed start frees only the claim it just wrote
            freed = self.db.execute(
                "DELETE FROM claims WHERE taken_at=? AND repo=? AND issue=? AND holder=?",
                (taken_at, repo, issue, holder),
            ).rowcount
            if freed:
                self._log(now, repo, issue, holder, "released", "the start that took it failed")
        return bool(freed)

    def release_by_owner(self, repo: str, issue: int, reason: str, by: str = "the owner") -> bool:
        """The owner, or a manager role `by` acting for them, lets go of any claim with a logged reason."""
        # RULE: the owner's release needs a reason and is logged
        if not reason.strip():
            raise ValueError("the owner's release needs a reason")
        now = self.clock()
        with self.db:
            row = self.db.execute("SELECT holder FROM claims WHERE repo=? AND issue=?", (repo, issue)).fetchone()
            if row is None:
                return False
            self.db.execute("DELETE FROM claims WHERE repo=? AND issue=?", (repo, issue))
            self._log(now, repo, issue, row["holder"], f"released by {by}", reason.strip())
        return True

    def live(self) -> list[dict[str, Any]]:
        """Every claim held now, oldest first."""
        rows = self._rows("SELECT * FROM claims ORDER BY taken_at, repo, issue")
        return [{**dict(r), "files": json.loads(r["files"])} for r in rows]

    def log(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._rows("SELECT * FROM claim_log ORDER BY rowid")]

    def _rows(self, sql: str) -> list[Any]:
        """The rows `sql` reads, in the store's turn like any write."""
        # RULE: reading the claims never sees another thread's half-done write
        with self.db:  # the read waits its turn
            return self.db.execute(sql).fetchall()

    def overlaps(self) -> list[tuple[tuple[str, int], tuple[str, int], str]]:
        """Pairs of live claims in one repository whose expected files meet, with a file they share.

        Advice for the manager only: nothing is refused for it."""
        held = self.live()
        out = []
        for i, a in enumerate(held):
            for b in held[i + 1 :]:
                met = _meeting(a["files"], b["files"]) if a["repo"] == b["repo"] else None
                # RULE: claims whose expected files overlap are listed and refuse nothing
                if met is not None:
                    out.append(((a["repo"], a["issue"]), (b["repo"], b["issue"]), met))
        return out

    def board(self) -> dict[str, Any]:
        """Every claim held now, and each pair whose expected files meet, for the manager to read."""
        # RULE: the claims list shows every overlap between expected files
        meets = [{"claims": [f"{a[0]}#{a[1]}", f"{b[0]}#{b[1]}"], "file": f} for a, b, f in self.overlaps()]
        return {"claims": self.live(), "overlaps": meets}


def _meeting(ours: list[str], theirs: list[str]) -> str | None:
    """A file both lists cover: an equal entry, or one entry matched by the other's pattern."""
    for x in ours:
        for y in theirs:
            if x == y or fnmatch.fnmatchcase(y, x):
                return y
            if fnmatch.fnmatchcase(x, y):
                return x
    return None
