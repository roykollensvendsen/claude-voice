"""Durable record of bridge sessions and what happened in them (SQLite)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from pathlib import Path
from types import TracebackType
from typing import Any, Literal

from .page_secret import MARK_SETTING as PAGE_MARK

QUIET = 600.0  # seconds a freed session number rests before another session gets it

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
  id TEXT PRIMARY KEY,
  claude_session_id TEXT,
  project_path TEXT NOT NULL,
  label TEXT,
  status TEXT NOT NULL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  last_error TEXT
);
CREATE TABLE IF NOT EXISTS events(
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL REFERENCES sessions(id),
  ts REAL NOT NULL,
  kind TEXT NOT NULL,
  payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_session_seq ON events(session_id, seq);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
-- Sign-ins to the companion page, by the hash of the cookie's value only.
CREATE TABLE IF NOT EXISTS web_sessions(
  token_hash TEXT PRIMARY KEY,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL
);
-- The numbers of page sign-in links already used, each kept until its link would have ended.
CREATE TABLE IF NOT EXISTS used_links(
  number TEXT PRIMARY KEY,
  expires_at REAL NOT NULL
);
-- Small named values the bridge keeps, such as the session the voice talks to.
CREATE TABLE IF NOT EXISTS settings(
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at REAL NOT NULL
);
-- Calls the bridge served to a voice client: the voice estimate's raw count.
CREATE TABLE IF NOT EXISTS voice_calls(
  ts REAL NOT NULL,
  client TEXT NOT NULL,
  connection TEXT NOT NULL,
  tool TEXT NOT NULL,
  chars INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS voice_calls_ts ON voice_calls(ts);
-- Tool calls per Oslo day and tool, with counts per duration bucket (calllog.py).
CREATE TABLE IF NOT EXISTS call_totals(
  day TEXT NOT NULL,
  tool TEXT NOT NULL,
  calls INTEGER NOT NULL,
  errors INTEGER NOT NULL,
  buckets TEXT NOT NULL,
  PRIMARY KEY (day, tool)
);
-- Each session's short number, kept while it runs; a released one is free again at once.
CREATE TABLE IF NOT EXISTS session_numbers(
  session_id TEXT PRIMARY KEY,
  number INTEGER NOT NULL,
  released_at REAL
);
-- Background sessions this bridge started; only these may it stop.
CREATE TABLE IF NOT EXISTS started(
  claude_session_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  cwd TEXT NOT NULL,
  started_at REAL NOT NULL
);
-- Running sessions renamed by voice: the name Claude Code had then, and the new one.
CREATE TABLE IF NOT EXISTS renamed(
  claude_session_id TEXT PRIMARY KEY,
  was TEXT NOT NULL,
  name TEXT NOT NULL,
  renamed_at REAL NOT NULL
);
-- Names a renamed session had before, which still reach it.
CREATE TABLE IF NOT EXISTS old_names(
  name TEXT PRIMARY KEY,
  claude_session_id TEXT NOT NULL,
  renamed_at REAL NOT NULL
);
-- Which role holds which issue (claims.py), and each change to a claim.
CREATE TABLE IF NOT EXISTS claims(
  repo TEXT NOT NULL,
  issue INTEGER NOT NULL,
  holder TEXT NOT NULL,
  taken_at REAL NOT NULL,
  renewed_at REAL NOT NULL,
  files TEXT NOT NULL,
  PRIMARY KEY(repo, issue)
);
CREATE TABLE IF NOT EXISTS claim_log(
  ts REAL NOT NULL, repo TEXT NOT NULL, issue INTEGER NOT NULL,
  holder TEXT NOT NULL, event TEXT NOT NULL, detail TEXT
);
"""

UPDATABLE = {"claude_session_id", "label", "status", "last_error"}


class SessionNotFound(KeyError):
    pass


