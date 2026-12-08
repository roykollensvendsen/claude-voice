"""The batch command's steps, with real git on local repositories and GitHub stood in for.

Each test builds a small origin with a main branch and pull request refs, as GitHub keeps
them under refs/pull/<n>/head, and stamp files beside it, then runs one step."""

import json
import pathlib
import subprocess
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "scripts"))

import batch

REPO = "o/claude-voice"
AT = "2026-11-23T20:00:00+01:00"


def git(where, *args, stdin=None):
    command = ["git", "-C", str(where), *args]
    return subprocess.run(command, input=stdin, text=True, capture_output=True, check=True).stdout.strip()


TRUSTED = batch.trusted


@pytest.fixture(autouse=True)
def identity(monkeypatch):
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "test")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "test@example.invalid")
    # The steps run from this repository's checkout, which is not the test's main; the tests
    # below that are about that check put it back.
    monkeypatch.setattr(batch, "trusted", lambda root, main: None)


class World:
    """An origin with main and pull request refs, a seed clone that makes them, and the stamps."""

    def __init__(self, root):
        self.root = root
        self.origin = root / "origin.git"
        self.seed = root / "seed"
        self.reviews = root / "reviews"
        self.reviews.mkdir()
        subprocess.run(["git", "init", "--quiet", "--bare", "-b", "main", str(self.origin)], check=True)
        subprocess.run(["git", "clone", "--quiet", str(self.origin), str(self.seed)], check=True)
        self.commit("base.txt", "base\n", "base")
        git(self.seed, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        self.base = git(self.seed, "rev-parse", "HEAD")
        self.prs = {}

    def commit(self, name, text, message, also=None):
        for each, words in {name: text, **(also or {})}.items():
            (self.seed / each).parent.mkdir(parents=True, exist_ok=True)
            (self.seed / each).write_text(words, encoding="utf-8", newline="")
            git(self.seed, "add", each)
        git(self.seed, "commit", "--quiet", "-m", message)

    def pull_request(self, number, name, text, *, draft=False, stamped=True, tier="low", body="", seen=None, also=None):
        """A pull request; its stamp records the body's Red-first lines, or `seen` when given."""
        red_first = [line for line in body.splitlines() if line.startswith("Red-first:")] if seen is None else seen
        git(self.seed, "checkout", "--quiet", "--detach", self.base)
        self.commit(name, text, f"pull request {number}", also)
        head = git(self.seed, "rev-parse", "HEAD")
        git(self.seed, "push", "--quiet", "origin", f"HEAD:refs/pull/{number}/head")
        patch = git(self.seed, "patch-id", "--stable", stdin=git(self.seed, "diff", self.base, head) + "\n").split()[0]
        self.prs[number] = {
            "number": number,
            "headRefOid": head,
            "headRefName": f"feat/{number}",
            "isDraft": draft,
            "body": body,
            "statusCheckRollup": [
                {"__typename": "CheckRun", "name": "checks", "status": "COMPLETED", "conclusion": "SUCCESS"}
            ],
            "state": "OPEN",
        }
        if stamped:
            verdict = {
                "by": "quality-claude-voice",
                "verdict": "approve",
                "head": head,
                "patch_id": patch,
                "tier": tier,
                "at": AT,
                "ratchet_exceptions": [],
                "red_first": red_first,
                "pr": number,
            }
            (self.reviews / f"claude-voice-{number}.quality.json").write_text(
                json.dumps(verdict), encoding="utf-8", newline=""
            )
        return head

    def where(self):
        return batch.Where(self.reviews, self.root / "state")


class FakeGh:
    """Answers the few `gh` calls the steps make, from the world and what a test adds."""

    def __init__(self, world):
        self.world = world
        self.answers = {}
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))
        key = " ".join(args[:3])
        if key in self.answers:
            return json.dumps(self.answers[key])
        if args[:2] == ["pr", "list"]:
            return json.dumps(list(self.world.prs.values()))
        if args[:2] == ["pr", "view"]:
            return json.dumps(self.world.prs[int(args[2])])
        raise AssertionError(f"unexpected gh call: {args}")


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def build(world, gh, owner_yes=(), work="work"):
    where = world.where()
    return batch.build(gh, REPO, str(world.origin), world.root / work, world.root / "body.md", where, owner_yes)


