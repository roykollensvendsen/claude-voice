"""The state every part of the bridge server shares, in one record.

build_server makes one `Bridge` once its shared parts are built. A part taken out of build_server
later is given this record, plus any parameter it needs as a typed keyword of its own, not a long
list of names from the function around it. This is step 0 of ADR-CV-026: the record is built, and
nothing reads it yet.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from typing import Any

from .. import config, events, mailbox
from ..harness.claude_code import ClaudeCode
from ..sessions import SessionManager
from ..tree import SessionTree


@dataclass(frozen=True)
class Bridge:
    """What the bridge server's parts share: the session manager, Claude Code behind its adapter,
    the live watcher, the mailbox, the session tree, the settings, the lock one look holds, and the
    bridge's own deliveries still under way.

    Frozen is shallow: no field can be pointed elsewhere, but `in_flight` and `looking` are shared
    mutable objects on purpose, the very set and lock build_server uses.
    """

    manager: SessionManager
    claude: ClaudeCode
    watcher: events.LiveWatcher
    replies: mailbox.Mailbox
    tree: SessionTree
    repos: config.Config
    looking: threading.Lock
    in_flight: set[asyncio.Future[Any]]
