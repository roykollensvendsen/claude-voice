"""Which kind of run a pull request gets, and the gate that adds the jobs up."""

import fnmatch
import pathlib
import re
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "scripts"))

import ci_scope

ROOT = pathlib.Path(__file__).parent.parent
WORKFLOW = (ROOT / ".github" / "workflows" / "checks.yml").read_text(encoding="utf-8")
REPO = "someone/claude-voice"
OWNER = "someone"


def ok(kind):
    return {"result": "success", "outputs": {"kind": kind}}


def kind(event="pull_request", author=OWNER, head_repo=REPO, head_ref="feat/x"):
    return ci_scope.kind(event, author, OWNER, head_repo, REPO, head_ref)


def test_only_the_owners_own_pull_request_from_this_repo_is_a_member():
    assert kind() == "member"
    assert kind(head_repo="stranger/claude-voice") == "full"  # a fork is never a member
    assert kind(author="stranger") == "full"
    assert kind(author="dependabot[bot]", head_ref="dependabot/uv/ruff-0.9") == "full"
    for event in ("push", "schedule", "workflow_dispatch"):
        assert kind(event=event) == "full", event
    # a missing or empty value is never a member
    assert kind(author="") == "full"
    assert kind(head_repo="") == "full"


def test_a_branch_name_only_ever_adds_checks():
    assert kind(head_ref="integration/2026-12-03") == "full"
    assert kind(head_ref="dependabot/uv/ruff-0.9") == "full"
    # a branch merely named like a batch is still a member
    for ref in ("integration-x", "feat/integration/y", "integration"):
        assert kind(head_ref=ref) == "member", ref


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def test_a_moved_file_counts_under_its_old_path_as_well_as_its_new_one(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "safe_git.py").write_text("x = 1\n" * 20, encoding="utf-8")
    git(tmp_path, "add", ".")
    git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "one")
    git(tmp_path, "mv", "safe_git.py", "moved.py")
    git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "two")
    assert sorted(ci_scope.changed("HEAD~1", "HEAD")) == ["moved.py", "safe_git.py"]


def test_every_path_that_runs_everything_names_a_file():
    tracked = subprocess.run(["git", "-C", str(ROOT), "ls-files"], check=True, capture_output=True, text=True)
    files = tracked.stdout.split()
    for glob in ci_scope.EVERYTHING:
        assert any(fnmatch.fnmatch(f, glob) for f in files), f"{glob} names no file"


ALL_RAN = {name: {"result": "success"} for name in ("commits", "checks", "voice-checks")}


def test_the_gate_passes_a_skipped_job_only_when_its_kind_of_run_may_skip_it():
    assert ci_scope.gate({"scope": ok("full"), **ALL_RAN, "windows": {"result": "success"}}) == []
    for name in ("windows", "clean-install", "template", "quality", "checks"):
        needs = {"scope": ok("full"), **ALL_RAN, name: {"result": "skipped"}}
        assert ci_scope.gate(needs) == [f"{name}: skipped"], name


def test_only_a_member_run_may_skip_a_job_and_only_one_on_its_list():
    skipped = {name: {"result": "skipped"} for name in ("windows", "clean-install", "template", "quality")}
    assert ci_scope.gate({"scope": ok("member"), **ALL_RAN, **skipped}) == []
    assert len(ci_scope.gate({"scope": ok("full"), **ALL_RAN, **skipped})) == len(skipped)
    for name in ("commits", "checks", "voice-checks"):
        needs = {"scope": ok("member"), **ALL_RAN, **skipped, name: {"result": "skipped"}}
        assert ci_scope.gate(needs) == [f"{name}: skipped"], name


def test_a_scope_that_did_not_say_member_leaves_nothing_out():
    skipped = {"windows": {"result": "skipped"}}
    assert ci_scope.gate({"scope": {"result": "failure"}, **ALL_RAN, **skipped})
    assert ci_scope.gate({"scope": {"result": "success", "outputs": {}}, **ALL_RAN, **skipped}) == ["windows: skipped"]


def test_the_gate_fails_a_job_that_failed_or_was_cancelled():
    for result in ("failure", "cancelled"):
        needs = {"scope": ok("member"), "windows": {"result": result}}
        assert ci_scope.gate(needs) == [f"windows: {result}"]


def test_the_gate_lets_dependabots_commits_job_skip_itself():
    needs = {"scope": ok("full"), "commits": {"result": "skipped"}}
    assert ci_scope.gate(needs, actor="dependabot[bot]") == []
    assert ci_scope.gate(needs, actor="someone") == ["commits: skipped"]