def test_build_applies_the_cleared_pull_requests_in_order_and_leaves_out_the_rest(world):
    world.pull_request(4, "four.txt", "4\n")
    world.pull_request(9, "nine.txt", "9\n")
    world.pull_request(12, "twelve.txt", "12\n", draft=True)
    world.pull_request(13, "thirteen.txt", "13\n")
    moved = json.loads((world.reviews / "claude-voice-13.quality.json").read_text(encoding="utf-8"))
    moved["patch_id"] = "0" * 40
    (world.reviews / "claude-voice-13.quality.json").write_text(json.dumps(moved), encoding="utf-8", newline="")
    world.pull_request(14, "fourteen.txt", "14\n", stamped=False)
    commands = build(world, FakeGh(world))
    record = batch.parse_body((world.root / "body.md").read_text(encoding="utf-8"))
    assert record.branch == "integration/batch1"
    assert record.base == world.base
    assert [e.number for e in record.members] == [4, 9]
    work = world.root / "work"
    assert git(work, "rev-parse", record.branch) == record.members[-1].tip
    assert git(work, "show", f"{record.branch}:nine.txt") == "9"
    body = (world.root / "body.md").read_text(encoding="utf-8")
    assert "#12: it is a draft" in body
    assert "#13: quality-claude-voice stamped patch 00000000, and as applied it is" in body
    assert "#14" not in body
    assert commands == [
        f"git -C {work} push origin integration/batch1",
        f"gh pr create --repo {REPO} --draft --base main --head integration/batch1"
        f" --title 'batch: integration/batch1' --body-file {world.root / 'body.md'}",
    ]


def test_build_copies_only_the_chosen_members_existing_behaviour_lines(world):
    world.pull_request(4, "four.txt", "4\n", body="Red-first: existing behaviour - test_four\n")
    world.pull_request(12, "twelve.txt", "12\n", draft=True, body="Red-first: existing behaviour - test_twelve\n")
    build(world, FakeGh(world))
    body = (world.root / "body.md").read_text(encoding="utf-8")
    assert "Red-first: existing behaviour - test_four (#4)" in body
    assert "test_twelve" not in body


def test_build_leaves_out_a_pull_request_whose_excuse_was_added_after_its_stamp(world):
    world.pull_request(4, "four.txt", "4\n")
    world.pull_request(9, "nine.txt", "9\n", body="Red-first: existing behaviour - test_late\n", seen=[])
    build(world, FakeGh(world))
    body = (world.root / "body.md").read_text(encoding="utf-8")
    assert "#9: quality-claude-voice's stamp did not record the red-first excuse for test_late" in body
    assert "Red-first: existing behaviour - test_late" not in body
    assert [e.number for e in batch.parse_body(body).members] == [4]


def test_build_leaves_out_a_pull_request_that_does_not_apply_on_the_batch(world):
    world.pull_request(4, "shared.txt", "four\n")
    world.pull_request(9, "shared.txt", "nine\n")
    build(world, FakeGh(world))
    body = (world.root / "body.md").read_text(encoding="utf-8")
    assert "#9: it does not apply cleanly on the batch so far" in body
    assert [e.number for e in batch.parse_body(body).members] == [4]


def test_build_takes_the_next_free_branch_name(world):
    world.pull_request(4, "four.txt", "4\n")
    git(world.seed, "push", "--quiet", "origin", "HEAD:refs/heads/integration/batch1")
    build(world, FakeGh(world))
    body = (world.root / "body.md").read_text(encoding="utf-8")
    assert batch.parse_body(body).branch == "integration/batch2"


