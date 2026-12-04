"""The bridge's own copy of each plugin's ready listing, so a call that starts while the plugins
are still starting is given their tools at once (#405 R1).

The copy is written only from a listing the bridge has just checked against the owner's approval,
and read only through that approval again: an entry is offered only when its fingerprint is the
one the owner approved (plugins.stored_listing). A copy that is missing, unreadable, too big or
not JSON lists nothing, and the bridge goes on as without it. It is kept beside the bridge's other
state, written whole through a temporary file, readable by the owner only.
"""

import contextlib
import json
import logging
import os
from pathlib import Path
from typing import Any

log = logging.getLogger("claude_voice")

FILE_NAME = "plugin-listings.json"
MAX_BYTES = 512 * 1024  # a copy larger than this is neither written nor read
KEYS = ("description", "schema", "read_only", "rules")  # all a stored entry holds


def entry(known: Any) -> dict[str, Any] | None:
    """A tool as the copy keeps it: its words, input schema, read-only mark and the plugin's
    rules, nothing else; None when it has no schema object or no description text."""
    if not isinstance(known, dict):
        return None
    # RULE: a stored entry needs a schema object and a description text
    if not isinstance(known.get("schema"), dict) or not isinstance(known.get("description"), str):
        return None
    # RULE: a stored entry keeps only the words, schema, mark and rules
    return {key: known.get(key) for key in KEYS}


def read(path: Path | None) -> dict[str, Any]:
    """Every plugin's stored listing, or nothing when the copy is missing, too big or not JSON."""
    if path is None:
        return {}
    try:
        # RULE: a copy over its size cap is not read
        if path.stat().st_size > MAX_BYTES:
            log.warning("%s is over %d bytes, so it is not read", path, MAX_BYTES)
            return {}
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def save(path: Path, name: str, listing: dict[str, dict[str, Any]]) -> None:
    """Keep the plugin's checked listing in the copy, beside the others, written whole."""
    kept = read(path)
    kept[name] = {tool: shown for tool, known in listing.items() if (shown := entry(known)) is not None}
    text = json.dumps(kept, sort_keys=True)
    # RULE: a copy over its size cap is not written
    if len(text.encode("utf-8")) > MAX_BYTES:
        log.warning("the listing copy would be over %d bytes, so %s is not kept", MAX_BYTES, name)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.partial")
    # RULE: the listing copy is written whole and readable by the owner only
    handle = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        out.write(text)
    os.chmod(partial, 0o600)
    os.replace(partial, path)


def keep(path: Path | None, name: str, listing: dict[str, dict[str, Any]]) -> None:
    """save, when there is a copy to keep; a copy that cannot be written never stops a plugin."""
    if path is None:
        return
    with contextlib.suppress(OSError):
        save(path, name, listing)
        return
    log.warning("the listing copy at %s could not be written", path)
