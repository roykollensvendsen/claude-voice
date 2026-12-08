"""CI's mutation run split into shards: one plan, a run per shard, one merge (mutation-shards-v1).

The merge fails closed. Each test here builds a plan and the shards' files by hand, then spoils
one thing, and the merge must name it. Both scripts are read from disk afresh for each test, as
the mutation run switches their lines off while it runs.
"""

from __future__ import annotations

import argparse
import copy
import json
import pathlib
import types

import pytest
from fresh_runner import fresh_runner

SHARDS = pathlib.Path(__file__).resolve().parent.parent / "scripts/shards.py"
OWN = "scripts/mutate.py"
HEAD = "a" * 40
PASSED = {"mutation-plan": {"result": "success"}, "mutation-shard": {"result": "success"}}


def split() -> types.ModuleType:
    """The shard rules, compiled from the file as it is on disk now."""
    module = types.ModuleType("shards_fresh")
    code = compile(SHARDS.read_text(encoding="utf-8"), str(SHARDS), "exec", dont_inherit=True)
    exec(code, module.__dict__)  # noqa: S102 - the repository's own script, read as it stands
    return module


def rule(name: str, file: str = "src/claude_voice/store.py") -> tuple[str, dict]:
    """One row as the plan keys it: by the path of its row file."""
    return (f"{file}/{name}.toml", {"name": name, "file": file, "find": "x = 1", "replace": "x = 2"})


def planned(*names: str, own: tuple[str, ...] = (), shards: int = 2) -> dict:
    """A plan of rows with these names, and of the runner's own rows `own`, dealt to `shards`."""
    s = split()
    rows = s.keyed([rule(name) for name in names] + [rule(name, OWN) for name in own])
    return s.plan(rows, "b" * 40, HEAD, shards, "7.1", OWN)


def killed(row: dict) -> dict:
    """A row's line as a shard sends it once its own test killed it."""
    name, file = row["rule"]["name"], row["rule"]["file"]
    own = f"test_{name}"
    return {"key": row["key"], "name": name, "file": file, "status": "KILLED"} | {
        "tests_red": 1,
        "own_test": own,
        "own_test_red": True,
    }


def sent(plan: dict) -> dict[int, dict]:
    """Every shard's file as a clean run sends it: complete, and each row killed."""
    s = split()
    by_key = {row["key"]: row for row in plan["rows"]}
    return {
        index: s.shard_file(plan, index, [killed(by_key[key]) for key in keys])
        for index, keys in enumerate(plan["lists"])
    }


def problems(plan: dict, shards: dict, needs: dict | None = None, head: str = HEAD) -> list[str]:
    return split().merge_problems(plan, shards, PASSED if needs is None else needs, head)


def test_a_plan_made_for_another_commit_than_the_merge_s_checkout_fails_the_merge():
    plan = planned("one", "two")
    assert problems(plan, sent(plan)) == []
    found = problems(plan, sent(plan), head="c" * 40)
    assert found == [f"the plan is for {HEAD[:12]}, but this checkout is {'c' * 12}"]


def test_a_plan_whose_fingerprint_or_count_does_not_match_its_own_rows_fails_the_merge():
    """A plan file edited after the plan job, with its fingerprint left as it was, is refused."""
    plan = planned("one", "two")
    files = sent(plan)
    edited = copy.deepcopy(plan)
    edited["rows"][0]["rule"]["replace"] = "something else"
    assert problems(edited, files) == ["the plan file does not match its own fingerprint or row count"]
    miscounted = copy.deepcopy(plan)
    miscounted["count"] = 0
    assert problems(miscounted, files) == ["the plan file does not match its own fingerprint or row count"]
    broken = copy.deepcopy(plan)
    del broken["run_id"]
    assert problems(broken, files) == ["the plan file does not match its own fingerprint or row count"]


def test_a_clean_run_of_every_shard_passes_the_merge():
    plan = planned("one", "two", "three", own=("four",))
    assert problems(plan, sent(plan)) == []


