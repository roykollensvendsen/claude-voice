# ADR-CV-031: Each working session runs as a system user of its own

## Status

Proposed 2026-12-30 by voice-architect, on the manager's request of the same
day, for #640. Tier: risky, because it changes who every session runs as.
It becomes Accepted when quality has agreed it and the owner has seen it,
before any build. The manager notes the owner's seeing on the pull request,
with the date.

## Context

Every session the bridge starts runs as the owner's own system user. The
deny rules, the session hook and the push guard keep a session away from
the owner's secrets, the bridge's settings and store, and other sessions'
folders. They read command text and tool input. So they catch slips well,
but the system itself enforces none of it: whatever a session can start
from a shell runs with all of the owner's rights.

The docs name the same limit in several places, and each points here:

- `docs/event-api.md` and `page_secret.py`: no session may make or read the
  page secret, and only text rules stop it.
- `session_hook.py`: the check that refuses `page-secret new`.
- `docs/permissions.md`: the OpenCode floor, and the bridge's store, which a
  program started from the shell can still change.

Today's session also reaches the bridge the way the owner does. The phone
hook reads the bridge's own token from the bridge's settings, and the
hook's records go to a socket in the owner's private runtime folder.
That folder is checked to be the owner's own, and the far end is checked to
be the bridge's process. But a session is the owner, so both checks pass
for it too.

Sessions live in tmux (ADR-CV-019), and the bridge drives them there: it
starts them, reads their screens and sends them keys. Claude Code keeps
each session's conversation under the home folder of the user it runs as.
Sessions also message each other through Claude Code's own channel, which
is private to one system user.

## Options considered

- **Do nothing.** The text rules stay the only wall. Each new way round them
  is found and patched after the fact. Not taken.
- **A container or sandbox per session.** It is strong, but it changes how
  every tool, clone and build runs at once. It also needs a runtime that the
  owner does not run today. Not taken now. It can come later, on top of
  separate users.
- **One shared system user for every working session.** It keeps the owner,
  the bridge and their secrets out of reach with one login and one set of
  folders. Sessions still reach each other's folders. This is step one of
  the decision below, not the end of it.
- **A system user for each role.** Each role's folders, login and push right
  are its own, so one session cannot change another's work. This is the
  decision, reached in steps.
- **Move the manager too, at once.** The manager runs the steps the owner
  approved. Those need the owner's rights, so it would stop working.
  Not taken in this record. The manager stays the owner's user until a later
  record moves the owner's steps into the bridge.

## Decision

1. **Who moves.** Every session the bridge starts for a role runs as a
   system user of its own, except the manager. Sessions the owner starts by
   hand are not changed. This holds only on Linux.
   Elsewhere nothing changes, and `health` says so.
2. **Users are made by the owner, never by a session.** `claude-voice
   users plan` prints what it would create: the users, their group, their
   folders and the one rule that lets the bridge start a session as them. It
   changes nothing. The owner runs the printed step by hand, with
   administrator rights, once. Removing is the same, through `claude-voice
   users plan --remove`. No session can run either step, and the bridge
   never asks for administrator rights itself.
3. **Names come from the bridge's own record.** A user is named `cv-` and a
   short number, never by the role's text, because role names can be long or
   reused. The mapping from user to role is kept in the bridge's store,
   which only the owner can write. It is never kept in a file that a session
   can write (the same rule as for the ids that bring a role back).
4. **What a session's user can reach.**
   - It has its own home, and in it the session's own clones and worktrees.
   - Its home is readable by the owner's group, and by no other session's
     user. So the bridge can read a session's conversation and screen, and
     one session cannot read or change another's.
   - It cannot read or write the owner's home, the bridge's checkout, its
     settings, its store, the page secret or the owner's logins. File
     permissions enforce this, not rules on text.
5. **Logins.** Each session's user has its own Claude Code login, made once
   by the owner for that user. It has its own push right too, limited to the
   repositories that role works in. The owner makes each one, as with
   every secret. A builder's push right reaches only its own repository, so
   the push guard's rule "a builder stays in its own repository" is then
   enforced by the code host as well.
