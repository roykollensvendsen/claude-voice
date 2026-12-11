# ADR-CV-027: Sign-up closes once the owner's app is in

## Status

Proposed, 2026-12-11, for the architect to decide. It narrows ADR-CV-002, which lets any client
register.

## Context

The bridge has a public address, so a voice app in the cloud can reach it (#624). ADR-CV-002 lets
any app register and start a sign-in there. Only the owner's secret on the consent page finishes
one.

So the secret is the one thing between the internet and the bridge. Today's limits around it:

- Five wrong secrets lock the consent page, and later lockouts grow, up to a day.
- An app that never signs in is forgotten after an hour.
- At most twenty apps may wait, and at most twenty sign-ins may be open.

The owner uses one or two voice apps, and adds a new one rarely. Every registration after the
first is either the owner adding an app or someone else knocking.

Already true on main: the phone page and its API answer only this computer and the tailnet. Still
on the public address: the MCP endpoint, the OAuth endpoints, the consent page and `/healthz`.

The first step is built: a registration while another app is signed in is logged, and nothing is
refused (`feat/sign-up-report`).

## Options considered

- **Do nothing.** The secret and its lockout stay the only gate. Anyone can keep registering and
  trying, a day at a time.
- **Close sign-up for good after the first app.** Adding a second app, or replacing a lost one,
  would need a hand edit of the database.
- **Ask the owner by voice at each registration.** The voice is often the app that is signing in,
  so it cannot be the one to say yes.
- **Close sign-up once an app is in, and let the owner open it for a short time from this
  computer.** Chosen.

## Decision

1. **Sign-up closes once an app is signed in.** While any app holds a sign-in that has not
   expired, a new registration is refused with a plain reason. The first app, and any app after
   every sign-in has expired, may still register.
2. **The owner opens sign-up from this computer.** `claude-voice apps open` opens it for ten
   minutes. It closes again when that time is up, or when one new app has signed in. It cannot
   be opened from the public address.
3. **The owner sees and removes apps.** `claude-voice apps` lists each signed-in app: its name,
   the host its sign-in returns to, and when it last refreshed. `claude-voice apps remove <id>`
   ends that app's sign-in and forgets it.
4. **Report first, then refuse.** The log step runs for at least a week of real use before the
   refusal is switched on. A registration the owner did not start shows there first.

### Open for the architect: the consent page

**Does the consent page stay public?** The voice app opens it in whatever browser the owner is
using. On a phone away from the tailnet, a private page would make signing in fail there. If it
stays public, the secret's lockout keeps guarding it, and a closed sign-up means fewer ever reach
it. If it moves, signing in needs the tailnet, but the secret is never typed on a public page.

The proposal is to keep it public for now. With sign-up closed, the page only answers during a
window the owner opened.

Provider address ranges and plugin hosts, steps 1 and 4 of #624, get records of their own.

## Consequences

- Adding an app takes one command on this computer first. Without the computer at hand, a new
  app cannot be added.
- A lost sign-in on the owner's only app needs that command too, unless every sign-in has expired.
- Worse: the bridge now holds one more state, open or closed, that a restart must keep right.
  Kept in memory, a restart closes sign-up, which is the safe side.

## Related

`src/claude_voice/oauth.py`, `src/claude_voice/cli.py`, ADR-CV-002, README.md (Signing in), #624.
