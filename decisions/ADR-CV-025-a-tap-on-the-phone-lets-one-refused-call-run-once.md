# ADR-CV-025: A tap on the phone lets one refused call run once

## Status

Proposed 2026-12-03 with #413. Its design was agreed by both reviewers before
any code. It becomes Accepted when #413 merges.

## Context

A session that runs without prompts gets some calls refused. Until now the
owner could only read about each one. To let it run, the owner had to reach the
laptop and type, which defeats working from the phone.

A yes from the phone is worth having only if it can never become more than the
owner meant. It must let exactly the call the owner saw run, once, soon, and in
the session that asked. Nothing a session writes may stand in for that yes.

## Options considered

- **Do nothing.** Each refusal still waits for the owner at the laptop.
- **Let the voice say yes.** The voice carries a token any client of the bridge
  can hold, and a spoken yes is easy to mishear. The owner's rules already keep
  such a yes out of the voice's reach.
- **Widen the session's rules after a yes.** A rule matches a pattern, not one
  call. It would let more than the owner saw run, and keep doing so.
- **A one-time grant for the exact call, given on the signed-in page.** This is
  the option taken.

## Decision

The owner says yes to a refused call on the bridge's own page, signed in, and
nowhere else. The page first shows every part of the call that its fingerprint
covers, whole. The yes becomes a grant for that fingerprint and that session's
own Claude process, and it lasts 15 minutes. When the session tries the call
again, its hook asks the bridge. The bridge answers "allow" only by using the
grant up. The hook trusts that answer only from the bridge's own process, as
the system's service manager names it. A call too long to show whole, or one the
owner's own rules keep for the terminal, is never offered. The session hears of
the yes in fixed words from the bridge.

## Consequences

- The owner can unblock a refused call from the phone, one call at a time.
- A yes never outlives its call: it is used up, or it runs out.
- When the bridge answers "allow", the hook asks the service manager once who
  the bridge is. Only a call the owner said yes to pays that time.
- Fingerprints now cover the call's folder too. Rows recorded before this change
  no longer match, so they are never let through. They fail closed.
- Worse: the phone app must show each field before the owner can say yes. A
  page that hides one field is not enough, and the app has to keep up. So the
  yes ships switched off, and the bridge takes none until the owner turns it on.
- Where the service manager cannot be asked, as on Windows, no yes is ever
  trusted, so nothing is let through there.

## Related

- [ADR-CV-003](ADR-CV-003-risky-actions-wait-for-a-spoken-yes.md)
- [ADR-CV-011](ADR-CV-011-a-short-list-of-owner-actions-is-approved-by-voice.md)
- #413, this change; #410, the record each hook sends before a call
