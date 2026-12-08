# Contributing

Every rule this repository states is enforced by something that can fail. If
you find a rule here with no mechanism behind it, that is a bug worth
reporting.

## Set up

<!-- not run: clones the repository the reader is already in -->
```
git clone https://github.com/roykollensvendsen/claude-voice
cd claude-voice
uv sync --all-extras
git config core.hooksPath .githooks
uv run claude-voice permissions
```

The `git config` line turns on the commit-msg hook, which refuses a message the gates
would refuse later while it is still being written. The last gives Claude Code
the permission rules for this clone and the other voice repositories. It may
look, run the tests and fast-forward main without asking. It must ask before a
GitHub write others see or a device tool. It may never push to main, delete
history or read a secret. [docs/permissions.md](docs/permissions.md) lists them; `--dry-run` shows
what it would add first.

The commit linter is a separate binary,
[committed](https://github.com/crate-ci/committed).

## The gates

All of these run in CI on every pull request. Run them before you push,
because they are the same lines:

<!-- not run: these are the gates; running them from inside a gate would recurse -->
```
uv run ruff check . && uv run ruff format --check .
uv run mypy src scripts
uv run pytest -q --cov
committed --no-merge-commit origin/main..HEAD
uv run python scripts/ratchet.py check --base origin/main
python3 scripts/clean_install.py
```

The ratchet and the mutation run take many minutes. Two quick forms catch most of what they
would, in seconds, and are worth running before every push. The first compares only what the
code shows and checks the rule rows. The second runs only the rule rows your branch added or
changed. Neither replaces the full run in CI.

<!-- not run: a gate's quick form; running it from inside a gate would recurse -->
```
uv run python scripts/ratchet.py check --base origin/main --fast
uv run python scripts/mutate.py --changed-since origin/main
```

The last of the gates follows the README's "Start here" on an empty Ubuntu, so it needs
Docker and about two minutes. Run it when you touch the README's first steps,
the setup check or the packaging.

A change to `templates/plugin/` also runs the template's own gates on a rendered copy, in a
job of its own: `uv run pytest -m template`. It takes a few minutes and needs no network.
Prove the template's rules there, on the rendered copy. Run its `scripts/mutate.py` inside
`templates/plugin/` here and it reads this repository's git tree, so every rule shows as
survived.

Run in full, the ratchet is the slowest gate by far, because it switches every
rule off in turn. `--skip-mutation` gives a quick look that keeps main's
mutation figures.
In continuous integration the rules a change reaches run in parallel shards
first, and the ratchet reads their merged result. So a batch's try is no longer
one long mutation run.
A red suite doesn't stop it: it lists the failing tests with every other measure
that got worse, so one flaky test can't hide a second problem.

Run them after the last edit, not before it. A file edited after the format
gate ran will fail in continuous integration, which is the cheapest possible
way to learn that the gates are not a ritual performed once.

## The quality ratchet

The gates above pass or fail. None of them notices the code slowly getting
worse, so the ratchet compares these levels with the ones main has reached:

| Measure | Better is |
| --- | --- |
| `coverage`: the share of the source the suite runs, in percent | higher (it may wobble by half a point between machines) |
| `mutation`: of the rules marked in the source, how many turn their own test red when switched off | higher |
| `tests`: how many tests pass | higher |
| `lint_errors`, `type_errors` | lower |
| `cycles`: groups of modules that import each other in a circle when they load | lower |
| `layer_violations`: imports, made when a module loads, that reach a module in the same or a higher layer (`LAYERS` in `scripts/ratchet.py`), plus modules given no layer | lower |
| `duplication`: the share of non-blank source lines, in percent, in a block of six or more lines that appears more than once, ignoring indentation | lower |
| `complexity`: per module, the McCabe count of its most tangled function, not counting functions defined inside it; a new module keeps every function at 15 or below | lower |
| `test_seconds`, `test_cpu_seconds`: how long the suite takes, on the clock and in CPU work | shown, never judged |

The layers, from the bottom: foundations (`procs`, `config`, `store`, `metrics`,
`titles`); parts, each about one thing; parts built from parts (`events`,
`tree`, `approvals`); the doors in from outside (`api`, `phone_hook`); `server`,
where it is all put together; and `cli`. A new module is given its layer in
`LAYERS`. When code is needed twice, it goes into a function both places call,
rather than being copied.

`scripts/ratchet.py check` fails a change that makes any of them worse than
main. Main's levels are measured by continuous integration after every merge
and kept with that run, so a pull request never records them, and merging one
never makes another stale ([ADR-CV-009](decisions/ADR-CV-009-main-keeps-the-quality-levels.md)).
When main's levels for that commit are missing, the check measures the commit
itself, which takes about ten minutes more. A change that must make a measure
worse says so in its pull request, on a line of its own:

<!-- not run: an example line in a pull request -->
```
Ratchet-Exception: coverage - the module it covered was deleted
```

The owner's own pull request gets the quick checks only: commits, the suite on
Python 3.12, voice-checks and the gate. Windows, the clean install, Python 3.13,
the template, the ratchet and the mutation run run once, on a batch: the
approved pull requests applied together on an `integration/` branch, and on
main after the batch merges
([ADR-CV-023](decisions/ADR-CV-023-the-mutation-run-and-ratchet-run-once-per-batch.md)).
A fork's pull request, dependabot's and the batch itself run every job.
The batch copies each pull request's exception lines into its own body.

Every run mutates only the rules its change reaches: a rule whose row, source
file or test files changed. A change to what judges the run mutates every rule.
Each rule it takes must be killed, and no total is compared. The whole table
runs once a week, on main, and each rule nothing guards becomes an issue
labelled `mutation-survivor`. A pull request that deletes a row, or moves it
out of `scripts/mutations/`, says why, on a line of its own, and the reviewer
judges it:

<!-- not run: an example line in a pull request -->
```
Row removed: a write is kept - the store it guarded was deleted
```

Before a member is stamped, its builder quotes two quick commands in its body:
`ratchet.py check --base origin/main --fast`, and
`mutate.py --changed-since origin/main`, with each new or changed row KILLED.

The suite has no time cap. The ratchet prints how long it took and fails
nothing on it ([ADR-CV-021](decisions/ADR-CV-021-the-test-suite-has-no-time-cap.md)).

## How a change is made

1. **Decide before you build.** A choice that costs more to reverse than to
   take is written as a record under `decisions/` before the code, in the form
   [`decisions/README.md`](decisions/README.md) gives.
2. **Say it before you build it.** A rule, a flag or a field is written down
   before it is code. If the documentation does not say it, it is not decided.
3. **Write a test and watch it fail.** A test that passes on its first run
   proves nothing. Commit it together with the code that turns it green: every
   commit on `main` is green. On the pull request, the `red-first` check runs
   your new and changed tests against the code before your change, and each must
   fail there. A test that pins behaviour that already exists (a refactor's
   pinning test, say) passes there. Excuse it with a line of its own in the pull
   request body: `Red-first: existing behaviour - <test name>`
   ([ADR-CV-015](decisions/ADR-CV-015-the-red-run-is-proved-by-ci.md)).
   Where the rule already exists and no test can precede it, turn the rule off
   with `uv run python scripts/mutate.py`, watch a named test go red, and keep
   the row.

   A rule is a line marked `# RULE: what it says` in the source. Every one needs
   a row and a test whose name is the rule's own
   words — `# RULE: a spoken reply is capped` wants
   `test_a_spoken_reply_is_capped`. `tests/test_rules_have_evidence.py` refuses
   a rule missing either. That naming is not decoration: the mutation script
   checks that the test named after a rule is one of the ones that went red, and
   fails the run when something else broke instead. A kill by an unrelated test
   is not evidence about the rule.

   A safety hook refuses a command when it fails while checking it. In the
   tests, a fixture makes that failure raise instead, so a broken check never
   passes for a rule's refusal. It lives in the plugin `tests/crash_guard.py`,
   which `tests/conftest.py` loads. Only a test of the failure itself is marked
   `@pytest.mark.crash_path`. It checks the refusal through `crash_refused` from
   that plugin, naming the failure's kind; a marked test that never calls it
   fails. Every test that runs a hook stays under `tests/`, where the plugin
   is loaded. The fixture reaches only hooks run inside the test's own process.
   A test that starts a hook as a separate program still sees a failure as a
   refusal, so it checks the reason the hook gave, not only that it refused.

   A row has a file of its own, named after the rule, in a folder that is the
   whole path of the file it switches off: `# RULE: a write is kept` in
   `src/claude_voice/store.py` goes in
   `scripts/mutations/src/claude_voice/store.py/a-write-is-kept.toml`. Every
   voice repository uses this same layout. One shared file collided
   with every other pull request that added a row; a file per row never does.
   `scripts/mutations/README.md` shows a row and what each field means.

   Do not edit the tree while it runs. It refuses to restore a file that
   changed underneath it and says so, but the run it was in the middle of is
   then about a tree that no longer exists.
4. **Write the smallest code that turns it green**, then refactor with the
   suite green.
5. **Open one pull request per change**, with the template's checklist
   answered. The template is the mechanism for the rules no script can measure.

`main` is protected: a pull request is required, every status check has to pass,
force pushes and deletions are refused, history stays linear, and none of it is
waived for administrators. That is a repository setting rather than a test,
because a test that proves it would need a credential to pass and would fail for
the wrong reasons. It is the one rule here enforced by something the suite
cannot see. `python scripts/forge.py roykollensvendsen/claude-voice` in the `start-repo` skill is what
applies it, and it says plainly when the forge refuses — branch protection needs
a public repository or a paid plan.

A pull request lands by rebase, and by nothing else. Every commit on a branch
therefore arrives on `main` individually, so write each one to stand alone:
green, lintable, and readable from `git blame` without the others. A branch
cannot be tidied at the end by squashing it, which is why `committed.toml`
refuses a fixup and a work-in-progress commit rather than trusting you to clean
up later.

A fixup is still the way to correct an earlier commit on your own branch, as
long as it is folded in before you push:

<!-- not run: it needs a branch with a commit to correct, and it rewrites that branch -->
```
git commit --fixup <the commit it corrects>
git rebase --autosquash origin/main
git push --force-with-lease origin <your branch>
```

The commit-msg hook lets a `fixup!`, `amend!` or `squash!` commit through for
this, and continuous integration still refuses one that reaches a pull request.

### Who merges

Only the manager merges, and only after both reviews. Approved pull requests
land together, in a batch: `scripts/batch.py` builds the batch and prints the
merge list, and the manager runs it (ADR-CV-023). The batch lands as one pull
request, rebased, so each member's commits keep their author. The `batch`
status goes on the batch's head only, so no member can be merged alone.
The script itself never merges, and never sets a check result.

When the batch's full run needs a fix, the fix goes on the member's own branch,
by its own builder, never on the batch branch. The member is stamped again, and
the batch is built again from main that day. If the fix cannot land that day,
the member leaves the batch.

What the batches have taught us:

- A batch member is a branch, never a pull request of its own. Its commit, tier
  and red-first lines go to the batch's list, and the batch is the only pull
  request.
- A rebuilt batch gets a new branch name, such as `integration/batch12b`, never
  a forced push over the old one. The old pull request is closed with a line
  naming the new one.
- The `batch` status is a manager step after the merge list. CI never posts it
  because of a branch's name, since a name proves nothing about who pushed.
- Before each batch push, run the cheap checks with the same tool versions as
  CI. These are the commit lint, ruff and its format check, and the encoding and
  doc tests.
- When members are waiting, the next batch is built right after a merge, not at
  a fixed hour.
- Finish a resolved pick with `git commit --no-edit`; never set `core.editor`.
  The session hook refuses a git setting that runs a program.
- After a body edit, re-run the run the edit started, never the older one: a
  re-run replays its own event's body.

A session the bridge starts for a role on this repository cannot merge either.
Before each shell command, the guard refuses `gh pr merge` in any spelling, and
any writing call to GitHub's API that merges, moves `main`, or sets a commit
status or a check run. It also refuses a write to the repository's branch
protection, rulesets, webhooks, Actions permissions or own settings. It reads
gh's flags wherever they sit, a full address, and a call wrapped in `env`,
`timeout`, a shell's `-c` or `eval`. It refuses a GraphQL query it cannot read,
and `gh auth token`. Text rules refuse the plain
spellings too. Such a role may merge only when the owner's own roles file says
`merges = true` in its entry. Roles on other repositories keep their merges,
unless their entry says `deny_merges = true`.

This is a guard against slips, not a wall. A program that calls GitHub with a
login it already holds is not read, and branch protection on `main` stays the
last word.

## More rules for every change

- **A tool's first line says what it is for.** The Claude app shows an
  assistant each tool by the start of its description until the tool is
  loaded. So the first line of its description says what the tool is for, in
  one whole sentence of at most 78 characters, where the app cuts it.
  `tests/test_surface.py` checks every tool the bridge offers itself. A
  plugin's tools are not checked here yet; [`decisions/deferred.md`](decisions/deferred.md)
  says when they will be.
- **One pull request per topic.** Several small changes on one subject go
  together; changes on different subjects go apart, so each can be reviewed,
  tested and, if need be, reverted on its own.
- **Never break what Hermes or the voice app uses.** Other programs call the
  bridge's tools by name and read their fields. Add a tool or a field rather
  than renaming or removing one, and say in the pull request which callers it
  touches. A change that must break one is agreed with that caller first. The
  voice is the main caller, so once a tool changes, ask it what it needs, as
  [docs/voice-feedback.md](docs/voice-feedback.md) describes.
- **No links to a Claude session in a commit message.** A `Claude-Session:`
  line, or any `claude.ai/code/session_` address, points into one person's
  account and is a dead link to everyone else. `scripts/no_session_links.py`
  refuses it, in the commit-msg hook and in continuous integration, for new
  commits only; older history is kept as it is.
- **Credit the people whose work a change builds on.** A commit that takes in
  someone else's work keeps them as author, or names them with a
  `Co-Authored-By:` line.
- **Say why a test or a mutation row is removed or weakened.** The tests and
  the mutation rows are what stop a later change from quietly breaking a rule,
  whoever wrote it. A pull request that deletes one, loosens what it checks, or
  points a row at something easier says why in its description, so the reviewer
  decides it on purpose.
- **Ask the person who wrote the lines you change.** When a pull request
  changes code or tests a contributor outside the project wrote, mention them
  in it, so they can say if something they relied on breaks. They are asked,
  not given a veto; the maintainer decides.

## When someone else's change comes in

A contribution from outside the project is reviewed as it is. Questions and
wishes go in a comment on the pull request. Nobody pushes to the contributor's
branch, except a small fix they have agreed to, and their commits keep them as
author.

**When it lands, thank them in the pull request, and say what was good.** Name
what made it easy to review or to trust, and why it helped, so they know what
to do again. Add a tip if there is one worth having. A bare "merged, thanks"
tells them nothing they can use.

**Then learn from it.** When a contribution does something better than our own
changes do, it goes in the list below, and our own pull requests are held to it
from then on. The `review-contribution` skill walks an assistant through all
of it in order, with a sandbox for running the contributor's code.

What contributions have taught us:

- **Measure it in the real product before writing a rule about it.** The rule
  for tools' first lines rests on what the Claude app was seen to show, not on
  what its documentation says (#108).
- **A new rule comes with the check that enforces it.** A note asks to be
  remembered; a test cannot be forgotten (#108).
- **Turn a slip into a check, once.** A mutation row that broke the code was
  found by hand; now a test refuses any such row (#129).
- **Say what was not checked.** A pull request that names the part with no test
  of its own saves the reviewer from finding it (#129).

## Sending a change from your own clone

You do not need to set any of this up by hand. Ask the bridge for the
*contribute* session, by voice ("start a contribute session") or in the
companion app. It starts a Claude Code session in your clone of claude-voice
that already knows these rules. Tell it what you want changed; it makes a fork
under your GitHub account if you have none, works on a branch, runs the gates
above, and opens a pull request to this repository.

It cannot push to this repository itself: a guard refuses every push whose
target is `roykollensvendsen/claude-voice`, however the command is written.
Its folder, name and first message are set in `src/claude_voice/roles.toml`;
change them for yourself in `~/.config/claude-voice/roles.toml`.

## When the lock file moves

The bridge reaches into a few private parts of the `mcp` library, where it has
no public way to do what it needs. A new release may change them without
warning. So whoever moves `uv.lock` to a new `mcp` checks each one by hand:

- `_tool_manager._tools`: plugin tools are added and taken back here
  (`plugins.py`), and the tool lists are read here (`agent.py`, `server.py`).
- `_request_handlers`: `listen_log.wrap` wraps the listen handler here, so the
  log names what each listen stream asks to hear about.
- `_lowlevel_server`: the tests reach the handler above through it.

Run `tests/test_listen_log.py` and the plugin tests after the bump. A failure
there usually means one of these moved. `tests/test_documentation.py` fails
when the bridge uses a private part this list does not name.

## Documents that restate a fact

Point rather than copy. Where a document has to copy anyway, two test files
keep the copy honest. Any block fenced as ` ```console ` is run by
`tests/test_documented_commands.py`, and its output has to match what the page
shows. Pages are found by asking git for every page it tracks rather than
listed, so a new one is covered the day it is added. Other checkouts kept inside
this folder, and pages not yet added, are left out. A block that looks like
commands and is not run must carry `<!-- not run: why -->` above it, because
choosing another fence would otherwise be an opt-out nobody sees.

`tests/test_documentation.py` checks the facts that are not commands: the
gates above against the workflow that must run them, and every deferred item
against its trigger. Add a test there whenever you write a fact into prose
that also lives in code.

## When something bites you

Write the lesson where the next person doing this task will read it, in the
same pull request as the fix. Where the mistake is checkable, make it a test or
a check rather than prose: prose gets skipped under the same pressure that
crowds out learning in the first place, and a failing test does not.

This is the one pattern with a measured effect behind it. A surgical checklist
run during the operation, rather than a lesson filed after it, halved the death
rate across eight hospitals. The incident-review literature diagnoses the
failure from the other side, naming the lesson nobody wired back to anything an
"orphan action item". The reasoning and its sources are in
[`references/learning-from-experience.md`](references/learning-from-experience.md).

Attach it to the step it belongs to, as a sentence in that step. Not a section
of its own, and never a "gotchas" heading: that is a drawer things are filed in
rather than read from. A lesson with no step to attach to does not belong in
that skill, and the absence is the signal that it belongs in another one. One
line in the skill, and the detail in `references/` if it needs more.

A lesson written into a skill keeps its provenance in `git blame`, not in the
text: point at the line, get the commit, get the story. Never write a commit
hash into a skill. It duplicates what blame already gives, it dates the
guidance, and the commit that records a lesson cannot cite itself.

What blame does not give is a corpus. It answers why one line says what it
says, and never which lessons have gone stale, which contradict each other, or
which step has none. That is what a knowledge base is for, and
[`decisions/deferred.md`](decisions/deferred.md) says what would make building
one worth it.

There is no retrospective ritual here on purpose. Every source measuring one
is about information flowing between people in a team, which has no referent
when the team is one person and their agents.

## Commit messages

**Write them for somebody who has never seen this project.** They do not know
the file names, the settings, or what any abbreviation here stands for, and a
message that sends them into the code to find out has failed. Everyday words,
and a term explained in the sentence before it is leaned on. Anything
mechanical — file paths, settings, flags, record numbers — goes at the bottom,
under a heading of its own, so that everything above it can be read without
them. The [`write-commit`](.claude/skills/write-commit/SKILL.md) skill has a
worked example of the same change written both ways.

[Conventional Commits](https://www.conventionalcommits.org/), checked by
`committed.toml`: one line, `type: Subject`, at most 72 characters,
capitalised after the type, no full stop. Types are build, chore, ci, docs,
feat, fix, perf, refactor, revert, style and test. Keep body lines at or under
100 characters. Say why the change was made, not what the diff already shows.

Write the subject in the imperative: it completes "if applied, this commit
will ...". So "Add the check", never "Added", "Adds", "Adding", and never a
noun phrase like "A new check". The linter has a setting for this, and it fires only on a lowercase first
word while the same configuration requires a capital, so it can never fire;
`scripts/imperative.py` is what refuses it.

A `commit-msg` hook runs both while you are writing the message, rather than
in CI afterwards. Turn it on once per clone:

<!-- not run: it is already on in this clone -->
```
git config core.hooksPath .githooks
```

It is a convenience and not the gate: `--no-verify` skips it, and CI is what
actually blocks.

The hook also warns when a body is harder to read than it needs to be:
sentences over thirty words, an average over twenty, a body far past eighty
words. It only warns. How long a sentence needs to be is a judgement, and a
gate that refuses a message nobody can shorten teaches people to bypass it.

## Licence

GPL-3.0-or-later, in `LICENSE`. A contribution you submit is under that licence;
there is no separate agreement to sign.