def test_a_doubled_row_key_is_refused():
    with pytest.raises(SystemExit, match="two rows have the key"):
        split().keyed([rule("one"), rule("one")])


def test_the_runner_s_own_rows_share_one_shard_last():
    plan = planned("one", "two", "three", "four", own=("five", "six"), shards=3)
    keys = [f"{OWN}/five.toml", f"{OWN}/six.toml"]
    assert plan["lists"][-1][-2:] == keys
    assert all(key not in shard for shard in plan["lists"][:-1] for key in keys)
    assert sorted(sum(plan["lists"], [])) == sorted(row["key"] for row in plan["rows"])


def test_a_shard_runs_only_the_plan_s_rows_by_position():
    plan = planned("one", "two", "three", "four", "five", shards=2)
    taken = split().shard_rows(plan, 1)
    assert [r["name"] for r in taken] == ["two", "four"]


def test_a_shard_whose_head_differs_refuses_to_run():
    plan = planned("one")
    s = split()
    assert s.head_problem(plan, HEAD) is None
    said = s.head_problem(plan, "c" * 40)
    assert said is not None
    assert "not the plan's" in said


def test_a_plan_or_shard_job_that_did_not_pass_fails_the_merge():
    plan = planned("one", "two")
    plan_failed = {**PASSED, "mutation-plan": {"result": "failure"}}
    assert "the plan job ended failure, not success" in problems(plan, sent(plan), plan_failed)
    for result in ("failure", "cancelled", "skipped"):
        needs = {**PASSED, "mutation-shard": {"result": result}}
        assert f"the shard jobs ended {result}, not success" in problems(plan, sent(plan), needs)


def test_no_row_planned_needs_no_shard():
    plan = planned()
    assert split().outputs(plan)[-1] == "shards=[]"
    assert problems(plan, {}, {"mutation-plan": {"result": "success"}, "mutation-shard": {"result": "skipped"}}) == []


def test_a_missing_shard_fails_the_merge():
    plan = planned("one", "two", "three")
    files = sent(plan)
    del files[1]
    assert "shard 1 sent no file" in problems(plan, files)


def test_a_shard_file_not_marked_complete_fails_the_merge():
    plan = planned("one", "two")
    files = sent(plan)
    files[0]["complete"] = False
    assert "shard 0 did not finish its list" in problems(plan, files)


def test_a_shard_from_another_plan_or_head_fails_the_merge():
    plan = planned("one", "two")
    for field, value in (("digest", "0" * 64), ("head", "c" * 40), ("index", 1)):
        files = sent(plan)
        files[0][field] = value
        assert "shard 0 was run for another plan or commit" in problems(plan, files), field
    assert "shard 5 is not one of the plan's" in problems(plan, {**sent(plan), 5: sent(plan)[0]})


def test_a_row_run_twice_or_not_at_all_fails_the_merge():
    plan = planned("one", "two", "three", shards=1)
    for rows in (lambda r: r + r[:1], lambda r: r[1:], lambda r: list(reversed(r))):
        files = sent(plan)
        files[0]["rows"] = rows(files[0]["rows"])
        assert "shard 0 ran other rows than its list, or in another order" in problems(plan, files)


def test_a_row_with_no_status_or_an_unknown_one_fails_the_merge():
    plan = planned("one", "two")
    for status in (None, "MAYBE"):
        files = sent(plan)
        files[0]["rows"][0]["status"] = status
        key = files[0]["rows"][0]["key"]
        assert f"{key} came back with no known status" in problems(plan, files), status


def test_any_survivor_in_any_shard_fails_the_merge():
    plan = planned("one", "two", "three", "four", own=("five",), shards=3)
    for index in range(3):
        for status in ("SURVIVED", "BY LUCK", "BROKEN", "CHANGED"):
            files = sent(plan)
            files[index]["rows"][-1]["status"] = status
            name = files[index]["rows"][-1]["name"]
            assert problems(plan, files) == [f"{status} {name}"], (index, status)


