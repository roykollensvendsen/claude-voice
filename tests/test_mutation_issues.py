"""The weekly mutation run files each rule nothing guards as an issue (batch-only-checks §9, v1.2 f4, v1.5).

GitHub is a fake here: the script is handed the gh command it runs.
"""

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import mutation_issues  # noqa: E402 - found through the path set just above

WEEKLY = (ROOT / ".github" / "workflows" / "mutation-weekly.yml").read_text(encoding="utf-8")
RUN = "https://github.com/o/r/actions/runs/9"
WEAK = {"name": "a weak rule", "file": "src/r/b.py", "row": "scripts/mutations/src/r/b.py/a-weak-rule.toml"}
WEAK["test"] = "test_a_weak_rule"


class FakeGitHub:
    """gh as far as the script uses it: labels, open issues, new issues and comments."""

    def __init__(self, issues=(), labels=("mutation-survivor",)):
        self.issues, self.labels, self.calls = list(issues), set(labels), []

    def __call__(self, args):
        self.calls.append(args)
        if args[:2] == ["label", "list"]:
            return json.dumps([{"name": n} for n in sorted(self.labels)])
        if args[:2] == ["label", "create"]:
            self.labels.add(args[2])
            return ""
        if args[:2] == ["issue", "list"]:
            assert args[args.index("--label") + 1] == "mutation-survivor"
            # every open issue, so the script's own check of the label is what is tested
            return json.dumps(self.issues)
        if args[:2] in (["issue", "create"], ["issue", "comment"]):
            return ""
        raise AssertionError(args)

    def made(self, verb):
        return [c for c in self.calls if c[:2] == ["issue", verb]]


def issue(number, title, labels=("mutation-survivor",)):
    return {"number": number, "title": title, "labels": [{"name": n} for n in labels]}


def test_each_new_survivor_gets_one_issue_under_its_exact_title():
    gh = FakeGitHub()
    mutation_issues.file_all([WEAK], RUN, "o/r", gh)
    [made] = gh.made("create")
    assert made[made.index("--title") + 1] == "Mutation survivor: a weak rule"
    assert made[made.index("--label") + 1] == "mutation-survivor"
    body = made[made.index("--body") + 1]
    for part in (WEAK["row"], WEAK["file"], WEAK["test"], RUN):
        assert part in body


def test_a_survivor_already_open_under_its_exact_title_gets_a_comment_and_no_second_issue():
    gh = FakeGitHub([issue(4, "Mutation survivor: a weak rule"), issue(5, "Mutation survivor: a weak rule too")])
    mutation_issues.file_all([WEAK], RUN, "o/r", gh)
    assert gh.made("create") == []
    [comment] = gh.made("comment")
    assert comment[2] == "4" and RUN in comment[comment.index("--body") + 1]


def test_an_issue_without_the_survivor_label_is_never_touched():
    gh = FakeGitHub([issue(4, "Mutation survivor: a weak rule", labels=("bug",))])
    mutation_issues.file_all([WEAK], RUN, "o/r", gh)
    assert gh.made("comment") == []
    assert len(gh.made("create")) == 1  # filed anew, under the label


def test_the_survivor_label_is_created_when_it_is_missing():
    gh = FakeGitHub(labels=())
    mutation_issues.file_all([WEAK], RUN, "o/r", gh)
    assert "mutation-survivor" in gh.labels
    again = FakeGitHub()
    mutation_issues.file_all([WEAK], RUN, "o/r", again)
    assert [c for c in again.calls if c[:2] == ["label", "create"]] == []


def test_the_survivors_are_the_rules_whose_own_test_did_not_go_red():
    figures = {
        "killed": 1,
        "total": 3,
        "rules": [
            {"name": "a guarded rule", "file": "src/r/a.py", "tests_red": 2, "own_test_red": True},
            {"name": "a weak rule", "file": "src/r/b.py", "tests_red": 0, "own_test_red": False},
            {"name": "a lucky rule", "file": "src/r/b.py", "tests_red": 1, "own_test_red": False},
        ],
    }
    found = mutation_issues.survivors(figures)
    assert [s["name"] for s in found] == ["a weak rule", "a lucky rule"]
    assert found[0] == WEAK


def jobs():
    body = WEEKLY.split("\njobs:\n", 1)[1]
    return {
        name: text
        for name, text in zip(
            re.findall(r"^  ([\w-]+):$", body, flags=re.MULTILINE),
            re.split(r"^  [\w-]+:$", body, flags=re.MULTILINE)[1:],
            strict=True,
        )
    }


def test_a_week_with_no_survivors_starts_no_issues_job(tmp_path, capsys):
    """Quality's review f1: the job runs when the output is not empty, so none must print nothing."""
    report = tmp_path / "mutations.json"
    report.write_text(json.dumps({"rules": []}), encoding="utf-8", newline="")
    assert mutation_issues.main(["mutation_issues.py", "survivors", str(report)]) == 0
    assert capsys.readouterr().out == "survivors=\n"


def test_the_weekly_run_has_its_own_file_on_sundays_and_by_hand_and_no_rights_by_default():
    top = WEEKLY.split("\njobs:\n", 1)[0]
    assert '    - cron: "0 3 * * 0"\n      timezone: "Europe/Oslo"' in top
    assert "workflow_dispatch:" in top
    assert "pull_request" not in top and "push:" not in top
    assert "\npermissions: {}\n" in top
    assert sorted(jobs()) == ["mutation-issues", "mutation-weekly"]


def test_both_weekly_jobs_run_on_main_only():
    """c5: a run by hand can name any branch, whose script would then hold issues: write."""
    for name, text in jobs().items():
        [condition] = re.findall(r"^    if: (.*)$", text, flags=re.MULTILINE)
        assert re.match(r"(\$\{\{ )?github\.ref == 'refs/heads/main'( &&|$)", condition), name
    # a survivor fails the weekly job, and its issues are still filed
    assert "!cancelled()" in jobs()["mutation-issues"]


def test_only_the_issues_job_may_write_and_only_issues():
    weekly, issues = jobs()["mutation-weekly"], jobs()["mutation-issues"]
    assert "    permissions:\n      contents: read\n" in weekly and ": write" not in weekly
    assert "    permissions:\n      contents: read\n      issues: write\n" in issues
    assert issues.count(": write") == 1


def test_the_issues_job_checks_out_only_its_script_and_keeps_no_credentials():
    issues = jobs()["mutation-issues"]
    assert "sparse-checkout: scripts/mutation_issues.py" in issues
    assert "persist-credentials: false" in issues
    assert "python3 -I scripts/mutation_issues.py file" in issues
    assert "SURVIVORS: ${{ needs.mutation-weekly.outputs.survivors }}" in issues


def test_no_run_line_interpolates_a_jobs_output():
    """A rule name read into a shell line would run as code; it reaches the script through env."""
    runs = re.findall(r"run: (?:>-|\|)?\n?((?:.*\n)*?)(?=      - |\Z|  \w)", WEEKLY)
    for text in runs:
        assert "${{ needs" not in text and "${{ steps" not in text


def test_the_weekly_job_runs_the_whole_table_with_no_time_limit_and_keeps_its_report():
    weekly = jobs()["mutation-weekly"]
    assert "uv run python scripts/mutate.py --json" in weekly
    assert "--files-changed-since" not in weekly and "--changed-since" not in weekly
    assert "timeout-minutes" not in weekly
    assert "name: quality-mutations" in weekly
    assert "timeout-minutes" not in jobs()["mutation-issues"]  # ci-limits counts it as a mutation job