def scope_env(monkeypatch, out, **overrides):
    env = {
        "EVENT": "pull_request",
        "AUTHOR": OWNER,
        "OWNER": OWNER,
        "HEAD_REPO": REPO,
        "REPO": REPO,
        "HEAD_REF": "feat/x",
        "GITHUB_OUTPUT": str(out),
        **overrides,
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)


def test_a_member_run_leaves_every_slower_job_to_its_batch(tmp_path, monkeypatch):
    out = tmp_path / "out"
    scope_env(monkeypatch, out)
    assert ci_scope.main(["ci_scope.py", "scope"]) == 0
    written = out.read_text(encoding="utf-8")
    assert "kind=member\n" in written
    for job in ("windows", "python313", "template", "quality"):
        assert f"{job}=false\n" in written, job
    out.write_text("", encoding="utf-8")
    scope_env(monkeypatch, out, HEAD_REF="integration/2026-12-03")
    ci_scope.main(["ci_scope.py", "scope"])
    written = out.read_text(encoding="utf-8")
    assert "kind=full\n" in written
    for job in ("windows", "python313", "template", "quality"):
        assert f"{job}=true\n" in written, job


def jobs():
    body = WORKFLOW.split("\njobs:\n", 1)[1]
    return re.findall(r"^  ([\w-]+):$", body, flags=re.MULTILINE)


def job(name):
    """The text of one job in checks.yml, up to the next job."""
    names = jobs()
    body = WORKFLOW.split(f"\n  {name}:\n", 1)[1]
    following = names[names.index(name) + 1 :]
    return body.split(f"\n  {following[0]}:\n", 1)[0] if following else body


def needs_of(name):
    found = re.search(r"needs: \[([^\]]*)\]", job(name))
    return sorted(n.strip() for n in found.group(1).split(",")) if found else []


#: The PATH a systemd user service starts with, where the bridge's update runs its tests.
UPDATE_PATH = "/usr/local/bin:/usr/bin:/bin"


def test_the_suite_runs_in_ci_with_the_path_a_live_update_has():
    """A test that needs a program outside the update's PATH fails here first, not live."""
    suite = job("checks").split("- name: The rules that guard the rules", 1)[1]
    run = re.search(r"run: (.+)", suite).group(1)
    assert f'PATH="$(dirname "$(command -v uv)"):{UPDATE_PATH}"' in run, run
    assert "uv run pytest" in run


def test_the_gate_names_every_other_job_in_checks():
    # the two status jobs and the weekly jobs are no check of a pull request
    left_out = ("gate", "dependabot-batch", "batch-status", "mutation-weekly", "mutation-issues")
    others = sorted(n for n in jobs() if n not in left_out)
    assert needs_of("gate") == others
    assert "always()" in job("gate")


def test_the_scope_reads_who_wrote_the_pull_request_and_from_where():
    scope = job("scope")
    for line in (
        "kind: ${{ steps.scope.outputs.kind }}",
        "AUTHOR: ${{ github.event.pull_request.user.login }}",
        "OWNER: ${{ github.repository_owner }}",
        "HEAD_REPO: ${{ github.event.pull_request.head.repo.full_name }}",
        "REPO: ${{ github.repository }}",
        "HEAD_REF: ${{ github.head_ref }}",
    ):
        assert line in scope, line
    assert "github.actor" not in scope


def test_the_slower_jobs_read_the_scope_and_run_when_it_failed():
    for name in ("windows", "template", "quality"):
        assert f"needs.scope.outputs.{name} != 'false'" in job(name), name
        assert "!cancelled()" in job(name), name
    clean = job("clean-install")
    assert "    needs: scope\n" in clean
    assert "needs.scope.outputs.kind != 'member'" in clean
    assert "github.event_name != 'schedule'" in job("quality")
    # the 3.13 leg still runs, so its check reports; only its steps are left out
    checks = job("checks")
    assert "needs.scope.outputs.python313 != 'false'" in checks
    steps = checks.split("    steps:\n", 1)[1]
    assert steps.count("        if: env.NEEDED == 'true'") == steps.count("      - ") - 1


def test_dependabots_run_reports_the_batch_status_itself_and_nothing_else_can():
    batch = job("dependabot-batch")
    assert "    needs: quality\n" in batch
    assert "github.actor == 'dependabot[bot]'" in batch
    assert "github.triggering_actor == 'dependabot[bot]'" in batch
    assert "needs.quality.result == 'success'" in batch
    assert "    permissions:\n      statuses: write\n" in batch
    assert "checkout" not in batch
    assert "github.event.pull_request.head.sha" in batch
    assert "context=batch" in batch
    # the two jobs that may write a status, and the whole run otherwise reads only
    assert [n for n in jobs() if "statuses: write" in job(n)] == ["dependabot-batch", "batch-status"]
    top = WORKFLOW.split("\njobs:\n", 1)[0]
    assert "permissions:\n  contents: read\n" in top
    assert "statuses" not in top


