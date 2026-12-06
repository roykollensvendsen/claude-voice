# Bringing sessions back

When the desktop session ends, every Claude Code session in a terminal window
ends with it. Sessions in tmux keep running. The decision behind this page is
[ADR-CV-019](../decisions/ADR-CV-019-sessions-live-in-tmux-and-a-private-file-lists-them.md).

## The sessions file

The bridge keeps one row per role in `~/.local/state/claude-voice/sessions.toml`.
Only its owner can read it, because it names conversations.

| Field | Holds |
|---|---|
| `organisation` | the programme the session belongs to in the org chart, or `solo` |
| `role` | the session's name |
| `folder` | the folder it works in |
| `conversation` | the Claude Code conversation it runs, which `claude --resume` takes |
| `tmux` | its tmux pane, as Claude Code writes it, or empty when it is not in tmux |
| `last_seen` | when the bridge last saw it running, in UTC |
| `state` | `running`; `ended` when it left while its tmux server ran; `lost` when its tmux server or the machine went with it |
| `kind` | `tmux`, or `window` for a session in a plain terminal window, which is never `lost` |
| `checked` | `yes` only while the bridge itself saw Claude Code's own program, started when the session says, working in a folder the org chart knows |
| `why` | when not checked, why not |

The bridge writes it as it looks at the running sessions, every few seconds.
A session that starts, changes its name or begins a new conversation is written
at the next look. A conversation is listed under one role only, so a renamed
session moves to its new row. A row stays when its session ends: that is the
row recovery needs.

Only sessions in a terminal are listed. The bridge's own background helpers are
not roles.

## `cv`

`cv` reads the sessions file. It is installed with the bridge, and works the
same over SSH, for example from a phone.

<!-- not run: it reads the owner's own sessions -->
```
cv ls
cv peek manager
cv peek voice/manager
```

- `cv ls` prints one line per role, under 40 characters, so it fits a phone:
  its organisation, its role, and `busy`, `idle`, `needs you` or `gone`.
  `gone` means no running session has that conversation.
- `cv peek <role>` prints the last 20 lines of the role's tmux pane, without
  attaching to it and without typing anything into it. A role whose name is
  used in two organisations is named as `<organisation>/<role>`.

Both say what to do when they cannot answer, such as when the role is gone or
not in tmux.

## Bringing a role back: `cv up`

<!-- not run: it starts one of the owner's own roles -->
```
cv up builder
```

`cv up <role>` brings back a role that the bridge's `start_role` started in the
background, once its session has ended. It runs `claude --bg --resume <id>` in
the role's folder, with no other flag and no first message. Claude Code then
wakes the role's own session with the options `start_role` gave it: its name,
settings and model. Given any other flag, Claude Code would start a copy
instead. Open the role with `claude attach <name>`, or follow it with `cv ls`
and `cv peek`.

It refuses, and says why, when:

- the role is retired, unknown, misses something it needs, or its settings
  file is refused, the same checks `start_role` makes;
- the bridge has no record of starting the role, or the record does not name
  that role's own name, a conversation and the role's folder;
- the role's settings are not those it started with. `start_role` keeps a
  fingerprint of them in the role's record, and a role started before that
  has none. Start it fresh with `start_role`;
- the model in the bridge settings, `[sessions] model`, is not the one the
  role started on. `start_role` keeps that model in the role's record, or that
  none was chosen. A role started before model pins has no such entry, so
  each role is started fresh once after the change;
- the role's folder does not yet refuse sessions writing the bridge's records.
  Run `claude-voice permissions` first;
- the conversation was not held in the role's folder;
- the conversation, or a session of the role's name, is running, by the
  bridge's list or by `claude agents --json`;
- `claude agents --json` fails or gives an answer it cannot read, since then
  it cannot tell whether the role runs;
- `claude agents --json --all` does not list the conversation as a background
  session of the role's name. A role started in a terminal window is such a
  case: it has no saved options, so it would come back without its settings.
  Start it again with `start_role`;
- another `cv up` or `start_role` of the same role is under way;
- the role is a builder, and the worker cap in the bridge settings,
  `[sessions] max_workers`, is reached. A manager or any other role that does
  not build wakes even at the cap. `cv up` reads the same org files as the
  bridge to tell them apart, and a role no org file places counts as a builder.
  It cannot tell which running sessions coordinate, as the bridge can. So it
  counts every Claude Code session against the cap, which errs on the safe side.

