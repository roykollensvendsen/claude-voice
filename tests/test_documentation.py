"""Wherever a document restates a fact that lives in code, check that it still holds.

Point rather than copy. Where a document has to copy anyway, because a reader
needs the fact in front of them, this is what keeps the copy honest.

The two tests here are the ones every project needs. Add one of your own for
every other fact a document restates: an exit code, a field name, a default,
an index of files.
"""

import pathlib
import re

ROOT = pathlib.Path(__file__).parent.parent


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_every_gate_the_contributing_guide_names_runs_in_the_workflow():
    """A guide naming a gate that runs nowhere is the commonest defect in careful work.

    The tool alone is not enough: `mypy src` and `mypy scripts` are both mypy
    and only one of them is the gate. So where the workflow runs the tool as a
    shell command, the target is compared too. A tool the workflow reaches
    through an action instead cannot be compared that way, and its presence is
    all there is to check.
    """
    guide = read("CONTRIBUTING.md")
    workflow = "\n".join(p.read_text(encoding="utf-8") for p in sorted((ROOT / ".github/workflows").glob("*.yml")))
    block = re.search(r"## The gates.*?```\n(.*?)```", guide, re.DOTALL)
    assert block, "CONTRIBUTING.md no longer lists the gates"
    run_steps = "\n".join(line for line in workflow.splitlines() if "run:" in line)
    for line in (x.strip() for x in block.group(1).splitlines() if x.strip()):
        for command in (c.strip() for c in line.split("&&")):
            words = command.removeprefix("uv run ").split()
            tool = words[0]
            target = next((w for w in words[1:] if not w.startswith("-")), "")
            assert tool in workflow, f"{tool} is a gate in CONTRIBUTING.md and runs nowhere in CI"
            if tool in run_steps and target:
                assert f"{tool} {target}" in run_steps, (
                    f"CONTRIBUTING.md runs `{tool} {target}` and no workflow runs {tool} on that"
                )


def test_the_deferred_list_gives_every_row_a_trigger():
    """A thing left undone with no trigger is a thing forgotten."""
    rows = [
        line
        for line in read("decisions/deferred.md").splitlines()
        if line.startswith("| ") and "---" not in line and not line.startswith("| Not done")
    ]
    assert rows, "the deferred list lost its rows"
    for row in rows:
        cells = [c.strip() for c in row.strip("|").split("|")]
        assert len(cells) == 3, f"a deferred row needs what, the trigger, and why not: {row[:60]}"
        assert cells[1], f"no trigger on: {cells[0]}"
        assert cells[2], f"no reason on: {cells[0]}"


def test_the_contributing_guide_gives_the_first_line_limit_the_suite_checks():
    """The guide states the rule for a tool's first line; the figure in it is the one tested."""
    from test_surface import FIRST_LINE_CHARS

    guide = " ".join(read("CONTRIBUTING.md").split())
    rule = "first line of its description says what the tool is for, in one whole sentence"
    assert f"{rule} of at most {FIRST_LINE_CHARS} characters" in guide


def test_the_plugin_standard_asks_a_request_to_end_the_turn_as_the_bridge_does():
    """A plugin's question ends with the same stop the bridge gives the voice (#423)."""
    from claude_voice.server import DEFAULT_RULES

    stop = "end your turn at once. Say nothing else until the owner answers."
    assert DEFAULT_RULES["wait_for_yes"].endswith(stop)
    standard = " ".join(read("docs/plugin-standard.md").split())
    assert f'"After reading the question aloud, {stop}"' in standard


def test_the_plugin_template_asks_a_request_to_end_the_turn_as_the_bridge_does():
    """A plugin started from the template is told the same stop, with no extra work (#423)."""
    from claude_voice.server import DEFAULT_RULES

    stop = "end your turn at once. Say nothing else until the owner answers."
    assert DEFAULT_RULES["wait_for_yes"].endswith(stop)
    template = " ".join(read("templates/plugin/README.md").split())
    assert f'"After reading the question aloud, {stop}"' in template