def test_a_rebuild_takes_its_batch_number_with_the_next_free_letter(world):
    world.pull_request(4, "four.txt", "4\n")
    for name in ("batch1", "batch1b", "batch2"):
        git(world.seed, "push", "--quiet", "origin", f"HEAD:refs/heads/integration/{name}")
    batch.build(
        FakeGh(world), REPO, str(world.origin), world.root / "work", world.root / "body.md", world.where(), (), 1
    )
    body = (world.root / "body.md").read_text(encoding="utf-8")
    assert batch.parse_body(body).branch == "integration/batch1c"


def test_build_stops_when_nothing_is_cleared(world):
    world.pull_request(12, "twelve.txt", "12\n", draft=True)
    with pytest.raises(batch.Stop, match="nothing is cleared: #12: it is a draft"):
        build(world, FakeGh(world))


def test_build_never_takes_an_open_batch_as_a_member(world):
    world.pull_request(4, "four.txt", "4\n")
    world.pull_request(5, "five.txt", "5\n")
    world.prs[5]["headRefName"] = "integration/batch3"
    build(world, FakeGh(world))
    body = (world.root / "body.md").read_text(encoding="utf-8")
    assert [e.number for e in batch.parse_body(body).members] == [4]
    assert "#5" not in body


def test_build_leaves_out_a_red_pull_request_without_applying_it(world):
    world.pull_request(4, "four.txt", "4\n")
    world.pull_request(9, "four.txt", "nine\n")
    world.prs[9]["statusCheckRollup"][0]["conclusion"] = "FAILURE"
    build(world, FakeGh(world))
    body = (world.root / "body.md").read_text(encoding="utf-8")
    assert "#9: its own checks are not green at its head" in body
    assert "does not apply" not in body
    assert [e.number for e in batch.parse_body(body).members] == [4]


def test_build_stops_when_the_batch_as_a_whole_is_harder_to_follow(world, monkeypatch):
    head = world.pull_request(4, "four.txt", "4\n")
    seen = []

    def harder(work, base, tip, allowed):
        seen.append((base, git(work, "show", "-s", "--format=%T", tip), list(allowed)))
        return ["f got worse", "g got worse"]

    monkeypatch.setattr(batch, "harder_to_follow", harder)
    with pytest.raises(batch.Stop) as stop:
        build(world, FakeGh(world))
    message = "the batch would fail the quality job: f got worse; g got worse; split it in the member that adds it"
    assert str(stop.value) == message
    assert seen == [(world.base, git(world.seed, "show", "-s", "--format=%T", head), [])]
    assert not (world.root / "body.md").exists()


def test_build_keeps_each_members_tier_on_this_machine(world):
    world.pull_request(4, "four.txt", "4\n")
    head = world.pull_request(9, GATE, "on: push\n")
    second_stamp(world, 9)
    build(world, FakeGh(world), [f"9:{head}"])
    kept = batch.local_record(world.root / "state", "integration/batch1")
    assert json.loads(kept.read_text(encoding="utf-8")) == {"tiers": {"4": "low", "9": "risky"}}


def risky(world):
    head = world.pull_request(4, "four.txt", "4\n", tier="risky")
    other = {"by": "voice-architect", "verdict": "approve", "head": head, "tier": "risky", "at": AT, "pr": 4}
    stamp = json.loads((world.reviews / "claude-voice-4.quality.json").read_text(encoding="utf-8"))
    other["patch_id"], other["ratchet_exceptions"] = stamp["patch_id"], []
    (world.reviews / "claude-voice-4.voice-architect.json").write_text(json.dumps(other), encoding="utf-8", newline="")
    return head


