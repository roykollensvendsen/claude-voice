#!/usr/bin/env python3
"""Approved pull requests, tested together once before they reach main (ADR-CV-023).

A batch is main with each cleared pull request's commits applied on top, in the order they
were cleared, on a branch named integration/batch<N>. A member's own run holds the quick
checks only; continuous integration runs every job once, on the batch, and the batch lands
as one pull request, rebased (batch-only-checks v1).

This module holds the judgement, with GitHub and git kept out, so each part can be tested on
its own:

- `why_not`: why a pull request may not go into a batch, or nothing when it may;
- `exceptions`: the Ratchet-Exception lines the batch body copies;
- `rows_removed`: the Row removed lines the batch body copies, for its mutation run;
- `pinned`: the members' "Red-first: existing behaviour" lines the batch body copies;
- `culprit`: the pull request that breaks a batch, found by merge order;
- `chain_refusals` and `patch_refusals`: whether the batch branch is what the record says,
  proved from git, since the body can be edited;
- `merge_list`: the one merge command the manager runs once a batch is green, and the
  records it rests on. This script never merges;
- `status_targets`: the one head, the batch's, that gets the `batch` status main requires;
- `tree_check` and `close_lines`: what main holds once the batch landed, and where each
  member went.

A fix the batch's first full run needs goes on the member's own branch, by its own builder,
and the batch is built again (v1.2 b2). A commit the batch owner adds to the batch branch
changes the next member's patch, and the merge list refuses it.

A member that changes a gate file, one of the files that judge pull requests, is risky
whatever its stamps say: both reviewers stamp it and the owner says yes. Build judges each
member's own change with the gate check from this script's checkout, never with the copy in
the batch tree. Build and the merge list stop unless that checkout is main, up to date and
with no local changes. Build keeps each member's tier on this machine, outside every
branch. The merge list reads the tiers there, and a member they do not call low is risky.
Any session on this machine can write that file, as it can the stamp files. So a session
could turn a member low between build and the merge list: the file guards against slips,
not against a session that means harm.

The steps, each run by the batch owner except where it says otherwise:

    batch.py --repo O/R build --work DIR --body FILE [--owner-yes N:SHA ...]
        prints the push and the draft pull request that publish the batch
    batch.py --repo O/R bisect --pr N --work DIR --copy NEWDIR -- COMMAND ...
        runs COMMAND in the sandbox on halves of the batch, by merge order. The one step
        outside the sandbox is `uv sync --frozen`, which installs each prefix's locked
        dependencies and builds the project: a member that changes the build system runs
        its build there, with the network
    batch.py --repo O/R merge-list --pr N [--owner-yes N:SHA ...] [--clone DIR]
        prints the status line on the batch head and the batch's one merge line; the
        manager runs them
    batch.py --repo O/R verify --pr N [--clone DIR]
        after the merge: main's tree, and main's own run there
    batch.py --repo O/R close --pr N [--clone DIR]
        prints the command that closes each member with where it landed
    batch.py --repo O/R doctor
        read-only: main requires exactly `gate`, from GitHub Actions, and `batch`

The verdict files and the owner's yes records are plain files on this machine. They are read
as the reviewers' and the manager's word, as every reviewer reads them today. They guard
against slips and habits, not against a session that means harm.

A reviewer's verdict file holds these fields, and this script reads each of them:

- `by`, `verdict` (approve or changes), `head`, `patch_id`, `tier` and `at`;
- `ratchet_exceptions`: the Ratchet-Exception lines the body held when the stamp was given;
- `red_first`: the "Red-first: existing behaviour" lines the body held then;
- `rows_removed`: the "Row removed: <rule> - <reason>" lines the reviewer read and accepted
  (batch-only-checks v1.4). A batch copies a line only when every approving stamp recorded it.
"""

from __future__ import annotations

import argparse
import functools
import importlib.util
import json
import re
import string
import subprocess
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

# This checkout's own code, found even under `python -I`, which puts neither folder on the path.
_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE), str(_HERE.parent / "src")]

import mutate  # noqa: E402  # it reads the Row removed lines, so the batch reads them the same way
import ratchet  # noqa: E402  # it reads the Ratchet-Exception lines, so the batch reads them the same way
import red_first  # noqa: E402  # it is what reads the excuses, so the batch reads them the same way

from claude_voice.tracker import verdicts  # noqa: E402

FULL_SHA = re.compile(r"[0-9a-f]{40}")
#: The reviewers a risky pull request needs, by the name each signs its verdicts with.
RISKY_NEEDS = ("quality-claude-voice", "voice-architect")
#: The shortest patch-id a stamp may record and still be compared.
SHORT = 8
BATCH = "integration/"
#: A batch branch's number, with an optional dash before it and any rebuild letters after.
NUMBERED = re.compile(rf"{BATCH}batch-?(\d+)[a-z]*")


def full_sha(value: str) -> str:
    """`value`, when it is a full 40-character lowercase sha."""
    if not FULL_SHA.fullmatch(value):
        raise ValueError(f"not a full sha: {value!r}")
    return value


@dataclass
class Member:
    """One pull request as the batch sees it."""

    number: int
    head: str
    patch_id: str  # as applied onto the batch so far, in full
    draft: bool
    ci_green: bool
    stamps: list[dict[str, Any]] = field(default_factory=list)
    yes: dict[str, Any] | None = None
    body: str = ""
    #: Why it is risky whatever its stamps say: the gate files it changes, or no local record
    #: that says it is low.
    gates: list[str] = field(default_factory=list)


def _approving(m: Member) -> list[dict[str, Any]]:
    return [s for s in m.stamps if s.get("verdict") == "approve" and s.get("head") == m.head]


def _risky(m: Member) -> bool:
    # RULE: a member that touches a gate file is risky whatever its stamps say
    if m.gates:
        return True
    # RULE: a pull request is low only when every stamp says low
    return not all(s.get("tier") == "low" for s in m.stamps)


def _when(at: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(at)).timestamp()
    except ValueError:
        return None


def _yes_holds(m: Member, built: str) -> bool:
    yes = m.yes or {}
    # RULE: a risky pull request needs the owners yes recorded before the build
    if yes.get("head") != m.head:
        return False
    if yes.get("source") == "manager-attested":
        return True
    at, start = _when(yes.get("at")), _when(built)
    return yes.get("source") == "checked" and at is not None and start is not None and at < start


