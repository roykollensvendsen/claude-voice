# ADR-CV-030: Only the apps the owner names connect to the bridge from outside

## Status

Proposed 2026-12-29 by voice-architect, on the owner's request of the same
day. Tier: risky, because it changes who can sign in. It becomes Accepted
when quality has agreed it and the owner has seen it, before any build. The
manager notes the owner's seeing on the pull request, with the date.

## Context

The bridge has a public address, so a voice app in the cloud can reach it.
ADR-CV-002 lets any app register there and start a sign-in. Only the owner's
secret on the consent page finishes one. `register_client` and `authorize`
in `src/claude_voice/oauth.py` look at no part of the app except the number
waiting. Neither checks where the sign-in's code is sent back to, which is
the app's return address.

The owner uses one app from outside, the Claude app. Every app it has
registered has used the one return address that Anthropic documents for its
connectors. The only other app ever registered was a test tool on this
computer, with a return address on loopback.

Issue #624 asks that only named voice providers reach the public address.
Each provider is named by its return address, and optionally by its
published address ranges. Every step runs in report mode first. ADR-CV-027
(sign-up closes once the owner's app is in) is that issue's step 3. One
fork's hardening branch (synt-or/claude-voice, `francois/hardening`) had the
same idea: redirect only to allowed hosts.

Anthropic publishes the fixed address ranges its connectors call from. Its
own page says that every Anthropic customer shares them, so a call from them
shows that it came through Anthropic, not which customer sent it. They
should not be the only access control. The page also says that the list does
not cover every kind of traffic, and that some calls come from addresses not
on it.

A check by address needs the address to come from the connection itself, or
from a proxy on this computer. A fix in batch 21 (fbbbe9ed, taken from
kelno/claude-voice) makes the bridge read it that way.

The settings file is already on the list of files a session may not edit
(`permissions.json`, the runs-as-owner rules). ADR-CV-029 says that a
setting which loosens something is a key of its own, with its own record.
This is that record.

## Options considered

- **Do nothing.** The secret, its lockout and ADR-CV-027 stay the only gates.
  Any app anywhere may knock. Not taken.
- **Allow by domain, any path.** This is easy to write. But any page on an
  allowed domain that forwards visitors elsewhere could pass the sign-in's
  code on. OAuth's current security advice is an exact match. Not taken.
- **Allow by the exact return address.** The sign-in's code can only go back
  to an address the owner named. This is the option taken, as the first
  gate.
- **Allow by source address alone.** The ranges are shared by every customer
  of a provider and do not cover all its traffic. They also say nothing
  about the owner's own browser, which opens the consent page from anywhere.
  Not taken as a gate on its own.
- **Source ranges as a second gate, per app, reported before enforced.**
  This is taken, off by default.
- **Hard-code the Claude app.** A second provider would then need a code
  change. Not taken: the Claude app is the default entry of a list.

## Decision

The settings file gets `[connect]`, the list of apps that may sign in from
outside. With no `[connect]` table, the list holds one entry: the Claude
app, with the return address Anthropic documents for its connectors. Adding
an app is the owner's own edit of the settings file:

```toml
[connect]
apps = ["claude"]                    # the default; [] lets no outside app in

[[connect.app]]
name = "another-voice-app"
redirect = "https://example.invalid/oauth/callback"   # exact; https only
# from = ["203.0.113.0/24"]          # optional second gate, below
# from_mode = "report"               # "report" first, then "enforce"
```

`apps` names what is allowed. It holds only names that are known: built-in
ones, such as `claude`, or one defined in a `[[connect.app]]` table. An
entry that is empty, or a name that is not known, stops the bridge at start.
So does a `redirect` that is not a whole `https` address, or an app with no
`redirect`, and so does any other key. A defined app that is not named in
`apps` is not allowed.

1. **Registering.** A new app is refused unless every return address it
   registers is, character for character, one an allowed app names. The
   refusal is logged with the app's name and the host of its return address,
   never with a whole client id (ADR-CV-027, point 6).
2. **Signing in.** `authorize` checks the return address again, against
   today's list. An app registered while it was allowed, and removed since,
   cannot start a sign-in.
3. **Removing an app ends it at once.** At start, the bridge revokes every
   token of an app whose return address is no longer allowed, and logs how
   many. Each time a token is loaded, the same check runs as well, so nothing
   from a removed app works for even one call.
4. **A test tool on loopback is not an outside app.** A return address on
   loopback is allowed only by a built-in entry, `loopback`, which is off by
   default. It matches the loopback host with any port, as OAuth allows for
   apps on the same computer. Nothing else changes for this computer or the
   tailnet. The phone page, the local port, the bearer token for this
   computer and the tailnet-only routes stay as they are.
5. **Source ranges are an optional second gate.** An app's `from` lists
   address ranges. They are checked only on the calls an app's own servers
   make: the MCP endpoint and the token endpoint. They are never checked on
   the consent page, which the owner opens in a browser from anywhere.
   `from_mode = "report"` logs a call from outside the ranges and lets it
   through. `"enforce"` refuses it. `from` is empty by default, and no ranges
   are shipped: the owner copies them from the provider's own page. Enforcing
   needs the batch-21 fix to be on main, so that the address comes only from
   the connection itself or from a proxy on this computer. Until then the
   bridge refuses to start with `from_mode = "enforce"`, and says why.
6. **The owner sees the list.** `health` and `claude-voice apps` (ADR-CV-027)
   name each allowed app, its return host and whether its ranges are
   reported or enforced.
7. **Report first.** As #624 asks, the first build logs a registration or
   sign-in that would be refused and lets it through. After a week of real
   use with nothing unexpected in the log, refusing is switched on. Revoking
   at start (point 3) comes with refusing, not before.

The gates in this record and the gates of ADR-CV-027 add up. An app must be
on the list, sign-up must be open, and the owner's secret must be typed.

## Weak spots and what limits them

- **Someone else's account on the same provider.** An allowed return
  address names an app, such as the Claude app, not a person. Another
  account of that app can still reach the consent page. The owner's secret,
  its lockout and ADR-CV-027's closed sign-up are what stop it. This record
  shrinks who can knock, from any app to the owner's chosen ones.
- **A session adds an app.** The settings file is already one a session may
  not edit, and the bridge reads it only at start. A changed list is logged
  at start.
- **A provider changes its return address.** Its sign-in is then refused
  with words naming the address that was refused and the setting to change.
  Report mode shows that before anything is refused.
- **A provider changes its ranges.** Report mode logs it first. Enforcing is
  the owner's choice for each app, and never the default.
- **An address read from the wrong place.** Enforcing is refused until the
  batch-21 fix is on main, and a test keeps it that way.
- **A token outlives the list.** The check at start, and again at each load,
  in point 3. A test removes an app and finds its access and refresh tokens
  refused on the next call.

Tests, before any code: an app with an unlisted return address is refused
at registration and at sign-in; the same address with one character changed
is refused; a domain match on another path is refused; an unknown or empty
entry stops the bridge; a removed app's tokens stop working; loopback is
refused unless `loopback` is listed; ranges are never checked on the consent
page; `enforce` before the batch-21 fix stops the bridge.

## Consequences

- With the default list, no app but the Claude app can start a sign-in from
  outside. That covers #624's first step.
- Adding another voice app is one edit to the settings and a bridge restart,
  then the sign-up window of ADR-CV-027.
- Worse: a provider that moves its return address locks the owner out from
  outside until the setting is changed. The refusal says what to change.
- Worse: the MCP Inspector, or any other test tool on this computer, needs
  `loopback` listed first.
- Worse: one more list the bridge must read right at every start.

## Related

- [ADR-CV-002](ADR-CV-002-oauth-in-the-bridge.md), which this narrows
- ADR-CV-027, sign-up closes once the owner's app is in (in batch 21)
- ADR-CV-029 (#692), a setting that loosens has a record of its own
- #624; fbbbe9ed in batch 21; synt-or/claude-voice `francois/hardening`
- Anthropic's page on its IP addresses, for the ranges and what they do not
  prove

## Changes after the first review

Quality's first review, at 2029cc4f on 2026-12-29, asked for these. Where
they differ from the text above, they win.

1. **A defined app may not take a built-in name.** A `[[connect.app]]`
   table named `claude` or `loopback`, or any other built-in name, stops the
   bridge at start and names the table. Otherwise it would quietly replace
   the built-in return address, or loopback's limits, while `apps =
   ["claude"]` still read as the default. The tests get one more case: a
   defined app with each built-in name stops the bridge.
2. **Loopback only for a registration from this computer.** With `loopback`
   listed, a loopback return address is allowed only when the registration
   itself comes from this computer, judged by the connection's own address.
   A loopback return address registered through the public address is
   refused even with `loopback` listed. A test registers one each way.
3. **The build checks the Claude app's return address.** The pull request
   that builds this quotes the built-in return address of the Claude app
   and its source, Anthropic's documentation for connectors. It also shows
   that every registration in the owner's database used that address. It
   gives this as a count, with no client ids.
4. **An app's name is quoted and cut short in the log.** An app names
   itself, so the refusal log quotes the name and keeps only its first
   characters, as ADR-CV-027's sign-up log does.
5. **The build waits for batch 21.** Batch 21 lands before any build here.
   So the start refusal of `from_mode = "enforce"` in point 5, and its weak
   spot and test, are withdrawn. In their place, the build of this record
   starts only once batch 21, with its forwarded-address fix, is on main.
6. **Which parts loosen.** The default list narrows what the bridge allows
   today, so it needs no record of the kind ADR-CV-029 means. Two parts
   loosen: listing `loopback`, and adding an app of one's own. Both are the
   owner's own edits of the settings file, and this record is their record.
