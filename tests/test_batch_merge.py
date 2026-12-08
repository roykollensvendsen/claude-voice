"""The batch lands as one pull request (batch-only-checks v1, §3): what merge-list proves from
git before it prints the one status line and the one merge line, what close maps, and what
doctor wants main to require."""

import json
import pathlib
import re
import subprocess
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "scripts"))

import batch

REPO = "o/claude-voice"
BATCH_PR = 100
BRANCH = "integration/2026-12-03"
HEAD_4 = "4" * 40
HEAD_9 = "9" * 40
GATE_URL = "https://github.com/o/claude-voice/actions/runs/7/job/1"


def git(where, *args):
    run = subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True, text=True)
    return run.stdout.strip()


def commit(where, name, text):
    (where / name).write_text(text, encoding="utf-8", newline="")
    git(where, "add", name)
    git(where, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", f"add {name}")
    return git(where, "rev-parse", "HEAD")


class Batch:
    """A repository with main at a base and a batch branch on it, and a clone that fetches it."""

    def __init__(self, tmp_path, extra_between=False, extra_after=False):
        self.origin = tmp_path / "origin"
        self.origin.mkdir()
        git(self.origin, "init", "-q", "-b", "main")
        self.base = commit(self.origin, "base.txt", "base\n")
        git(self.origin, "checkout", "-q", "-b", BRANCH)
        self.tip_4 = commit(self.origin, "four.txt", "four\n")
        self.patch_4 = batch._patch_id(self.origin, self.base, self.tip_4)
        before_9 = self.tip_4
        if extra_between:
            before_9 = commit(self.origin, "owner.txt", "a fix the batch owner added\n")
        self.tip_9 = commit(self.origin, "nine.txt", "nine\n")
        self.patch_9 = batch._patch_id(self.origin, before_9, self.tip_9)
        self.head = commit(self.origin, "late.txt", "late\n") if extra_after else self.tip_9
        git(self.origin, "checkout", "-q", "main")
        self.clone = tmp_path / "clone"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.clone)], check=True)
        self.reviews = tmp_path / "reviews"
        self.reviews.mkdir()
        self.state = tmp_path / "state"
        self.gate = "SUCCESS"
        self.quality = "SUCCESS"
        self.missing: set[str] = set()  # jobs the batch's run does not report at all
        self.batch_head = self.head
        self.main = self.base

    def entries(self, **patches):
        return [
            batch.Entry(4, HEAD_4, patches.get("p4", self.patch_4), "low", self.tip_4),
            batch.Entry(9, HEAD_9, patches.get("p9", self.patch_9), "low", self.tip_9),
        ]

    def record(self, entries=None):
        entries = self.entries() if entries is None else entries
        self.body = batch.render_body(batch.Recorded(BRANCH, self.base, entries), [], {})
        kept = batch.local_record(self.state, BRANCH)
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_text(json.dumps({"tiers": {"4": "low", "9": "low"}}), encoding="utf-8", newline="")
        for number, head, patch in ((4, HEAD_4, self.patch_4), (9, HEAD_9, self.patch_9)):
            self.stamp(number, head, patch)

    def stamp(self, number, head, patch, **more):
        body = {
            **more,
            "by": "quality-claude-voice",
            "verdict": "approve",
            "head": head,
            "patch_id": patch[:8],
            "tier": "low",
            "at": "2026-12-03T10:00:00+01:00",
            "ratchet_exceptions": [],
            "pr": number,
        }
        (self.reviews / f"claude-voice-{number}.quality.json").write_text(
            json.dumps(body), encoding="utf-8", newline=""
        )

    def gh(self, args):
        if args[:2] == ["api", f"repos/{REPO}/commits/main"]:
            return json.dumps({"sha": self.main})
        number = int(args[2])
        if number == BATCH_PR:
            rollup = [
                check("quality", self.quality),
                *(check(name) for name in BATCH_JOBS),
                check("dependabot-batch", "SKIPPED"),
                {**check("gate", self.gate), "detailsUrl": GATE_URL},
            ]
            rollup = [c for c in rollup if c["name"] not in self.missing]
            return json.dumps({"body": self.body, "headRefOid": self.batch_head, "statusCheckRollup": rollup})
        head = {4: HEAD_4, 9: HEAD_9}[number]
        return json.dumps(
            {
                "number": number,
                "headRefOid": head,
                "headRefName": f"feat/{number}",
                "isDraft": False,
                "statusCheckRollup": [check("checks (3.12)"), check("windows", "SKIPPED")],
                "body": "",
            }
        )

    def merge_list(self):
        where = batch.Where(self.reviews, self.state)
        return batch.merge_commands(self.gh, REPO, BATCH_PR, where, [], self.clone)