def _not_ready(m: Member) -> list[str]:
    """The one reason a draft or a red pull request is left out, before its stamps are read."""
    # RULE: a draft is not cleared
    if m.draft:
        return ["it is a draft"]
    # RULE: a pull request whose own checks are not green is not cleared
    if not m.ci_green:
        return ["its own checks are not green at its head"]
    return []


def _stamp_faults(m: Member, s: dict[str, Any]) -> list[str]:
    """What is wrong with one approving stamp of `m`."""
    found = []
    recorded = str(s.get("patch_id") or "")
    # RULE: a pull request whose patch moved is not cleared
    if len(recorded) < SHORT or not m.patch_id.startswith(recorded):
        found.append(f"{s.get('by')} stamped patch {recorded[:SHORT]}, and as applied it is {m.patch_id[:SHORT]}")
    # RULE: a stamp that does not record its exceptions leaves the pull request out
    if not isinstance(s.get("ratchet_exceptions"), list):
        found.append(f"{s.get('by')}'s stamp does not record its ratchet exceptions")
    return found


def _risky_faults(m: Member, stamps: list[dict[str, Any]], built: str) -> list[str]:
    """What a risky `m` still lacks: a stamp from each reviewer, and the owner's yes."""
    found: list[str] = []
    by = {str(s.get("by")) for s in stamps}
    # RULE: a risky pull request needs both stamps
    found += [f"risky, and {who} has not stamped its head" for who in RISKY_NEEDS if who not in by]
    if not _yes_holds(m, built):
        found.append("risky, and the owner's yes for its head is not recorded")
    return found


def why_not(m: Member, built: str) -> list[str]:
    """Why `m` may not go into a batch built at `built`; empty when it is cleared."""
    if not_ready := _not_ready(m):
        return not_ready
    stamps = _approving(m)
    at_head = [s for s in m.stamps if s.get("head") == m.head]
    # RULE: a stamp at its head that does not approve leaves the pull request out
    against = [f"{s.get('by')} says {s.get('verdict')} at its head" for s in at_head if s.get("verdict") != "approve"]
    # RULE: a stamp at another head does not count
    if not stamps:
        return ["no approving stamp at its head", *against]
    found = list(against)
    for s in stamps:
        found += _stamp_faults(m, s)
    found += unrecorded(m)
    if _risky(m):
        found += _risky_faults(m, stamps, built)
    return found


def checked_yes(rows: Iterable[dict[str, Any]], repo: str, number: int, head: str) -> dict[str, Any] | None:
    """The owner's yes for pull request `number` at `head`, from the decision checks' log.

    Only an accepted check counts, whose decision names this pull request and whose sha is
    `head` and was matched when it was checked.
    """
    names = {f"#{number}", f"{repo}#{number}"}
    for row in rows:
        decision = row.get("decision") or {}
        # RULE: the owners yes is taken only from an accepted check of this pull request at its head
        if row.get("result") != "accepted" or row.get("sha_matched") is not True:
            continue
        if str(decision.get("item")) in names and decision.get("sha") == head:
            return {"source": "checked", "head": head, "at": row.get("at"), "uuid": row.get("uuid")}
    return None


ATTESTED = re.compile(r"(?P<number>[1-9][0-9]*):(?P<sha>[0-9a-f]{40})")


def attested(flags: Iterable[str]) -> dict[int, dict[str, Any]]:
    """The owner's yes the manager attests to, from repeated --owner-yes N:sha flags."""
    out = {}
    for flag in flags:
        match = ATTESTED.fullmatch(flag)
        # RULE: an attested yes must be a number and a full sha
        if not match:
            raise ValueError(f"--owner-yes takes N:<40-character sha>, not {flag!r}")
        out[int(match["number"])] = {"source": "manager-attested", "head": match["sha"]}
    return out


def exceptions(members: Iterable[Member]) -> list[str]:
    """The Ratchet-Exception lines every approving stamp of a pull request recorded, tagged."""
    out = []
    for m in members:
        recorded = [s.get("ratchet_exceptions") for s in _approving(m)]
        if not recorded or not all(isinstance(r, list) for r in recorded):
            continue
        # RULE: only exceptions every stamp recorded are copied tagged with their pull request
        shared = set.intersection(*(set(map(str, r)) for r in recorded if isinstance(r, list)))
        out += [f"{line} (#{m.number})" for line in sorted(shared)]
    return out


def rows_removed(members: Iterable[Member]) -> list[str]:
    """The Row removed lines every approving stamp of a pull request recorded, tagged.

    The batch's selected mutation run fails on a row removed without one (batch-only-checks
    v1.4). A stamp that kept no record copies nothing, so a line added after review fails closed.
    """
    out = []
    for m in members:
        recorded = [s.get("rows_removed") for s in _approving(m)]
        lists = [set(map(str, r)) for r in recorded if isinstance(r, list)]
        # RULE: only a removed row every stamp recorded is copied tagged with its pull request
        agreed = set.intersection(*lists) if lists and len(lists) == len(recorded) else set()
        out += [f"{row} (#{m.number})" for row in sorted(agreed)]
    return out


#: A line saying a test only pins behaviour that was already there, as red_first.py reads it.
PINNED = re.compile(r"^[ \t]*(Red-first:[ \t]*existing behaviou?r[ \t]*[-–—].*?)[ \t]*$", re.MULTILINE)


def _excused(lines: Iterable[Any]) -> set[str]:
    """The tests the lines excuse, read with red_first.py's own pattern so the two never drift."""
    return {m.group(1) for line in lines if (m := red_first.MARKER.search(str(line).strip()))}


def _recorded(s: dict[str, Any]) -> set[str]:
    """The tests a stamp saw excused in the body at its head; none when it kept no record."""
    lines = s.get("red_first")
    return _excused(lines) if isinstance(lines, list) else set()


def unrecorded(m: Member) -> list[str]:
    """Each approving stamp that did not see every excuse the body holds now, and the tests it missed.

    The body is not covered by a stamp, so a line added after review would excuse its own test (#538).
    """
    live = _excused(PINNED.findall(m.body))
    found = []
    for s in _approving(m):
        # RULE: an excuse in the body that a stamp did not record leaves the pull request out
        missed = sorted(live - _recorded(s))
        if missed:
            found.append(f"{s.get('by')}'s stamp did not record the red-first excuse for {', '.join(missed)}")
    return found


