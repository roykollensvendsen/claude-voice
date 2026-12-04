"""The owner's yes for one refused call, used once (#413).

A refused call waits in the owner's queue (#410). On the phone the owner may say yes to it. The
yes is a grant, kept in the bridge's database: the row, the session, the claude process that
speaks for it, the tool, the hash of exactly what the call would do, and fifteen minutes. When
that session makes that very call again, its hook's record finds the grant. Once the hook trusts
that the bridge answered, it asks for the grant, which is used up in the one statement that
finds it again (#611). A restart of the bridge ends every grant.

The log keeps each offer, yes, no, use, peek never taken and expiry: when, which row, session, tool and hash, and
which sign-in said it. Never what the call would do.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable

from claude_voice import denials

#: How long the owner's yes waits for the call to come again.
GRANT_SECONDS = 15 * 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS refused_grants(
  row TEXT PRIMARY KEY,
  session TEXT NOT NULL,
  pid INTEGER NOT NULL,
  started TEXT NOT NULL,
  tool TEXT NOT NULL,
  hash TEXT NOT NULL,
  expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS refused_log(
  ts REAL NOT NULL,
  event TEXT NOT NULL,
  row TEXT NOT NULL,
  session TEXT NOT NULL,
  tool TEXT NOT NULL,
  hash TEXT NOT NULL,
  signin TEXT NOT NULL
);
"""
TAKE = "DELETE FROM refused_grants WHERE session=? AND pid=? AND started=? AND tool=? AND hash=? RETURNING row"
PEEK = "SELECT row FROM refused_grants WHERE session=? AND pid=? AND started=? AND tool=? AND hash=?"
EXPIRE = "DELETE FROM refused_grants WHERE expires_at < ? RETURNING row, session, tool, hash"


class Grants:
    """Grants and their log, in the bridge's own database."""

    def __init__(self, db: sqlite3.Connection, clock: Callable[[], float] = time.time) -> None:
        self.db, self.clock = db, clock
        self.db.executescript(SCHEMA)
        with self.db:
            # RULE: a restart of the bridge ends every grant
            for row in self.db.execute("DELETE FROM refused_grants RETURNING row, session, tool, hash").fetchall():
                self._log("ended", *row)

    def _log(self, event: str, row: str, session: str, tool: str, call: str, signin: str = "") -> None:
        self.db.execute(
            "INSERT INTO refused_log VALUES (?,?,?,?,?,?,?)", (self.clock(), event, row, session, tool, call, signin)
        )

    def note(self, event: str, row: denials.Row, signin: str = "") -> None:
        """One line in the log, for a row offered or answered no."""
        with self.db:
            self._log(event, row.id, row.session, row.tool, row.hash, signin)

    def give(self, row: denials.Row, proc: denials.Proc, signin: str) -> None:
        """The owner's yes for `row`, from the sign-in `signin`, for the process that speaks for
        its session now."""
        with self.db:
            self._expire()
            self.db.execute(
                "INSERT OR REPLACE INTO refused_grants VALUES (?,?,?,?,?,?,?)",
                (row.id, row.session, proc.pid, proc.started, row.tool, row.hash, self.clock() + GRANT_SECONDS),
            )
            self._log("yes", row.id, row.session, row.tool, row.hash, signin)

    def peek(self, session: str, proc: denials.Proc, tool: str, call: str) -> str | None:
        """The row whose live grant fits this call exactly, found but not used; else None."""
        with self.db:
            self._expire()
            found = self.db.execute(PEEK, (session, proc.pid, proc.started, tool, call)).fetchone()
        return found[0] if found else None

    def seen(self, row: str, session: str, tool: str, call: str) -> None:
        """One line in the log for a grant the door offered and the hook never took."""
        with self.db:
            self._log("peeked", row, session, tool, call)

    def take(self, session: str, proc: denials.Proc, tool: str, call: str) -> str | None:
        """The row whose live grant fits this call exactly, used up as it is found; else None."""
        with self.db:
            self._expire()
            # RULE: a grant is found and used up in one statement
            found = self.db.execute(TAKE, (session, proc.pid, proc.started, tool, call)).fetchall()
            for (row,) in found:
                self._log("used", row, session, tool, call)
        return found[0][0] if found else None

    def _expire(self) -> None:
        # RULE: a grant older than fifteen minutes is never used
        gone = self.db.execute(EXPIRE, (self.clock(),)).fetchall()
        for row in gone:
            self._log("expired", *row)

    def log(self) -> list[dict[str, object]]:
        """The log, oldest first."""
        cursor = self.db.execute("SELECT * FROM refused_log ORDER BY rowid")
        names = [c[0] for c in cursor.description]
        return [dict(zip(names, line, strict=True)) for line in cursor.fetchall()]
