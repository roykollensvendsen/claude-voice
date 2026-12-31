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

## Changes after the fork's reply

The fork's owner answered on #697 on 2026-12-29. These follow from that
answer and from what the first group pull requests built. Each one is
something the core already has, so the table may take it. Where they differ
from the text above, they win.

10. **Questions keep their routes.** The routes through which a session's
    hook opens a question, waits for its answer and closes it belong to
    `questions`: `/api/v1/prompts`, with its `wait`, `close` and answer
    routes. They have been in no group so far. With `questions` off they
    answer that the group is switched off, and the hook steps aside to the
    session's own prompt, as point 5 says. So an owner who keeps
    `questions` keeps these routes, whatever else is off.
11. **A new group, `page`: the phone page and its views.** It holds the
    page itself (`/ui`, and `/` that leads to it), and the routes only the
    page and its views use: `/api/v1/sessions` with its `output`,
    `pending`, `prs`, `detail` and `focus` routes, and `/api/v1/whoami`,
    `/api/v1/events`, `/api/v1/settings`, `/api/v1/doctor`,
    `/api/v1/usage`, `/api/v1/update` and `/api/v1/update/changes`,
    `/api/v1/health/software`, `/api/v1/work`, `/api/v1/bridge`, the
    `/api/v1/activity` routes and the `/api/v1/calls` routes. A route
    another group already holds stays in that group. So the routes of
    `chosen_session`, `roles`, `org`, `refused` and `questions` go with
    their own group, not with `page`.
    - **Signing in stays outside.** `/api/v1/signin`, `/api/v1/signout`,
      the OAuth routes and the consent page are parts of a safeguard, and
      no group holds them. With `page` off they still answer, and a signed-in
      page cookie can reach only the routes that are still on.
    - **The call log stays.** The `/api/v1/calls` routes only show the log.
      With `page` off the bridge keeps writing it, as the safeguard says.
    - **A route the build finds in use elsewhere stays out.** Before `page`
      is built, each route above is checked for a caller other than the
      page, such as a hook or the companion app. A route with one leaves
      this list, and the pull request says where it went.
12. **A new group, `summaries`.** It holds `refresh_session_summary`, which
    asks a model for a summary, and the page's route for one,
    `/api/v1/sessions/{session}/summary`. It also holds any watcher that
    makes summaries without being asked, and the build lists each one. The
    tool leaves `[core]`. With `summaries` off, no fresh summary is made and
    no model is asked. Views show whatever summary they already hold.
13. **The sessions file is not a group.** The fork named "the sessions file"
    among what it switches off. If that is the recovery file of ADR-CV-019,
    it belongs to the launcher, not to a group. A launcher that can bring
    sessions back writes it, and one that cannot writes none and says so.
    Until the launcher seam is built, tmux writes it as today. The fork is
    asked to confirm which file it meant. A different file gets its own
    answer.
14. **The local port is not a group.** The HTTP listener carries the public
    address, signing in, the page, the hooks' questions and the refused
    queue. Switching it off changes how the bridge is reached, not which
    parts it offers, and it would leave safeguards with no path. It is left
    for later in [`deferred.md`](deferred.md). If it comes, it is a key of
    its own with its own record.
15. **A question with nowhere to go stops the bridge.** A launcher says
    whether its sessions have a terminal. With `questions` off and a
    launcher whose sessions have none, a permission request would reach
    nobody. That combination stops the bridge at start, and the words name
    both. With `questions` on, such a request reaches the phone as today.
    The test of the launcher seam covers this.
16. **What the launcher seam also does.** The fork resumes sessions more
    often than it starts them, renames them, and sees starts that wait on a
    question before the session begins. So the seam also resumes a session
    and renames one. It also says when a start waits on a question, such as
    whether to trust a folder. The bridge then tells the voice that the
    start is waiting and why. It never answers that question itself.

## Changes after the review of points 10 to 16

Quality's review, at e17b0c8f on 2026-12-31, asked for these. Where they
differ from the text above, they win.

17. **The prompt routes stay outside every group. Point 10 is withdrawn.**
    The hook opens two kinds of prompt through `/api/v1/prompts`: a
    question and an approval. Batch 23b (#704) recorded a departure from
    point 5, which the manager agreed. With `questions` off, an approval is
    not a question, so it is still held for the phone. That is the safer
    choice, because the phone still sees every permission box. Point 10
    would have taken approvals off the phone with the routes, and so it is
    withdrawn. The routes belong to no group. With `questions` off they
    refuse only a question, as they do today, and the hook then steps aside
    to the session's own prompt. An approval is held for the phone as
    before. Test: with `questions` off, an approval still reaches the phone
    and waits there, and a question does not.
18. **A prompt is held only while something can answer it.** A question
    can be answered on the page, or by voice through `questions`. An
    approval can be answered only on the page, because the voice never
    answers a box that a session's hook holds. So the bridge holds a
    question only while `questions` is on. It holds an approval only while
    `page` is on. When nothing can answer a kind, the routes tell the hook
    not to wait, and the hook steps aside to the session's own prompt, as
    with `questions` off. With `page` off and `questions` on, questions
    are answered by voice alone, and approvals go to the terminal. Test:
    with `page` off, an approval is not held, and a question is held and
    can be answered by voice.
19. **Point 15 covers every kind.** If the groups that are off leave a
    kind of prompt with nothing to answer it, and the launcher's sessions
    have no terminal, the bridge stops at start. That holds for a question
    with `questions` off, and for an approval with `page` off. The words
    name the groups and the kind of prompt that would reach nobody.
20. **The callers the in-use check looks for.** Before `page` is built,
    each route in point 11 is checked for these callers: the phone hook,
    the session hook, the companion app, the `check` and `update` commands
    of the command line, and the clients the event API documents. The pull
    request lists what it found for each caller, and where any route went.
