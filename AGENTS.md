# For an assistant setting this up for someone

You are helping a person install claude-voice, a bridge that lets a voice
assistant drive the Claude Code sessions on their computer. The steps
themselves are in the README's "Start here" section; follow them there rather
than from memory, because continuous integration proves that section on an
empty machine and nothing proves this page.

## Let the check lead

`claude-voice check --json` lists every check with `ok`, `required`, `detail`
and `fix`. Run it after each step, do the `fix` of the first required check that
fails, and stop when `ready` is `true`. Add `--transport http` once the person
wants to reach the bridge from a phone.

A check named `env_file` is a warning about one line of
`~/.config/claude-voice/env`. It names the line and its KEY, and its `fix` says
how to quote the value. Ask the person to make that edit; never open the file
yourself, because it holds the login secret.

## What only the person can do

- **Sign in to Claude.** `/login` inside `claude` opens a browser for their own
  account. Ask them to do it; never sign in for them.
- **Approve a public address.** Exposing the bridge to the internet (for
  example `tailscale funnel`) changes their network. Ask first.
- **Answer approvals.** A pending approval is the person's yes or no. Never
  approve one yourself.

## What never to do

- **Never print the login secret** (`CLAUDE_VOICE_TOKEN`, kept in
  `~/.config/claude-voice/env`). It signs in anyone who has it. If the person
  needs it on another device, put it on their clipboard or tell them where the
  file is.
- **Never set `ANTHROPIC_API_KEY`** to get past a sign-in problem. The bridge
  refuses it on purpose: the person's subscription pays, not per-token billing.
  `CLAUDE_VOICE_ALLOW_API_KEY=1` is for a person who has chosen that, not for
  you.

## When the person wants another machine reached

The steps are in [docs/other-machines.md](docs/other-machines.md). On the other
machine, `claude-voice agent install --sessions` checks what is missing and says
what to add on the hub. Then:

- **Pairing is the person's.** They type the code the machine shows, and then its
  name, in `claude-voice machines approve <name>` on the hub. Never type either
  for them, and never pipe the code into it. A changed tool list makes the hub
  refuse the machine until they approve it again; that is the check working, not
  a fault to work around.
- **Never widen what an agent offers** to get something done: it offers its
  session tools and its own approved plugins, nothing about the bridge.
- **Never copy a key between machines.** The hub's key for a machine is in
  `~/.config/claude-voice/machines/<name>/key`; do not print it, move it or put it
  in a message.
- **Ask before installing** the agent on a machine, before `sudo` of any kind
  there, and before keeping a shell login on it once the agent is set up.

## Talking to the person

