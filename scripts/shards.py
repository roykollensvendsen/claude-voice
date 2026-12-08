"""The mutation run split into shards: one plan, a run per shard, and one merge (mutation-shards-v1).

The plan job selects the rows once and writes each shard's ordered list of row keys. Each shard
runs exactly its list, on the commit the plan checked out, and writes one file when its loop has
ended and the tree is back. The merge fails closed: it passes only when every shard came back
complete, from this plan and commit, with every row run once and killed by its own test.

`scripts/mutate.py` loads this file by its path and does the running; this file only decides.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

#: Every status a planned row can end with. Anything else, or none, fails the merge.
STATUSES = ("KILLED", "BY LUCK", "SURVIVED", "BROKEN", "CHANGED")
#: What a row is made of, in the order the digest reads it.
ROW_FIELDS = ("name", "file", "find", "replace", "occurrence")
#: The names the merge reads the jobs by, in the workflow's `needs`.
PLAN_JOB = "mutation-plan"
SHARD_JOB = "mutation-shard"


def keyed(rows: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """Each row with its key, the path of the file that holds it. A key held twice is refused,
    since the merge could then not tell the two rows' results apart."""
    seen: set[str] = set()
    found = []
    for key, rule in rows:
        # RULE: a doubled row key is refused
        if key in seen:
            raise SystemExit(f"two rows have the key {key!r}; reword one rule so each row has a file of its own")
        seen.add(key)
        found.append({"key": key, "rule": rule})
    return found


def lists(rows: list[dict[str, Any]], shards: int, own: str) -> list[list[str]]:
    """Each shard's ordered keys: the rows dealt in turn, then the runner's own rows, all of them
    last in the last shard, so a row that can break the runner never stops another file's rows."""
    others = [row["key"] for row in rows if row["rule"]["file"] != own]
    dealt = [others[i::shards] for i in range(shards)]
    # RULE: the runner's own rows share one shard, last
    dealt[-1] += [row["key"] for row in rows if row["rule"]["file"] == own]
    return dealt


def digest(base: str, head: str, shards: int, run_id: str, rows: list[dict[str, Any]]) -> str:
    """The plan's fingerprint: sha256 of its base, head, shard count, run and rows, as canonical JSON."""
    body = [base, head, shards, run_id, [[row["key"], *(row["rule"].get(f) for f in ROW_FIELDS)] for row in rows]]
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def plan(rows: list[dict[str, Any]], base: str, head: str, shards: int, run_id: str, own: str) -> dict[str, Any]:
    """The plan every shard and the merge read: the rows, each shard's list, and the fingerprint."""
    return {
        "base": base,
        "head": head,
        "shards": shards,
        "run_id": run_id,
        "count": len(rows),
        "rows": rows,
        "lists": lists(rows, shards, own),
        "digest": digest(base, head, shards, run_id, rows),
    }


def outputs(planned: dict[str, Any]) -> list[str]:
    """The plan job's outputs, as lines for GITHUB_OUTPUT: no shard runs when no row is planned."""
    indexes = list(range(planned["shards"])) if planned["count"] else []
    return [
        f"count={planned['count']}",
        f"head={planned['head']}",
        f"size={planned['shards']}",
        f"shards={json.dumps(indexes)}",
    ]


def shard_rows(planned: dict[str, Any], index: int) -> list[dict[str, Any]]:
    """The rules one shard runs: its own list from the plan, in its order, never selected again."""
    by_key = {row["key"]: row["rule"] for row in planned["rows"]}
    # RULE: a shard runs only the plan's rows, by position
    return [by_key[key] for key in planned["lists"][index]]


def head_problem(planned: dict[str, Any], head: str) -> str | None:
    """Why a shard must not run on this checkout, or None when it is the plan's own commit."""
    # RULE: a shard whose head differs refuses to run
    if head != planned["head"]:
        return f"this checkout is {head[:12]}, not the plan's {planned['head'][:12]}; re-run the whole batch"
    return None