#: The condition under which a run posts the `batch` status on its own pull request's head.
BATCH_IF = (
    "github.event_name == 'pull_request' && startsWith(github.head_ref, 'integration/batch')"
    " && github.event.pull_request.head.repo.full_name == github.repository"
    " && needs.gate.result == 'success'"
)


def batch_if_holds(event, head_ref, head_repo, gate):
    """BATCH_IF worked out for one run, as GitHub reads it: every clause must hold."""
    batch_branch = head_ref.startswith("integration/batch") and head_repo == REPO
    return event == "pull_request" and batch_branch and gate == "success"


def test_a_batchs_own_run_posts_the_batch_status_once_its_gate_passed():
    batch = job("batch-status")
    assert "    needs: gate\n" in batch
    assert f"    if: {BATCH_IF}\n" in batch
    assert "    permissions:\n      statuses: write\n" in batch
    assert "checkout" not in batch
    assert "SHA: ${{ github.event.pull_request.head.sha }}" in batch
    assert "context=batch" in batch
    # the branch name reaches the shell as a value, never as part of the command
    assert "BRANCH: ${{ github.head_ref }}" in batch
    assert "${{ github.head_ref }}" not in batch.split("run:", 1)[1]
    assert batch_if_holds("pull_request", "integration/batch11", REPO, "success")


def test_no_run_but_a_batchs_own_gets_the_batch_status():
    """A member, a fork, a push to main, a failed gate: none of them may post it."""
    assert f"    if: {BATCH_IF}\n" in job("batch-status")
    refused = [
        ("pull_request", "feat/x", REPO, "success"),
        ("pull_request", "fix/integration/batch1", REPO, "success"),
        ("pull_request", "integration/2026-12-03", REPO, "success"),
        ("pull_request", "integration/batch11", "stranger/claude-voice", "success"),
        ("pull_request", "integration/batch11", REPO, "failure"),
        ("pull_request", "integration/batch11", REPO, "cancelled"),
        ("push", "integration/batch11", REPO, "success"),
        ("schedule", "", REPO, "success"),
    ]
    for case in refused:
        assert not batch_if_holds(*case), case


def test_a_push_to_main_stops_main_runs_still_going_and_nothing_else_does():
    top = WORKFLOW.split("\njobs:\n", 1)[0]
    main_push = "(github.event_name == 'push' && github.ref == 'refs/heads/main')"
    group = re.search(r"^  group: (.*)$", top, flags=re.MULTILINE).group(1)
    cancel = re.search(r"^  cancel-in-progress: (.*)$", top, flags=re.MULTILINE).group(1)
    # pull requests keep a group each, main's pushes share one, every other run is its own
    assert group == (
        "${{ github.workflow }}-${{ github.event_name == 'pull_request' && github.ref"
        f" || {main_push} && 'main-push' || github.run_id }}}}"
    )
    assert cancel == f"${{{{ github.event_name == 'pull_request' || {main_push} }}}}"


def test_the_quality_job_mutates_the_selection_against_its_own_base():
    """batch-only-checks v1.3: one mutation mode in CI, each run against its own base."""
    quality = job("quality")
    assert 'ratchet.py check --mutation selected --base "$BASE"' in quality
    assert "BASE: ${{ github.event.pull_request.base.sha || github.event.before }}" in quality
    assert "ROWS_REMOVED: ${{ github.event.pull_request.body }}" in quality
    assert "fetch-depth: 0" in quality  # the selection needs the base's history
    # a selection's report is a part of the table, so main's push keeps none for the health page
    assert "quality-mutations" not in quality


def test_a_job_that_runs_the_tests_has_no_time_limit():
    """Time caps are removed, never raised (ADR-CV-021): a slow runner may take as long as it needs."""
    runs_tests = [
        n for n in jobs() if any(w in job(n) for w in ("pytest", "clean_install.py", "ratchet.py", "mutate.py"))
    ]
    assert {"windows", "clean-install", "checks", "voice-checks", "quality", "template"} <= set(runs_tests)
    assert [n for n in runs_tests if "timeout-minutes" in job(n)] == []


def test_main_and_a_nightly_run_run_everything():
    assert "  push:\n    branches: [main]" in WORKFLOW
    assert '    - cron: "0 2 * * *"\n      timezone: "Europe/Oslo"' in WORKFLOW