6. **How a session reaches the bridge.** The bridge opens one socket for
   sessions, in a folder that only the bridge's user and the sessions' group
   can enter. On each connection the bridge reads the user of the process at
   the other end from the system itself, and looks that user up in its own
   record (point 3). The hook's call records, the phone hook's questions and
   a role's claims all go through this socket. A session no longer needs the
   bridge's token, and its user cannot read it.
7. **tmux.** Each session's tmux runs as its own user. The bridge starts it
   through the one rule from point 2, which lets the bridge's user run tmux,
   and nothing else, as the sessions' users. It reads screens and sends keys
   the same way. The sessions file of ADR-CV-019 gains the user for each row.
8. **Messages between sessions.** Claude Code's own channel is kept per
   system user, and the bridge cannot rely on it to cross from one to
   another. Messages between a role and its manager
   go through the bridge instead, which knows each end by point 6. The first
   build proves that a manager's message reaches a worker and a worker's
   answer reaches the manager, before any role moves.
9. **The text rules stay.** The deny rules, the session hook and the push
   guard keep working as they do. They are a second wall and still catch a
   slip early, with words that say why. Where a rule becomes one the system
   enforces anyway, its text says so.
10. **In steps, each proven before the next.**
    1. One reviewer role moves alone. The tests in this record pass on the
       owner's own computer, and a week of real use shows nothing unexpected.
    2. All reviewers and architects move. Their work only reads and writes
       designs, so it needs the fewest rights.
    3. Builders move, each with a push right for its own repository.
    4. Each role gets a user of its own. Until then, steps 1 to 3 may share
       one user per kind of role.
    A setting, `[sessions] own_users`, says which steps are on. It is off
    by default, and it only ever narrows what a session may reach.

## Weak spots and what limits them

- **The manager keeps the owner's rights.** It is the one session left as
  the owner, and it runs only steps the owner said yes to. A later record
  moves those steps into the bridge, so that the manager can move too.
- **The voice connector belongs to the account.** A session signed in to the
  same Claude account may see the same connectors. A system user does not
  change what the account may call. The bridge's own checks on each tool stay
  the guard there.
- **The one start rule.** It lets the bridge's user run tmux as the
  sessions' users, and nothing more. A test reads the rule as installed and
  refuses to start any session if it allows more.
- **A wrong user in the record.** The bridge refuses a connection from a
  user it has no row for, and logs it. A test connects as an unknown user
  and finds it refused.
- **Setup by hand can drift.** `claude-voice users check` compares what is
  installed with what `users plan` would make, and `health` shows any
  difference. A role whose user is missing or wrong does not start, and the
  refusal names the check to run.
- **More logins to keep.** Each user's Claude login and push right can expire.
  `health` names the role whose login failed, and the step to make it again.

Tests, before any code: a session's user cannot read the page secret, the
bridge's settings, its store or another session's home; the bridge reads the
user at the far end of its socket and refuses an unknown one; a message
crosses from manager to worker and back; a session started as its own user
shows its screen to the bridge; the start rule allows tmux only; with
`own_users` off, nothing changes.

## Consequences

- The walls that the docs call slip guards become walls the system enforces,
  for every role that moves.
- A session's rights can be read from the system itself, not only from rules.
- Worse: the owner makes users, logins and push rights once per role or kind
  of role, and keeps them current.
- Worse: messages between sessions take a new path through the bridge.
- Worse: Linux only. Elsewhere, sessions keep running as the owner.

## Related

- #640, this record's issue
- [ADR-CV-019](ADR-CV-019-sessions-live-in-tmux-and-a-private-file-lists-them.md),
  sessions in tmux, which gains a user per row
- [ADR-CV-029](ADR-CV-029-an-owner-switches-parts-of-the-bridge-off-in-the-settings.md),
  settings that narrow and settings that loosen
- `docs/permissions.md`, "What later runs as the owner" and the push guard
