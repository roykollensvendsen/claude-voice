# Permission rules for the voice repositories

A Claude Code session asks before every command it has no rule for. In the
bridge's repositories that means a question for each `git log` and each test
run, and from a phone each one is a tap. These rules let a session look and
test without asking. They make it ask before anything others would see or that
moves something in the house, and they refuse what must never happen without
the owner.

They live in [`src/claude_voice/permissions.json`](../src/claude_voice/permissions.json),
in named groups, so they ship with the bridge. One command adds them to each
repository:

<!-- not run: changes the settings of the reader's own clones -->
```
claude-voice permissions --dry-run      # say what it would add
claude-voice permissions                # add it
```

With no folders named it uses the clones the settings file knows. Those are
the bridge's own clone, the companion app's, the phone app's
(`claude-voice-mobile`, next to the bridge's clone unless `[paths]
claude_voice_mobile` names another), and each plugin's `cwd`. A clone that is
not on this computer is skipped. Name folders to choose them instead:
`claude-voice permissions ~/src/garage-door`. A folder that is not there is
refused and the rest go on:

```console
$ claude-voice permissions --dry-run no-such-folder
claude-voice: no-such-folder is not a folder, so it was left alone
```

## Accepting a repository's rights

A session's rights come from its repository's `.claude/settings.json` and
`.claude/settings.local.json`. A session can write those files too, so a change
on disk is not a change the owner wanted. The owner accepts a version by typing:

<!-- not run: it waits for a name typed at a terminal -->
```sh
claude-voice permissions --accept ~/src/garage-door
```

It shows each file's changes since the version last accepted. The lines that
widen a session's rights come first, marked `WIDENS`: a new allow rule, a removed
ask or deny rule, or any other changed setting, such as a hook. A file never
accepted before is shown whole, as widening. Then it asks for the repository's
name, read from the terminal itself, so a pipe cannot answer.

Several repositories can be accepted at once: name them all, or use `--all` for
every repository the org chart places in the bridge's own programme. It prints one
line per repository, with how many lines widen and how many narrow. Then it prints
every widening line in full, and asks once: type `accept <n>`, where n is the number
of repositories. A repository that only narrows gets its one line.

Only the files it showed are recorded, and only as they were shown. A file that
changes before the name is typed refuses the accept; run it again and read it
anew. The record is `accepted.json` in the bridge's state folder, with a private
copy of each accepted file beside it, so the next accept is compared with the
real contents.

With `--dry-run`, the accept shows everything the same way and records nothing.
It asks for no answer, and its last line says that nothing was accepted.

The shipped rules refuse the usual ways a session would run it. That is not a wall:
a session can still call the same code another way, or type into a terminal it
started itself. Until the bridge runs under a system user of its own, the record is
the owner's file, and a session that can write it could forge it. A forged record can
only restart sessions sooner; it never widens what is on disk.

### After an update

An update brings the shipped rules to the repositories by itself, once the new
bridge answers. For each repository it works out what `claude-voice permissions`
would write, and compares that with the file on disk:

- **A change that only takes rights away is written,** and recorded as accepted
  from the shipped rules: a new deny or ask rule, or a removed allow rule.
- **Everything else waits for the owner's accept,** and the update's log says so,
  with the command to run:
  - a change that widens rights, or any change outside the rule lists;
  - a broad new rule, marked `BROAD`, such as `Bash(*)`, a whole tool like `Edit`,
    or a pattern that starts with `*`, which could lock a session out of its own work;
  - a file the owner never accepted, or has edited since, even while the new
    rules are being written: only the exact bytes that were checked are replaced;
  - the manager's own repository, so a bad rule never cuts off the session that
    relays the owner's answers.
- **Only the bridge's own programme is touched.** A folder is written only when
  the org chart places it in the programme whose file is in the bridge's own clone.
  A folder in another programme or in none, or a chart that cannot be read, is
  left exactly as it is.

To run the same step by hand: `claude-voice permissions --shipped`. It records
the commit the bridge runs from.

Rolling sessions onto accepted rights builds on this record.

## What it changes, and what it leaves alone

It writes `.claude/settings.local.json` in each repository. That file stays out
of git, so the rules are the owner's and not the project's.

- **Adds, and takes away only a retired rule or one that matches nothing.** It writes three lists,
  `permissions.allow`, `permissions.ask` and `permissions.deny`. The owner's own
  rules stay where they are, and every other setting in the file is kept. The
  one exception is a short list of retired rules in the table, under
  `retired.allow` and `retired.ask`. An older table wrote them, and they are
  gone now. Each is removed only from its own list, and only where the file has
  exactly that text; a rule that merely looks like it stays.
  It also drops a rule that can never match, from any of the three lists. That
  is a rule in the older prefix form ending in `:*` with a star before it, which
  that form reads as a literal star. A working prefix rule such as `Bash(ls:*)`
  stays. A `Write(...)` rule beside the same `Edit(...)` rule is dropped too,
  since Claude Code checks the Write tool against Edit rules. A lone `Write(...)`
  rule stays. Dropping one changes nothing a session may do, but the owner's accept
  view still lists a dropped deny rule as widening, so it waits for the owner.
  Each dropped rule is logged with its list, its text and the Claude Code
  version these readings were checked on. A newer Claude Code may read rules
  otherwise, so the log shows what to check again after an update.
- **Each rule once.** A rule the file already has is not added again.
- **A backup before each change, outside the repository.** It copies the old
  file to
  `~/.local/state/claude-voice/settings-backups/<repository>/settings.local.json.<time>`
  and says where. It never overwrites an older backup. A copy inside the
  repository would make its checkout dirty, and `claude-voice plugins approve`
  refuses a plugin whose checkout is dirty.
- **A second run writes nothing.** When every rule is there already, the file is
  not touched.
- **`--dry-run` writes nothing,** not even a missing file.
- **A file that is not JSON is left alone,** and the command says so.

A missing file is created with the rules alone. To undo the rules, put the
backup back, or remove the rules from the file by hand.

The dry run says what it would remove as well as what it would add:

<!-- not run: the counts depend on the reader's own settings -->
```
~/src/claude-voice: would add 21 allow, 83 ask and 30 deny rules, and remove 2 retired allow rules
```

The retired rules so far are all allow rules:

- `Bash(cp * /tmp/*)`. The first installer allowed it, and a copy into `/tmp`
  got round the secret rules. So every computer that ran that installer kept a
  way round them until this removed it.
- `Bash(git commit -m *)` and `Bash(git commit -F *)`. One rule,
  `Bash(git commit *)`, took their place, so a commit with `-q` or `--amend`
  no longer asks.

### Keeping an ask out of one folder

When you delete an ask rule from a folder's settings, the next run adds it back,
and so does the bridge's start. To keep one out for good, name it in
`~/.config/claude-voice/ask-waivers.toml`:

<!-- not run: a made-up folder -->
```toml
[[folder]]
path = "/home/you/src/some-clone"
asks = ["Bash(gh pr review*)"]
why = "its own gate sorts the safe forms; approving stays denied"
```

- **Only asks the table marks waivable.** The list is `"waivable asks"` in
  `permissions.json`. Today it holds `Bash(gh pr review*)` and
  `Bash(gh issue comment*)`, so a builder's folder can comment on issues without
  a box each time. Widening it is a change to the public table, with its own review.
- **A deny is never waived, and an allow is never touched.** The deny rules on
  approving a pull request stay exactly as they are when the review ask is
  waived.
- **A rule you kept stays yours.** If the folder's file has the waived ask
  already, it is neither added nor removed.
- **Every run says so,** with the reason, for example
  `kept 1 ask out by the owner's waiver: Bash(gh pr review*) (why: "…")`. The
  reason is shown on one line, cut to 200 characters.
- **The dry run says what then decides the command:** the allow rule that lets
  it through, your session hook, or Claude Code's own question. Read it before
  you add the line.
- **A file that cannot be trusted waives nothing,** and every ask comes back.
  The run's first line says why. That covers a link, anything but a plain file,
  text that is not UTF-8 or not TOML, a relative path, a missing `why`, a folder
  named twice, and any text that is not a waivable ask. A retired ask is skipped
  with a note instead, and a folder that is gone is noted once.

You write the file by hand. No command writes it, and every session is denied
writing it, as with the files in [What later runs as the owner](#what-later-runs-as-the-owner).
Like those files, it runs under your own Unix user, so the boundary is the same
as theirs.

## The groups

**Allowed, so a session does not ask:**

| Group | What it is for |
| --- | --- |
| read files and folders | `cat`, `head`, `tail`, `grep`, `ls` and `wc`, to look at code |
| git, looking only | status, diffs, logs, branches and the list of worktrees, read but not changed; a plain `git fetch` |
| git, making work on a branch | adding and committing; new branches, switching branch, cherry-picks; `git rebase origin/main` and `--continue`; pruning and removing worktrees, and adding one under the clone's own `.worktrees/` |
| bringing main up to date, by fast-forward only | `git fetch origin`, with or without `main`; `git pull --ff-only`, with or without `origin main`; and `git merge --ff-only origin/main` |
| GitHub, looking only | reading pull requests, their checks and status, workflow runs and watching one, issues, the repository and its releases |
| pushing a session's own pull-request branch | `git push origin <branch>`, with `-u` or `-q -u`; `git push --force-with-lease origin <branch>`, with or without `-u`; and `gh pr update-branch <n> --rebase` |
| the gates of the Python repositories | `uv sync`, alone or with `--locked` or `--frozen` and with or without `--all-extras`; ruff, mypy and pytest, also with `uv run --quiet`, the mutation run and the ratchet |
| the gates of the companion app | `npm ci`, its tests, lint, typecheck and build |
| the gates of the Android app | Gradle's assemble, check, lint and test |
| editing files in the repository | `Edit(./**)`, every file under the repository. Claude Code checks a file write against `Edit` rules, so there is no `Write` rule |

Merging, opening a pull request, `gh api` and installing anything else still
ask, as does anything no rule names. So does `git -C <folder>`, which can carry
any option before the command. To work in another clone, `cd` into it in a call
of its own, then run the plain git command in the next call. Merging gets no rule of either kind on
purpose: the owner lets a session merge its own pull request once every check
is green.

The owner decided that a session may bring its local `main` up to date with
GitHub. It does so by fast-forward only, which adds GitHub's commits and changes
none. Moving `main` by force, with `git branch -f` or `git reset --hard`, stays
refused, and so does every push to it.

**Asked, even where an allow rule would let it through.** An ask rule wins over
an allow rule, and a deny rule wins over both. The question reaches the phone
like any other.

| Group | What it is for |
| --- | --- |
| pushes that delete a branch or could land on main without naming it | `--delete`, `-d`, `origin :feature`, pushing `HEAD`, `--all`, and a push naming no branch |
| a lease push in any other form than the one allowed | `--force-with-lease` after the remote, as in `git push origin feature --force-with-lease` |
| GitHub, writing what others read | commenting on, closing or reviewing a pull request; creating or commenting on an issue; creating or editing a release; editing the repository; secrets; `gh api graphql`; and `gh api` with `-X`, `--method`, `-f`, `-F`, `--field`, `--raw-field` or `--input` |
| deleting files | `rm -f`; a recursive remove is asked by the session hook, below |
| a new worktree whose path climbs out of the worktrees folder | `git worktree add` with `..` anywhere in it |
| changing the session's own settings | `Edit(./.claude/**)`, so a session cannot edit its own rules without the owner |
| the devices in the house | the tools that open the garage door, switch a TV on or off, or start, stop, pause, send home, find or clean with the vacuum |
| the garage door's own server, run in its repository | the same garage tools, by the name the garage door's repository gives its own server |
| sending mail | Gmail's send, reply and forward |

The device tools are listed once, under `device tools`, with the names a session
sees the bridge under. Added with `claude mcp add` it is `claude-voice`, so a
tool is `mcp__claude-voice__garage_request`. As a claude.ai connector it is
`claude_ai_claude-voice`, so the same tool is
`mcp__claude_ai_claude-voice__garage_request`. The bridge writes each pair as a
rule. Looking at a device, such as `garage_status` or `vacuum_where`, does not
ask. A new plugin whose tools move something adds them to `device tools.tools`
in the same pull request as the plugin.

Some confirms only the voice may call, after the owner's spoken yes. They are
listed under `voice only`, and they are refused to every session, never asked.
The first is the phone's `sms_send_confirm`. It sends a text the voice has read
back. The bridge offers a machine's tool with the machine's name in front, such
as `phone-a_sms_send_confirm`. So the rule is written once for each machine in
the table's own `machines` list and once for each machine in the bridge's
settings, under both of the bridge's names. A phone approved on another
laptop's agent is offered as `laptop-b_phone-a_sms_send_confirm`, so the rule is
also written for each pair of those machines. When the settings can't be read,
only the table's own machines are covered, and the command says which file to
fix before running it again. After `machines add` or
`machines approve` names a machine the table doesn't, the command says to run
`claude-voice permissions` again, so its confirm is refused too. Drafting a text
(`phone-a_sms_send_request`) and stopping it (`phone-a_sms_send_cancel`) are not
refused: a draft sends nothing, and a stop can only keep a text from going.

A tool that carries out the owner's answer is refused outright, under `device
tools` › `acting in the owner's name`. That covers `approve`, `deny` and
`answer_question`, and every tool ending in `_confirm`. A session holding the
connector could otherwise approve its own prompt, or confirm a device action
nobody said yes to. Only the voice, with the owner speaking, calls these. A new
plugin with a `_confirm` tool adds it there, and a test reads the bridge's own
tools to catch one that is missing.

### Forced pushes to a session's own branch

The owner decided that a session may rebase its own pull-request branch and push
it again. It pushes with `--force-with-lease` only. That form refuses to
overwrite a commit the session has not seen, so another person's push is not
lost. The rules cannot tell whose branch it is. Only touching its own branches
is the session's duty, set in [AGENTS.md](../AGENTS.md).

GitHub's branch protection on `main` is the real guard. It refuses every force
push to `main`, for administrators too. These rules are the second lock, for a
clone whose remote has no such protection. They refuse a forced push that names
`main` or `master` in any of these ways:

- the branch alone: `origin main`, `-u origin main`, or `origin feature main`;
- a refspec ending in it: `HEAD:main`, `feature:main`, `feature:refs/heads/main`;
- a forced refspec: `+main`;
- the lease itself naming it: `--force-with-lease=main` or `--force-with-lease=refs/heads/main`.

They match wherever the lease stands in the command, so
`git push origin --force-with-lease main` is refused too.

The table lists the branches once and these forms once. The bridge writes each
pair as a rule, the way it writes the secret rules. A push that is not forced
but names `main` or `master` is refused too, from the forms under `other pushes`.

**Refused, even when the owner would say yes:**

- **Stopping processes by name.** `pkill`, `killall`, and a list of process
  numbers piped into `kill` through `xargs`. A name matches every session's
  processes, so one session's cleanup can end another's work. Stopping one
  process by its number with `kill <pid>` still asks. The `xargs` rule also
  refuses a few harmless forms, such as `xargs echo kill`. A refusal costs a
  reworded command, and a miss costs another session's work.
- **Running OpenCode.** The `opencode` CLI signs in with the stored login of the
  owner's OpenCode service. Any session could then start OpenCode sessions, or
  answer a request with `always`. Only the bridge runs it, from its own process.
  The table refuses the plain name, `opencode2`, the installed folder under
  home, and `npx`, `bunx`, `pnpm dlx`, `npm exec` and `yarn dlx`. The session
  hook also refuses any command whose program's base name starts with
  `opencode`, including after `~`, `$HOME`, a launcher such as `timeout` or
  `env`, and inside `bash -c` or `eval`. Where a launcher's option may or may
  not take a value, both readings are judged. OpenCode's config, data, state and
  cache folders are in the owner-run group. Its login and service files are
  secrets. This is a slip guard only, since every session runs as the same
  user. A session can still reach the server some other way, such as a copied
  binary under another name. Forms such as `deno run npm:opencode-ai` or a
  container started with `docker` are not covered either. Nor is a shell
  started with `sudo -s` or `sudo -i` that reads its command from standard
  input. The real fix is a system user for each session
  (#640), or a server password the CLI doesn't store.
- **History that cannot be got back.** A hard reset, discarding changes with
  `checkout --`, `git clean -f`, deleting or moving a branch, forcing a
  worktree away, and a `git switch` with `-f`, `--force`, `--discard-changes`
  or `-C`. Each one can lose work no commit holds.
- **Forced pushes that check nothing, or could land anywhere.** Plain `--force`
  and `-f`, anywhere in a push, also run together with `-u`, `-q` or `-v`. A
  forced refspec such as `+feature`, and `--mirror`. A lease push that names no
  branch or only `HEAD`, since that could be `main`. A lease push that deletes
  a branch, or pushes every branch with `--all`. The plain pushes the table
  allows would let all of these through without these rules.
- **Approving a pull request,** with `gh pr review --approve` or `-a`, or with
  any `gh api` call that names `APPROVE`. A session acts on GitHub as the owner,
  so its approval would show publicly in the owner's name. Commenting on a review, or
  asking for changes, is asked instead. An approval sent from a file with
  `gh api --input` cannot be seen in the command, so it is only asked.
- **Removing what cannot be got back,** with `rm -r`, `-R`, `-fr` or `--recursive`: the
  root, the home folder by any spelling, the repository itself or `.`, any `.git`, and
  Claude Code's, the bridge's and the settings folders under home. The table lists the
  removers and the targets once, and the bridge writes every pair. The home folder and
  the repository are written as placeholders, `{home}` and `{folder}`, filled in for
  each repository when the rules are written. Every other recursive remove asks.
- **A forced push to `main` or `master`,** in every form listed above.
- **Any other push to `main` or `master`.** That is a push naming the branch
  alone, `HEAD:main`, `feature:refs/heads/main` or `+main`. A change reaches
  `main` through a pull request only.
- **Secrets.** Each command allowed to read a file is refused for each secret
  file by its path. So are the commands that copy a file, `cp` and `rsync`,
  and those that print its bytes in another form, `base64`, `xxd` and `od`.
  The table lists these readers and the files once, and the bridge writes every
  pair as a rule. The Read tool opens a file with no shell command at all, so
  the bridge also refuses each file to it, folder and all. A Read rule without
  `~/` or `//` in front counts from the session's own folder only. So
  `secrets.yaml` is refused from the root, and a session here cannot read the
  one in the garage door's repository. The files are:

| File | Whose secret |
| --- | --- |
| `~/.config/claude-voice/env` | the bridge's login secret |
| `~/.config/claude-voice/machines/` | the hub's keys for the other machines |
| `~/.config/claude-voice/page-secret` | the phone page's own sign-in secret; sessions may not write it either |
| `~/.config/dreame…` | the robot vacuum plugin's cloud sign-in |
| `~/.config/tv-mcp…` | the TV plugin's keys |
| `~/.config/heatpump-mcp…`, `~/.config/xbox-mcp…`, `~/.config/ams-mcp…`, `~/.config/mister-mcp…`, `~/.config/garage-door…` | the heat pump, Xbox, power meter, MiSTer and garage door plugins' own files |
| `secrets.yaml`, in any folder | the garage door's firmware secrets |
| `~/.config/gh/hosts.yml` | the GitHub command line's sign-in |
| `~/.claude/.credentials.json` | Claude Code's own sign-in |
| `~/.config/messages-mcp/` | the messages plugin's keys, who may reach it, and its undo delay |
| `~/.local/share/mautrix-meta/`, `~/.local/share/synapse/`, `~/.local/share/sms-bridge/` | the message bridges' keys and databases |
| `~/.config/ntfy/`, `~/.local/share/ntfy/`, `~/.local/state/ntfy/` | the push server's settings, cache and user list |
| `~/.local/state/messages-mcp/sent.jsonl` | the record of messages sent |

- **Read tool only.** A file that a shell check uses as input, and that a
  session never needs to read, is listed under `secrets."read tool only"`. The
  Read tool is refused it, as it is a secret file. The shell readers are left
  free, so the check that reads it still runs. The first is
  `~/.config/personal-terms`, the word list the check before a push counts with
  `grep -F -f`. Only the count comes back, never the words.

Four of those files decide what the messages plugin may do. `door.toml` lists
who may reach it, and `send.toml` sets how long a message waits before it goes.
`matrix-login.json` holds the token that sends as the owner, and the server it
goes to. The push server's `server.yml` keeps everyone out who isn't on its user
list. No session may write any of them, with any tool or command. Only the owner
changes them.

- **Settings and secrets, read broadly with `sed`.** `sed -n` is refused for
  anything under a `.config` folder, and for any path that says `secrets`. These
  two are wider than the pairs above, and were in the first rules the owner
  installed. A test keeps every rule refused then refused now, so moving the
  rules into the bridge took nothing away.

The secret rules guard the usual way of reading a file, not every way. A search
over a whole folder that holds a secret is not refused by them. They are a
fence against a slip, and the files themselves stay readable by the owner alone.

A new plugin that keeps a secret in a file of its own adds that file to
`secrets.files` in the table, in the same pull request as the plugin.

## The push guard for a role

A session started for a role, such as `contribute`, runs behind a second hook,
the push guard. It reads every `git push` in a command. It has two modes, and
only the role's entry in the owner's own roles file chooses between them.

- **Fork-only**, the default. A push is refused when any push address of the
  named remote is on GitHub under the upstream's owner, whatever the repository
  name, since GitHub sends a renamed repository's old address on. Every push
  address must be a plain GitHub address the guard can read, or the push is
  refused. A push to an address written in the command is refused too.
- **Own-clone**, set with `push_mode = "own-clone"` on the role. Every push
  address of `origin` must be the role's `upstream`, or the push is refused.
  Every push then asks the owner.
- **Branches**, set with `push_mode = "branches"` on a builder's role. Its own
  branch goes to `origin` with no box, as `git push [-u] origin <branch>` or
  `git push origin <src>:refs/heads/<branch>`. Every other push is refused,
  never asked. The rules are:
  - Every push address of `origin` must be the role's `upstream`, after
    pushurl, insteadOf and pushInsteadOf.
  - A bare branch must be a branch of the clone, not a tag. It goes only while
    `remote.origin.push` is unset.
  - main, master, origin's default branch and `integration/` branches are
    never pushed. The clone must know origin's default branch: `git remote
    set-head origin --auto` sets it.
  - The only options are `-u`, `--set-upstream`, `-q`, `--quiet`, `-v` and
    `--verbose`. A force, a delete, a mass push or a git option before `push`
    is refused.

In all modes the guard reads a push's remotes only when the command is a
plain push, on one line, as a call of its own:

- `git push <words>`, `git -C <folder> push <words>`, or either after one
  `cd <folder> && `. The push is judged by the remotes of that folder.
- The folder is written out: no variable, pattern, `~user` or leading `-`.
  While CDPATH is set, a relative folder must start with `./` or `../`.
- After `push`, the only options are `-u`, `--set-upstream`, `-q`, `--quiet`,
  `-v`, `--dry-run` and `--force-with-lease`, bare or as `=<ref>:<sha>`.
- Nothing else is in the command: no redirection such as `2>&1`, second
  command, pipe, variable, subshell or `NAME=value` before git. Bash may run a
  redirection's target as a command, so the guard reads none.
- A folder has no backslash. Bash reads an unquoted backslash as an escape, so
  on Windows write `C:/Users/...`, not `C:\Users\...`.
- The hook's environment holds no GIT_ variable, apart from `GIT_EDITOR`,
  `GIT_SEQUENCE_EDITOR`, `GIT_PAGER` and `GIT_TERMINAL_PROMPT`.

Any other command with a push in it is refused in fork-only mode, with the
plain shape to use instead, and asks in own-clone mode. Common forms are
refused this way: `git push ... 2>&1`, `git push ... | tail -1` and
`cd X; git push`. Run the push on its own, or with `&&` after the `cd`.

This covers a push in the same command as a change of where a remote goes:
`git remote set-url`, `remote add`, `remote rename`, or a `git config` write
of a `remote.` or `url.` key. The guard reads the remotes before the command
runs, so it would judge the old address. A push joined to such a change is
refused in fork-only mode, and asks in own-clone mode.

The shape rule judges only pushes the guard finds: `git push` itself, and one
behind a wrapper such as `timeout` or `sh -c`. A push the guard cannot see,
such as one inside a file run with `source` or `.`, text piped into a shell,
or a push spelled through variables or command substitution, is not covered.
No text check can catch every disguise. Fork-only mode is a guard against
slips; the boundary against a deliberate trick is the rights of the credential
the session pushes with.

The guard is a fence against a slip, not a wall. It cannot see a repository
that was moved to another owner, since the old address then names someone else.

### A builder stays in its own repository

A role with `guard = true` is a builder, and the guard also keeps it to its own
repository and folder. It refuses the role's `gh` or `git` command when that
command:

- names a repository other than the role's `upstream`: after `-R` or `--repo`,
  in `GH_REPO`, in a `gh api repos/...` path, in a GitHub link, or in
  `gh repo clone`, `view` or `fork`;
- is `gh search` or `gh api graphql`, which reach more than one repository;
- runs `gh` outside the role's folder, since gh takes its repository from there;
- points `git -C` outside the folder, judged both as written and with links followed;
- clones, fetches or pulls an address other than the upstream;
- leaves its repository to the shell, through a variable, `$(...)` or `eval`.

The refusal says where the question goes instead: one message to the programme's
manager, with the repository, what is needed, and why. Reviewers and the manager
have no such guard, so they still read across repositories.

Each task gets a folder of its own inside the builder's clone, with
`git worktree add .worktrees/<task> -b <branch>`. Inside the clone, the clone's
rules cover it. The guard refuses a new worktree anywhere else, and one whose
`.worktrees` folder is a link that leads out of the clone. Keep `.worktrees/`
out of git with a line in the clone's `.git/info/exclude`; nothing is committed.
The clone itself stays on `main`, since git checks a branch out in one worktree
only, and the batch checks need a clean `main` there. Every task works on its
own branch, in its own worktree.

This guards against habit and is not a boundary. Every session runs as the same
user, with a gh login that reaches every repository, so a session set on it can
always get round a text check. A real boundary would be a token per builder,
limited to its upstream. That choice is the owner's, for later.

## The session hook

Two routine steps used to wait on the owner many times a day: clearing out a
session's own scratch folder, and filing an issue. The owner decided that a
session may take both alone, within narrow limits. A rule pattern cannot hold
those limits, so a small hook does. Claude Code runs it before every shell
command, and the bridge writes it beside the rules.

It lets through:

- **a recursive remove inside the session's own scratchpad.** It must be a plain
  `rm` with no quoting, chain, glob or variable. Every target, with links and
  `..` followed, must lie inside the scratchpad of the session that runs it.
  Another session's scratchpad does not count.
- **an issue in the programme's own repositories.** The repository must be named
  with `--repo`, and listed as a component's remote in the org chart. These
  repositories are public, so whatever the issue holds is published at once.
  The session may take the issue itself with `--assignee @me` or `-a @me`.

So an issue asks when:

- its command names a variable or a home folder (`$`, `~`), which the shell would
  fill in after the hook has looked;
- it assigns anyone but the session itself, since that hands work to someone else;
- it gives a flag twice. gh uses every one, while only the last would be checked;
- its body file is neither in the session's own scratchpad nor a file git tracks.
  An ignored file, such as one holding a network password, never qualifies;
- its title, body or body file holds the shape of a secret: a token prefix such as
  `ghp_`, a private-key header, a long run of hex or base64, or a secret's name set
  to a value. A 40-character hex run is a commit, and allowed;
- it names one of the owner's personal terms. The bridge passes the hook a terms
  file from its own settings, `personal_terms_file`. Only a count of matches is
  read, never the words. With no terms file, every issue asks.
- its body file lies under `~/.config`, even one git tracks there.

A comment on an issue, or a close of one, the hook never lets through. Only
the folder's own allow lines can do that. The hook asks about one unless it has
this shape: one bare issue number, then each flag apart from its value, and
`--repo` once, last, naming the programme's own repository. A comment gives
exactly one `--body-file`, and a close at most one `--reason`. No link, `#`,
`$`, `~`, other flag or second body file is accepted. The body file passes the
same checks as an issue's.

Every other recursive remove it asks about, however it is spelled: in quotes,
behind a backslash, `command` or `env`, by a full path, as `find -delete` or
`-exec rm`, or as a tree removal inside another program. A single-file `rm` and
`git rm` keep the rules they always had, but only with a plain command word and
plain flags. A command whose name the shell builds, from a glob or `$'…'`, is not
caught, as it was not before; the deny rules above stay the floor for what cannot
be got back.

A settings ask beats a hook's allow, so the old asks `Bash(rm -r*)` and
`Bash(gh issue create*)` are retired; the hook asks in their place. The hook runs with
the system `python3` and the standard library only, so a broken bridge
environment cannot stop it. If it cannot start at all, a recursive remove inside
a repository would run unasked. So `claude-voice permissions --check` runs each
repository's hook once, and the bridge's health shows a hook that does not
answer as an error, with the fix.

## Who answers a prompt

When a session asks to run a tool, the phone hook hands the prompt to the bridge.
The plan is for a manager session to answer the routine ones for the sessions
under it, so the owner is asked less. For now, every prompt still goes to the
owner. The bridge only sorts each one and records how, so the sorting can be
checked before anyone relies on it.

The sorting (`routing.py`) looks at the tool and its input, never at what a
session says about it.

- **The fixed list** names what only the owner may ever answer. A match goes to
  the owner, whatever else is true. It has 19 lines: secrets, force pushes,
  money, writes in another account, the rules and configuration, plugin
  approval, the owner's own list, the standing rules, anything that can't be
  read safely, main and admin, typing into another terminal, device tools, the
  bridge's state, start-up and identity files, the sandbox, making something
  public, installs, and stopping processes.
- **Line 15 is retired.** It sent a merge at night to the owner. Night work
  became a standing rule on 02.12, so the hour no longer matters. A merge still
  goes to the owner under lines 8 and 10. That holds for `gh pr merge` and for
  a merge through GitHub's API, a `PUT` to a pull request's `merge` path. The
  number stays, so counts by line keep their meaning.
- **The shapes** say what a manager may answer at all: reading and editing
  inside the session's own repo, everyday git and test commands, the read
  tools with only the options on their list, and three bridge tools by name.
  Anything of no shape goes to the owner.

A secret is found by its realpath, so a link, `~` or `$HOME` doesn't hide it.
The table covers the usual credential files under the home folder, key files,
and `.env` files anywhere. A tracked `.env.example` that is a plain file in the
repo is not secret. A hard link to one of the secret files is caught too, by
comparing the file's device and inode with theirs.

The hard-link search covers only the table's own paths under the home folder,
looked up at most once a minute and bounded like the walk below. When it runs
past that bound, any hard-linked file goes to the owner. It doesn't cover a
secret found by name elsewhere, such as another repo's `.env`. Planting such a
link takes a command that already goes to the owner. Files under `.venv`,
`node_modules` and `.git` are skipped only when the search ran past its bound,
as their tools link files on purpose. A known set is always checked.
The sorting runs in a thread, so it never holds up the bridge. `routed` appears
on the prompt a moment after it opens.

A read that walks a tree, such as `grep -r`, `rg`, `find`, `ls -R` or the Grep
tool on a folder, is walked first, the way grep does it: no links followed, and
`.git` skipped. A secret found there goes to the owner, and the reason names the
file. So does a tree of over 20 000 entries, or one that takes over a second to
walk.

A session's place is the git checkout it runs in, and only when the repo it
belongs to is one the org chart knows. A worktree, inside the repo or not,
belongs to the repo that holds git's common folder, and only when that repo
lists it as its own worktree. So a `.git` file written to point at a known repo
counts for nothing. A worktree reads in its own checkout and in its repo, and
writes only in its own checkout. A session anywhere else gets no shape at all.
Relative paths are read against the folder the session runs in.

Each git subcommand of a shape takes only the options on its own list. So
`--output`, `--upload-pack` and `--exec` are no shape, and `git fetch` names a
remote, never a URL or a path. `uv sync` takes only `--locked`, `--frozen`,
`--all-extras`, `--dev` and `-q`.

Where the data to judge a prompt doesn't exist yet, the answer is the owner.
That covers a session's own branch and pull request, a plugin's money or
read-only mark, and its scratchpad. Each such case has a test, so the change
that fills it in has to change the test on purpose.

Each opened approval carries `routed`: `to` (always `owner` for now; older bridges wrote the owner's first name, so read any value but `manager` as the owner), the
fixed-list `lines` it matched, the first as `line`, and `shape`.

### Why a box came

Each approval also carries `cause`, a moment after it opens. It is one of:

- `ask rule: <rule>`, the folder's ask rule that matches the call;
- `owner-only ask rule: <rule>`, a shipped ask that the table does not list under
  `"waivable asks"`, so it stays the owner's to answer. The nightly report
  never proposes cutting it;
- `session hook asked`;
- `not in auto mode`, for a session Claude Code runs in another mode;
- `no rule matched (classifier or its pause)`;
- `a deny matched: <rule>`, which should never make a box, so the bridge also
  logs a warning.

The rules are read as Claude Code reads them: the owner's own settings, then the
project's shared and local ones. A voice session's box gets a cause too. Its
folder is not known there, so only the owner's own rules count.

The cause is advice. An answer is always read from the box itself, never from
this line. Each box also gets one line in `~/.local/state/claude-voice/boxes.jsonl`,
on this computer only. Past 2 MB the log moves to `boxes.jsonl.1` and a new one
starts, so at most two are kept. The line holds the time, the prompt, the session, the
tool, the mode, the cause, and what the box is about. A command is named by its
first two words, and a file by its path. All box text is shown as data: on one
line, without control characters, and cut at 200 characters. The work page adds
the cause to a waiting item whose `prompt` names the box.

Each night the manager runs `claude-voice boxes`. It groups the day's lines by
session, tool, what and cause, with counts, and proposes one removal for each
group. For an ask rule, that is weighing it in the ask cuts. For no rule, it is
an allow row by pull request. For a session not in auto mode, it is starting it
in auto. The report only proposes, and writes nothing.

The matching is the bridge's own reading of Claude Code's rule syntax, from the
permissions docs. A path rule's leading `/` is read from where its settings file
applies: `~/.claude` for the owner's own rules, the project for a project's. It
can be wrong at the edges, such as a chain of commands inside quotes. That is
one more reason the cause is never what is pressed.

## What later runs as the owner

Some files run later as the owner, with no session watching: at login, on a
timer, from the shell, from git on the owner's own commits, or from Claude Code
at its next start. A session can read them, but never write them. That covers
the user's systemd units, autostart files, the shell's start files, `~/.local/bin`
and `~/bin`, git's hooks and code-running settings, ssh and tmux settings,
Claude Code's own settings, hooks and plugins, and the bridge's settings. The
whole list is the group "what later runs as the owner" in `permissions.json`.

Each path is refused to the Edit and Write tools by one `Edit(...)` rule, which
Claude Code also applies to Write. It is refused to each command that
writes a file there: `tee`, `cp`, `mv`, `install`, `ln`, `rsync`, `sed -i`,
`dd`, `truncate`, `chmod` and `touch`. Moving into one of these folders with
`cd`, `pushd` or a `-C` option is refused too. Every form of `crontab` is
refused. Two gaps are not caught here, and the command gate will close both:

- a move to a folder above them, such as `cd ~`;
- a copy into such a folder that names only the folder, such as `cp x/.bashrc ~/`,
  `rsync -a d/ ~/` or `cp -t ~ .profile`.

The bridge's own records of the roles it started are in the list too: its store,
`bridge.db` with its journal files, and the sessions file `sessions.toml`, both
in `~/.local/state/claude-voice`. A command that brings a role back trusts
them, so a session can read them but not write them.

This refusal has a limit, and it is accepted. It covers the Edit and Write tools
and the plain writing commands above. A session runs as the same user as the
bridge. So a program it starts from the shell, such as `sqlite3` or `python`,
can still change `bridge.db`. Only a separate user for sessions would close
that, and none is planned.

A repository's own `.claude/settings.json` and `.claude/settings.local.json` are
refused too, in every clone. The owner changes them by hand, or through
`claude-voice permissions`.

### What steers the next session

Claude Code loads more than settings into the next session. It also loads
hooks, skills, agents, commands, rules, output styles, the MCP list and the
instruction files. A session that writes one steers the next session before
anyone has seen it. So, in every clone and at home:

| Where | What | Edit, Write and shell |
| --- | --- | --- |
| any clone | `.claude/hooks`, `agents`, `commands`, `rules`, `output-styles`, `.mcp.json`, `CLAUDE.local.md` in any folder | refused |
| any clone | `.claude/skills`, `CLAUDE.md` in any folder, `.claude/CLAUDE.md`, `AGENTS.md` | asked |
| home | all of the above under `~/.claude`, and `~/.claude/CLAUDE.md` | refused |

The asked ones are tracked in a repository, and a pull request reviews them.
A local edit still steers the next session before that review, so the owner
is asked each time.

The deny and ask rules catch the Edit and Write tools and the plain shell
forms. The session hook catches the rest. It reads every word of a shell
command that names a path, follows `..` and links, and judges where it lands.
A word it can't resolve counts as locked. Only a plain read passes:

- one of `cat`, `head`, `tail`, `wc`, `grep`, `rg`, `ls` and `stat`, or
  `git diff`, `log`, `show`, `status` and `blame`;
- on its own, with no chain, pipe, redirection, substitution or wrapper such as
  `env`, `xargs` or `sh -c`;
- with none of the options that write or run: `--output`, `--ext-diff`,
  `--textconv` and `rg --pre`.

`git grep` and `git cat-file` also pass, but only with options from a fixed list.
git accepts any unique start of a long option, so a list of refused ones can't hold.
`git grep` may search with plain flags such as `-n`, `-F`, `-e` and `--cached`.
`git cat-file` may show one object with `-p`, `-t`, `-s` or `-e`.

Anything else that names such a path is refused, or asked for the tracked ones.
That covers `find .claude -delete` and `sed`.

Each word is read as bash reads it. `$'...'` escapes are decoded, braces are
expanded (`.{c,}laude` is `.claude`), and globs are matched. A path is judged
both as written and as resolved, so a steering folder linked elsewhere is still
locked. Where a skill or hook under `~/.claude` is a link, what it points to is
locked too. A brace too big to expand, and a parameter such as `${X:-.cla}ude`,
count as locked.

Some edges stay open, and sessions running as their own user close them:

- a program that builds a path itself, such as `python -c`;
- a command that writes what a file or a commit says: `git apply`, `am`,
  `checkout`, `merge`, `pull` and `stash`, `patch`, `tar x` and `unzip`;
- a plain variable other than `HOME`.

The memory folder under `~/.claude/projects` stays writable on purpose, since
sessions keep their notes there.

Some of the bridge's own files run as the owner from the owner's checkout, in
every session's hooks. They are the session hook, the git helper it loads, the
phone hook, the GitHub command check and the org rules. In that checkout, a
session can't write them. In a worktree it can, since nothing runs from there.
The list is the group "own checkout" in `permissions.json`.

Installing the phone hook asks the owner first, by its own file or by the
bridge's command. The hook then runs as the owner on every call. These asks
catch the usual spellings only. The lane users are the real boundary against a
script that writes the settings by hand.

git settings that run code are refused in the settings file for the global
forms. The session hook refuses them in every form, including `git -c` and
`git --config-env`. The one
value it lets through is `git config core.hooksPath .githooks`, the setup line
in CONTRIBUTING.

The session hook also checks a push's arguments. It refuses a push that deletes
or force-updates a branch on the remote, in every spelling git accepts:
shortened and stuck-together options, a refspec that starts with `:` or `+`, and
settings given with `git -c` for that one push. A branch is deleted only on the
owner's yes, asked through the manager. `--force-with-lease` and `HEAD:<branch>`
keep the rules they had.

Both git checks read a git command wherever it stands in the line, including one
that another command runs. They also refuse git settings handed in through the
environment, and settings that decide what a push sends.

The bridge runs git itself too, in folders a session can write to: to sort a
prompt, for the live view's git status, for the work cards, in the session hook
and in the updater. Every such git runs with `core.fsmonitor` and hooks switched
off, and reads no system-wide settings file. In a repository whose own settings
name a program anyway, such as a filter or diff driver, git is skipped. The log
says which repository and which setting, and the live view shows no git status
for it. A fetch reaches a remote only over https or from a local clone, and a
repository whose own settings allow another way is skipped. A test fails if a
module runs git any other way.

That check runs just before git does, so a session that changes its settings in
between is not caught. It is a known limit until sessions run as their own user.

These paths are written the POSIX way, so they don't cover a session running on
native Windows yet. The session hook's git checks are tested on Windows too.

### The floor under an OpenCode session

Each OpenCode session the bridge starts gets a permission file of its own. The
bridge writes it into `~/.local/state/claude-voice/opencode`, which only the
owner can open and sessions can't write. It is never the project's own
`opencode.json`. In it:

- a shell command and an edit each ask first;
- a folder outside the session's own is refused;
- reads and edits of `~/.claude`, `~/.config/gh`, `~/.ssh`, `~/.opencode`,
  OpenCode's own folders and the bridge's are refused.

The session runs as the owner, so this floor guards against slips, not intent.
The guard plugin and sessions running as their own user are the real boundary.

The bridge's settings change only through its own commands. A key that changes
what a plugin runs is set only back to what the owner approved by typing. The
commands change only the lines they name, so comments and order are kept.

```console
$ claude-voice set profile /tmp/x.toml
claude-voice: set: profile can't be set by command; these can: voice_instructions_file
$ claude-voice roles add demo terminal_command=sh
claude-voice: roles add: a role's start line comes only from the template; leave out terminal_command
```