#: The jobs a real batch run reports besides quality and the gate, as on #615.
BATCH_JOBS = ("scope", "commits", "windows", "clean-install", "template", "voice-checks")
BATCH_JOBS += ("checks (3.12)", "checks (3.13)", "red-first", "tool-surface")


def check(name, conclusion="SUCCESS"):
    return {
        "__typename": "CheckRun",
        "name": name,
        "workflowName": "checks",
        "status": "COMPLETED",
        "conclusion": conclusion,
        "startedAt": "2026-12-03T11:00:00Z",
    }


@pytest.fixture
def made(tmp_path, monkeypatch):
    monkeypatch.setattr(batch, "trusted", lambda root, main: None)

    def make(**kwargs):
        built = Batch(tmp_path, **kwargs)
        built.record()
        return built

    return make


def refused(built):
    with pytest.raises(batch.Stop) as stop:
        built.merge_list()
    return str(stop.value)


def test_the_merge_list_prints_one_status_line_on_the_batch_head_and_one_merge_line(made):
    built = made()
    lines = built.merge_list()
    commands = [line for line in lines if line.startswith("gh ")]
    assert commands == [
        f"gh api --method POST repos/{REPO}/statuses/{built.head} -f state=success -f context=batch"
        f" -f description={BRANCH} -f target_url={GATE_URL}",
        f"gh pr merge {BATCH_PR} --repo {REPO} --rebase --match-head-commit {built.head}",
    ]
    text = "\n".join(lines)
    for number, head in ((4, HEAD_4), (9, HEAD_9)):
        assert f"#{number} at {head}" in text
        assert f"claude-voice-{number}.quality.json" in text


def test_the_merge_list_refuses_a_batch_head_that_is_not_its_last_recorded_tip(made):
    built = made(extra_after=True)
    assert "is not its last recorded tip" in refused(built)


def test_the_recorded_tips_must_be_the_batch_branchs_own_first_parent_chain(made, tmp_path):
    built = made()
    elsewhere = tmp_path / "elsewhere"
    subprocess.run(["git", "clone", "-q", str(built.origin), str(elsewhere)], check=True)
    stray = commit(elsewhere, "stray.txt", "never on the batch branch\n")
    entries = built.entries()
    built.record([batch.Entry(4, HEAD_4, built.patch_4, "low", stray), entries[1]])
    assert "first-parent chain" in refused(built)
    built.record(entries[::-1])
    assert "first-parent chain" in refused(built)


def test_a_members_patch_is_recomputed_from_the_branch_and_must_equal_the_recorded_one(made):
    built = made()
    built.record(built.entries(p4="0" * 40))
    assert "#4's patch as applied is" in refused(built)


def test_a_commit_the_batch_owner_added_between_members_is_refused(made):
    built = made(extra_between=True)
    # the body records #9's own patch, but on the branch #9's step also holds the added commit
    assert "#9's patch as applied is" in refused(built)


def test_a_stamp_on_another_patch_than_the_branch_holds_is_refused(made):
    built = made()
    built.stamp(9, HEAD_9, "0" * 40)
    assert "#9 is no longer cleared" in refused(built)


def test_the_merge_list_refuses_a_batch_whose_run_is_not_wholly_green_with_the_gate_passed(made):
    built = made()
    built.gate = "FAILURE"
    assert "the batch's run is not wholly green at its head" in refused(built)
    built.gate = "SKIPPED"
    assert "the batch's run is not wholly green at its head" in refused(built)


def test_a_batch_run_that_skipped_a_job_main_does_not_let_it_skip_is_refused(made):
    """Quality's review b1: a member could edit the scope so the batch reads as a member run.

    Its own gate would pass the skips, so main's script keeps its own short list.
    """
    built = made()
    built.quality = "SKIPPED"
    assert "skipped quality" in refused(built)


@pytest.mark.parametrize("gone", ["quality", "template", "red-first", "checks (3.13)"])
def test_a_batch_run_without_each_job_main_requires_passed_is_refused(made, gone):
    """#605: a member could take a job out of the workflow and out of the gate's needs. The run
    would then be green with nothing skipped, so main's script keeps its own list of jobs."""
    built = made()
    built.missing = {gone}
    assert f"has no passed {gone}, which main requires of a batch" in refused(built)


