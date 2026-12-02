"""The mutation runner, read from disk afresh for each test of one of its own rules.

The runner switches lines of its own source off while it runs, and each of those rules is
proven by its test going red. That test must see the line as it is on disk at that moment:
never a module imported earlier, and never a compiled file kept from before. So the source
is compiled here from its text every time, and nothing is cached.
"""

from __future__ import annotations

import pathlib
import types

RUNNER = pathlib.Path(__file__).resolve().parent.parent / "scripts/mutate.py"


def fresh_runner(name: str = "mutate_fresh") -> types.ModuleType:
    """A new module made from the runner's source as it is on disk now."""
    module = types.ModuleType(name)
    module.__file__ = str(RUNNER)
    code = compile(RUNNER.read_text(encoding="utf-8"), str(RUNNER), "exec", dont_inherit=True)
    exec(code, module.__dict__)  # noqa: S102 - the repository's own script, read as it stands
    return module