- **When a tool's answer says what to do next, say that step.** Read it out or
  pass it on as it is; never swallow it into "it failed". The same holds for
  errors you write: name what is wrong and the next step (the `plugin`
  skill's [rules](.claude/skills/plugin/rules.md#r1), and [the plugin standard](docs/plugin-standard.md), A.4).
- **A command that asks for input is the person's to type.** Give it to them to
  run in a plain terminal, such as `claude-voice plugins approve <name>`. Never
  run it for them, and never pipe an answer into it.

## Answering the voice

The voice asks a session something through `ask_active_session`, or as a message
that ends "Your reply is read by the voice".

- **Answer in the reply text of that same turn.** The voice reads it from there.
- **Never send the answer by a separate SendMessage.** The name it goes to can
  belong to a relay session that has already moved on, and then nobody hears it.
- **Answer first, and keep that turn short.** The person is listening, often
  while driving. Other work goes in a later turn.

## When something fails

- **`check` is not ready:** do its `fix`.
- **The service will not stay up:** read `journalctl --user -u claude-voice -n 50`.
- **Something went wrong earlier**, such as the phone's connector showing as
  disconnected: `~/.local/state/claude-voice/bridge.log`, next to the bridge's
  database, keeps every request, each token refresh with its outcome, and each
  tool call, across restarts.
- **A phone cannot connect:**
  - `curl https://<their host>/healthz` should print `ok` from outside;
  - port 443 is the one claude.ai reaches.
- **The bridge runs but a tool misbehaves:**
  - its `health` tool lists the latest errors;
  - each error carries the trace id of the call that caused it.

## Freedom under responsibility

This holds for every session that works under a manager.

- Do the side tasks your own job needs without asking: re-run a check, rebase
  your own branch, clean up what you made.
- Never work round a refusal. Send the manager the exact refused command.
- Run one destructive step per call. A command chained with a refused part is
  refused whole, even when the rest is allowed.
- When the work does not flow, tell the manager in one message what stopped you,
  how often, and what you propose.

## What may ask the owner

The owner's rule, said by voice on 19.11, for every role and the base rule pack:

> A box may reach the owner only for a real decision he can judge in one
> sentence: merging, marking a PR ready, pushing to main, real hardware,
> secrets, deleting unmerged work. Routine, harmless steps must never ask him,
> such as a session writing its own scratch files or doing a read-only ls.
> Treat any such box as friction, fix its cause, and record it with the reason.

A box is a permission question on the owner's screen. When a harmless step
asks, don't route round it: tell the manager the exact command and the box.

Most boxes come from how a command is written, not from what it does.

How to write a command: base pack line 7. Until the base pack is installed,
here is that line in full (rule-packs v1 notes, 4a51663e38be):

> **Commands the gate can read.** Run each command on its own and plain, with every
> value written out. Use no `&&`, `;`, `|`, loops, `$VAR`, `$(…)` or backticks,
> and no `$` inside an awk or jq program. Never feed one command's output into the
> next: run the first, read its result, and write the value into the second. Read
> files and logs with the Read tool, and search them with Grep where the session
> has it, not cat, head, tail or grep. Put a text body or a script in a file and
> run it by path, never in the command itself. Temporary files go only in your own
> scratchpad, never in another session's. Never `rm -r` or `rm -rf`: reuse one
> folder per job. *Why: the gate and the permission rules judge one plain command;
> anything else, and any rule word inside a body, stops at the owner's box.*

## Working without stopping the owner

These habits keep a session from raising boxes. The line quoted above has the
full form.

- **One plain command per shell call.** No `&&`, `;` or `|`, and no awk or sed
  programs. Read files with Read, and change them with Edit or Write. Search
  with one plain grep per call: a fixed word, no backslashes, and `-e` before a
  pattern that starts with a dash. Or use the Grep tool where the session has
  one. This is a habit; nothing enforces it.
- **gh commands carry literal values only.** No `$` and no loops, and one gh
  command per call. Text that holds a `$` goes in a file, passed with
  `--body-file`. The session hook refuses a gh command that breaks this.
- **Workers never write under a `.claude/` folder**, memory included. A note
  worth keeping goes to the manager as a message. Such a write always raises a
  box, so it is caught but not refused.
- **When a box or a refusal comes anyway**, tell the manager the exact command.
  Never try it again in another form. This is a habit; nothing enforces it.

## When you are changing claude-voice itself

If you are the session working in this repository on the owner's own machine,
you are the manager for the bridge and every plugin: see
[docs/organisation.md](docs/organisation.md) and the `manage` skill.

If you are a session working on this repository, rather than installing it:

- Follow [CONTRIBUTING.md](CONTRIBUTING.md): the gates, a failing test before
  the code, the mutation run, and the three rules for every change.
- In a fresh clone, give the repositories their permission rules with
  `uv run claude-voice permissions`, after a `--dry-run` the person has seen. It
  only adds rules, keeps theirs and backs the file up once
  ([docs/permissions.md](docs/permissions.md)). Never edit their settings by hand
  to get past a refused command.
- Keep the quality ratchet: `uv run python scripts/ratchet.py check --base origin/main`
  must hold. Never make a measure worse without a `Ratchet-Exception:` line in
  the pull request saying why. Main keeps the levels, and the time the suite
  takes is shown, never judged. Before every push, run its quick form, `--fast`, and
  `scripts/mutate.py --changed-since origin/main`; never a throwaway script of your own.
- Push only to your owner's fork; a pull request goes to
  `roykollensvendsen/claude-voice` with `gh pr create --repo`.
- You may rebase your own pull-request branch and push it again, with
  `git push --force-with-lease` only. You may also run
  `gh pr update-branch <n> --rebase` on your own pull request. Never use plain
  `--force` or `-f`. Never force-push `main`, `master`, another protected
  branch, or anyone else's branch. The permission rules refuse the main and
  master forms, and GitHub's branch protection refuses them too
  ([docs/permissions.md](docs/permissions.md)).
- Never rename or remove a tool or field that Hermes or the voice app uses.
- When an outside contributor's pull request lands, thank them in it and say
  concretely what was good. Hold your own pull requests to what contributions
  have taught (CONTRIBUTING, "When someone else's change comes in").
- Never put a `Claude-Session:` line or a claude.ai/code session address in a
  commit message; the checks refuse it. Credit with `Co-Authored-By:` only.
