# Changelog

Every release, what changed in it, and why. Dates are the tag's date. The
format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
versions follow [semantic versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Added

- Each row in the sessions file says how its session left: `ended` on purpose, or `lost`
  with its tmux server or the machine. A row is `checked` only while the bridge itself sees
  Claude Code's own program working in a folder the org chart knows (#627).
- A terminal session's approval box stays on the voice's list once it shows on the
  laptop's screen, marked "on the screen, answer there". No phone, page or voice
  answer can reach it, since no hook is left to carry one (#628).
- `health` and `plugins_status` show each plugin's running commit and its
  checkout's commit. A plugin is flagged when its checkout has moved past the
  code it runs, or when its rules name one of its tools the bridge has not
  loaded. Each flag says what to do (#626).
- A plugin's approval keeps the commit it was given at, and when. `plugins_status`
  flags a plugin approved at newer code than it runs. Nothing that decides whether a
  plugin runs reads the commit (#626).
- The bridge's log has one line when a client opens a listen stream, naming
  the changes it asks to hear about. A second line, when the stream closes,
  counts the tool list changes sent meanwhile (#405).
- An MCP server that starts, follows, resumes and stops Claude Code sessions
  through the Claude Agent SDK, on the owner's subscription.
- Sign-in with OAuth for phone apps, and the login secret as a bearer token for
  local tools.
- Risky actions wait for a spoken approval and are refused after ten minutes.
- Sessions open elsewhere can be listed, messaged, read and searched.
- `whats_new`, a cheap delta of what happened since the last poll.
- `CLAUDE_VOICE_ACCESS_TOKEN_SECONDS` sets how long an access token lasts, for a
  bridge on a computer that sleeps: the Claude app gives a connector up after about
  an hour of failed token refreshes.
- The log is kept in `bridge.log` next to the database as well as on the console,
  with the outcome of every token refresh, so a connector that dropped while
  nobody watched can be diagnosed afterwards.
- `wait_for_session` waits, sending nothing, until a running session's turn ends
  or it needs its user, so a voice assistant can wait for a reply instead of polling.
- `claude-voice check` and `claude-voice serve`, and a user service installer.
- A session's choice box can be answered by voice while the phone hook waits on it.
  `list_pending_approvals` also lists these questions with numbered options,
  `answer_question` answers one, and `whats_new` reports a new one as `needs_answer`.
  `send_task` and `message_active_session` say, in `waiting_on`, what box a session waits on.
- `scripts/mutate.py --changed-since <ref>` runs the mutation check on only the rows
  added or changed since that commit, so a batch finds a weak test before it is pushed.
- When the quality check's mutation run is not clean, its log names each rule whose
  test never failed, instead of only the totals.
- The mutation runner's own rules have rows, run last, so its tests are proven too.
  A run killed while one of its own lines was off puts it back at the next start.
- The settings file takes `[voice] dispatcher`, true by default, and refuses any
  other value at start-up. It will turn off the voice's read-only tool reach (#405).
- `use_read_tool` lets a call already running use a plugin's read-only tool that it
  was not given, such as one from a plugin that started later. It reaches only a
  ready plugin tool that the approval and the live listing both mark read-only. It
  never reaches a bridge tool or a tool that presses. `[voice] dispatcher = false`
  leaves it out (#405).
- Health's timings, the log and the call log name a call through `use_read_tool` by
  the tool it reaches too, as `use_read_tool:weather_now`, so a slow one shows.
- A call that starts while the plugins still start is given their tools at once. They
  are listed from the bridge's own copy of each plugin's last checked listing, and
  only what the owner approved exactly so is listed. A call to one waits a few
  seconds for the plugin, then says it is starting. A missing or broken copy lists
  nothing (#405).

### Changed

- Asking a session answers the Claude app within 8 seconds, down from 10,
  counted from the start of the call with delivery included. A slower delivery
  is answered "sending", and a late answer comes as a reply. The same ask
  again, while the first still works, sends nothing twice (#405).
- The bridge itself marks its tool list as stale at once, so a client never keeps
  an old copy after a plugin starts. Until now this held only by the SDK's default (#405).
- The prompt sorting no longer sends a merge to the owner just because it is night.
  Night work is a standing rule, so line 15 of the fixed list is retired.
- The agent protocol's version 1 descriptions speak of the owner by role, and as they.
  Only description words changed, by a re-pin that the tests prove from git (#606).
- The prompt sorting sends a merge made through GitHub's API to the owner, as it does for `gh pr merge`.
- The plugin template's guide gives the sentence that ends a yes-or-no question, so the voice
  waits for the owner's answer in a new plugin too (#423).
- The owner's ask waivers may now name `Bash(gh issue comment*)` too, so a builder's
  folder can comment on issues without a box each time. Every other comment form still asks.
- The session hook now judges `gh issue comment` and `gh issue close` too. It asks about any
  but the plain form, and never lets one through itself; the folder's own rules decide.
- A role with the guard is kept to its own repository and folder. Its gh or git command
  that names another repository, or runs outside the folder, is refused with where to ask.
- A new worktree is allowed under the clone's own `.worktrees/`, no longer in a shared folder
  outside it. A builder's guard refuses one anywhere else, even through a linked folder.

### Fixed

- A step of the bridge's background loop that fails is now logged, once until
  its failure changes, instead of dropped. The reader warm-up logs its failure
  too. Ported from kelno's fork, with thanks (#286).
- A choice box no longer shows on the phone twice, as the question and as a
  permission for the question. One that asks several questions, or that comes from
  the session the voice is talking to, goes straight to the screen.
- A tool with an unset, empty, or whitespace-only title now falls back to its
  shared display title. If neither provides a non-blank title, the tool is
  refused.

### Security

- A plugin's approval now covers every word the voice reads from it: each tool's
  description and the plugin's own instructions. Before, a changed plugin could rewrite
  them and tell the voice to do something without being approved again. After upgrading,
  every plugin is approved once more, typed or by voice in developer mode.
- `claude-voice plugins list` checks a plugin the way a restart does, so it no longer
  says a plugin is approved while the bridge refuses its changed tools.
- A builder that exports git's folder or work tree to somewhere outside its own folder is
  refused, as it already was when the setting stood in front of one git command. A change
  of folder behind a shell word such as `if`, `then`, `do` or `{` is refused too, and the
  command behind such a word is checked as itself.
- A builder's change of folder anywhere inside a loop, an `if`, a `case` or a `{ }` group
  is refused, since the shell may run it many times or not at all (#642).
- The session hook refuses `PAGER`, `EDITOR`, `VISUAL` and `SSH_ASKPASS` set before a git
  command, and `GIT_PROXY_COMMAND`, `GIT_EXEC_PATH` and `GIT_TEMPLATE_DIR` anywhere: git
  runs the program each one names.
