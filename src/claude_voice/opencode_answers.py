"""How the hub may answer an OpenCode approval (harness layer v1.2 k4, v1.5 k11a).

By voice or from the phone, only `once` and `reject` are answers. `always` writes a lasting
right into OpenCode, the same as Claude Code's "don't ask again", so it is refused in any
spelling, before OpenCode is called. A reply message from the voice is never passed on.

Before a request is offered at all, the shared guard checker judges it for every role, so a
session can't get through OpenCode what its own guard refuses. A request every role refuses
is rejected without asking. One some role refuses stays on the laptop's screen. Only a
request no role refuses is offered, as once or reject.

These are pure functions: the checker's verdicts come in, the way to go comes out.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

ANSWERS = ("once", "reject")

Way = Literal["reject", "screen", "offer"]


class Refused(ValueError):
    """An answer the hub never sends to OpenCode; the message says why."""


@dataclass(frozen=True)
class Route:
    way: Way
    reason: str = ""
    choices: tuple[str, ...] = ()


def route(verdicts: Mapping[str, str | None]) -> Route:
    """Where a request goes, from each role's verdict: its refusal reason, or None."""
    reasons = [reason for reason in verdicts.values() if reason]
    # RULE: an opencode request every role refuses is rejected without asking
    if verdicts and len(reasons) == len(verdicts):
        return Route("reject", reasons[0])
    # RULE: an opencode request some role refuses is screen only
    if reasons or not verdicts:
        return Route("screen", reasons[0] if reasons else "no role's rules to judge it by")
    return Route("offer", choices=ANSWERS)


def reply(choice: str, *, message: str | None = None, route: Route | None = None) -> dict[str, str]:
    """The reply body for OpenCode. `message` is taken and dropped: the voice's words never
    reach the session as part of an answer."""
    # RULE: only an offered request takes an answer from the voice
    if route is not None and route.way != "offer":
        raise Refused("this request is answered on the laptop's screen only")
    # RULE: always and every other choice are refused before opencode is called
    if choice not in ANSWERS:
        raise Refused(f"an OpenCode request is answered once or reject, not {choice!r}")
    return {"decision": choice}
