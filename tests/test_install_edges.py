"""The edges of plugins install: refusals before anything is written, kept files it cannot read, and
an install with no one at the terminal."""

import sys

import pytest
from test_install import MANIFEST, checkout, env, home, home_file, plugin_config  # noqa: F401  (fixtures)

from claude_voice import install, safe_git

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes, as in test_install")

# The fuel plugin with nothing personal and no home position: nothing to ask.
PLAIN = MANIFEST.split("uses = ")[0] + '\n[config]\ndefault = "config.default.toml"\ndir = "fuel-mcp"\n'


class Asked:
    """An asker that writes down what is said, and answers nothing."""

    def __init__(self):
        self.said = []

    def asker(self):
        return install.Asker(self.said.append, self.never, self.never)

    def never(self, prompt):
        raise AssertionError(f"asked: {prompt}")


def test_an_unknown_plugin_without_a_checkout_named_is_refused(home):  # noqa: F811
    with pytest.raises(install.InstallError, match="not a known plugin; say where its checkout is"):
        install.plan("nosuch", None, env(home))


def test_a_missing_checkout_of_an_unknown_plugin_says_to_clone_it_there(home):  # noqa: F811
    with pytest.raises(install.InstallError, match="Clone the plugin's repository there"):
        install.plan("nosuch", str(home / "nosuch-mcp"), env(home))


def test_a_checkout_that_is_not_a_git_repository_is_refused(home):  # noqa: F811
    folder = home / "fuel-mcp"
    folder.mkdir()
    (folder / "claude-voice-plugin.toml").write_text(PLAIN, encoding="utf-8", newline="")
    with pytest.raises(install.InstallError, match="is not a git checkout"):
        install.plan("fuel", str(folder), env(home))


def test_a_default_config_that_is_not_toml_is_refused(home):  # noqa: F811
    folder = checkout(home, manifest=PLAIN, default="fuel = = petrol\n")
    with pytest.raises(install.InstallError, match="default config .* could not be read"):
        install.plan("fuel", str(folder), env(home))


def test_an_answer_cannot_go_under_a_plain_value_of_the_default():
    with pytest.raises(install.InstallError, match="has sources as a value"):
        install.config_doc({"sources": "x"}, {"sources.min_age_minutes": 5}, home_file=False)


def test_a_plugin_config_folder_open_to_others_is_narrowed(home):  # noqa: F811
    plan = install.plan("fuel", str(checkout(home, manifest=PLAIN)), env(home))
    plugin_config(home).parent.mkdir(parents=True, mode=0o755)
    plugin_config(home).parent.chmod(0o755)
    asked = Asked()
    outcome = install.run(plan, asked.asker())
    assert not outcome.stopped, outcome.error
    assert any("narrowed ~/.config/fuel-mcp to owner-only" in line for line in asked.said)
    assert plugin_config(home).parent.stat().st_mode & 0o077 == 0


def test_an_existing_entry_the_bridge_cannot_read_counts_as_different(home):  # noqa: F811
    plan = install.plan("fuel", str(checkout(home, manifest=PLAIN)), env(home))
    plan.bridge.parent.mkdir(parents=True, exist_ok=True)
    plan.bridge.write_text('[plugins.fuel]\ncommand = "uv"\n', encoding="utf-8", newline="")
    outcome = install.run(plan, Asked().asker())
    assert outcome.stopped and "already has a different [plugins.fuel]" in outcome.error


def test_a_dry_run_says_it_would_ask_before_writing_to_a_folder_no_known_plugin_uses(home):  # noqa: F811
    manifest = PLAIN.replace('dir = "fuel-mcp"', 'dir = "my-fuel"')
    plan = install.plan("fuel", str(checkout(home, folder="my-fuel", manifest=manifest)), env(home))
    asked = Asked()
    outcome = install.run(plan, asked.asker(), dry=True)
    assert not outcome.stopped, outcome.error
    assert any("would ask before writing it, since no known plugin uses" in line for line in asked.said)


def test_a_kept_config_is_not_checked_for_home_file_when_the_plugin_has_no_home(home):  # noqa: F811
    plan = install.plan("fuel", str(checkout(home, manifest=PLAIN)), env(home))
    plugin_config(home).parent.mkdir(parents=True)
    plugin_config(home).write_text("not toml [\n", encoding="utf-8", newline="")
    asked = Asked()
    install.run(plan, asked.asker(), dry=True)
    assert any("kept your config" in line for line in asked.said)
    assert not any("home_file" in line or "TOML" in line for line in asked.said)


def test_a_kept_config_that_is_not_toml_is_said_so_when_the_plugin_uses_home(home):  # noqa: F811
    plan = install.plan("fuel", str(checkout(home)), env(home))
    plugin_config(home).parent.mkdir(parents=True)
    plugin_config(home).write_text("not toml [\n", encoding="utf-8", newline="")
    asked = Asked()
    install.run(plan, asked.asker(), dry=True)
    assert any("could not be read as TOML, so whether it names home_file is not known" in line for line in asked.said)


def test_git_that_cannot_start_reads_as_no_push_address(home, monkeypatch):  # noqa: F811
    def run(*args, **how):
        raise OSError("no git")

    monkeypatch.setattr(safe_git, "run", run)
    assert install._pushes_to(home) == []


def test_an_unknown_plugin_is_never_installed_with_no_one_asked(home):  # noqa: F811
    manifest = PLAIN.replace('name = "fuel"', 'name = "nosuch"').split("[config]")[0]
    plan = install.plan("nosuch", str(checkout(home, folder="nosuch-mcp", manifest=manifest)), env(home))
    assert install.no_ask_refusal(plan) == "nosuch is not a known plugin"


def test_a_known_plugin_checked_out_elsewhere_is_never_installed_with_no_one_asked(home):  # noqa: F811
    plan = install.plan("fuel", str(checkout(home, folder="elsewhere/fuel-mcp", manifest=PLAIN)), env(home))
    assert install.no_ask_refusal(plan) == "its checkout is not at ~/fuel-mcp"


def test_any_question_stops_an_install_with_no_one_at_the_terminal():
    asker = install.no_asker(print)
    with pytest.raises(install.InstallError, match=r"it asks you something \(Latitude\?\)"):
        asker.secret("  Latitude? ")
    with pytest.raises(install.InstallError, match="so you install it in a terminal"):
        asker.line("Write it? ")
