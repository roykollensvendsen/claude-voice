# ADR-CV-029: An owner switches parts of the bridge off in the settings, never by changing the code

## Status

Proposed 2026-12-29 by voice-architect, on the owner's request of the same
day. Tier: risky, because it decides what may leave the tool list and what
never may. It becomes Accepted when quality has agreed it and the owner has
seen it, before any build.

## Context

The bridge ships as one whole. Every tool, watcher, route and socket is on
wherever it runs. A few pieces already have a setting, and each of them only
narrows: `[voice] dispatcher = false` drops `use_read_tool`
(`offer_read_tool` in `src/claude_voice/server.py`), and `[stalled_prompt]`
and `[stuck]` each have `enabled`. The voice's default rules are named one by
one in `DEFAULT_RULES` "so each can later be switched on or off", but no
setting does that yet.

Another owner's fork, [kelno/claude-voice](https://github.com/kelno/claude-voice),
runs the bridge in a different setup: background sessions with Remote
Control instead of tmux, Windows instead of systemd, and another issue
tracker. Its notes (`UPSTREAM.md`, "Upstream tools the fork removed or
switched off") list about thirty of our tools that it keeps in the code but
does not register. It does this with a list of names in `server.py`, and a
second list for the voice's default rules. The groups it switched off are:

- the sessions run inside the bridge (`create_session`, `send_task`,
  `session_recap`, `cancel`, `close_session`, `list_sessions`, `approve`,
  `deny`);
- the chosen session (`get_active_session`, `set_active_session`);
- the plugin tools, and `plugins_status` and `use_read_tool`;
- `org_chart`, `start_role` and `claims_list`;
- questions answered by voice (`list_pending_approvals`, `answer_question`);
- the voice mailbox (`list_replies`);
- `refresh_session_summary`.

It keeps some background work off by passing it no file: the sessions file,
the refused-call queue, the claims socket and the local port. It turns our
Stop hook and our skills off in its repository's own settings. The fork is
630 commits ahead of our main, and none of them is equal to one of ours, so
every resync redoes these edits by hand. Our fixes reach it late.

Most of those choices suit that setup, and each one narrows what the bridge
offers. A few of the fork's changes do the opposite and widen access. These
are a board served without a key, the bridge handling the owner's own
sessions as if it had started them, messages marked as not destructive, and
folders opened outside the root. They are not part of this record.

Every tool reaches a client through one function, `titles.titled`, which
already refuses a tool that has no title. That gives one place where a tool
can be left out.

Sessions start in three ways today: in a window, in tmux when no desktop is
reachable, or with `claude --bg` (`[sessions] launch`,
`src/claude_voice/launch.py`). Roles always start in tmux, and recovery
after a crash reads tmux and the sessions file (ADR-CV-019). The bridge
restarts itself through systemd (`updater.py`).

The Stop hook and the skills in `.claude/` serve sessions that work on this
repository, not the bridge. Claude Code's own local settings and skill
overrides already let anyone turn them off without changing our code.

## Options considered

- **Do nothing.** Each fork keeps patching. Every choice an owner makes then
  costs a merge at each resync, and our fixes reach them late. Not taken.
- **A switch for each tool.** This is the most precise. But a tool switched
  off while its partner stays on breaks a pair: a request without its
  confirm, or a question listed with no way to answer it. Not taken; a group
  of tools that belong together is the unit.
- **Ready-made profiles, such as "minimal" and "full".** Fewer choices. But
  an owner who differs from a profile by one group is back to patching. Not
  taken now. A profile can come later as a named list of groups.
- **A setting that can switch groups on as well as off, or change a limit.**
  The settings file would then become a way past a safeguard. Not taken.
- **Groups switched off by one list in the settings.** This is the option
  taken.
- **For sessions, more branches in today's start code.** This is where
  background, Windows and tmux recovery would tangle. Not taken.
- **For sessions, one way in that each launcher fills.** This is the option
  taken, as the second step.
- **Extras for one setup, such as another tracker, in the core behind a
  switch.** The core would grow for each owner. Not taken: extras are
  plugins.

## Decision

The settings file gets `[features] off = [...]`, a list of group names. Only
switching off can be written there. A name the bridge does not know stops it
at start, with the known names listed. Each group is written once, in a data
file beside `tool_titles.toml`, with its tools, its lines in the voice's
instructions, its background watchers, its routes and its sockets. When a
group is off, `titles.titled` leaves its tools out, the instructions leave
its lines out, and its watchers and sockets never start. Its routes answer
that the group is switched off. `health` and `check_dependencies` name the
groups that are off. A change takes effect at the next bridge start, so the
tool list never changes under a running call. Today's switches keep working
and mean the same as naming their group. Sessions start through one launcher
seam, with tmux as the default. Extras that serve one setup are plugins.

### The first groups

These come from what the fork switched off.

| Group | What goes when it is off |
|---|---|
| `inner_sessions` | the sessions run inside the bridge: `create_session`, `send_task`, `session_recap`, `cancel`, `close_session`, `list_sessions`, `approve`, `deny` |
| `chosen_session` | `get_active_session`, `set_active_session`; the phone page's chosen-session routes refuse |
| `plugins` | every plugin tool, `plugin_restart`, developer mode, approving a plugin by voice, `plugins_status`, `use_read_tool`; no plugin is started |
| `org` | `org_chart` and its hints; `roles` goes with it |
| `roles` | `start_role`, `claims_list`, the claims socket, the worker cap, and the notices to a programme's manager (idle builders, questions left waiting, stuck sessions) |
| `questions` | `list_pending_approvals`, `answer_question` and the voice rule that names them; a question then waits on the screen, as it does without the phone |
| `mailbox` | `list_replies`; the mailbox keeps no reply |
| `refused` | the refused-call queue, its socket and its route; a refused call stays refused |

The table grows only with what the core already has.

### What a switch may never do

- **It only switches off.** No key in `[features]` switches on a group that
  is off by default, widens a path or a list of hosts, lengthens a time, or
  weakens a check. A setting that loosens something is a key of its own,
  with its own record, as `[refused] yes_from_phone` is.
- **Safeguards are not groups.** These are: signing in (OAuth, the page
  secret, the lockouts), the spoken yes before a risky action (ADR-CV-003),
  the yes the hub signs (ADR-CV-018), the shipped permission rules and
  guards, the session root, and the call log. None of them is in the table.
  Naming one in `off` stops the bridge, with words saying that it is a
  safeguard and cannot be switched off.
- **A group goes whole.** A step that checks something stays in the same
  group as the action it checks. No group holds a confirm without its
  request, or a request without its confirm. The `wait_for_yes` rule stays
  while any tool that asks for a yes is registered.
- **Off means gone, never let through.** A call, route or socket of a group
  that is off is refused. Nothing falls back to a weaker path in its place.
- **Other groups are unchanged.** An off group changes nothing in another
  group except that a pointer to it goes. Text that names an off tool goes
  with its group.

### Sessions: one way in, several launchers

A launcher starts a session in a folder under a name. It also stops it, says
whether it still runs, lists what it started for recovery, and says what it
can do: open a terminal, outlive a bridge restart, and carry Remote Control.
tmux stays the default, and recovery (ADR-CV-019) runs on it alone. The
window and the background launchers move behind the same seam. A launcher
for Remote Control alone or for Windows can sit beside them. Whoever needs
one builds it, with its own tests in a CI job of its own. When the chosen
launcher cannot bring sessions back, recovery says so plainly. Roles start
through the same seam, and their start lock and pinned model do not change.

A launcher decides where a session runs, never what it may do. The
permission mode, the allowed tools, the root and the session's settings come
from the bridge as today. A test checks that each launcher passes them on
unchanged.

How the bridge restarts itself, which is systemd today, is a second seam. It
is left for later in [`deferred.md`](deferred.md).

### Extras are plugins

A feature that one setup needs, such as another tracker or one household's
devices, is a plugin under ADR-CV-016 and ADR-CV-020. It is not a group in
the core.

### Order

The feature table comes first, because it is the smallest step with the
largest gain. Its first pull request adds the table, the loader and the
leaving-out in `titles.titled`, with one group: `plugins`. The other groups
follow one pull request each. The launcher seam comes after all of them.

## Weak spots and what limits them

- **Something other than the owner edits the settings file.** It can only
  remove things. At worst the voice loses tools, and `health` says which
  ones. The file is the owner's already.
- **A new tool is added without a group.** A test fails unless every
  registered tool belongs to exactly one group, or to the core.
- **A route or watcher keeps running when its group is off.** For each group,
  a test builds the bridge with it off. It checks that the tool list lacks
  the group's tools, the instructions name none of them, its routes refuse,
  and its watchers and sockets did not start.
- **Switching off weakens a safeguard by the way.** One test builds the
  bridge with every group off and runs the safeguard tests unchanged.
- **A launcher drops a permission setting.** The launcher test above.

## Consequences

- An owner like the fork's can replace most of its patches with one line in
  the settings. Resyncs get smaller, and our fixes reach the fork sooner.
- The voice's tool list shrinks to what the owner uses, which helps the model
  pick the right tool.
- Worse: one more table to keep current. Every new tool needs a group, so a
  pull request that adds a tool touches it.
- Worse: the tests cover all on, each group off by itself, and all off. Other
  combinations are not run, so one of them could break unseen.
- Worse: the suite builds the bridge once more for each group, which adds to
  its time.
- The fork's changes that widen access stay its own. They may be looked at
  again together with a design for the owner's confirmation by passkey,
  which would be a record of its own.

## Related

- [ADR-CV-003](ADR-CV-003-risky-actions-wait-for-a-spoken-yes.md)
- [ADR-CV-016](ADR-CV-016-a-plugin-is-installed-from-its-own-manifest.md)
- [ADR-CV-018](ADR-CV-018-a-paired-machine-powers-off-only-on-a-yes-the-hub-signed.md)
- [ADR-CV-019](ADR-CV-019-sessions-live-in-tmux-and-a-private-file-lists-them.md)
- [ADR-CV-020](ADR-CV-020-a-plugins-tools-come-from-its-manifest-and-wait-alone.md)
- [ADR-CV-026](ADR-CV-026-the-server-builder-is-split-by-moves-one-step-at-a-time.md):
  the split builder makes leaving a group out simpler
- kelno/claude-voice, `UPSTREAM.md` and `UPSTREAM-CANDIDATES.md`, where the
  groups and the launcher idea come from

## Changes after the first review

Quality's first review, at 41b4fa1c on 2026-12-29, asked for these. Where
they differ from the text above, they win.

1. **Today's switches are finer switches inside a group.** The sentence
   "Today's switches keep working and mean the same as naming their group"
   is withdrawn. Each older key goes on narrowing within its group, as it
   does now:
   - `[voice] dispatcher = false` drops `use_read_tool` alone. It is part of
     `plugins`, and the rest of that group stays on.
   - The watch for a question left waiting (`[stalled_prompt]`) and the
     watch for a stuck session (`[stuck]`) tell the voice about every
     session, in a programme or not. That part is core, not `roles`. Only
     their notices to a programme's manager belong to `roles`.
2. **Off wins over every other key.** No older key or listing brings back
   any part of a group that is off. That covers `[stalled_prompt] enabled =
   true`, `[stuck] enabled = true`, `[voice] dispatcher = true` and a plugin
   named in the plugin settings. A test sets each of these to on with its
   group off, and finds the group still gone.
3. **`[features]` takes one key, `off`, a list of strings.** Any other key,
   a later `on` or a typo such as `of`, stops the bridge at start and names
   the key. So does an `off` that is not a list of strings. A test covers
   each case.
4. **The safeguards are one closed list, kept in code.** A test checks that
   no group's tools, routes, sockets, watchers or rule lines meet it. The
   list is:
   - signing in: OAuth, the page secret and the lockouts;
   - the spoken yes before a risky action (ADR-CV-003);
   - the yes the hub signs (ADR-CV-018);
   - pairing a machine, and the hub's refusal of a machine whose tool list
     changed until it is approved again;
   - approving a plugin by typing its name, and the check of its manifest
     (ADR-CV-016, ADR-CV-020);
   - the refusal to run on per-token billing unless the person chose it
     with a setting of its own;
   - the shipped permission rules and guards;
   - the session root;
   - the call log.

   Switching `plugins` off removes plugins, never the approval they need to
   come back.
5. **Questions off fall back to the terminal's own prompt.** With
   `questions` off, a permission request from the phone hook is left to the
   prompt in the session's own terminal. It is never allowed in its place.
   The group's off test checks this.
6. **Roles off means no role can start.** With `roles` off, every path that
   can start a role is gone: the voice, the phone page and every route. The
   group's off test tries each one and finds none that starts a role.
7. **A switched-off route answers only after sign-in.** It answers "switched
   off" only once the sign-in check has passed, so a caller who is not
   signed in learns nothing about the settings. A refused call of an off
   group goes to the call log like any other refusal.
8. **Remote Control is a setting of its own.** Carrying Remote Control
   widens who can reach a session. So it is never a side effect of choosing
   a launcher. It stays the `[sessions] remote_control` setting, with its
   own default, and this record does not change it. A launcher carries
   Remote Control only when that setting says so. The launcher test checks
   that a launcher never adds it.
9. **Where the owner's seeing is recorded.** The manager notes on the pull
   request, with the date, that the owner has seen the record. That note,
   with quality's agreement, makes the record Accepted.
