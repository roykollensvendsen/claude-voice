# ADR-CV-026: The server builder is split by moves, one step at a time

## Status

Proposed 2026-12-07, from the architect's sketch. No step starts until the
architect has reviewed this record and the owner has seen the plan.

Accepted 2026-12-31: the architect reviewed it and the owner accepted the plan.

## Context

One function builds the whole bridge server: `build_server` in
`src/claude_voice/server.py`. On 2026-12-07 it ran to about 2840 lines. It took
about 75 keyword parameters and held about 200 functions inside it. Every tool
the voice can call is defined and registered there.

What holds it together is shared state. The functions inside it read the
session manager, the store, the live watcher, the replies, the tool registry
and the parameters. Each of them reaches that state as a name from the outer
function, so none can be moved without taking the state with it.

The quality check scores each function on its own, including the functions
defined inside another one, and keeps only each module's highest score. No
function's score includes the functions defined inside it. So it scores
`build_server` like an ordinary function. Ruff's count, which adds the inner
functions into the outer one, puts it far above every other function in the
repository.

So the point of this split is readability and structure, not the quality
check's number. That number barely moves, because the inner functions are
small. What changes is that a reader, a reviewer or a builder can find a tool,
see what it depends on, and change it without opening a 2840-line function.

## Options considered

- **Do nothing.** The function works and is well tested. But every change to
  any tool lands in the same function. Reviews read past hundreds of unrelated
  lines, and two changes that touch different tools still clash.
- **Split it in one change.** That is the fastest, but no reviewer can check
  thousands of moved lines at once, and a slip would land in every tool.
- **Rewrite it as classes.** That gives the clearest end state. It also changes
  every line, so no review could tell a move from a change in behaviour.
- **Move it in small steps, each proven to change nothing.** This is slower.
  Each step stays small enough to review and has its own proof.

## Decision

The function is split in ten steps, each its own member of a batch. One more
member comes before them all, so that step 0 has something to prove against:

- **Before step 0.** The tool-surface check's snapshot gains the custom
  routes and the names of the background steps. It is shown red first:
  changing one route, or renaming one background step, makes the check fail.

0. A small `Bridge` record is built at the top of `build_server`. It holds the
   shared state and the parameters as they are. Nothing moves yet.
1. The session lookups move to `serve/session_index.py`, as one class that takes
   the `Bridge`. Every later group uses it, so it goes first.
2. The watches finish moving into `serve/watches/`, one file each. This
   member only moves. Reshaping each watch into a pure `now()` and a
   `tell()` changes its shape, so that is done first, in a member of its own
   per watch, as the splits in batches 16 to 18 were.
3. The update, software, doctor and dependency tools move to
   `serve/update_tools.py`.
4. The plugin and approval tools move to `serve/approval_tools.py`, with no
   change at all. This step is tier risky.
5. Starting and launching roles moves to `serve/role_tools.py`.
6. The reading tools move to `serve/read_tools.py`. The page's interface moves
   to `serve/page_api.py`.
7. Messaging and waiting move to `serve/talk.py`. These are the most sensitive
   to timing, so they go last, and their timing tests stay as they are.
8. The start-up and shut-down step moves to `serve/lifespan.py`. It puts
   together the background steps each module offers.
9. After every move, the parameters are grouped into a few records: paths,
   timings and test seams. This is a member of its own. It is the one stated
   exception to "no test changes beyond its imports", because it changes
   every call to `build_server` in the tests. Its proof is instead the same
   tests and the same count, each call rewritten mechanically, and a diff
   limited to grouping the keywords.

Each step must show six things before it merges:

- **The tool surface is the same, byte for byte.** The tool-surface check
  compares the tool list before and after: names, titles, notes, input
  shapes and descriptions, and, from the member before step 0, the custom
  routes and the names of the background steps.
- **It is only a move.** `git diff --color-moved=zebra
  --color-moved-ws=allow-indentation-change` shows the moved blocks. The only
  other changes are reads through the `Bridge` or the session index. The pull
  request says how many lines were not moved.
- **No test changes beyond its imports.** The suite passes with the same number
  of tests, as continuous integration reports it.
- **Each mutation row moves with its line.** Its pattern still matches exactly
  once in the new file, the same tests still fail, and the ratchet records no
  new survivor.
- **The complexity count only goes down.** No function moved or created in a
  step goes over the level per function that the quality check enforces. The
  pull request body also gives ruff's count for `build_server` before and
  after the step, and it must go down. That count includes the inner
  functions, so without it the quality check's number stays flat while the
  real work happens. The figure is never committed.
- **No new module is loaded by a safety hook.** The test of what the hooks load
  stays in each step's checks.

One step goes in each member, and one or two steps in each batch. Two steps
that both touch the session index never share a batch. A real change in
behaviour goes in its own member, before or after a move, never inside one.

If a step misbehaves after it merges, its member is undone whole, by a new
commit, before any fix. No fix is mixed into a move.

After the split, and not before it, the quality check changes how it counts.
Each function gets a level of its own, not only the worst one in its module.
An outer function also gets a second figure that includes the functions
defined inside it. Then no other module can grow tangled code hidden inside
one outer function.
It waits until after the split so that no step's number jumps for a reason
the step did not cause. That change gets an issue of its own when step 8
lands, so it is not lost.

## Consequences

- Each tool can be found in a file named for what it does, and reviewed there.
- Two changes to different tools stop clashing in one function.
- Worse: about ten batches carry a move each, and each costs a review. The
  bridge does nothing new for the owner while that runs.
- Worse: while the moves run, the code is half in one shape and half in the
  other. A builder must look in both places until step 8 lands.
- The quality check's complexity figure stays about where it is. Anyone judging
  the work by that number will see no gain, and should judge it by the above.
- The tool surface check grows to cover routes and background steps, and keeps
  that after the split.

## Related

- [ADR-CV-005](ADR-CV-005-how-a-change-is-made.md), one change per pull request
- [ADR-CV-009](ADR-CV-009-main-keeps-the-quality-levels.md), the quality levels
- [ADR-CV-023](ADR-CV-023-the-mutation-run-and-ratchet-run-once-per-batch.md),
  batches, and so one or two steps per batch
- `src/claude_voice/server.py`, `src/claude_voice/serve/`