def test_main_requires_of_a_batch_every_job_its_pull_request_checks_run():
    """The list in main's script follows the workflows: each job a pull request runs, the
    weekly jobs and dependabot's own job left out, and the Python versions spelled as CI does."""
    flows = pathlib.Path(__file__).parent.parent / ".github" / "workflows"
    names = set()
    for flow in ("checks.yml", "red-first.yml"):
        body = (flows / flow).read_text(encoding="utf-8").split("\njobs:\n", 1)[1]
        names |= set(re.findall(r"^  ([\w-]+):$", body, flags=re.MULTILINE))
    # quality judges the mutation plan and shards, which a full run may skip
    names -= {"dependabot-batch", "mutation-weekly", "mutation-issues", "checks", "mutation-plan", "mutation-shard"}
    assert batch.BATCH_REQUIRED == names | {"checks (3.12)", "checks (3.13)"}


def test_the_merge_list_refuses_a_body_whose_copied_lines_the_stamps_did_not_record(made):
    """Quality's review b2: CI reads these lines from the batch body, which can be edited after build."""
    built = made()
    built.body = built.body.replace("Left out:", "Row removed: a rule - no reason (#4)\n\nLeft out:")
    assert "Row removed lines" in refused(built)
    built.record()
    built.body = built.body.replace("Left out:", "Ratchet-Exception: coverage - slipped in (#4)\n\nLeft out:")
    assert "Ratchet-Exception lines" in refused(built)


def test_the_merge_list_passes_a_body_whose_copied_lines_every_stamp_recorded(made):
    built = made()
    line = "Row removed: a rule - its test went with it"
    built.stamp(4, HEAD_4, built.patch_4, rows_removed=[line])
    built.body = built.body.replace("Left out:", f"{line} (#4)\n\nLeft out:")
    assert any(row.startswith("gh pr merge") for row in built.merge_list())


def test_the_merge_list_refuses_when_main_moved(made):
    built = made()
    built.main = built.tip_4
    assert "build the batch again" in refused(built)


def test_verify_waits_until_the_batch_pull_request_is_merged(made):
    built = made()
    with pytest.raises(batch.Stop) as stop:
        batch.verify(built.gh, REPO, BATCH_PR, built.clone)
    assert "not merged" in str(stop.value)


def tree(sha):
    return {"t1": "A", "t2": "B", "m1": "A", "m2": "B", "m3": "C"}[sha]


def test_close_maps_each_member_to_the_main_commit_at_its_tips_place():
    entries = [batch.Entry(4, HEAD_4, "p", "low", "t1"), batch.Entry(9, HEAD_9, "p", "low", "t2")]
    lines = batch.close_lines(REPO, BATCH_PR, entries, ["t1", "t2"], ["m1", "m2", "m3"], tree)
    assert lines == [
        f'gh pr close 4 --repo {REPO} --comment "Landed in #{BATCH_PR} as m1."',
        f'gh pr close 9 --repo {REPO} --comment "Landed in #{BATCH_PR} as m2."',
    ]


def test_close_refuses_a_member_whose_tip_tree_differs_from_its_landed_commit():
    entries = [batch.Entry(4, HEAD_4, "p", "low", "t1"), batch.Entry(9, HEAD_9, "p", "low", "t2")]
    with pytest.raises(batch.Stop) as stop:
        batch.close_lines(REPO, BATCH_PR, entries, ["t1", "t2"], ["m1", "m3"], tree)
    assert "#9" in str(stop.value)
    with pytest.raises(batch.Stop):
        batch.close_lines(REPO, BATCH_PR, entries, ["t1", "t2"], ["m1"], tree)


def test_doctor_wants_main_to_require_exactly_gate_from_actions_and_batch():
    want = [{"context": "gate", "app_id": 15368}, {"context": "batch", "app_id": None}]
    assert batch.protection_drift(want) == []
    assert batch.protection_drift([*want, {"context": "quality", "app_id": 15368}]) == [
        "main's protection also requires quality; only gate and batch should be required"
    ]
    assert batch.protection_drift(
        [{"context": "gate", "app_id": 1}, {"context": "checks (3.12)", "app_id": 15368}]
    ) == [
        "main's protection does not require gate from GitHub Actions",
        "main's protection does not require batch",
        "main's protection also requires checks (3.12); only gate and batch should be required",
    ]
