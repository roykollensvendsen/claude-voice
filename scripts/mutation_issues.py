#!/usr/bin/env python3
"""File each rule the weekly mutation run found unguarded as an issue (batch-only-checks §9, v1.5).

Two steps, in two jobs:

    python3 scripts/mutation_issues.py survivors mutations.json
        in the weekly job, with the whole checkout: prints `survivors=<json>` for its outputs
    python3 -I scripts/mutation_issues.py file
        in the issues job, with this file alone: reads SURVIVORS, RUN_URL and REPO from the
        environment, and files or comments with gh

A rule's name reaches gh as one argument and never through a shell, so a name cannot run.
An issue is matched on its exact title, under its own label; one without the label is never
touched, and a survivor open for weeks gets a comment with each new run's link.
"""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import subprocess
import sys
from collections.abc import Callable
from typing import Any

LABEL = "mutation-survivor"
TITLE = "Mutation survivor: "

#: gh, as the script calls it: its arguments in, its output out.
Gh = Callable[[list[str]], str]


def survivors(figures: dict[str, Any]) -> list[dict[str, str]]:
    """Each rule whose own test did not go red: nothing noticed it, or only another test did."""
    mutate = _mutate()
    return [
        {
            "name": rule["name"],
            "file": rule["file"],
            "row": f"scripts/mutations/{mutate.row_path(rule)}",
            "test": mutate.test_name_for(rule["name"]),
        }
        for rule in figures.get("rules", [])
        if not rule.get("own_test_red")
    ]


def _mutate() -> Any:
    """The mutation runner, loaded by its path, for its own row and test naming."""
    path = pathlib.Path(__file__).resolve().with_name("mutate.py")
    spec = importlib.util.spec_from_file_location("mutate_for_issues", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"can't load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _body(survivor: dict[str, str], run_url: str) -> str:
    return "\n".join(
        [
            "The weekly mutation run turned this rule off, and its own test did not go red.",
            "",
            f"- Rule: {survivor['name']}",
            f"- Row: `{survivor['row']}`",
            f"- Source: `{survivor['file']}`",
            f"- Its test: `{survivor['test']}`",
            f"- Run: {run_url}",
            "",
            "Strengthen the test until switching the rule off turns it red, or say why the rule goes.",
        ]
    )


def _ensure_label(repo: str, gh: Gh) -> None:
    names = {label["name"] for label in json.loads(gh(["label", "list", "--repo", repo, "--json", "name"]) or "[]")}
    # RULE: the survivor label is created when it is missing
    if LABEL not in names:
        gh(
            [
                "label",
                "create",
                LABEL,
                "--repo",
                repo,
                "--description",
                "A rule the weekly mutation run found unguarded",
            ]
        )


def _open(repo: str, gh: Gh) -> dict[str, int]:
    """The open issues under the label, by exact title."""
    listed = gh(
        ["issue", "list", "--repo", repo, "--state", "open", "--label", LABEL, "--limit", "1000"]
        + ["--json", "number,title,labels"]
    )
    found: dict[str, int] = {}
    for issue in json.loads(listed or "[]"):
        # RULE: an issue without the survivor label is never touched
        if LABEL in {label["name"] for label in issue.get("labels", [])}:
            found.setdefault(issue["title"], issue["number"])
    return found


def file_all(found: list[dict[str, str]], run_url: str, repo: str, gh: Gh) -> None:
    """One issue per new survivor, and a comment on the one already open for an old survivor."""
    _ensure_label(repo, gh)
    open_now = _open(repo, gh)
    for survivor in found:
        title = TITLE + survivor["name"]
        # RULE: a survivor already open under its exact title gets a comment and no second issue
        if title in open_now:
            gh(["issue", "comment", str(open_now[title]), "--repo", repo, "--body", f"Still unguarded in {run_url}"])
            continue
        # RULE: each new survivor gets one issue under its exact title
        gh(["issue", "create", "--repo", repo, "--title", title, "--label", LABEL, "--body", _body(survivor, run_url)])


def _gh(args: list[str]) -> str:
    done = subprocess.run(["gh", *args], capture_output=True, text=True, check=False)  # noqa: S603, S607
    if done.returncode:
        raise SystemExit(f"gh {args[0]} {args[1]} failed: {done.stderr.strip()[:300]}")
    return done.stdout


def main(argv: list[str]) -> int:
    if argv[1:2] == ["survivors"] and len(argv) == 3:  # noqa: PLR2004 - the command and its file
        figures = json.loads(pathlib.Path(argv[2]).read_text(encoding="utf-8"))
        found = survivors(figures)
        # RULE: a week with no survivors starts no issues job
        print(f"survivors={json.dumps(found) if found else ''}")  # noqa: T201
        return 0
    if argv[1:] == ["file"]:
        found = json.loads(os.environ.get("SURVIVORS") or "[]")
        file_all(found, os.environ["RUN_URL"], os.environ["REPO"], _gh)
        return 0
    print(__doc__, file=sys.stderr)  # noqa: T201
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