def pinned(members: Iterable[Member]) -> list[str]:
    """Each member's lines excusing a test that passed before, tagged with its pull request.

    The batch runs red-first over all its members' tests at once, so it needs their excuses too.
    Only a line every approving stamp recorded is copied.
    """
    out: list[str] = []
    for m in members:
        stamps = _approving(m)
        seen_by_all = set.intersection(*(_recorded(s) for s in stamps)) if stamps else set()
        # RULE: only an excuse every stamp recorded is copied
        lines = [line for line in dict.fromkeys(PINNED.findall(m.body)) if set() < _excused([line]) <= seen_by_all]
        # RULE: a members existing behaviour lines are copied tagged with its pull request
        out += [f"{line} (#{m.number})" for line in lines]
    return out


def branch_name(taken: set[str], rebuild: int | None = None) -> str:
    """integration/batch<N>, one past the highest batch number among the names `taken`.

    batch11c, a rebuild of batch 11, counts as 11; a name with no batch number counts as none.
    With `rebuild`, the batch skill's rebuild name instead: that number with the first letter
    from b on that no name in `taken` holds, so an older batch branch is never pushed over."""
    if rebuild is not None:
        # RULE: a rebuilt batch keeps its number and takes the next free letter
        free = [c for c in string.ascii_lowercase[1:] if f"{BATCH}batch{rebuild}{c}" not in taken]
        # RULE: a rebuild past the last letter stops with a plain message
        if not free:
            raise Stop(f"every rebuild name up to {BATCH}batch{rebuild}z is taken; build under a new number")
        return f"{BATCH}batch{rebuild}{free[0]}"
    numbers = [int(m.group(1)) for name in taken if (m := NUMBERED.fullmatch(name))]
    # RULE: the batch branch is numbered one past the highest batch and never reuses a name
    highest = max(numbers, default=0)
    return f"{BATCH}batch{highest + 1}"


def culprit(order: Sequence[int], fails: Callable[[Sequence[int]], bool]) -> int | None:
    """The pull request whose prefix first fails, found by halving; None when nothing is to blame.

    `fails(prefix)` runs the batch made of that prefix of `order`. The whole batch has already
    failed once, in its own run. Before it names anyone, the prefix that names the culprit is
    run once more and must fail, and the prefix just before it must pass. So one flaky run,
    whether a false fail or a false pass, never blames a pull request.
    """
    low, high = 0, len(order)  # the shortest failing prefix is longer than low, at most high
    while high - low > 1:
        mid = (low + high) // 2
        if fails(order[:mid]):
            high = mid
        else:
            low = mid
    # RULE: a failing prefix is run again before a culprit is named
    if not fails(order[:high]):
        return None
    # RULE: a culprit is named only when the prefix before it passes again
    if fails(order[: high - 1]):
        return None
    return order[high - 1]


def merge_list(number: int, head: str, members: Sequence[Member], repo: str) -> list[str]:
    """The one merge command for batch `number` at `head`, then each member's records, in order.

    The batch lands as one pull request, rebased, so each member's commits keep their author.
    """
    # RULE: the merge list prints one merge line for the batch with each members records
    lines = [f"gh pr merge {number} --repo {repo} --rebase --match-head-commit {full_sha(head)}"]
    for m in members:
        lines.append(f"  #{m.number} at {m.head}, patch {m.patch_id}")
        for s in _approving(m):
            lines.append(f"  stamp: {s.get('by')}, head {s.get('head')}, patch {s.get('patch_id')}, {s.get('file')}")
        if m.yes:
            source = m.yes.get("source")
            detail = f", {m.yes.get('uuid')}" if source == "checked" else ""
            lines.append(f"  owner's yes: {source}{detail}")
    return lines


def tree_check(main_tree: str, batch_tree: str) -> list[str]:
    """Nothing when main's tree is the one the batch proved; otherwise what to do."""
    # RULE: the tree check reports a difference and passes only on equal trees
    if main_tree != batch_tree:
        return [f"main's tree is {main_tree}, and the batch's is {batch_tree}: stop, and open an issue"]
    return []


def read_stamps(reviews: Path, repo: str, number: int) -> list[dict[str, Any]]:
    """The verdict files for pull request `number` of `repo` (its bare name), each with its file name.

    A file counts only when it is plain JSON under the size limit, and its `by` is a reviewer
    who writes under that file's suffix. The rest of the judgement is `why_not`'s.
    """
    out = []
    for path in sorted(reviews.glob(f"{repo}-{number}.*.json")):
        match = verdicts.NAME.match(path.name)
        if not match or match["repo"] != repo or int(match["number"]) != number:
            continue
        body = verdicts._body(path)
        # RULE: only a stamp from a known reviewer under its own file name counts
        if body is None or match["suffix"] not in verdicts.REVIEWERS.get(str(body.get("by")), ()):
            continue
        if body.get("pr") not in (None, number, str(number)):
            continue
        out.append({**body, "file": path.name})
    return out


GREEN = {"SUCCESS", "SKIPPED", "NEUTRAL"}


def _age(c: dict[str, Any]) -> tuple[bool, str]:
    """Oldest first; a run with no start time yet (one still queued) counts as the newest."""
    return c.get("startedAt") is None, str(c.get("startedAt") or "")


def _finished(c: dict[str, Any]) -> bool:
    if c.get("__typename") == "StatusContext":
        return c.get("state") not in (None, "PENDING", "EXPECTED")
    return c.get("status") == "COMPLETED"


def ci_green(rollup: Sequence[dict[str, Any]]) -> bool:
    """Whether every check GitHub reports for a head finished, and none failed.

    GitHub lists every run at the head, reruns too. A run still going or queued counts as not
    green; otherwise the latest run of each check decides. The `batch` status is left out: it
    is what a batch sets, so a member waits on it until its batch is green.
    """
    # RULE: a pull requests own checks leave out the batch status
    rollup = [c for c in rollup if not (c.get("__typename") == "StatusContext" and c.get("context") == "batch")]
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for c in sorted(rollup, key=_age):
        latest[str(c.get("workflowName") or ""), str(c.get("name") or c.get("context") or "")] = c
    states = [
        c.get("state") if c.get("__typename") == "StatusContext" else c.get("conclusion") for c in latest.values()
    ]
    # RULE: own checks are green only when every check finished and none failed
    return bool(states) and all(_finished(c) for c in rollup) and all(state in GREEN for state in states)


