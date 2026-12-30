# Apps that may sign in from outside

The bridge's public address lets an app sign in with OAuth. The settings file's `[connect]`
table names the apps that may (ADR-CV-030). With no table, the one app is `claude`.

```toml
[connect]
apps = ["claude", "loopback", "notes"]

[[connect.app]]
name = "notes"
redirect = "https://notes.example.invalid/oauth/callback"
```

An app is judged by its return address, character for character. A domain match on another
path is not the same address.

| App | Return address |
| --- | --- |
| `claude` | `https://claude.ai/api/mcp/auth_callback`, the one Anthropic documents for its hosted apps |
| `loopback` | `localhost`, `127.0.0.1` or `[::1]` on any port, and only for a sign-up from this computer |
| your own | the `redirect` of its `[[connect.app]]`, a whole `https` address |

`loopback` is off unless `apps` names it. It is for tools such as Claude Code that return to a
port on this computer. A sign-up through the public address never counts as from this computer,
even when it names a loopback address.

A sign-up counts as from this computer only when its connection comes from a loopback address
and carries no `X-Forwarded-For`. This trusts that Tailscale adds `X-Forwarded-For` to every
request it forwards, through Funnel and `tailscale serve` alike. Tailscale connects from this
computer, so a forwarded request without that header would count as from here. Any other proxy
put in front of the bridge must add the header too, or `loopback` must stay off.

`apps = []` lets no outside app in. A defined app that `apps` does not name is not allowed.

The bridge stops at start, with the reason, on any of these:

- a name in `apps` that is empty or not an app;
- a `[[connect.app]]` that takes a built-in name, or has no name;
- a `redirect` that is missing or not a whole `https` address;
- a `from` that is not a list of address ranges, or a `from_mode` other than `report` or `enforce`;
- any other key.

## Report first

For now nothing is refused. A sign-up or a sign-in the list would refuse is logged as "would be
refused (report only)", with the app's name, cut to 60 characters, and the return address's
host. The log never carries a client id. The bridge logs the allowed apps once at start.

`from` and `from_mode` are read and checked, but not used yet.