class OneWriterAtATime(sqlite3.Connection):
    """A connection whose `with` blocks take turns, one thread at a time.

    The bridge writes its one database from the event loop and from the watcher's thread,
    and the watcher and the sign-in share this connection. On a shared connection a write
    started in the middle of another joins its transaction: its commit commits the other's
    half, and the other's rollback is lost. Waiting for the turn keeps each one whole.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._turn = threading.RLock()  # re-entrant: a write may call another on the same thread

    def __enter__(self) -> OneWriterAtATime:
        self._turn.acquire()
        return super().__enter__()

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> Literal[False]:
        try:
            return super().__exit__(kind, error, trace)
        finally:
            self._turn.release()


class Store:
    def __init__(self, path: str | Path, clock: Callable[[], float] = time.time) -> None:
        if str(path) != ":memory:":
            Path(path).expanduser().parent.mkdir(parents=True, exist_ok=True)
            path = Path(path).expanduser()
        self.clock = clock
        # RULE: a write from one thread never lands inside another
        # RULE: a read from one thread never gets another threads row
        # No statement cache: it hands threads running the same SQL one prepared statement.
        self.db = sqlite3.connect(path, check_same_thread=False, factory=OneWriterAtATime, cached_statements=0)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self._recover_interrupted()

    def _recover_interrupted(self) -> None:
        # A session cannot really be running when the bridge has just started.
        for row in self.db.execute("SELECT id FROM sessions WHERE status='running'").fetchall():
            self.update_session(row["id"], status="interrupted")
            self.add_event(row["id"], "interrupted", {"reason": "bridge restarted"})

    def add_web_session(self, token_hash: str, seconds: float, *, mark: str | None = None) -> bool:
        """Keep a page sign-in. With `mark`, the page secret's mark the typed secret was compared
        against, it is kept only while the stored mark is still that one (#623 f3)."""
        now = self.clock()
        with self.db:
            self.db.execute("DELETE FROM web_sessions WHERE expires_at < ?", (now,))
            if mark is not None:
                stored = self.get_setting(PAGE_MARK)
                # RULE: a sign-in racing a rotation leaves no row
                if stored is not None and stored != mark:
                    return False
                if stored is None:  # the first sign-in under a page secret: older rows go
                    self.db.execute("DELETE FROM web_sessions")
                    self.db.execute(
                        "INSERT OR REPLACE INTO settings VALUES (?, ?, ?)", (PAGE_MARK, json.dumps(mark), now)
                    )
            self.db.execute("INSERT INTO web_sessions VALUES (?, ?, ?)", (token_hash, now, now + seconds))
        return True

    def _page_mark(self, mark: str) -> None:
        """Store the page secret's mark; when it differs from the stored one, end every page
        sign-in in the same transaction. One guarded statement, so two checks can't both drop.
        Each page request checks its cookie, so the usual case, an unchanged mark, is a read
        alone: a write would take the write lock and wait behind every other write."""
        # RULE: checking a page sign in writes nothing while the mark is unchanged
        if self.get_setting(PAGE_MARK) == mark:
            return
        with self.db:
            changed = self.db.execute(
                "INSERT INTO settings VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
                " updated_at=excluded.updated_at WHERE settings.value IS NOT excluded.value",
                (PAGE_MARK, json.dumps(mark), self.clock()),
            ).rowcount
            # RULE: a changed page secret mark ends every page sign in at once
            if changed:
                self.db.execute("DELETE FROM web_sessions")

    def web_session_valid(self, token_hash: str, mark: str | None) -> bool:
        """Whether a page cookie is good under the page secret's current mark (#623 p8).
        Without a mark, no secret is usable and no cookie passes."""
        # RULE: no page sign in is valid while the page secret is missing or refused
        if mark is None:
            return False
        self._page_mark(mark)
        row = self.db.execute(
            "SELECT 1 FROM web_sessions WHERE token_hash = ? AND expires_at >= ?", (token_hash, self.clock())
        ).fetchone()
        return row is not None

    def use_link(self, number: str, expires_at: float) -> bool:
        """Record a page sign-in link's number as used; False when it was used already. One
        guarded insert, so two sign-ins with the same link can't both pass."""
        with self.db:
            self.db.execute("DELETE FROM used_links WHERE expires_at < ?", (self.clock(),))
            # RULE: a sign in link works once
            return self.db.execute("INSERT OR IGNORE INTO used_links VALUES (?, ?)", (number, expires_at)).rowcount == 1

    def drop_web_session(self, token_hash: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM web_sessions WHERE token_hash = ?", (token_hash,))

    def set_setting(self, key: str, value: Any) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?, ?)", (key, json.dumps(value), self.clock()))

    def replace_setting(self, key: str, was: Any, value: Any) -> bool:
        """Write `value` only if the stored value is still `was`, in one statement, so a write
        by another thread or process in between is never overwritten. False when it was not."""
        with self.db:
            done = self.db.execute(
                "UPDATE settings SET value = ?, updated_at = ? WHERE key = ? AND value = ?",
                (json.dumps(value), self.clock(), key, json.dumps(was)),
            )
        return done.rowcount == 1

    def save_call_totals(self, rows: list[tuple[str, str, int, int, list[int]]], flushed_to: str) -> None:
        """Set each (day, tool)'s counts, and the time they are counted up to, in one transaction."""
        with self.db:
            self.db.executemany(
                "INSERT INTO call_totals(day, tool, calls, errors, buckets) VALUES (?,?,?,?,?) "
                "ON CONFLICT(day, tool) DO UPDATE SET calls=excluded.calls, errors=excluded.errors, "
                "buckets=excluded.buckets",
                [(day, tool, calls, errors, json.dumps(buckets)) for day, tool, calls, errors, buckets in rows],
            )
            self.db.execute(
                "INSERT INTO settings(key, value, updated_at) VALUES ('calls_flushed_to', ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (json.dumps(flushed_to), self.clock()),
            )

    def call_totals(self, first: str, last: str) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT day, tool, calls, errors, buckets FROM call_totals WHERE day BETWEEN ? AND ? ORDER BY day, tool",
            (first, last),
        ).fetchall()
        return [{**dict(row), "buckets": json.loads(row["buckets"])} for row in rows]

    def call_totals_flushed_to(self) -> str:
        """When the last flush counted up to, as the call log's lines write a time; empty for never."""
        value = self.get_setting("calls_flushed_to")
        return str(value) if value is not None else ""

    def drop_call_totals_before(self, day: str) -> None:
        with self.db:
            # RULE: totals older than two years are dropped
            self.db.execute("DELETE FROM call_totals WHERE day < ?", (day,))

    def add_voice_call(self, ts: float, client: str, connection: str, tool: str, chars: int) -> None:
        with self.db:
            self.db.execute("DELETE FROM voice_calls WHERE ts < ?", (ts - 31 * 86400,))
            self.db.execute("INSERT INTO voice_calls VALUES (?, ?, ?, ?, ?)", (ts, client, connection, tool, chars))

    def voice_calls_since(self, since: float) -> list[tuple[float, str, str, int]]:
        rows = self.db.execute(
            "SELECT ts, client, connection, chars FROM voice_calls WHERE ts >= ? ORDER BY ts", (since,)
        ).fetchall()
        return [(float(r[0]), str(r[1]), str(r[2]), int(r[3])) for r in rows]

    def number_sessions(
        self, session_ids: list[str], hold_seconds: float = QUIET, scope: Callable[[str], bool] | None = None
    ) -> dict[str, int]:
        """Each session's short number: kept while it lives, the smallest free one for a new
        session, and a number whose session ended free again after `hold_seconds`.

        `scope` says which sessions this list speaks for: one that is in scope and missing
        has ended. Sessions outside it (another machine's) keep their numbers."""
        now = self.clock()
        wanted = set(session_ids)
        with self.db:
            self.db.execute(
                "DELETE FROM session_numbers WHERE released_at IS NOT NULL AND released_at <= ?", (now - hold_seconds,)
            )
            rows = self.db.execute("SELECT session_id, number, released_at FROM session_numbers").fetchall()
            known = {str(r[0]): (int(r[1]), r[2]) for r in rows}
            self._mark_ended(known, wanted, now, scope)
            out = {sid: known[sid][0] for sid in session_ids if sid in known}
            self._give_numbers(session_ids, out, {number for number, _ in known.values()})
        return out

    def _mark_ended(
        self, known: dict[str, tuple[int, Any]], wanted: set[str], now: float, scope: Callable[[str], bool] | None
    ) -> None:
        for sid, (_, released) in known.items():
            # RULE: a list of sessions frees only the numbers of the sessions it speaks for
            if sid not in wanted and released is None and (scope is None or scope(sid)):
                self.db.execute("UPDATE session_numbers SET released_at = ? WHERE session_id = ?", (now, sid))
            elif sid in wanted and released is not None:
                self.db.execute("UPDATE session_numbers SET released_at = NULL WHERE session_id = ?", (sid,))

    def _give_numbers(self, session_ids: list[str], out: dict[str, int], taken: set[int]) -> None:
        """Give each session in `session_ids` without a number the smallest one not taken."""
        for sid in session_ids:
            if sid in out:
                continue
            n = 1
            while n in taken:
                n += 1
            taken.add(n)
            out[sid] = n
            self.db.execute("INSERT OR REPLACE INTO session_numbers VALUES (?, ?, NULL)", (sid, n))

    def number_sessions_peek(self, session_id: str) -> int | None:
        row = self.db.execute(
            "SELECT number FROM session_numbers WHERE session_id = ? AND released_at IS NULL", (session_id,)
        ).fetchone()
        return int(row[0]) if row else None

    def session_by_number(self, number: int) -> str | None:
        row = self.db.execute(
            "SELECT session_id FROM session_numbers WHERE number = ? AND released_at IS NULL", (number,)
        ).fetchone()
        return str(row[0]) if row else None

    def clear_setting(self, key: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM settings WHERE key = ?", (key,))

    def get_setting(self, key: str) -> Any:
        row = self.db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def record_started(self, claude_session_id: str, name: str, cwd: str) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO started VALUES (?, ?, ?, ?)", (claude_session_id, name, cwd, self.clock())
            )

    def was_started(self, claude_session_id: str) -> bool:
        row = self.db.execute("SELECT 1 FROM started WHERE claude_session_id = ?", (claude_session_id,)).fetchone()
        return row is not None

    def rename(self, claude_session_id: str, was: str, name: str, old: Iterable[str]) -> None:
        """Session `claude_session_id`, which Claude Code calls `was`, is now `name`; the
        names in `old` still reach it."""
        now = self.clock()
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO renamed VALUES (?, ?, ?, ?)", (claude_session_id, was, name, now))
            for alias in set(old) - {name}:
                self.db.execute("INSERT OR REPLACE INTO old_names VALUES (?, ?, ?)", (alias, claude_session_id, now))
            self.db.execute("DELETE FROM old_names WHERE name = ?", (name,))
            self.db.execute("UPDATE started SET name = ? WHERE claude_session_id = ?", (name, claude_session_id))

    def renamed(self) -> dict[str, tuple[str, str]]:
        rows = self.db.execute("SELECT claude_session_id, was, name FROM renamed").fetchall()
        return {r[0]: (r[1], r[2]) for r in rows}

    def old_names(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for r in self.db.execute("SELECT name, claude_session_id FROM old_names ORDER BY renamed_at").fetchall():
            out.setdefault(r[1], []).append(r[0])
        return out

    def create_session(self, project_path: str, label: str | None = None) -> dict[str, Any]:
        now = self.clock()
        sid = str(uuid.uuid4())
        with self.db:
            self.db.execute(
                "INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?)",
                (sid, None, project_path, label, "idle", now, now, None),
            )
        return self.get_session(sid)

    def get_session(self, session_id: str) -> dict[str, Any]:
        row = self.db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        if row is None:
            raise SessionNotFound(session_id)
        return dict(row)

    def update_session(self, session_id: str, **fields: Any) -> None:
        unknown = set(fields) - UPDATABLE
        if unknown:
            raise ValueError(f"cannot update {sorted(unknown)}")
        self.get_session(session_id)
        fields["updated_at"] = self.clock()
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.db:
            self.db.execute(f"UPDATE sessions SET {cols} WHERE id=?", (*fields.values(), session_id))

    def list_sessions(
        self, project_path: str | None = None, status: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        q, args = "SELECT * FROM sessions WHERE 1=1", list[Any]()
        if project_path:
            q += " AND project_path=?"
            args.append(project_path)
        if status:
            q += " AND status=?"
            args.append(status)
        q += " ORDER BY updated_at DESC, rowid DESC LIMIT ?"
        args.append(limit)
        return [dict(r) for r in self.db.execute(q, args)]

    def add_event(self, session_id: str, kind: str, payload: dict[str, Any]) -> int:
        self.get_session(session_id)
        with self.db:
            cur = self.db.execute(
                "INSERT INTO events(session_id, ts, kind, payload) VALUES(?,?,?,?)",
                (session_id, self.clock(), kind, json.dumps(payload, default=str)),
            )
        assert cur.lastrowid is not None  # always set after an INSERT
        return cur.lastrowid

    def events(self, session_id: str, after: int = 0, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT seq, session_id, ts, kind, payload FROM events WHERE session_id=? AND seq>? ORDER BY seq LIMIT ?",
            (session_id, after, limit),
        )
        return [_decode(r) for r in rows]

    def tail(self, session_id: str, limit: int = 30) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT seq, session_id, ts, kind, payload FROM events WHERE session_id=? ORDER BY seq DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
        return [_decode(r) for r in reversed(rows)]

    def recent_events(self, since: float, project_path: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        q = (
            "SELECT e.seq, e.session_id, e.ts, e.kind, e.payload, s.project_path, s.label"
            " FROM events e JOIN sessions s ON s.id=e.session_id WHERE e.ts>=?"
        )
        args: list[Any] = [since]
        if project_path:
            q += " AND s.project_path=?"
            args.append(project_path)
        q += " ORDER BY e.seq DESC LIMIT ?"
        args.append(limit)
        return [_decode(r) for r in reversed(self.db.execute(q, args).fetchall())]


def _decode(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["payload"] = json.loads(d["payload"])
    return d