def test_the_merged_figures_are_shaped_as_one_run_s():
    plan = planned("one", "two", "three", own=("four",), shards=3)
    results = split().results(plan, sent(plan))
    figures = fresh_runner().figures(results)
    assert figures == {
        "killed": 4,
        "total": 4,
        "rules": [
            {"name": name, "file": file, "tests_red": 1, "own_test_red": True}
            for name, file in (
                ("one", "src/claude_voice/store.py"),
                ("two", "src/claude_voice/store.py"),
                ("three", "src/claude_voice/store.py"),
                ("four", OWN),
            )
        ],
    }


def test_the_digest_changes_with_any_row_or_with_the_run():
    plan = planned("one", "two")
    s = split()
    again = s.plan(copy.deepcopy(plan["rows"]), plan["base"], HEAD, 2, "7.1", OWN)
    assert again["digest"] == plan["digest"]
    other_run = s.plan(copy.deepcopy(plan["rows"]), plan["base"], HEAD, 2, "8.1", OWN)
    assert other_run["digest"] != plan["digest"]
    changed = copy.deepcopy(plan["rows"])
    changed[0]["rule"]["replace"] = "x = 3"
    assert s.plan(changed, plan["base"], HEAD, 2, "7.1", OWN)["digest"] != plan["digest"]


def test_a_shard_s_rows_carry_each_row_s_status():
    runner = fresh_runner()
    rules = [{"name": n, "file": f} for n, f in (("a", "x.py"), ("b", "y.py"), ("c", "z.py"), ("d", "x.py"))]
    results = [("a", "x.py", 1, "test_a", True), ("b", "y.py", 2, "test_b", False), ("c", "z.py", 0, "test_c", False)]
    rows = runner._statuses(["ka", "kb", "kc", "kd"], rules, results, ["d"], [])
    assert [row["status"] for row in rows] == ["KILLED", "BY LUCK", "SURVIVED", "BROKEN"]
    lost = runner._statuses(["ka"], rules[:1], results[:1], [], ["x.py"])
    assert lost[0]["status"] == "CHANGED"


def _merge(tmp_path, plan, files, needs):
    """The runner's merge step on these files, as CI calls it."""
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps(plan), encoding="utf-8", newline="")
    paths = []
    for index, doc in files.items():
        paths.append(tmp_path / f"shard-{index}.json")
        paths[-1].write_text(json.dumps(doc), encoding="utf-8", newline="")
    out = tmp_path / "mutations.json"
    args = argparse.Namespace(plan=plan_file, merge=paths or [tmp_path / "shard-*.json"], json=out)
    runner = fresh_runner()
    runner._head = lambda: HEAD  # the merge job's own checkout, as CI has it
    return runner._merge(split(), args), out


def test_the_merge_writes_figures_only_when_every_shard_passed(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setenv("NEEDS", json.dumps(PASSED))
    plan = planned("one", "two", "three")
    code, out = _merge(tmp_path, plan, sent(plan), PASSED)
    assert code == 0
    assert json.loads(out.read_text(encoding="utf-8"))["killed"] == 3
    files = sent(plan)
    files[1]["rows"][0]["status"] = "SURVIVED"
    out.unlink()
    code, out = _merge(tmp_path, plan, files, PASSED)
    assert code == 1
    assert not out.exists()
    assert "mutation: SURVIVED two" in capsys.readouterr().err


def test_the_merge_without_a_plan_fails(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("NEEDS", json.dumps(PASSED))
    args = argparse.Namespace(plan=tmp_path / "plan.json", merge=[tmp_path / "shard-*.json"], json=tmp_path / "m.json")
    assert fresh_runner()._merge(split(), args) == 1
    assert "mutation: there is no plan" in capsys.readouterr().err
