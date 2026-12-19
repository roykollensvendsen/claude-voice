# ADR-CV-028: The phone page is signed in by scanning a code on the terminal

## Status

Accepted 2026-12-19 by the owner, who chose the sign-in link that works
once over putting the page secret itself in the address. Proposed
2026-12-11 by voice-architect, on the owner's request of the same day.
Tier: risky, because it changes how the page signs in, so each slice that
builds it still needs both reviewers.

## Context

`claude-voice page-secret new` makes a fresh page secret and shows it once,
on the terminal device itself, never on stdout, so neither a pipe nor a log
can take it (`src/claude_voice/page_secret.py`, `page_secret_command` in
`src/claude_voice/cli.py`). The owner must then carry 43 characters to the
phone by hand. A new secret ends every page sign-in at once, and the voice
hears that it changed.

The page itself lives in the claude-voice-ui repository and is served at
`/ui/`. It signs in with `POST /api/v1/signin {"secret": ...}`, which sets a
cookie for 30 days and stops after five wrong tries in ten minutes
(`docs/event-api.md`, "Signing in").

The owner wants the same command to draw a QR code. Scanning it with the
phone's camera opens the page and signs it in.

A scanned address can outlive the scan: the camera app, the browser's
history, and an account that syncs either of them may keep it. So whatever
the code holds should be worth nothing soon after it is used.

## Options considered

- **Do nothing.** The owner keeps typing or carrying the secret by hand.
- **Put the page secret itself in the address, after `#`.** The browser
  never sends the part after `#` to the server, so no request line, proxy
  or server log sees it. The page reads it, signs in, and wipes it. Smallest
  change. But the address then carries the standing secret: any copy kept by
  the camera app or browser signs a phone in until the next rotation. Not
  taken, for that reason alone.
- **Put the page secret in the query string (`?`).** The server, any proxy
  and the access log would see it. Not taken.
- **The code holds a sign-in link that works once, for ten minutes, after
  `#`.** The command derives it from the fresh secret it has just made, so
  the bridge can check it with no new file and no new channel from the
  command to the bridge. This is the option taken.
- **Use the public address instead of the tailnet one.** The phone reaches
  the tailnet address everywhere it has Tailscale, and only devices on the
  tailnet can open it at all, which is a second lock on the page. The public
  address adds reach the owner does not need for this. Not taken.
- **Vendor a small QR encoder and draw it with block characters.** A correct
  encoder (Reed-Solomon, masks, versions) is several hundred lines we would
  own and test. One small library is less. Not taken.

## Decision

`page-secret new` makes the secret as today, then draws on the same terminal
device a QR code of `https://<this machine's tailnet name>/ui/#link=<code>`,
with the text secret beneath it for typing by hand. The code is a random
number, an end time ten minutes ahead, and a keyed hash of both under the
new secret. The page reads the part after `#` first, before it loads
anything else, replaces the address with `/ui/` in place so the history
entry no longer holds it, and posts `{"link": <code>}` to the same sign-in
endpoint. The bridge signs the phone in only when the hash matches the
current secret, the time has not passed, and the number has not been used;
it then records the number as used. A wrong link counts against the same
five tries. The command finds the tailnet name from Tailscale itself; if it
cannot, it draws no code, says why and what to run, and still shows the text
secret. The code is drawn with segno (BSD licence, pure Python, no
dependencies on Python 3.10 and later), writing to the terminal device and
nothing else.

## Weak spots and what limits them

- **Someone reads or photographs the screen.** The command waits for Enter,
  then wipes both the code and the text from the screen and its scrollback.
  The link works once and for ten minutes. The text secret lasts until the
  next `page-secret new`, which the owner runs again if the screen was seen.
- **The camera app, the browser, or a synced account keeps the scanned
  address.** The link is used up by the owner's own scan and expires in ten
  minutes, so a kept copy signs nothing in. The standing secret is never in
  the address.
- **Another phone scans first.** The link works once, so the owner's own
  scan is then refused with words saying to run the command again. Running
  it makes a new secret, which ends every sign-in, the other one included.
- **The command runs inside tmux.** Tmux keeps its own scrollback, which a
  plain screen wipe does not reach. The command says so before it shows
  anything and asks the owner to run it in a plain terminal.
- **The page or a script on it keeps the address.** The page wipes the
  address before anything else runs, sends no address to any error report,
  and loads no script from another site.
- **The server or a proxy logs it.** The part after `#` never leaves the
  phone in a request. The sign-in body is not logged, as today.

## Consequences

- Signing in the phone is one command and one scan.
- The bridge gains a second way through `POST /api/v1/signin` and a small
  record of used link numbers. Both are covered by the same rules and tries
  as the secret.
- Two repositories change: claude-voice (command and bridge) and
  claude-voice-ui (the page reads the link). The page change ships first or
  together; a code the page cannot read yet does nothing harmful.
- Worse: one new dependency to keep current, and the command now asks
  Tailscale for the machine's name, so it is slower and has one more way to
  come out without a code.
- Worse: as today, every new secret signs out every phone. A way to make a
  fresh link without a new secret is left for later
  ([`deferred.md`](deferred.md) holds the row).

## Related

- [ADR-CV-002](ADR-CV-002-oauth-in-the-bridge.md)
- [ADR-CV-025](ADR-CV-025-a-tap-on-the-phone-lets-one-refused-call-run-once.md)
- `docs/event-api.md`, "Signing in"; #623, the page secret