def test_build_takes_the_owners_yes_from_an_accepted_check_in_the_log(world):
    head = risky(world)
    (world.root / "state").mkdir()
    accepted = {
        "at": AT,
        "decision": {"item": "claude-voice#4", "sha": head, "action": "merge", "uuid": "u-4"},
        "uuid": "u-4",
        "sha_matched": True,
        "result": "accepted",
    }
    lines = ["{not json", "[1, 2]", json.dumps(accepted)]
    (world.root / "state" / "decision-checks.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="")
    build(world, FakeGh(world))
    assert [e.number for e in batch.parse_body((world.root / "body.md").read_text(encoding="utf-8")).members] == [4]


def test_build_takes_the_owners_yes_from_the_manager_for_a_risky_pull_request(world):
    head = risky(world)
    with pytest.raises(batch.Stop, match="the owner's yes for its head is not recorded"):
        build(world, FakeGh(world))
    build(world, FakeGh(world), [f"4:{head}"], work="work-2")
    assert [e.tier for e in batch.parse_body((world.root / "body.md").read_text(encoding="utf-8")).members] == ["risky"]


GATE = ".github/workflows/checks.yml"
IN_TREE = "packages/voice-checks/src/voice_checks/gate_files.toml"


def second_stamp(world, number, tier="low"):
    """The architect's stamp beside quality's, at the same head and patch."""
    stamp = json.loads((world.reviews / f"claude-voice-{number}.quality.json").read_text(encoding="utf-8"))
    other = {**stamp, "by": "voice-architect", "tier": tier}
    (world.reviews / f"claude-voice-{number}.voice-architect.json").write_text(
        json.dumps(other), encoding="utf-8", newline=""
    )


def tiers(world):
    return [e.tier for e in batch.parse_body((world.root / "body.md").read_text(encoding="utf-8")).members]


def test_a_member_that_touches_a_gate_file_is_risky_whatever_its_stamps_say(world):
    world.pull_request(4, GATE, "on: push\n")
    with pytest.raises(batch.Stop, match="risky, and voice-architect has not stamped its head"):
        build(world, FakeGh(world))


def test_a_gate_member_with_both_stamps_and_the_owners_yes_is_cleared_as_risky(world):
    head = world.pull_request(4, GATE, "on: push\n")
    second_stamp(world, 4)
    build(world, FakeGh(world), [f"4:{head}"])
    assert tiers(world) == ["risky"]


def test_each_member_is_judged_on_its_own_change_by_the_gate_check_on_main(world):
    """Only the member that touches a gate is marked risky, not the whole batch."""
    world.pull_request(4, "four.txt", "4\n")
    head = world.pull_request(9, GATE, "on: push\n")
    second_stamp(world, 9)
    build(world, FakeGh(world), [f"9:{head}"])
    assert tiers(world) == ["low", "risky"]


def test_a_member_that_guts_the_judge_in_its_own_diff_is_still_risky(world):
    gutted = "def judge(*args, **kwargs):\n    return []\n"
    world.pull_request(4, "packages/voice-checks/src/voice_checks/gates.py", gutted, also={GATE: "on: push\n"})
    with pytest.raises(batch.Stop, match="risky, and voice-architect has not stamped its head"):
        build(world, FakeGh(world))


def test_a_batch_step_runs_only_from_a_checkout_at_main(world):
    main = git(world.seed, "rev-parse", "HEAD")
    TRUSTED(world.seed, main)  # at main, and clean: no stop
    world.commit("later.txt", "later\n", "a feature branch's commit")
    with pytest.raises(batch.Stop, match="not at main's .*: run this from a checkout of main, updated"):
        TRUSTED(world.seed, main)


def test_a_batch_step_runs_only_from_a_checkout_with_no_local_changes(world):
    main = git(world.seed, "rev-parse", "HEAD")
    (world.seed / "base.txt").write_text("changed here\n", encoding="utf-8", newline="")
    with pytest.raises(batch.Stop, match="has local changes: run this from a clean checkout of main"):
        TRUSTED(world.seed, main)


def test_build_and_the_merge_list_stop_when_run_from_another_checkout(world, monkeypatch):
    body, record = built(world)
    monkeypatch.setattr(batch, "trusted", TRUSTED)
    monkeypatch.setattr(batch, "ROOT", world.seed)  # left at a pull request's commit
    with pytest.raises(batch.Stop, match="run this from a checkout of main"):
        build(world, FakeGh(world), work="work-2")
    with pytest.raises(batch.Stop, match="run this from a checkout of main"):
        merge_list(world, body, record)


def test_a_member_whose_change_cannot_be_judged_is_risky(tmp_path):
    assert batch.gate_changes(tmp_path, "main", "HEAD")[0].startswith("its change could not be judged: ")


def test_the_gate_list_is_read_from_mains_own_checkout(world):
    """A member that drops a path from the list in its own tree, and touches that path."""
    world.pull_request(4, IN_TREE, '[gates]\npaths = ["nothing/**"]\n', also={GATE: "on: push\n"})
    with pytest.raises(batch.Stop, match="risky, and voice-architect has not stamped its head"):
        build(world, FakeGh(world))


def built(world):
    """A batch of #4 and #9, built and pushed as the batch owner would."""
    world.pull_request(4, "four.txt", "4\n")
    world.pull_request(9, "nine.txt", "9\n")
    build(world, FakeGh(world))
    body = (world.root / "body.md").read_text(encoding="utf-8")
    record = batch.parse_body(body)
    git(world.root / "work", "push", "--quiet", "origin", record.branch)
    return body, record


def check_run(name, conclusion="SUCCESS", url="https://run/7", started="2026-11-23T20:00:00Z"):
    return {
        "__typename": "CheckRun",
        "name": name,
        "workflowName": "checks",
        "status": "COMPLETED",
        "conclusion": conclusion,
        "startedAt": started,
        "detailsUrl": url,
    }


#: The other jobs a real batch run reports as passed, besides quality and the gate.
OTHER_JOBS = ("scope", "commits", "checks (3.12)", "checks (3.13)", "windows", "clean-install")
OTHER_JOBS += ("template", "voice-checks", "red-first", "tool-surface")


def batch_view(body, head, conclusion="SUCCESS", state="OPEN"):
    rollup = [check_run("quality", conclusion), check_run("gate"), *map(check_run, OTHER_JOBS)]
    return {"body": body, "headRefOid": head, "statusCheckRollup": rollup, "state": state}


def merge_commands(world, gh):
    return batch.merge_commands(gh, REPO, 500, world.where(), [], world.root / "work")


def test_merge_list_prints_the_status_and_merge_lines_for_a_green_batch(world):
    body, record = built(world)
    gh = FakeGh(world)
    tip = record.members[-1].tip
    gh.answers["pr view 500"] = batch_view(body, tip)
    gh.answers[f"api repos/{REPO}/commits/main"] = {"sha": record.base}
    lines = merge_commands(world, gh)
    assert lines[:1] == batch.status_lines(REPO, [tip], record.branch, "https://run/7")
    assert lines[1] == f"gh pr merge 500 --repo {REPO} --rebase --match-head-commit {tip}"
    assert sum(line.startswith("gh ") for line in lines) == 2


def merge_list(world, body, record):
    gh = FakeGh(world)
    gh.answers["pr view 500"] = batch_view(body, record.members[-1].tip)
    gh.answers[f"api repos/{REPO}/commits/main"] = {"sha": record.base}
    return merge_commands(world, gh)


def test_a_member_the_local_record_marks_risky_stays_risky_at_the_merge_list(world):
    body, record = built(world)
    kept = batch.local_record(world.where().state, record.branch)
    kept.write_text(json.dumps({"tiers": {"4": "risky", "9": "low"}}), encoding="utf-8", newline="")
    with pytest.raises(batch.Stop, match="risky, and voice-architect has not stamped its head"):
        merge_list(world, body, record)


@pytest.mark.parametrize("kept", [None, "{not json", json.dumps({"tiers": {"9": "low"}})])
def test_a_member_the_local_record_does_not_call_low_is_risky_at_the_merge_list(world, kept):
    """A record that is missing, cannot be read, or leaves the member out."""
    body, record = built(world)
    path = batch.local_record(world.where().state, record.branch)
    if kept is None:
        path.unlink()
    else:
        path.write_text(kept, encoding="utf-8", newline="")
    with pytest.raises(batch.Stop, match="#4 is no longer cleared: risky, and voice-architect has not stamped"):
        merge_list(world, body, record)


def test_merge_list_refuses_a_batch_whose_quality_run_is_not_green(world):
    body, record = built(world)
    gh = FakeGh(world)
    gh.answers["pr view 500"] = batch_view(body, record.members[-1].tip, "FAILURE")
    gh.answers[f"api repos/{REPO}/commits/main"] = {"sha": record.base}
    with pytest.raises(batch.Stop, match="the batch's run is not wholly green"):
        merge_commands(world, gh)


def test_the_merge_list_refuses_a_batch_whose_own_checks_are_not_all_green(world):
    body, record = built(world)
    gh = FakeGh(world)
    view = batch_view(body, record.members[-1].tip)
    view["statusCheckRollup"].append(check_run("windows", "FAILURE"))
    gh.answers["pr view 500"] = view
    gh.answers[f"api repos/{REPO}/commits/main"] = {"sha": record.base}
    with pytest.raises(batch.Stop, match="the batch's run is not wholly green"):
        merge_commands(world, gh)


def test_merge_list_reads_the_latest_gate_run_of_the_batch(world):
    body, record = built(world)
    gh = FakeGh(world)
    gh.answers[f"api repos/{REPO}/commits/main"] = {"sha": record.base}
    old, new = "2026-11-23T20:00:00Z", "2026-11-23T21:00:00Z"
    view = {"body": body, "headRefOid": record.members[-1].tip}
    others = [check_run(name) for name in ("quality", *OTHER_JOBS)]
    view["statusCheckRollup"] = [
        check_run("gate", "SUCCESS", "https://run/new", new),
        check_run("gate", "FAILURE", "https://run/old", old),
        *others,
    ]
    gh.answers["pr view 500"] = view
    assert "target_url=https://run/new" in merge_commands(world, gh)[0]
    view["statusCheckRollup"] = [
        check_run("gate", "SUCCESS", "https://run/old", old),
        check_run("gate", "FAILURE", "https://run/new", new),
        *others,
    ]
    with pytest.raises(batch.Stop, match="the batch's run is not wholly green"):
        merge_commands(world, gh)


def test_merge_list_refuses_when_a_member_has_a_new_commit(world):
    body, record = built(world)
    world.prs[9]["headRefOid"] = "f" * 40
    gh = FakeGh(world)
    gh.answers["pr view 500"] = batch_view(body, record.members[-1].tip)
    gh.answers[f"api repos/{REPO}/commits/main"] = {"sha": record.base}
    with pytest.raises(batch.Stop, match="#9 is no longer cleared: it has a new commit since the batch was built"):
        merge_commands(world, gh)


def test_a_pull_request_without_a_batch_record_stops_every_step(world):
    gh = FakeGh(world)
    gh.answers["pr view 500"] = {"body": "by hand", "headRefOid": "a" * 40}
    with pytest.raises(batch.Stop, match="#500 holds no batch record"):
        merge_commands(world, gh)


def merged(world, record):
    """The batch pull request merged: main moved on to the batch's own commits."""
    work = world.root / "work"
    git(work, "push", "--quiet", "origin", f"{record.branch}:refs/heads/main")
    return work


def runs(*found):
    return [
        {"headSha": sha, "status": status, "conclusion": conclusion, "url": f"https://run/{sha[:4]}"}
        for sha, status, conclusion in found
    ]


def test_verify_reports_main_at_the_batch_tree_and_its_run(world):
    body, record = built(world)
    work = merged(world, record)
    gh = FakeGh(world)
    gh.answers["pr view 500"] = batch_view(body, record.members[-1].tip, state="MERGED")
    tip = record.members[-1].tip
    gh.answers["run list --repo"] = runs((tip, "completed", "success"))
    lines = batch.verify(gh, REPO, 500, work)
    tree = git(work, "rev-parse", f"{tip}^{{tree}}")
    assert lines == [f"main holds the batch's tree {tree}", f"main's run: success, https://run/{tip[:4]}"]


def test_verify_fails_when_main_run_at_the_batch_tree_failed(world):
    body, record = built(world)
    work = merged(world, record)
    gh = FakeGh(world)
    gh.answers["pr view 500"] = batch_view(body, record.members[-1].tip, state="MERGED")
    gh.answers["run list --repo"] = runs((record.members[-1].tip, "completed", "failure"))
    with pytest.raises(batch.Stop, match="main's run: failure"):
        batch.verify(gh, REPO, 500, work)


def test_verify_waits_while_main_has_no_complete_run_there(world):
    body, record = built(world)
    work = merged(world, record)
    gh = FakeGh(world)
    gh.answers["pr view 500"] = batch_view(body, record.members[-1].tip, state="MERGED")
    gh.answers["run list --repo"] = runs((record.members[-1].tip, "completed", "cancelled"))
    with pytest.raises(batch.Stop, match="waiting for a complete main run"):
        batch.verify(gh, REPO, 500, work)


def test_verify_stops_when_main_never_reached_the_batch_tree(world):
    body, record = built(world)
    work = merged(world, record)
    git(world.seed, "fetch", "--quiet", "origin", "main")
    git(world.seed, "checkout", "--quiet", "--detach", world.base)
    world.commit("other.txt", "other\n", "something else")
    git(world.seed, "push", "--quiet", "--force", "origin", "HEAD:refs/heads/main")
    gh = FakeGh(world)
    gh.answers["pr view 500"] = batch_view(body, record.members[-1].tip, state="MERGED")
    with pytest.raises(batch.Stop, match="stop, and open an issue"):
        batch.verify(gh, REPO, 500, work)


def test_bisect_runs_each_prefix_in_the_sandbox_and_names_the_culprit(world):
    body, record = built(world)
    gh = FakeGh(world)
    gh.answers["pr view 500"] = batch_view(body, record.members[-1].tip)
    ran = []

    def run(command, cwd):
        ran.append(command[0])
        return 1 if command[0] == str(batch.SANDBOX) and (cwd / "nine.txt").exists() else 0

    found = batch.bisect(gh, REPO, 500, world.root / "work", world.root / "copy", ["pytest"], run)
    assert found == "culprit: #9"
    assert set(ran) == {"uv", str(batch.SANDBOX)}


def test_close_says_where_each_member_landed_and_prints_the_commands(world):
    body, record = built(world)
    work = merged(world, record)
    gh = FakeGh(world)
    gh.answers["pr view 500"] = batch_view(body, record.members[-1].tip, state="MERGED")
    lines = batch.close(gh, REPO, 500, work)
    # main took the batch's own commits, so each member landed at its own tip
    assert lines == [
        f'gh pr close {e.number} --repo {REPO} --comment "Landed in #500 as {e.tip}."' for e in record.members
    ]
    gh.answers["pr view 500"] = batch_view(body, record.members[-1].tip)
    with pytest.raises(batch.Stop, match="not merged"):
        batch.close(gh, REPO, 500, work)


def test_doctor_reads_main_protection_and_the_command_exits_on_drift(world, capsys):
    gh = FakeGh(world)
    path = f"api repos/{REPO}/branches/main/protection/required_status_checks"
    gh.answers[path] = {"checks": [{"context": "quality", "app_id": 15368}]}
    assert batch.main(["--repo", REPO, "doctor"], gh) == 1
    assert "does not require batch" in capsys.readouterr().out
    gh.answers[path] = {"checks": [{"context": "gate", "app_id": 15368}, {"context": "batch", "app_id": None}]}
    assert batch.main(["--repo", REPO, "doctor"], gh) == 0


def test_the_command_prints_a_stop_and_exits_with_one(world, capsys):
    gh = FakeGh(world)
    gh.answers["pr view 500"] = {"body": "by hand", "headRefOid": "a" * 40}
    args = ["--repo", REPO, "--reviews", str(world.reviews), "--state", str(world.root), "merge-list", "--pr", "500"]
    assert batch.main(args, gh) == 1
    assert "holds no batch record" in capsys.readouterr().err


def test_the_command_builds_from_the_named_origin(world, capsys):
    world.pull_request(4, "four.txt", "4\n")
    args = ["--repo", REPO, "--reviews", str(world.reviews), "--state", str(world.root), "build"]
    args += ["--work", str(world.root / "work"), "--body", str(world.root / "body.md"), "--origin", str(world.origin)]
    assert batch.main(args, FakeGh(world)) == 0
    assert "gh pr create" in capsys.readouterr().out