def test_every_private_part_of_the_mcp_library_the_bridge_uses_is_on_the_lock_file_checklist():
    """A new mcp release may move what is private without warning. Whoever moves uv.lock checks
    each place the bridge reaches into it, so the list in the guide names every one."""
    used = set()
    for path in (ROOT / "src").rglob("*.py"):
        used |= set(
            re.findall(
                r"\b(_tool_manager\._\w+|_request_handlers|_lowlevel_server)\b", path.read_text(encoding="utf-8")
            )
        )
    section = read("CONTRIBUTING.md").split("## When the lock file moves", 1)
    assert len(section) == 2, "CONTRIBUTING.md has no section on moving uv.lock"
    listed = set(re.findall(r"`[\w.]*?(_\w+(?:\._\w+)?)`", section[1].split("\n## ", 1)[0]))
    assert used, "the bridge reaches into no private part of mcp; drop the section and this test"
    assert used <= listed, f"add these to the lock file checklist: {sorted(used - listed)}"


def test_checking_plugin_tools_first_lines_is_on_the_deferred_list():
    """The bridge checks only its own tools' first lines; the plugins' wait for a trigger."""
    assert "Checking the first line of each plugin tool" in read("decisions/deferred.md")


def test_the_readme_lists_exactly_the_tools_the_bridge_offers(tmp_path):
    """The tool table is the only place a reader learns what they can ask for."""
    import asyncio
    import re

    from mcp.client import Client

    from claude_voice.server import build_server
    from claude_voice.sessions import SessionManager
    from claude_voice.store import Store

    async def offered() -> set[str]:
        m = SessionManager(Store(tmp_path / "b.db"), project_root=tmp_path)
        async with Client(build_server(m)) as client:
            return {t.name for t in (await client.list_tools()).tools}

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    table = readme.split("## What you can ask for", 1)[1].split("\n## ", 1)[0]
    documented = set(
        re.findall(r"`(\w+)`", "\n".join(row.split("|")[1] for row in table.splitlines() if row.startswith("| `")))
    )
    assert documented == asyncio.run(offered())


def test_the_start_here_steps_are_run_on_a_clean_machine_by_continuous_integration():
    """The five-minute start is what a stranger follows; nothing else proves it still works."""
    import re

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    marked = re.findall(r"<!-- not run:[^>]*the clean-install job runs it[^>]*-->\n```bash\n", readme)
    assert len(marked) == 1, "exactly one block in the README is the clean install"
    workflow = (ROOT / ".github" / "workflows" / "checks.yml").read_text(encoding="utf-8")
    job = workflow.split("\n  clean-install:", 1)
    assert len(job) == 2, "checks.yml has no clean-install job"
    assert "python3 scripts/clean_install.py" in job[1].split("\n  checks:", 1)[0]


def test_the_org_chart_page_shows_the_example_file_as_it_is():
    """The page copies the example org file, so the copy is held to the file."""
    page = (ROOT / "docs" / "org-chart.md").read_text(encoding="utf-8")
    example = (ROOT / "docs" / "examples" / "acme-robots" / ".claude" / "org.toml").read_text(encoding="utf-8")
    assert "```toml\n" + example + "```" in page


def test_the_readme_lists_exactly_the_skills_the_repository_ships():
    """A new user finds the skills through the README's table, so it names every one and no others."""
    table = read("README.md").split("\n## Skills", 1)
    assert len(table) == 2, "the README has no Skills section"
    rows = [row for row in table[1].split("\n## ", 1)[0].splitlines() if row.startswith("| `")]
    listed = [re.findall(r"`([^`]+)`", row.split("|")[1])[0] for row in rows]
    shipped = sorted(p.parent.name for p in (ROOT / ".claude" / "skills").glob("*/SKILL.md"))
    assert sorted(listed) == shipped, (
        f"README's Skills table lists {sorted(listed)}, .claude/skills/ holds {shipped}: "
        "add a row for each new skill and remove the row of one that is gone"
    )
    for row in rows:
        assert all(cell.strip() for cell in row.strip("|").split("|")), f"a skill row has an empty cell: {row[:60]}"
