"""The state every part of the bridge server shares, in one record.

build_server makes one `Bridge` once its shared parts are built. A part taken out of build_server
later is given this record, not a long list of names from the function around it. This is step 0
of ADR-CV-026: the record is built, and nothing reads it yet.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .. import config, events, mailbox
from ..harness.claude_code import ClaudeCode
from ..sessions import SessionManager
from ..tree import SessionTree


@dataclass(frozen=True)
class Bridge:
    """What the bridge server's parts share: the session manager, Claude Code behind its adapter,
    the live watcher, the mailbox, the session tree, the settings, the lock one look holds, the
    bridge's own deliveries still under way, and build_server's keyword arguments.

    `arguments` are build_server's keyword arguments as they were passed, before any default was
    filled in. Where build_server fills one in, a part reads the filled-in value from its own field
    here: `claude` for deliver and read_transcript, `repos` for repo_config.
    """

    manager: SessionManager
    claude: ClaudeCode
    watcher: events.LiveWatcher
    replies: mailbox.Mailbox
    tree: SessionTree
    repos: config.Config
    looking: threading.Lock
    in_flight: set[asyncio.Future[Any]]
    arguments: Mapping[str, Any]
