# Changelog

Every release, what changed in it, and why. Dates are the tag's date. The
format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
versions follow [semantic versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Added

- `message_active_session` answers with `next_after`, where the session's transcript ended
  before the message. Pass it as `after` to `wait_for_session` to wait for the reply, with no
  read first.
- `list_active_sessions` and `start_active_session` give `app_url`, as `fleet_recap` already
  did: the address that opens a Remote Control session in the Claude app, or null.
- Once a session's turn has ended, `wait_for_session` and `read_session_output` give its last
  reply whole, not cut to `max_chars`, up to 20,000 characters. A reply longer still says so
  with `reply_cut`, naming the turn and where to read on.
- When a new app signs up to the bridge while another app is still signed in, the log says so.
  It names the app and where its sign-in returns. Nothing is refused yet: this is the report
  step before the bridge closes sign-up once the owner's app is in (#624).
- The settings' `[connect]` names the apps that may sign in from outside (ADR-CV-030,
  docs/connect.md). With none, the one app is the Claude app, with its documented return
  address. An app is judged by its return address, character for character. `loopback` is off
  unless named, and counts only for a sign-up from this computer. A bad `[connect]` stops the
  bridge at start with the reason. For now a sign-up or sign-in the list would refuse is only
  logged, with the app's name cut short and the host it returns to.
- `claude-voice check` and `setup --check` say when typing `claude-voice` in a shell would not
  run the program being checked: either nothing answers to the name, or another copy does.
  The note gives the `ln -sf` that links it into `~/.local/bin`. It never fails either check.
- The phone page can sign in with a link that works once and for ten minutes (ADR-CV-028).
  The link is keyed by a key drawn from the current page secret, so a kept copy of it signs
  nothing in later. Two sign-ins with one link at once let only one in. A wrong link counts
  against the same five tries as a wrong secret.
- `claude-voice page-secret new` draws that link as a QR code on the terminal, above the text
  secret, and wipes both from the screen and its scrollback after Enter. Inside tmux or GNU
  screen it warns first and shows only the code, never the secret. With no tailnet name from
  Tailscale, it shows only the secret and says why; inside tmux or screen it then makes no
  new secret. A forged or late link never takes up the real link's number.
- An owner can switch parts of the bridge off in the settings, with `[features] off = [...]`
  (ADR-CV-029, docs/features.md). The first group is `plugins`: with it off, no plugin starts
  and none of the plugin tools is offered. That holds even when the settings list a plugin or
  set `[voice] dispatcher = true`. An unknown name, another key, or a value that is not a list
  of names stops the bridge at start with the reason. The safeguards, such as signing in and
  the spoken yes, are a closed list that no setting can switch off. `health` and
  `check_dependencies` name the groups that are off.
- A second group, `chosen_session`, can be switched off. Then the voice has no tool to read or
  pick the chosen session, and a choice kept from before is never used. The phone page's
  `/api/v1/active` answers that it is switched off. A route of any group that is off answers so
  only after sign-in, and each refusal leaves one line in the call log.
- A third group, `refused`, can be switched off. Then the bridge keeps no queue of refused
  calls and opens no socket for the hook's records, and the page's `/api/v1/refused` routes
  answer that they are switched off. A refused call stays refused.
- A fourth group, `mailbox`, can be switched off. Then no reply a session sends back is kept
  for the voice, and `list_replies` is not offered. The phone page still shows each reply.
- A fifth group, `questions`, can be switched off. Then the voice has no tool to list or
  answer a session's question, nor its rule for answering one. The bridge holds no question,
  so the terminal asks it. Approvals still reach the phone, and the spoken yes stays.
- A sixth group, `roles`, can be switched off. Then no role starts by any path: not by
  `start_role`, the phone page, a resume or `cv up`. The claims tool is gone, the claims door
  never opens, and the watchers of roles tell no one. No session placed as a manager is told
  of a waiting question; the voice still is. Other sessions still start. `[sessions]
  max_workers` limits only builder roles, so with roles off it has no effect.
- A seventh group, `org`, can be switched off: then the voice has no `org_chart` tool and no
  rule to call it, and the page's org chart routes answer that they are switched off. A role is
  placed by the chart, so `roles` goes off with it, however the settings are built. Roles off
  alone keep the chart.
- An eighth group, `inner_sessions`, can be switched off. Then no session runs inside the
  bridge: the tools that start, attach, task, recap, approve and close one are gone, and so are
  the voice's lines on how to use them. Sessions in a terminal are listed and messaged as before.
