"""The session index: how the bridge finds a session from what the voice or the page names it by.

A number the page shows, a bridge id, a Claude Code id, a name or a name it had, or an address in
the org chart: each tool that takes a session asks this one index. build_server makes it once
(ADR-CV-026, step 1) and binds its methods back to the names its tools have always called.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from claude_agent_sdk import SDKSessionInfo
from mcp.server.mcpserver.exceptions import ToolError

from .. import fleet, org, renames, transcripts
from ..store import SessionNotFound
from .bridge import Bridge

SPOKEN_NUMBER = fleet.SPOKEN_NUMBER  # a session named by its short number


class SessionIndex:
    """The lookups every session tool shares, over the bridge's store and Claude Code's rows."""

    def __init__(
        self,
        shared: Bridge,
        *,
        projects_dir: Path,
        conversations: Callable[..., list[SDKSessionInfo]],
        rename: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
        org_now: Callable[[], org.Chart],
    ) -> None:
        self.manager = shared.manager
        self.store = shared.manager.store
        self.claude = shared.claude
        self.projects_dir = projects_dir
        self.conversations = conversations
        self.renamed = rename
        self.org_now = org_now

    def by_number(self, session: str) -> str:
        """`session`, or the id of the session its number names: "3", "nr 3", "nummer 3"."""
        match = SPOKEN_NUMBER.fullmatch(str(session).strip())
        if not match:
            return session
        return self.store.session_by_number(int(match.group(1))) or session

    def known(self, session_id: str) -> str:
        """Resolve a bridge session id, or a Claude session id the bridge has adopted,
        to the bridge's id. Explain when it is a terminal session the bridge never saw."""
        session_id = self.by_number(session_id)
        try:
            return self.store.get_session(session_id)["id"]
        except SessionNotFound:
            pass
        adopted = [s for s in self.store.list_sessions(limit=1000) if s["claude_session_id"] == session_id]
        open_ = [s for s in adopted if s["status"] != "closed"]
        if open_:
            return open_[0]["id"]
        running = renames.find(self.live_sessions(), session_id) is not None
        # RULE: a closed bridge record never stands in for a session running now
        if adopted and not running:
            return adopted[0]["id"]
        if running:
            raise ToolError(
                f"{session_id} is a Claude Code session running on this machine (in a "
                "terminal or in the background), not one this bridge has open. "
                "Use read_session_output to read it, message_active_session to talk to it, or "
                "attach_conversation to work on a copy of its conversation."
            )
        raise ToolError(f"No session with id {session_id}")

    def under_root(self, cwd: str | None) -> str | None:
        """Project name relative to the root, or None if the folder is outside it."""
        if not cwd:
            return None
        try:
            return str(self.manager.resolve_project(cwd).relative_to(self.manager.root))
        except ValueError:
            return None

    def live_sessions(self) -> list[dict[str, Any]]:
        return self.renamed(self.claude.rows())

    def moved_to(self, d: dict[str, Any]) -> dict[str, Any] | None:
        """Where a running session's conversation went, if Claude Code continued it elsewhere."""
        new = transcripts.continued_in(str(d.get("sessionId")), str(d.get("cwd")), self.projects_dir)
        if not new:
            return None
        name = next((x.get("name") for x in self.live_sessions() if x.get("sessionId") == new), None)
        return {"id": new, "name": name}

    def running(self) -> list[dict[str, Any]]:
        managed = {
            s["claude_session_id"]
            for s in self.store.list_sessions(limit=1000)
            if s["claude_session_id"] and s["status"] != "closed"
        }
        now_ms = self.manager.clock() * 1000
        sessions = []
        for d in self.live_sessions():
            name = self.under_root(d.get("cwd"))
            if name is None:
                continue
            row = {
                "claude_session_id": d.get("sessionId"),
                "name": d.get("name"),
                "project": name,
                "status": d.get("status"),
                "kind": d.get("kind"),
                "managed_by_bridge": d.get("sessionId") in managed,
                "minutes_since_update": round((now_ms - d.get("updatedAt", now_ms)) / 60000),
            }
            moved = self.moved_to(d)
            if moved:
                row["status"], row["moved_to"] = "moved", moved
            elif d.get("status") == "waiting":
                row["waiting_for"] = d.get("waitingFor")
                question = transcripts.open_question(
                    str(d.get("sessionId")), str(d.get("cwd")), self.projects_dir, d.get("waitingFor")
                )
                if question:
                    row["question"] = question
            sessions.append(row)
        sessions.sort(key=lambda s: s["minutes_since_update"])
        return sessions

    def where_and_name(self, claude_session_id: str) -> tuple[str, str | None]:
        """A conversation's folder and name: a terminal's own, else from its record on disk."""
        live = next((d for d in self.live_sessions() if d.get("sessionId") == claude_session_id), None)
        if live is not None:
            return live.get("cwd") or "", live.get("name")
        match = next((c for c in self.conversations(limit=1000) if c.session_id == claude_session_id), None)
        if match is None:
            raise ToolError(f"No Claude Code conversation with id {claude_session_id}")
        return match.cwd or "", match.custom_title or match.summary

    def reachable(self) -> list[dict[str, Any]]:
        """The running sessions under the root, leaving out the bridge's own messengers."""
        return [
            d
            for d in self.live_sessions()
            # the bridge's own messengers, gone as soon as they deliver
            if not transcripts.is_courier(d) and self.under_root(d.get("cwd"))
        ]

    def named(self, rows: list[dict[str, Any]], session: str) -> dict[str, Any] | None:
        """The running session `session` names: by its name, id or a name it had, and
        otherwise by its address in the org chart. Words that fit several raise org.Ambiguous."""
        found = renames.find(rows, session)
        return found if found is not None else org.find(rows, session, self.org_now().placer())

    def named_for_voice(self, rows: list[dict[str, Any]], session: str) -> dict[str, Any] | None:
        try:
            return self.named(rows, self.by_number(session))
        except org.Ambiguous as exc:
            raise ToolError(str(exc)) from None

    def find_live(self, session: str) -> dict[str, Any]:
        found = self.named_for_voice(self.reachable(), session)
        if found is not None:
            return found
        raise ToolError(f"No running session called {session!r}; see list_active_sessions")