def cleared_order(members: Iterable[Member]) -> list[Member]:
    """`members` in the order they were cleared: by their last approving stamp at their head."""

    def cleared(m: Member) -> tuple[float, int]:
        times = [_when(s.get("at")) for s in _approving(m)]
        return max((t for t in times if t is not None), default=float("inf")), m.number

    # RULE: the batch keeps the order the pull requests were cleared in
    return sorted(members, key=cleared)


@dataclass(frozen=True)
class Entry:
    """One member as the batch body records it, with the batch's commit after it."""

    number: int
    head: str
    patch_id: str
    tier: str
    tip: str


@dataclass(frozen=True)
class Recorded:
    branch: str
    base: str
    members: list[Entry]


RECORD = re.compile(r"<!-- batch-record\n(?P<lines>.*?)\n-->", re.S)


def render_body(
    record: Recorded,
    copied: Sequence[str],
    left_out: dict[int, list[str]],
    pins: Sequence[str] = (),
    removed: Sequence[str] = (),
) -> str:
    """The batch pull request's body: for people at the top, and the record the script reads back."""
    lines = [
        "Do not merge. This is a batch: main with each cleared pull request applied in order (ADR-CV-023).",
        "",
        f"Base: `{record.base}`",
        "",
        "| Pull request | Head | Patch-id | Tier |",
        "|---|---|---|---|",
        *(f"| #{e.number} | `{e.head}` | `{e.patch_id}` | {e.tier} |" for e in record.members),
        "",
        "Ratchet exceptions the stamps recorded, each at the start of its line, where the ratchet reads it:",
        *(list(copied) or ["none"]),
        "",
        "Tests the members say only pin behaviour already there, each at the start of its line,"
        " where red-first reads it:",
        *(list(pins) or ["none"]),
        "",
        "Mutation rows the members removed on purpose, each at the start of its line, where the mutation run reads it:",
        *(list(removed) or ["none"]),
        "",
        "Left out:",
        *([f"- #{n}: {'; '.join(why)}" for n, why in sorted(left_out.items())] or ["- none"]),
        "",
        "<!-- batch-record",
        f"branch {record.branch}",
        f"base {record.base}",
        *(f"member {e.number} {e.head} {e.patch_id} {e.tier} {e.tip}" for e in record.members),
        "-->",
    ]
    return "\n".join(lines) + "\n"


def parse_body(body: str) -> Recorded | None:
    """The record `render_body` wrote, or None when the body holds none, or a broken one."""
    found = RECORD.search(body)
    if found is None:
        return None
    fields = [line.split() for line in found["lines"].splitlines()]
    named = {f[0]: f[1] for f in fields if len(f) == 2}
    try:
        members = [Entry(int(f[1]), f[2], f[3], f[4], f[5]) for f in fields if f[0] == "member" and len(f) == 6]
        return Recorded(named["branch"], named["base"], members)
    except (KeyError, ValueError):
        return None


def merge_refusals(base: str, main_now: str, reasons: dict[int, list[str]]) -> list[str]:
    """Why the merge list may not be printed: main moved, or a member is no longer cleared."""
    out = []
    # RULE: the merge list refuses when main moved off the base or a member is no longer cleared
    if main_now != base:
        out.append(f"main is at {main_now}, not the batch's base {base}: build the batch again")
    out += [f"#{n} is no longer cleared: {'; '.join(why)}; nothing is merged" for n, why in reasons.items() if why]
    return out


def status_lines(repo: str, heads: Sequence[str], branch: str, run_url: str) -> list[str]:
    """The commands that set the `batch` status on each member head, for the manager to run."""
    return [
        f"gh api --method POST repos/{repo}/statuses/{full_sha(head)} -f state=success -f context=batch"
        f" -f description={branch} -f target_url={run_url}"
        for head in heads
    ]


