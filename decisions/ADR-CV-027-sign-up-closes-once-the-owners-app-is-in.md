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
- **Let an app register again when its return host matches a signed-in app's.** Refused. The
  sign-in's code comes back in the consent page's redirect. Anyone who registers that same return
  address could read it.
- **Close sign-up once an app is in, and let the owner open it for a short time, from this
  computer or the phone page.** Chosen.

## Decision

1. **Sign-up closes once an app is signed in.** While any app holds a sign-in that has not
   expired, a new registration is refused with a plain reason. The first app, and any app after
   every sign-in has expired, may still register.
2. **The owner opens sign-up for ten minutes, in one of two ways.** Neither is ever on the public
   address.
   - On this computer, `claude-voice apps open` asks for a confirmation typed in the terminal
     itself, never read from a pipe.
   - On the phone page, an "Open sign-up for 10 minutes" button. That page answers only this
     computer and the tailnet, behind the page secret. Reconnecting the voice app registers it
     again, so the owner needs this away from the laptop.
   - Each way has its own door into the bridge. The command's door answers loopback only and
     needs the typed step. The phone page's door answers only this computer and the tailnet,
     behind the page secret.
3. **The window has its own limits.** It closes when the ten minutes are up, or once one new app
   has signed in. At most three apps may register while it is open; more are refused until it
   closes. A sign-in already at the consent page when the window closes still finishes, since the
   secret was typed.
4. **The owner sees and removes apps.** `claude-voice apps` lists each signed-in app: its name,
   the host its sign-in returns to, when it last refreshed, and its id.
   `claude-voice apps remove <id>` ends that app's sign-in and forgets it, after the same typed
   confirmation.
5. **Sessions cannot open sign-up or remove apps.** Sessions run on this computer too. The session
   hook refuses `claude-voice apps open` and `claude-voice apps remove`, as it refuses
   `page-secret new`.
6. **Client ids stay off the record.** A client id with the consent redirect is enough to finish a
   sign-in once the secret is known. So no whole id goes into a log, a report or public text.
   Today's sign-in logs keep only an id's first 8 characters, too few to finish one. Only
   `claude-voice apps`, on this computer, shows whole ids.
7. **Report first, then refuse.** The log step runs for at least a week of real use before the
   refusal is switched on. A registration the owner did not start shows there first. The week
   also counts how often a registration came from the owner reconnecting. That count goes in this
   record before the refusal is switched on.
8. **The consent page stays public.** The voice app opens it in whatever browser the owner is
   using. A tailnet-only page would make signing in fail on a phone off the tailnet. Its secret
   and lockout keep guarding it. It serves only apps already signed in and, while a window is
   open, new ones.

Provider address ranges and plugin hosts, steps 1 and 4 of #624, get records of their own.

## Consequences

- Adding an app, or reconnecting the voice app, takes one step first: the phone page's button or
  the command on this computer.
- A lost sign-in on the owner's only app needs that step too, unless every sign-in has expired.
- One more command the session hook must refuse, and a test that it does.
- The secret is still typed on a public page. Closing sign-up makes that page rare, not private.
- Worse: the bridge now holds one more state, open or closed, that a restart must keep right.
  Kept in memory, a restart closes sign-up, which is the safe side.
- This changes how the owner signs in, so the owner sees this record before the refusing step is
  built.

## Related

`src/claude_voice/oauth.py`, `src/claude_voice/cli.py`, `src/claude_voice/api.py`, the session
hook, ADR-CV-002, README.md (Signing in), #624.
