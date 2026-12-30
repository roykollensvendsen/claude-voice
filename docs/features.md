# Switching parts of the bridge off

An owner who does not use a part of the bridge can switch it off in the settings file,
`~/.config/claude-voice/config.toml`. The decision behind it is ADR-CV-029.

```toml
[features]
off = ["plugins"]
```

A change takes effect at the bridge's next start. `health` and `check_dependencies` name
the groups that are off, so a tool the voice no longer has is explained.

## Only switching off

`off` names groups, and nothing else can be written under `[features]`. The bridge stops at
start, saying why, when:

- `off` is not a list of names;
- another key is written there, such as `on` or a typo like `of`;
- a name in `off` is no group, and the message then lists the groups;
- a name in `off` is a safeguard.

A group that is off is gone whole. No other setting brings a part of it back.

## The groups

Each group is written once, in `src/claude_voice/features.toml`: its tools, and later its
lines in the voice's rules, its routes, its sockets and its background watchers. Every
tool the bridge offers is in exactly one group or in the core, which no setting switches
off. A test fails when a new tool is in neither.

| group | what goes |
|-------|-----------|
| `plugins` | Every plugin, and the tools around them: `plugins_status`, `use_read_tool`, `plugin_restart`, developer mode, and approving a changed plugin by voice. No plugin starts, even one the settings list, and none starts again by a restart or a typed approval. |
| `refused` | The owner's queue of refused calls: no queue is kept, the hook's record socket never opens, and the page's `/api/v1/refused` routes answer that they are switched off. A refused call stays refused; the permission rules that refuse it are a safeguard. |
| `questions` | A session's question to the owner: `list_pending_approvals`, `answer_question` and the voice's rule for answering. The bridge holds no question, so the phone hook steps aside and the terminal asks. An approval is not a question and still reaches the phone. The spoken yes before a risky action is a safeguard and stays. |
| `roles` | Sessions the bridge starts for a programme's roles: `start_role`, `claims_list`, the page's role routes, the claims door, and the watchers of roles. No role starts by any path, whether `start_role`, the page, a resume or `cv up`. No session placed as a manager is told of a waiting question, an idle builder or a stuck session; the voice still is. A session started by hand or with `create_session` is not a role, and still starts. With roles off, `[sessions] max_workers` has no effect: it limits only builder roles. |
| `org` | The org chart as the voice and the page see it: `org_chart`, the voice's rule to call it, and the page's `/api/v1/org` routes. A role is placed by the chart, so switching `org` off switches `roles` off too; `roles` off alone keeps the chart. |
| `mailbox` | The replies sessions send back to the voice: `list_replies` is not offered and no reply is kept, so `whats_new` and the session tools carry none. A reply still shows on the phone page's stream. |
| `inner_sessions` | The sessions run inside the bridge: `create_session`, `attach_conversation`, `send_task`, `session_recap`, `list_sessions`, `cancel`, `close_session`, `approve` and `deny`, and the voice's lines on how to use them. Sessions in a terminal or the desktop app stay: they are still listed, read, messaged and asked. |
| `chosen_session` | The one session the owner picks to talk to: `get_active_session`, `set_active_session` and the phone page's `/api/v1/active`. A choice kept from before is never read, so the page's list names none and a summary asks which session. |

More groups come in later steps of ADR-CV-029.

## A route that is switched off

A web route of a group that is off answers 404 with
`{"error": "... is switched off in the settings ...", "switched_off": "<group>"}`.
It answers so only once the caller has signed in, as any change on the page must. A caller who
has not signed in gets the usual `sign in first`, and learns nothing about the settings. Each
refused request leaves one line in the call log, with the method and path as its tool, `page`
as its source and `refused` as its outcome.

## The safeguards

These can never be switched off. They are a closed list in `src/claude_voice/features.py`,
not in the data file, and a test checks that no group holds a part of one. Naming one in
`off` stops the bridge, saying it is a safeguard.

- `sign_in`: signing in, with OAuth, the page secret and the lockouts
- `spoken_yes`: the spoken yes before a risky action (ADR-CV-003)
- `hub_yes`: the yes the hub signs (ADR-CV-018)
- `pairing`: pairing a machine, and refusing one whose tool list changed
- `plugin_approval`: approving a plugin by typing its name, and the manifest check
- `billing`: refusing per-token billing unless a setting of its own chose it
- `permission_rules`: the shipped permission rules and guards
- `session_root`: the session root
- `call_log`: the call log

With `plugins` off, approving a plugin by typing its name still works. The approval waits
until the group is on again.