On Windows there is no lock that keeps two starts of one role apart. Roles
start only on Linux and macOS, so the lock is left out there.

If Claude Code starts a copy of the conversation instead, `cv up` says so,
with the copy's id and the `claude stop` command for it.

What `cv up` cannot check: the settings and model Claude Code saved for the
session itself. Claude Code does not show them, so `cv up` trusts that it
saved what `start_role` gave it. This was seen with Claude Code 2.1.335. When the role is not
seen running within 30 seconds, it says so and points at `cv peek`.

## After a crash: `cv up --all`

<!-- not run: it starts the owner's own sessions -->
```
cv up --all
```

`cv up --all` brings back every row marked `lost` in one go. Each is resumed
in a new tmux session, in its own folder, under its own name:

<!-- not run: an example of the command it builds -->
```
tmux new-session -d -s <name> -c <folder> -- claude --resume <id> -n <name> --model <model>
```

It gives no permission mode, so Claude Code's own settings for that folder
decide. A role the bridge started also gets `--settings` with the exact
settings it started with, so it never comes back with wider rights. They come
from the bridge's record of the role, which no session may write, and must
match the hash kept beside them. A role whose record has no settings, whose
settings changed, or that was started again on another conversation is not
brought back; start it again with `start_role`. Managers come back first, then
the oldest. It prints one line: how
many came back, and each one that did not, with the reason.

It brings back only a row that:

- the bridge marked `checked`. A row a session could have written itself is
  never trusted;
- is not on the owner's skip list;
- has a name tmux takes, with no `:` or `.`;
- still has its conversation, held in its folder;
- is not running already, by the bridge's list and by `claude agents --json`.
  When that list can't be read, nothing starts;
- has a free tmux name, and fits under the worker cap.

Nothing is restored when `[sessions] model` is not set. A session counts as
back only when it runs the same conversation under the same name, at its
prompt. One waiting on a trust screen is named, with `cv peek` to look.

Two settings, in the bridge settings file:

<!-- not run: an example of the owner's settings -->
```toml
[recovery]
skip = ["old-lane"]  # sessions retired on purpose; never brought back
home = false         # whether a session in the home folder may be checked
```

`cv up --all` runs only when the owner types it. Nothing brings sessions back
by itself.

When lost sessions run their same conversation again, however they were
brought back, the voice hears it once on `whats_new` as `sessions_back`, in
one line naming them.

## Holding an issue: `cv claim` and `cv release`

```
cv claim owner/repo 614 --file src/claude_voice/claims.py
cv release owner/repo 614
```

A role the bridge started runs these in its own terminal. `cv claim` holds the
issue for that role, so no other role builds it at the same time. Each
`--file` names a file the work expects to touch. It is only a note: two roles
may name the same file. `cv release` lets the issue go again.

The bridge names the holder by the role it started, never by anything typed.
A terminal the bridge did not start as a role is refused. When the bridge is
not running, both say so.

```
cv free owner/repo 614 --reason "the role that held it has ended"
```

A manager frees any role's claim with `cv free`, for a role that ended or moved
on. It works only from a role the bridge started whose role the org file codes
`manager`. The reason is logged with the manager's name.

A role brought back with `cv up` runs as a new process. On its next claim call,
the bridge binds the role to that process, but only when every check holds:

- the process the bridge recorded for the role has ended;
- the new process is Claude Code, resuming the role's own conversation with
  exactly the arguments `cv up` gives it, in the role's own folder;
- Claude Code keeps that conversation as a background session of the role's
  name;
- it started after the recorded process, measured by the clock across a reboot;
- no other process passes the same checks.

Each check reads the kernel or Claude Code's own list, never a file a session
writes. If two processes pass, none is bound, and the role's manager hears it
once. A role brought back with `cv up --all` runs in a terminal, not in the
background, so it is not bound.

When a role is not bound, its `cv claim` and `cv release` are refused. Start
it fresh with `start_role`, or leave the claim to lapse: it lapses once the
role has shown no movement for two hours. A manager can free it sooner with
`cv free`.