def shard_file(planned: dict[str, Any], index: int, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """What a shard sends the merge, written only once its loop has ended and its tree is back."""
    return {
        "index": index,
        "shards": planned["shards"],
        "digest": planned["digest"],
        "head": planned["head"],
        "rows": rows,
        "complete": True,
    }


def merge_problems(planned: dict[str, Any], shards: dict[int, Any], needs: dict[str, Any], head: str) -> list[str]:
    """Everything that keeps the merge from passing on the checkout at `head`; an empty list is a pass."""
    found = _plan_problems(planned, head)
    if found:
        return found
    found = _jobs_problems(planned, needs) + _cover_problems(planned)
    strays = sorted(set(shards) - set(range(planned["shards"])))
    found += [f"shard {index} is not one of the plan's" for index in strays]
    for index in range(planned["shards"]) if planned["count"] else []:
        found += _shard_problems(planned, index, shards.get(index))
    return found


def _plan_problems(planned: dict[str, Any], head: str) -> list[str]:
    """The plan holds by itself: made for this checkout, and its fingerprint and count match its rows.

    Nothing the workflow passes in is taken on trust; the merge reads it all from the plan file."""
    found = []
    # RULE: a plan made for another commit than the merge's checkout fails the merge
    if planned.get("head") != head:
        found.append(f"the plan is for {str(planned.get('head'))[:12]}, but this checkout is {head[:12]}")
    try:
        again = digest(planned["base"], planned["head"], planned["shards"], planned["run_id"], planned["rows"])
    except (KeyError, TypeError, AttributeError):
        again = None
    # RULE: a plan whose fingerprint or count does not match its own rows fails the merge
    if again != planned.get("digest") or planned.get("count") != len(planned.get("rows") or []):
        found.append("the plan file does not match its own fingerprint or row count")
    return found


def _jobs_problems(planned: dict[str, Any], needs: dict[str, Any]) -> list[str]:
    """The plan job, and the shard jobs when any row was planned, must each have passed."""
    plan_said = needs.get(PLAN_JOB, {}).get("result")
    shards_said = needs.get(SHARD_JOB, {}).get("result")
    found = []
    # RULE: a plan or shard job that did not pass fails the merge
    if plan_said != "success":
        found.append(f"the plan job ended {plan_said or 'unseen'}, not success")
    if planned["count"] and shards_said != "success":
        found.append(f"the shard jobs ended {shards_said or 'unseen'}, not success")
    return found


def _cover_problems(planned: dict[str, Any]) -> list[str]:
    """The shards' lists together hold each planned row exactly once."""
    dealt = [key for keys in planned["lists"] for key in keys]
    if sorted(dealt) != sorted(row["key"] for row in planned["rows"]):
        return ["the plan's shard lists do not hold each planned row exactly once"]
    return []


def _shard_problems(planned: dict[str, Any], index: int, sent: Any) -> list[str]:
    """What is wrong with one shard's file, judged against its own list in the plan."""
    # RULE: a missing shard fails the merge
    if not isinstance(sent, dict):
        return [f"shard {index} sent no file"]
    # RULE: a shard file not marked complete fails the merge
    if sent.get("complete") is not True:
        return [f"shard {index} did not finish its list"]
    # RULE: a shard from another plan or head fails the merge
    if (sent.get("digest"), sent.get("head"), sent.get("index")) != (planned["digest"], planned["head"], index):
        return [f"shard {index} was run for another plan or commit"]
    rows = sent.get("rows") or []
    # RULE: a row run twice or not at all fails the merge
    if [row.get("key") for row in rows] != planned["lists"][index]:
        return [f"shard {index} ran other rows than its list, or in another order"]
    return [said for row in rows if (said := _row_problem(row))]


def _row_problem(row: dict[str, Any]) -> str | None:
    """What keeps one row from passing, or None when its own test killed it."""
    # RULE: a row with no status, or an unknown one, fails the merge
    if row.get("status") not in STATUSES:
        return f"{row.get('key')} came back with no known status"
    # RULE: any survivor in any shard fails the merge
    if row["status"] != "KILLED":
        return f"{row['status']} {row.get('name')}"
    return None


def results(planned: dict[str, Any], shards: dict[int, Any]) -> list[tuple[str, str, int, str, bool]]:
    """Every row that ran, as one run's results, in the plan's order whatever shard ran it."""
    sent = [row for doc in shards.values() if isinstance(doc, dict) for row in doc.get("rows") or []]
    by_key = {row.get("key"): row for row in sent if "tests_red" in row}
    ran = [by_key[row["key"]] for row in planned["rows"] if row["key"] in by_key]
    # RULE: the merged figures are shaped as one run's
    return [(row["name"], row["file"], row["tests_red"], row["own_test"], row["own_test_red"]) for row in ran]
