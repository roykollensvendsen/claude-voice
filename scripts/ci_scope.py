"""Which kind of run a pull request gets, and whether the jobs that ran add up to a pass.

    python3 scripts/ci_scope.py scope    # writes kind=, windows=, python313=, template=, quality= to GITHUB_OUTPUT
    python3 scripts/ci_scope.py gate     # reads NEEDS, the run's jobs and results, and exits 1 on a fail

There are two kinds of run (batch-only-checks v1). A `member` is the owner's own pull request
from this repository that is not a batch: it runs the quick checks only, and its full checks
run once, on the batch it goes into. Everything else is `full` and runs every job: a batch
(an integration/ branch), a fork's pull request, dependabot, a push to main and the nightly run.

`gate` is the one job a branch rule can require instead of the many. A member run may skip
only the jobs on MEMBER_SKIPS; a full run may skip none. A job cancelled or failed never
passes. It runs only the standard library, so it needs no install step before it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

# A change to how CI itself is run, or to the lock, may break any job, so it runs them all.
# The shared test helpers are in it too, since every test leans on them.
EVERYTHING = (
    ".github/workflows/*",
    "scripts/ci_scope.py",
    "pyproject.toml",
    "uv.lock",
    "tests/conftest.py",
    "tests/fakes*.py",
)

MEMBER = "member"
FULL = "full"
#: Branch names that only ever add checks: a batch, and dependabot's own branches.
FULL_REFS = ("integration/", "dependabot/")
#: The jobs a member run leaves to its batch. The 3.13 leg still reports, with its steps skipped.
MEMBER_SKIPS = frozenset({"windows", "clean-install", "template", "quality"})
#: The scope's outputs for the slower jobs, each read by that job's `if:`.
SLOWER = ("windows", "python313", "template", "quality")


def _ours(author: str, owner: str, head_repo: str, repo: str) -> bool:
    """Whether the owner wrote the pull request, from a branch of this repository."""
    # RULE: only the owners own pull request from this repo is a member
    return bool(author) and author == owner and bool(head_repo) and head_repo == repo


def kind(event: str, author: str, owner: str, head_repo: str, repo: str, head_ref: str) -> str:
    """`member` for the owner's own pull request from this repository, `full` for anything else.

    It reads who wrote the pull request and where its branch is, which a push to it does not
    change, never who pushed last. A missing value makes the run full.
    """
    if event != "pull_request" or not _ours(author, owner, head_repo, repo):
        return FULL
    # RULE: a branch name only ever adds checks
    return FULL if head_ref.startswith(FULL_REFS) else MEMBER


def gate(needs: dict[str, dict], actor: str = "") -> list[str]:
    """What keeps the run from passing, one line a job; none when it passes."""
    said = needs.get("scope", {})
    if said.get("result") != "success":
        return [f"scope: {said.get('result', 'missing')}, so nothing can be left out"]
    # RULE: only a member run may skip a job and only one on its list
    skippable = set(MEMBER_SKIPS) if said.get("outputs", {}).get("kind") == MEMBER else set()
    if actor == "dependabot[bot]":
        skippable.add("commits")  # its messages are not a person's to fix; the job skips itself
    wrong = []
    for job, ran in sorted(needs.items()):
        result = ran.get("result")
        # RULE: the gate passes a skipped job only when its kind of run may skip it
        if result == "success" or (result == "skipped" and job in skippable):
            continue
        wrong.append(f"{job}: {result}")
    return wrong


def changed(base: str, head: str) -> list[str]:
    """Every path the pull request changed. A move lists both its old and its new path."""
    # RULE: a moved file counts under its old path as well as its new one
    diff = ["git", "diff", "--name-only", "--no-renames", f"{base}...{head}"]
    out = subprocess.run(diff, check=True, capture_output=True, text=True)
    return out.stdout.split()


def main(argv: list[str]) -> int:
    if argv[1:] == ["scope"]:
        facts = ("EVENT", "AUTHOR", "OWNER", "HEAD_REPO", "REPO", "HEAD_REF")
        found = kind(*(os.environ.get(name, "") for name in facts))
        # RULE: a member run leaves every slower job to its batch
        runs = "false" if found == MEMBER else "true"
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8", newline="") as out:
            out.write(f"kind={found}\n")
            out.writelines(f"{job}={runs}\n" for job in SLOWER)
        print(f"kind: {found}; the slower jobs {'run' if runs == 'true' else 'are left to the batch'}")
        return 0
    if argv[1:] == ["gate"]:
        wrong = gate(json.loads(os.environ["NEEDS"]), os.environ.get("ACTOR", ""))
        for line in wrong:
            print(line, file=sys.stderr)
        print("gate: fail" if wrong else "gate: pass")
        return 1 if wrong else 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