- The voice's rule on handing a task to another session no longer names the tools to use, and
  the `whats_new` description no longer names `list_pending_approvals`, since either can be off.
- Both safety hooks now start through one small start file that loads the hook inside a try.
  A hook whose own file cannot be loaded refuses every command, says to tell the manager, and
  leaves a box log line the doctor counts. Run `claude-voice permissions` once to write the
  session hook's new command; a role picks up the guard's new command when it next starts.
  `claude-voice permissions --check` names a session hook still in the old form, with that fix. The
  push guard loads only from the start file's own copy of the code, named by a full path
  that holds no link and lies outside any linked worktree. When it does not, the refusal,
  `claude-voice permissions --check` and the doctor each name the first part of the path at fault,
  with the fix.
- The session hook makes the same check on its start file's place as the push guard. A start
  file under a link, or named by a path not written in full, is refused with the fix "run
  `claude-voice permissions`". One in a linked worktree is told to install in a real clone
  first. The session hook runs for shell commands only, so reading, editing and messages
  still work while it refuses.
- An update checks the start file the session hook names before it merges anything. It stops,
  having changed nothing, when that file lies in a bad place or the new version lacks it, and
  says which check failed. It also stops when the new version holds a link or a folder where
  the start file or a file it loads should be, naming each one. When the bridge's own session
  hook is there but no start file can be read from it, the update stops too and gives the fix
  (#681). What it merges is the very commit it checked, by its sha, never a newer one that
  arrived in between (#680).
- The push guard writes the same box log line when it refuses a command because it failed,
  so the doctor counts its failures together with the session hook's.
- Each command the session hook refuses because it failed leaves one line in the box log,
  with the session and what failed, never the command. The doctor flags three or more in
  an hour, and says to check the bridge log and tell the manager.
- The sessions file records a session's tmux server only when its socket is the owner's,
  in a folder only the owner can use. A row on any other socket keeps no server and is
  not checked, so nothing is restored onto it (#627).
- `cv up --all` brings back every session a crash took, in one command. It resumes
  only rows the bridge checked, in tmux, on the owner's model, managers first.
  It prints one line naming each one it did not bring back, and why.
  `[recovery] skip` and `[recovery] home` set what it may bring back (#627).
- The voice hears once, as `sessions_back` on `whats_new`, which sessions a crash
  took are running their same conversation again (#627).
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
- A role brought back with `cv up` can hold and release its own claims again. On its
  next claim call, the bridge binds the role to its new process, but only when the
  kernel and Claude Code's own list prove it is that role woken. A record now keeps
  the boot it was made under, so this also works after a reboot (#622).
- A role `cv up --all` brings back gets the exact settings it was started with, so
  it never comes back with wider rights. The bridge keeps them in the role's record,
  beside their hash. If they are missing or changed, the role is not brought back,
  and the line says to start it again with `start_role` (#627).
- A builder's role can set `push_mode = "branches"`. Its own branch then goes to `origin`
  with no box. A push to main, master, origin's default branch or an `integration/` branch
  is refused, never asked. So is one that is forced, deletes, pushes many refs, carries
  another option, or goes anywhere but the role's own repository (#617).
- The mutation check runs one row alone with `--row <name>`, so a builder can
  prove a fixed test before a push. Such a run writes no evidence.
- The doctor checks that the owner's OpenCode server refuses a call made without its
  password (401), calling it once on this computer and reading only the status. It says
  "not running" when no server is up. It also names any machine OpenCode lists of its own,
  and says that OpenCode's pair links can't be seen from outside.
- The bridge can write the permission floor for an OpenCode session it starts, one private
  file per session in its own state folder. Shell commands and edits ask first, other
  folders are refused, and so are the owner's private folders. Nothing starts OpenCode yet.
- The rules for answering an OpenCode approval are written, ready for the approval path. By
  voice or phone, only once or reject is an answer, and always is refused in any spelling. A
  request some role's guard refuses stays on the laptop's screen. One every role refuses is
  rejected without asking. Nothing calls them yet.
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
- A rule its own test did not kill now shows, under its verdict, the tests that failed
  and each ERROR line of its run. A rule's own test that fails only at setup or teardown
  kills it, marked as such, and is never taken for another test's kill (#685).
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

- The quality check runs its selected mutation rows in six parallel shards (#676). A plan job
  selects the rows once and deals them out. Each shard runs only its own rows, on the plan's
  commit. The merge, still in the job named `quality`, fails unless every shard came back
  complete with every row killed by its own test. The ratchet then reads the merged figures.
- When the session hook asks about an issue command, its reason names the fix. With
  `$` or `~` in the command, it says to write the title without them and paths in full.
  With no repository given, it says to add `--repo owner/name`. Both still ask.

- Every tmux command the bridge runs is built in one place, which names the tmux server
  for each call. Nothing changes yet: every call still goes to tmux's own default server.
  A test fails on any tmux command built anywhere else (#627).
- Checking a phone page sign-in only reads the bridge's database while the page secret is
  unchanged. Before, each page request opened a write, which waited behind every other
  write the bridge made (#623).
- The shipped rules no longer carry Write asks on the files that steer the next
  session. Claude Code judges the Write tool by Edit rules, so the Edit asks beside
  them already ask for both. An update drops the old Write asks once (#620).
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

- `claude-voice check --transport http` run inside a session the bridge started fails the secret
  check, since such a session is given no secret. Its fix now says so, and names the env file the
  bridge and the phone hook read the secret from.
- Behind a listener that takes IPv4 and IPv6 alike, an IPv4 call arrives mapped, as
  `::ffff:127.0.0.1`. Older Python releases do not count that as loopback, and none places a
  mapped tailnet address in the tailnet, so the bridge refused such a call as another machine's.
  An IPv4 address mapped into IPv6 is now judged by its IPv4 form, for this computer and the
  tailnet alike. The usage page labels such a call from this computer the same way.
- A call that auto mode's classifier refuses now reaches the owner's queue of refusals, as a
  refusal in dontAsk mode already did (#411). The classifier's reason is never kept.
- A clone checked out with CRLF line endings, as Git for Windows does by default, no longer
  reads to an update as full of local changes. Every text file now checks out with LF, set in
  the repository's own `.gitattributes` (#691).
- An update on a branch that follows no project branch now stops and says so. Before, it went on
  to the start file's checks with no version to check, and stopped naming the wrong cause (#687).
- The quality job's merge of the mutation shards checks the plan by itself. The plan must be
  for the merge's own commit, and its fingerprint and row count are worked out again from its
  rows; any difference fails the merge (#688).
- A phone page secret file written by hand in a Windows editor, ending in "\r\n", now matches.
  Its one line end is taken off whole, as a bare "\n" already was (#669).
- `phone-hook install` no longer refuses a clean Windows clone whose hook is checked out
  with CRLF line endings. It compares the hook's bytes with the committed ones, and a
  carriage return just before a line's end is not a change. Any other change is still
  refused, and so are a hook with no committed copy and a hook that is a link (#659).
- Choosing a session from the page with no session named now answers 400 and says how to ask,
  instead of a 404 for a session called "". The earlier choice stays (#660).
- `claude-voice page-secret new` and `page-secret status` run again. The verb was missing
  from the command's list, so it was taken for arguments to serve, which refused them.
  Tests now check that every verb with its own parser is on that list, that each answers
  `-h` with its own usage, and that every `claude-voice <verb>` a text names exists. The
  texts that named a `hook-check` verb now name `claude-voice permissions --check`.
- A hook that refuses because it failed no longer makes a folder named `~` when no home
  folder can be found. The shared crash line writer and the start file now skip the box log
  line then, and the refusal still holds (#665).
- A hook's crash line is never written through a link placed where the box log should be.
  The shared crash line writer and the start file open the log without following a link,
  so such a line is lost and the refusal still holds (#671).
- The doctor names a clone's settings file it cannot read as unreadable settings, with the
  file and the error, and the fix is to that file. It no longer blames the hooks (#668).
- A box log line whose time has no time zone is skipped by the doctor's crash count, like any
  other unreadable line, instead of stopping the count (#667).
- The doctor's crash check names each safety hook that failed, with its count, instead of
  blaming the session hook for every crash. The day's report says a safety hook failed (#666).
- A settings file that is not valid TOML now stops the bridge and every command that reads it
  with one line. The line names the file, the line and column, and says to fix the TOML or
  restore the file, instead of a Python traceback.
- Rebuilding a batch whose rebuild names are taken up to z now stops with a plain message
  that says to build under a new number, instead of a Python traceback.
- An OpenCode session's floor now refuses every secret file and owner-run path the main
  rules list, read from the same file, so a path added there is refused here too. The
  key folder `.gnupg` and the bridge's `.local/share/claude-voice` are refused as well.
- The doctor's call to the owner's OpenCode server never follows a redirect or a proxy.
  A redirect comes back as its own status, so the call stays on this computer.
- The doctor no longer passes OpenCode's machine check when `opencode machine list` fails.
  It says it could not check, and how to look. OpenCode's own word that machines are
  switched off still passes.
- The session hook's opencode refusal judges only the program a launcher runs.
  `timeout 60 uv run pytest -k opencode` and `xargs grep opencode` pass again, while
  `timeout 5 opencode` and `xargs opencode` are still refused.
- The opencode refusal also reads a command line written straight onto a launcher's
  short option, as in `env -S"opencode run x"`.
- A command nested more than three layers deep, through `bash -c` or a launcher's
  command-line value, is refused by the opencode check instead of let through.
- The phone page's yes for a refused call follows the page secret while the bridge runs.
  `claude-voice page-secret new` turns it on without a restart, and a removed secret turns
  it off at once. Before, the bridge decided once, when it started (#623).
- A paired machine that turns away the hub's key, such as a phone whose app was
  installed fresh, is no longer reported as asleep or offline. The voice says the
  machine was probably reinstalled and how to pair it again. `machines list`
  shows it until it is approved again, and the voice's list of machines shows it
  as `key_refused` with the same step (#641).
- A builder's change of folder inside a loop, an if branch, a `case` or a `{ }` group
  is refused, since the shell may run it many times or not at all (#642).
- The session hook refuses a command that sets LESSOPEN or MANPAGER, as it already
  did for PAGER and EDITOR. less runs LESSOPEN's program on each file, and git help
  opens its pages through MANPAGER.
- A claim call no longer asks Claude Code about the same woken role each time.
  Its answer is kept for thirty seconds, so a role that is not yet kept costs
  one program start in that time, not one per call.
- When cv up writes a role's record while the bridge is binding that role
  again, cv up's write now survives. The bridge writes only if the record is
  still the one it read, and otherwise leaves it as it is.
- Two harmless commands no longer ask the owner through the session hook. One is a quoted
  word that starts with a dash, such as `"---"` in a jq filter, after a word the shell
  builds. The other is a glob in an option's value, such as grep's `--include=*.md`, which
  was matched against CLAUDE.md in the folder. Every spelling rm reads as recursive still
  asks, and a value or an assignment that names a steering file is judged as before.
- `ratchet.py measure --fast` gives only the code-only measures in seconds. It used to drop the
  flag and run the suite and every mutation, in silence. With `--out` it is refused (#645).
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

- Every page the bridge serves, the sign-in page and the phone page among them, tells the
  browser never to show it inside another site's page. Such a site could lay its own buttons
  over the page and have the owner click or type into it unseen.
- An internal error in the session hook or the push guard is answered with a refusal.
  The refusal names the kind of error and says what to do: run the command in a simpler
  form, or tell the manager. This holds for every command, removals and issues included.
- The phone page and the sign-in consent form take a secret of their own, made by the owner
  typing `claude-voice page-secret new`. No session can read, write or make it. The bridge's
  token, which sessions may see, no longer signs anyone in there. A new secret ends every
  page sign-in at once, and each change is news on `whats_new`. Until the secret exists,
  the page refuses sign-ins and its yes for a refused call stays off; `claude-voice check`
  names the command (#623).
- A page secret whose mode or owner changes after the bridge read it is checked again at
  the next sign-in. A chmod that made it readable to others was missed before, since it
  changes neither the time it was written nor its size (#623).
- The phone hook is installed with `claude-voice phone-hook install`, and only from the
  clone `[paths] claude_voice` names: a main checkout on main, with the hook as committed.
  It goes only into the owner's settings or that clone's local settings. The hook's own
  `--install` now refuses and names the command (#618).
- Every part of the bridge that reads Claude Code's running sessions now trusts only a file
  named after its own process. A file a session wrote under any other name is skipped, so
  it can't add a session to the feed, the tree, `cv` or the voice's list (#639).
- A plugin's approval now covers every word the voice reads from it: each tool's
  description and the plugin's own instructions. Before, a changed plugin could rewrite
  them and tell the voice to do something without being approved again. After upgrading,
  every plugin is approved once more, typed or by voice in developer mode.
- `claude-voice plugins list` checks a plugin the way a restart does, so it no longer
  says a plugin is approved while the bridge refuses its changed tools.
- Sessions can no longer run `opencode`, which signs in with the stored login of the
  owner's OpenCode service. The table refuses its plain forms and package runners. The
  session hook refuses it however it is reached. OpenCode's login and service files are
  secrets, and its folders are in the owner-run group. It is a slip guard only.