def main_run(since: Sequence[str], runs: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """The newest complete main run at the batch's tree or after it; None while there is none.

    `since` holds main's commits from its tip back to the first one with the batch's tree.
    """
    ours = set(since)
    for r in runs:
        # RULE: verify waits for a complete main run at the batch tree or later
        if r.get("headSha") in ours and r.get("status") == "completed" and r.get("conclusion") != "cancelled":
            return dict(r)
    return None


#: GitHub Actions' app, the only source the `gate` check may come from.
ACTIONS_APP = 15368
REQUIRED = ("gate", "batch")


def protection_drift(checks: Iterable[dict[str, Any]]) -> list[str]:
    """What is wrong with main's required checks, read-only: exactly `gate`, from GitHub
    Actions, and `batch`, from any source."""
    have = {str(c.get("context")): c.get("app_id") for c in checks}
    out = []
    # RULE: doctor wants main to require exactly gate from actions and batch
    if have.get("gate") != ACTIONS_APP:
        out.append("main's protection does not require gate from GitHub Actions")
    if "batch" not in have:
        out.append("main's protection does not require batch")
    extra = sorted(set(have) - set(REQUIRED))
    out += [f"main's protection also requires {name}; only gate and batch should be required" for name in extra]
    return out


def status_targets(batch_head: str, last_tip: str, green: bool) -> list[str]:
    """The one head that gets the `batch` status: the batch's own, at its last recorded tip,
    once its whole run is green. A member head never gets it, so no member merges alone."""
    # RULE: the batch status goes only on the batch head at its last tip after its whole run is green
    if not green or batch_head != last_tip:
        return []
    return [full_sha(batch_head)]


def chain_refusals(chain: Sequence[str], entries: Sequence[Entry], head: str) -> list[str]:
    """Why the recorded tips are not the batch branch as it stands; empty when they are.

    `chain` is the branch's first-parent commits after the base, oldest first. Each recorded
    tip must be on it, in order, the last one at its end and at the batch's head.
    """
    out = []
    # RULE: the merge list refuses a batch head that is not its last recorded tip
    if head != entries[-1].tip:
        out.append(f"the batch's head {head} is not its last recorded tip {entries[-1].tip}: build the batch again")
    at = [chain.index(e.tip) if e.tip in chain else -1 for e in entries]
    ordered = all(a < b for a, b in zip(at, at[1:], strict=False))
    # RULE: the recorded tips must be the batch branchs own first parent chain
    if not chain or -1 in at or not ordered or at[-1] != len(chain) - 1:
        out.append("the recorded tips are not the batch branch's own first-parent chain: build the batch again")
    return out


def patch_refusals(entries: Sequence[Entry], recomputed: dict[int, str]) -> list[str]:
    """Each member whose patch as the branch holds it is not the one the body records.

    The body can be edited, so the patch is worked out again from git, each member's step from
    the tip before it. A commit added between two members changes the later one's patch.
    """
    # RULE: a members patch is recomputed from the branch and must equal the recorded one
    return [
        f"#{e.number}'s patch as applied is {recomputed.get(e.number, 'missing')[:SHORT]}, and the body"
        f" records {e.patch_id[:SHORT]}: build the batch again"
        for e in entries
        if recomputed.get(e.number) != e.patch_id
    ]


def _latest(rollup: Iterable[dict[str, Any]], name: str) -> dict[str, Any]:
    """The latest run of the check `name`, or an empty one when there is none."""
    runs = sorted((c for c in rollup if c.get("name") == name), key=_age)
    return runs[-1] if runs else {}


#: The only jobs a batch's run may skip. The list is main's own: the batch's gate reads the scope
#: from the batch tree, which a member could have changed so the batch reads as a member run.
BATCH_MAY_SKIP = frozenset({"dependabot-batch"})


#: Every job a batch's run must report as passed. The list is main's own too: the workflow and
#: the gate's needs live in files a member can change, and a job taken out of both would leave
#: the run green with nothing skipped (#605). A test holds it to the workflows.
BATCH_REQUIRED = frozenset(
    {
        "scope",
        "commits",
        "checks (3.12)",
        "checks (3.13)",
        "windows",
        "clean-install",
        "quality",
        "template",
        "voice-checks",
        "gate",
        "red-first",
        "tool-surface",
    }
)


def _unpassed(rollup: Sequence[dict[str, Any]]) -> list[str]:
    """The jobs main requires of a batch whose latest run in it is missing or did not pass."""
    return sorted(n for n in BATCH_REQUIRED if _latest(rollup, n).get("conclusion") != "SUCCESS")


def _skipped(rollup: Sequence[dict[str, Any]]) -> list[str]:
    """The checks whose latest run in the batch was skipped, and that main does not let it skip."""
    names = {str(c.get("name")) for c in rollup if c.get("__typename") == "CheckRun"}
    return sorted(n for n in names - BATCH_MAY_SKIP if _latest(rollup, n).get("conclusion") == "SKIPPED")


def run_refusals(rollup: Sequence[dict[str, Any]]) -> list[str]:
    """Nothing when the batch's own run is wholly green, its gate passed and it skipped nothing
    that main's own list does not allow."""
    gate = _latest(rollup, "gate")
    passed = gate.get("status") == "COMPLETED" and gate.get("conclusion") == "SUCCESS"
    out = []
    # RULE: the merge list refuses a batch whose run is not wholly green with the gate passed
    if not (passed and ci_green(rollup)):
        out.append("the batch's run is not wholly green at its head, with the gate passed")
    # RULE: a batch run that skipped a job main does not let it skip is refused
    out += [f"the batch's run skipped {name}, which a batch must run" for name in _skipped(rollup)]
    # RULE: a batch run without each job main requires passed is refused
    out += [f"the batch's run has no passed {name}, which main requires of a batch" for name in _unpassed(rollup)]
    return out


def body_refusals(body: str, members: Sequence[Member]) -> list[str]:
    """Each kind of line CI reads from the batch body that differs from what the stamps recorded.

    The body can be edited after the batch is built, so the lines are worked out again from the
    stamps, and compared as the ratchet and the mutation run read them.
    """
    out = []
    copied = {
        "Ratchet-Exception": (ratchet.exceptions, exceptions(members)),
        "Row removed": (mutate.removals_named, rows_removed(members)),
    }
    for kind, (read, recorded) in copied.items():
        # RULE: the merge list refuses a body whose copied lines the stamps did not record
        if read(body) != read("\n".join(recorded)):
            out.append(f"the batch body's {kind} lines are not the ones the stamps recorded: build the batch again")
    return out


def close_lines(
    repo: str,
    number: int,
    entries: Sequence[Entry],
    batch_chain: Sequence[str],
    main_chain: Sequence[str],
    tree: Callable[[str], str],
) -> list[str]:
    """The command that closes each member with where it landed on main.

    The batch landed rebased onto its base, so the k-th commit after the base on main is the
    k-th on the batch branch. Each member's tip and the main commit at its place must hold the
    same tree.
    """
    lines, wrong = [], []
    for e in entries:
        k = batch_chain.index(e.tip) if e.tip in batch_chain else len(main_chain)
        # RULE: close maps each member to the main commit at its tips place
        landed = main_chain[k] if k < len(main_chain) else ""
        # RULE: close refuses a member whose tip tree differs from its landed commit
        if not landed or tree(landed) != tree(e.tip):
            wrong.append(f"#{e.number}: main holds no commit with its tip's tree at its place; stop, and open an issue")
            continue
        lines.append(f'gh pr close {e.number} --repo {repo} --comment "Landed in #{number} as {landed}."')
    if wrong:
        raise Stop("\n".join(wrong))
    return lines


# The command. GitHub comes in as `gh`, a callable that runs `gh` with its arguments and returns
# what it printed, so the tests can stand in for it. Git runs for real, in folders the caller names.

Gh = Callable[[Sequence[str]], str]
STATE = Path("~/.local/state/claude-voice").expanduser()
ROOT = Path(__file__).resolve().parent.parent
SANDBOX = ROOT / ".claude/skills/review-contribution/sandboxed.sh"
#: The gate check, read from this script's own checkout, which is main's: never from the batch
#: tree, where a member could have changed it to judge itself.
GATES = ROOT / "packages/voice-checks/src/voice_checks/gates.py"
#: Where build keeps each batch's tiers, outside every branch, so no member can change them.
BATCHES = "batches"
CHECKS_LOG = "decision-checks.jsonl"
FIELDS = "number,headRefOid,headRefName,isDraft,statusCheckRollup,body"


class Stop(Exception):
    """A step that cannot go on; its message says why, and nothing was changed on GitHub."""


def git(where: Path, *args: str, stdin: str | None = None) -> str:
    # A repository's own hooks never run here: the batch applies other sessions' commits.
    command = ["git", "-C", str(where), "-c", "core.hooksPath=/dev/null", *args]
    return subprocess.run(command, input=stdin, text=True, capture_output=True, check=True).stdout.strip()


def _patch_id(where: Path, before: str, after: str) -> str:
    """The stable patch-id of the change from `before` to `after`, in full."""
    return git(where, "patch-id", "--stable", stdin=git(where, "diff", before, after) + "\n").partition(" ")[0]


def _chain(where: Path, base: str, ref: str) -> list[str]:
    """`ref`'s first-parent commits after `base`, oldest first."""
    return git(where, "rev-list", "--first-parent", "--reverse", f"{base}..{ref}").split()


def real_gh(args: Sequence[str]) -> str:
    return subprocess.run(["gh", *args], text=True, capture_output=True, check=True).stdout


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _member(
    pr: dict[str, Any], repo: str, reviews: Path, rows: list[dict[str, Any]], vouched: dict[int, Any]
) -> Member:
    number, head = int(pr["number"]), str(pr["headRefOid"])
    name = repo.rpartition("/")[2]
    yes = checked_yes(rows, name, number, head) or vouched.get(number)
    stamps = read_stamps(reviews, name, number)
    green = ci_green(pr.get("statusCheckRollup") or [])
    return Member(number, head, "", bool(pr["isDraft"]), green, stamps, yes, str(pr.get("body") or ""))


def _apply(work: Path, tip: str, number: int) -> str | None:
    """The batch's new tip with pull request `number` rebased onto `tip`, or None on a conflict."""
    git(work, "fetch", "--quiet", "origin", f"pull/{number}/head:refs/batch/{number}")
    since = git(work, "merge-base", "origin/main", f"refs/batch/{number}")
    git(work, "checkout", "--quiet", "--detach", f"refs/batch/{number}")
    try:
        git(work, "rebase", "--quiet", "--onto", tip, since)
    except subprocess.CalledProcessError:
        git(work, "rebase", "--abort")
        git(work, "checkout", "--quiet", "--detach", tip)
        return None
    return git(work, "rev-parse", "HEAD")


def harder_to_follow(work: Path, base: str, tip: str, allowed: Iterable[str]) -> list[str]:
    """What the quality job's complexity measure would refuse in the batch, found in seconds.

    The quality job takes over an hour, mostly for its mutation run. Two members can each stay
    within the level alone and pass it together, so the batch is measured as a whole here."""
    if "complexity" in ratchet.exceptions("\n".join(allowed)):
        return []
    levels = []
    for rev in (base, tip):
        git(work, "checkout", "--quiet", "--detach", rev)
        levels.append(ratchet.complexity(work / "src"))
    # RULE: a batch is measured as a whole, from main to its tip
    return ratchet.complexity_found(*levels)


@dataclass(frozen=True)
class Where:
    """The folders a step reads and writes."""

    reviews: Path
    state: Path


def build(
    gh: Gh,
    repo: str,
    url: str,
    work: Path,
    body_file: Path,
    where: Where,
    owner_yes: Sequence[str],
    rebuild: int | None = None,
) -> list[str]:
    """Build the batch in `work`, a new clone of `url`, and return the two commands that publish it.
    With `rebuild`, it is that batch built again, under its number and the next free letter."""
    built = datetime.now().astimezone().isoformat()
    candidates = _candidates(gh, repo, where, attested(owner_yes))
    subprocess.run(["git", "clone", "--quiet", url, str(work)], check=True)
    base = git(work, "rev-parse", "origin/main")
    trusted(ROOT, base)
    git(work, "checkout", "--quiet", "--detach", base)
    entries, chosen, left_out, tip = _stack(work, base, candidates, built)
    if not entries:
        raise Stop("nothing is cleared: " + "; ".join(f"#{n}: {', '.join(w)}" for n, w in sorted(left_out.items())))
    if found := harder_to_follow(work, base, tip, exceptions(chosen)):
        raise Stop(
            "the batch would fail the quality job: " + "; ".join(found) + "; split it in the member that adds it"
        )
    heads = git(work, "ls-remote", "--heads", "origin", f"{BATCH}*")
    branch = branch_name({line.split("refs/heads/")[-1] for line in heads.splitlines()}, rebuild)
    git(work, "branch", branch, tip)
    _keep_tiers(where.state, branch, entries)
    record = Recorded(branch, base, entries)
    body = render_body(record, exceptions(chosen), left_out, pinned(chosen), rows_removed(chosen))
    body_file.write_text(body, encoding="utf-8", newline="")
    return [
        f"git -C {work} push origin {branch}",
        f"gh pr create --repo {repo} --draft --base main --head {branch}"
        f" --title 'batch: {branch}' --body-file {body_file}",
    ]


def _candidates(gh: Gh, repo: str, where: Where, vouched: dict[int, Any]) -> list[Member]:
    """The open pull requests, batches aside, with at least one approving stamp at their head."""
    rows = read_jsonl(where.state / CHECKS_LOG)
    prs = json.loads(gh(["pr", "list", "--repo", repo, "--state", "open", "--limit", "100", "--json", FIELDS]))
    candidates = [
        _member(pr, repo, where.reviews, rows, vouched) for pr in prs if not str(pr["headRefName"]).startswith(BATCH)
    ]
    # A pull request whose stamps are all at an older head is not a candidate, so it is not listed.
    return [m for m in candidates if _approving(m)]


def _stack(
    work: Path, base: str, candidates: list[Member], built: str
) -> tuple[list[Entry], list[Member], dict[int, list[str]], str]:
    """Apply each cleared candidate in turn on `base`; give the entries, members, reasons and tip."""
    tip = base
    entries: list[Entry] = []
    chosen: list[Member] = []
    left_out: dict[int, list[str]] = {}
    for m in cleared_order(candidates):
        if m.draft or not m.ci_green:
            left_out[m.number] = why_not(m, built)
            continue
        after = _apply(work, tip, m.number)
        if after is None:
            left_out[m.number] = ["it does not apply cleanly on the batch so far"]
            continue
        m.patch_id = _patch_id(work, tip, after)
        m.gates = gate_changes(work, tip, after)
        why = why_not(m, built)
        if why:
            left_out[m.number] = why
            git(work, "checkout", "--quiet", "--detach", tip)
            continue
        entries.append(Entry(m.number, m.head, m.patch_id, "risky" if _risky(m) else "low", after))
        chosen.append(m)
        tip = after
    return entries, chosen, left_out, tip


def _keep_tiers(state: Path, branch: str, entries: list[Entry]) -> None:
    """Keep each member's tier on this machine, where the merge list reads it back."""
    kept = local_record(state, branch)
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text(json.dumps({"tiers": {str(e.number): e.tier for e in entries}}), encoding="utf-8", newline="")


def trusted(root: Path, main: str) -> None:
    """Stop unless `root`, this script's checkout, is main at `main` with no local changes. Its
    gate check is the one that judges, so a feature branch's copy must never stand in for it."""
    head = git(root, "rev-parse", "HEAD")
    # RULE: a batch step runs only from a checkout at main
    if head != main:
        raise Stop(f"{root} is at {head}, not at main's {main}: run this from a checkout of main, updated")
    # RULE: a batch step runs only from a checkout with no local changes
    if git(root, "status", "--porcelain"):
        raise Stop(f"{root} has local changes: run this from a clean checkout of main")


@functools.cache
def _gates() -> Any:
    """The gate check from this script's own checkout, loaded by its path."""
    spec = importlib.util.spec_from_file_location("main_gates", GATES)
    if spec is None or spec.loader is None:
        raise Stop(f"the gate check {GATES} cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def gate_changes(work: Path, tip: str, after: str) -> list[str]:
    """How the one member applied from `tip` to `after` touches a gate; empty when it does not."""
    gates = _gates()
    try:
        # RULE: each member is judged on its own change, by the gate check on main
        return list(gates.judge(work, tip, after))
    except gates.GateError as failed:
        # RULE: a member whose change cannot be judged is risky
        return [f"its change could not be judged: {failed}"]


def local_record(state: Path, branch: str) -> Path:
    """Where build keeps a batch's tiers on this machine."""
    return state / BATCHES / (branch.replace("/", "-") + ".json")


def kept_tiers(state: Path, branch: str) -> dict[str, str]:
    """Each member's tier as build kept it; empty when the record is missing or cannot be read."""
    try:
        kept = json.loads(local_record(state, branch).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    tiers = kept.get("tiers") if isinstance(kept, dict) else None
    return {str(k): str(v) for k, v in tiers.items()} if isinstance(tiers, dict) else {}


def _record(gh: Gh, repo: str, number: int) -> tuple[Recorded, dict[str, Any]]:
    fields = "body,headRefOid,statusCheckRollup,state"
    pr = json.loads(gh(["pr", "view", str(number), "--repo", repo, "--json", fields]))
    record = parse_body(str(pr.get("body") or ""))
    if record is None:
        raise Stop(f"#{number} holds no batch record")
    return record, pr


def bisect(
    gh: Gh, repo: str, number: int, work: Path, copy: Path, command: Sequence[str], run: Callable[..., int]
) -> str:
    """Find the member that breaks the batch, running `command` in the sandbox on each prefix."""
    record, _ = _record(gh, repo, number)
    tips = {e.number: e.tip for e in record.members}
    subprocess.run(["git", "clone", "--quiet", "--no-checkout", str(work), str(copy)], check=True)

    def fails(prefix: Sequence[int]) -> bool:
        commit = tips[prefix[-1]] if prefix else record.base
        git(copy, "checkout", "--quiet", "--detach", commit)
        run(["uv", "sync", "--frozen", "--quiet"], cwd=copy)
        failed = run([str(SANDBOX), str(copy), *command], cwd=copy) != 0
        print(f"{' '.join(f'#{n}' for n in prefix) or 'base'}: {'fails' if failed else 'passes'}")
        return failed

    found = culprit([e.number for e in record.members], fails)
    return f"culprit: #{found}" if found else "no culprit: the failure did not come back"


def _members_now(
    gh: Gh, repo: str, record: Recorded, where: Where, owner_yes: Sequence[str], patches: dict[int, str]
) -> tuple[list[Member], dict[int, list[str]]]:
    """Each member as GitHub and the stamps see it now, judged at its patch as the branch holds it."""
    vouched = attested(owner_yes)
    rows = read_jsonl(where.state / CHECKS_LOG)
    built = datetime.now().astimezone().isoformat()
    members, reasons = [], {}
    tiers = kept_tiers(where.state, record.branch)
    for e in record.members:
        pr = json.loads(gh(["pr", "view", str(e.number), "--repo", repo, "--json", FIELDS]))
        m = _member(pr, repo, where.reviews, rows, vouched)
        m.patch_id = patches.get(e.number, e.patch_id)
        # RULE: a member the local record does not call low is risky at the merge list
        m.gates = [] if tiers.get(str(e.number)) == "low" else ["the local record does not call it low"]
        reasons[e.number] = ["it has a new commit since the batch was built"] if m.head != e.head else why_not(m, built)
        members.append(m)
    return members, reasons


def _from_git(clone: Path, record: Recorded, head: str) -> tuple[list[str], dict[int, str]]:
    """What git says against the record: why the chain is wrong, and each member's patch as
    the branch holds it. The patches are worked out only on a chain that holds."""
    git(clone, "fetch", "--quiet", "origin", record.branch)
    wrong = chain_refusals(_chain(clone, record.base, f"origin/{record.branch}"), record.members, head)
    if wrong:
        return wrong, {}
    patches, before = {}, record.base
    for e in record.members:
        patches[e.number], before = _patch_id(clone, before, e.tip), e.tip
    return patch_refusals(record.members, patches), patches


def merge_commands(gh: Gh, repo: str, number: int, where: Where, owner_yes: Sequence[str], clone: Path) -> list[str]:
    """The status and merge lines for a green batch, after checking it against git and every
    member again. All or none: one refusal prints nothing to run."""
    record, batch_pr = _record(gh, repo, number)
    main_now = json.loads(gh(["api", f"repos/{repo}/commits/main"]))["sha"]
    trusted(ROOT, main_now)
    head = str(batch_pr["headRefOid"])
    refusals, patches = _from_git(clone, record, head)
    members, reasons = _members_now(gh, repo, record, where, owner_yes, patches)
    refusals += merge_refusals(record.base, main_now, reasons)
    rollup = batch_pr.get("statusCheckRollup") or []
    refusals += run_refusals(rollup)
    refusals += body_refusals(str(batch_pr.get("body") or ""), members)
    heads = status_targets(head, record.members[-1].tip, not refusals)
    if refusals or not heads:
        raise Stop("\n".join(refusals))
    run_url = str(_latest(rollup, "gate").get("detailsUrl"))
    return status_lines(repo, heads, record.branch, run_url) + merge_list(number, head, members, repo)


def _landed(batch_pr: dict[str, Any], number: int) -> None:
    """Stop unless the batch pull request is merged: before that, nothing of it is on main."""
    # RULE: verify waits until the batch pull request is merged
    if batch_pr.get("state") != "MERGED":
        raise Stop(f"#{number} is {batch_pr.get('state')}, not merged: nothing of the batch landed")


def verify(gh: Gh, repo: str, number: int, clone: Path) -> list[str]:
    """Whether main now holds the batch's tree, and how main's own run there went."""
    record, batch_pr = _record(gh, repo, number)
    _landed(batch_pr, number)
    git(clone, "fetch", "--quiet", "origin", "main", record.branch)
    want = git(clone, "rev-parse", f"{record.members[-1].tip}^{{tree}}")
    since = []
    for line in git(clone, "log", "--first-parent", "--format=%H %T", f"{record.base}..origin/main").splitlines():
        sha, tree = line.split()
        since.append(sha)
        if tree == want:
            break
    else:
        raise Stop("\n".join(tree_check(git(clone, "rev-parse", "origin/main^{tree}"), want)))
    runs = json.loads(
        gh(
            [
                "run",
                "list",
                "--repo",
                repo,
                "--branch",
                "main",
                "--event",
                "push",
                "--workflow",
                "checks.yml",
                "--limit",
                "30",
                "--json",
                "headSha,status,conclusion,url",
            ]
        )
    )
    found = main_run(since, runs)
    if found is None:
        raise Stop(f"main holds the batch's tree {want}; waiting for a complete main run there")
    lines = [f"main holds the batch's tree {want}", f"main's run: {found['conclusion']}, {found['url']}"]
    if found["conclusion"] != "success":
        raise Stop("\n".join(lines))
    return lines


def close(gh: Gh, repo: str, number: int, clone: Path) -> list[str]:
    """The commands that close each member with where it landed. The batch pull request was
    closed by its own merge; its branch is left for the manager to delete."""
    record, batch_pr = _record(gh, repo, number)
    _landed(batch_pr, number)
    git(clone, "fetch", "--quiet", "origin", "main", record.branch)
    batch_chain = _chain(clone, record.base, f"origin/{record.branch}")
    main_chain = _chain(clone, record.base, "origin/main")
    return close_lines(
        repo, number, record.members, batch_chain, main_chain, lambda sha: git(clone, "rev-parse", f"{sha}^{{tree}}")
    )


def doctor(gh: Gh, repo: str) -> list[str]:
    checks = json.loads(gh(["api", f"repos/{repo}/branches/main/protection/required_status_checks"]))
    return protection_drift(checks.get("checks") or [])


def main(argv: Sequence[str] | None = None, gh: Gh = real_gh) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True, help="owner/name on GitHub")
    parser.add_argument("--reviews", type=Path, default=STATE / "reviews")
    parser.add_argument("--state", type=Path, default=STATE)
    steps = parser.add_subparsers(dest="step", required=True)
    one = steps.add_parser("build", help="apply the cleared pull requests onto main in a new clone")
    one.add_argument("--work", type=Path, required=True, help="a new folder for the batch's clone")
    one.add_argument("--body", type=Path, required=True, help="where to write the batch's body")
    one.add_argument("--owner-yes", action="append", default=[], metavar="N:SHA")
    one.add_argument("--origin", help="where to clone from; GitHub's address for --repo when left out")
    one.add_argument("--rebuild", type=int, metavar="N", help="build batch N again, as batchNb, then c")
    for name in ("bisect", "merge-list", "verify", "close"):
        step = steps.add_parser(name)
        step.add_argument("--pr", type=int, required=True, help="the batch's pull request")
    steps.choices["bisect"].add_argument("--work", type=Path, required=True, help="the batch's clone")
    steps.choices["bisect"].add_argument("--copy", type=Path, required=True, help="a new folder for the runs")
    steps.choices["bisect"].add_argument("command", nargs="+")
    steps.choices["merge-list"].add_argument("--owner-yes", action="append", default=[], metavar="N:SHA")
    for name in ("merge-list", "verify", "close"):
        steps.choices[name].add_argument("--clone", type=Path, default=Path("."), help="a clone to fetch into")
    steps.add_parser("doctor", help="check main's required checks, read-only")
    args = parser.parse_args(argv)
    where = Where(args.reviews, args.state)
    try:
        if args.step == "build":
            url = args.origin or json.loads(gh(["repo", "view", args.repo, "--json", "sshUrl"]))["sshUrl"]
            lines = build(gh, args.repo, url, args.work, args.body, where, args.owner_yes, args.rebuild)
        elif args.step == "bisect":
            lines = [bisect(gh, args.repo, args.pr, args.work, args.copy, args.command, _run)]
        elif args.step == "merge-list":
            lines = merge_commands(gh, args.repo, args.pr, where, args.owner_yes, args.clone)
        elif args.step == "verify":
            lines = verify(gh, args.repo, args.pr, args.clone)
        elif args.step == "close":
            lines = close(gh, args.repo, args.pr, args.clone)
        else:
            lines = doctor(gh, args.repo)
            print("\n".join(lines or ["main's protection requires exactly gate and batch"]))
            return 1 if lines else 0
    except (Stop, ValueError) as stop:
        print(stop, file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


def _run(command: Sequence[str], cwd: Path) -> int:
    return subprocess.run(list(command), cwd=cwd, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
