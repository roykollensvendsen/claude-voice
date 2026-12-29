"""Give each MCP tool its display title from one shared table.

The titles live in ``tool_titles.toml`` beside this file, so this repository and
its forks keep one list and each adds only the tools it introduces. This module
depends on nothing else in the package and can be copied as it is.

Use it in place of ``mcp.tool``::

    tool = titled(mcp, load())

    @tool(annotations=READ_ONLY)
    def health() -> dict: ...

A tool needs a non-blank title either on itself or in the table. Without one
it is refused when added, so a new tool cannot reach a client with only its
code name.
"""

from __future__ import annotations

import tomllib
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any

TABLE = Path(__file__).with_name("tool_titles.toml")


def load(path: Path = TABLE) -> dict[str, str]:
    """Tool name to title, read from the shared table."""
    with path.open("rb") as f:
        return {str(k): str(v) for k, v in tomllib.load(f).get("titles", {}).items()}


def titled(
    mcp: Any, table: Mapping[str, str], left_out: Collection[str] = ()
) -> Callable[..., Callable[[Callable[..., Any]], Any]]:
    """A drop-in for ``mcp.tool`` that adds the tool's title from ``table``, by function name.

    A tool named in ``left_out`` is never registered, so no client sees it; the function is
    handed back unchanged, for the code that calls it directly."""

    def tool(**kwargs: Any) -> Callable[[Callable[..., Any]], Any]:
        def register(fn: Callable[..., Any]) -> Any:
            name = kwargs.get("name") or fn.__name__
            # RULE: a tool of a group that is off is never offered
            if name in left_out:
                return fn
            title = _effective_title(kwargs.get("title"), table.get(name))
            # RULE: a tool with no usable title is refused
            if title is None:
                raise KeyError(f"no title for tool {name!r}; add it to {TABLE.name}")
            return mcp.tool(**{**kwargs, "title": title})(fn)

        return register

    return tool


def _effective_title(explicit: Any, fallback: Any) -> str | None:
    """The display title: a non-blank explicit string, else a non-blank table entry, else none.

    An explicitly empty or whitespace-only title is no title, so it falls back
    to the shared table; with no table entry either there is no title at all.
    """
    for candidate in (explicit, fallback):
        if isinstance(candidate, str) and candidate.strip():
            return candidate
    return None
