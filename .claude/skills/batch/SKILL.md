---
name: batch
description: Build a batch of approved changes and hand it to the manager, or, as the manager, stamp, merge and deploy one. Use whenever a builder is told to build, rebuild or push a batch, or the manager is about to merge one.
---

# Building and landing a batch

The rules and the reasons for them are in the contributing guide, under
[Who merges](../../../CONTRIBUTING.md#who-merges). This page holds only the
steps. When the two disagree, the guide wins.

## The builder's part

1. **Build from a clean main.** Work in the clean batch-main worktree. Fetch
   main, then check out `FETCH_HEAD` detached, as two separate commands, so the
   gates load from main. Then run `scripts/batch.py build`. If you build by
   hand instead, say so in the batch body, and say when.
2. **Members are branches.** Each member comes as a branch and a commit, never
   as a pull request of its own. Mend a clash right after the member that
   caused it, as a commit of its own.
3. **A rebuild gets a new branch name.** Use `integration/batchNb`, then `c`,
   and never push over an older batch branch.
4. **Run the cheap checks at CI's versions.** Run the commit lint at the version
   the workflow pins, ruff and its format check, and the encoding and doc tests.
   Leave the full suite and the ratchet to CI.
5. **Fill in the red-first lines.** Take each member's
   `Red-first: existing behaviour - <file>::<test> (why)` lines from its commit
   or its brief, and copy them into the batch body.
6. **Hand the head to the manager.** Open the batch pull request as a draft.
   Send the manager its full head sha once every check is green.

## The manager's part

1. **Stamps at the full head.** Reviewers stamp only once `gh pr checks` is
   green at the head. They read the member diffs for any rise in complexity or
   duplication.
2. **The owner's yes on risky members.** A member whose tier is risky waits for
   the owner's yes. One yes can cover the whole batch.
3. **Ready, then the status by hand.** Run `gh pr ready N` first. Then post the
   `batch` status on the head by hand. CI never posts it.
4. **Merge as one.** Run
   `gh pr merge N --rebase --match-head-commit <the full 40-character sha>`.
5. **Deploy.** Call `update_bridge` with no pull first. Then call
   `update_status` until it is done. Check that `health` shows the new short
   sha, and check `plugins_status`.
6. **Close what it replaced.** Close every batch pull request this one
   replaced, with a comment naming the new one.

When members are waiting after a merge, the next batch starts right away.
