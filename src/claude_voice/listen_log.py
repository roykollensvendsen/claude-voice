"""What a client asks to hear about on a listen stream, written to the log (#405, step 1).

The Claude app reads the tool list when a call starts and, as measured, never during it. The
bridge already announces each change. These two lines show whether the app ever asks for the
announcement: one when a stream opens, naming what it asks for, and one when it closes, with the
tool list changes the bridge published while it was open. Resource addresses are only counted.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

log = logging.getLogger("claude_voice.listen")

#: The change kinds a stream may ask for, as the protocol spells them.
KINDS = (
    ("tools_list_changed", "toolsListChanged"),
    ("prompts_list_changed", "promptsListChanged"),
    ("resources_list_changed", "resourcesListChanged"),
)

Handler = Callable[[Any, Any], Awaitable[Any]]


class ToolChanges:
    """How many tool list changes the bridge has published since it started."""

    def __init__(self) -> None:
        self.count = 0


def asked_for(notifications: Any) -> str:
    """The kinds a stream asks to hear about, in words, with resources only counted."""
    kinds = [spelled for field, spelled in KINDS if getattr(notifications, field, None)]
    followed = len(getattr(notifications, "resource_subscriptions", None) or [])
    if followed:
        kinds.append(f"{followed} resources")
    return ", ".join(kinds) or "nothing"


def logged(handler: Handler, changes: ToolChanges) -> Handler:
    """`handler`, serving listen streams as before, with a line when each opens and closes."""

    async def listen(ctx: Any, params: Any) -> Any:
        before = changes.count
        # RULE: each listen stream is logged with what it asks for
        log.info("listen opened, asks for: %s", asked_for(params.notifications))
        try:
            return await handler(ctx, params)
        finally:
            published = changes.count - before
            log.info("listen closed; %d tool list changes published while it was open", published)

    listen.logs_listen = True  # type: ignore[attr-defined]
    return listen


def wrap(lowlevel: Any, changes: ToolChanges) -> None:
    """Have the server's own listen handler, when it has one, log each stream it serves."""
    listening = lowlevel._request_handlers.get("subscriptions/listen")
    if listening is not None:
        # RULE: the bridge logs each listen stream a client opens
        logging_one = logged(listening.handler, changes)
        lowlevel.add_request_handler("subscriptions/listen", listening.params_type, logging_one)
