"""The model the bridge starts a role on: one setting, pinned in the role's record, checked by cv up (#609)."""

from __future__ import annotations

import json
import os

import pytest
from mcp.client import Client
from test_role_up import Claude, keep, machine, place, refused  # noqa: F401 - place is a fixture
from test_roles import FakeClaude, ReadyHost, Starter, Stopper, ready_clone, world  # noqa: F401 - world is a fixture

from claude_voice import config, doctor, role_start, role_up
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

#: A made-up full model id; the owner's own choice is never committed.
MODEL = "claude-placeholder-9-9"


def settings(tmp_path, body=""):
    f = tmp_path / "bridge.toml"
    f.write_text(body, encoding="utf-8", newline="")
    return config.load(f, env={"HOME": str(tmp_path)})


# -- the setting ---------------------------------------------------------------------------


def test_no_model_set_means_none():
    assert config.Sessions().model is None


def test_a_full_model_id_is_kept(tmp_path):
    assert settings(tmp_path, f'[sessions]\nmodel = "{MODEL}"\n').sessions.model == MODEL


def test_a_full_model_id_with_the_long_context_suffix_is_kept_on_purpose(tmp_path):
    """[1m] picks the context size of one fixed model, so it never names another model later.
    The record keeps the whole string, so a change of suffix is a change of model for cv up."""
    chosen = f"{MODEL}[1m]"
    assert settings(tmp_path, f'[sessions]\nmodel = "{chosen}"\n').sessions.model == chosen


NOT_FULL_IDS = ["opus", "sonnet", "haiku", "opus[1m]", "default", "Claude-Opus-5-5", "claude-opus"]


@pytest.mark.parametrize("alias", [*NOT_FULL_IDS, f"{MODEL}[2m]", f"{MODEL}[1M]"])
def test_a_model_setting_that_is_not_a_full_model_id_is_refused(tmp_path, alias):
    with pytest.raises(config.ConfigError, match=r"full model id, such as claude-opus-5-5"):
        settings(tmp_path, f'[sessions]\nmodel = "{alias}"\n')


# -- the start -----------------------------------------------------------------------------


def test_the_checked_start_carries_the_model():
    start = role_start.checked("builder", {"builder": {"folder": os.getcwd()}}, ReadyHost(), model=MODEL)
    assert start.model == MODEL
    assert role_start.checked("builder", {"builder": {"folder": os.getcwd()}}, ReadyHost()).model is None


class ModelStarter(Starter):
    """The roles tests' starter, also keeping the model each start was given."""

    def __init__(self, live):
        super().__init__(live)
        self.models = []

    async def __call__(self, cwd, name, model=None, effort=None, prompt=None, settings=None, **how):
        self.models.append(model)
        await super().__call__(cwd, name, model=model, effort=effort, prompt=prompt, settings=settings, **how)


def bridge(tmp_path, made, starter, repos):
    home, _, live, table = made
    store = Store(tmp_path / "b.db")
    m = SessionManager(store, project_root=home, client_factory=FakeClaude())
    return build_server(
        m,
        conversations=lambda **k: [],
        live_dir=live,
        start_background=starter,
        find_program=lambda name: None,
        stop_background=Stopper(live),
        start_seconds=1.0,
        roles_file=table,
        doctor_host=ReadyHost(),
        repo_config=repos,
    )


async def launched(tmp_path, made, chosen):
    """Start the contribute role on a bridge whose settings choose `chosen`; the starter and the record."""
    ready_clone(made)
    starter = ModelStarter(made[2])
    body = f'[sessions]\nmodel = "{chosen}"\n' if chosen else ""
    async with Client(bridge(tmp_path, made, starter, settings(tmp_path, body))) as c:
        await c.call_tool("start_role", {"role": "contribute"})
    return starter, Store(tmp_path / "b.db").get_setting("role:contribute")


@pytest.mark.parametrize("chosen", [MODEL, None])
async def test_a_launched_role_starts_on_the_bridge_model(tmp_path, world, chosen):  # noqa: F811
    starter, _ = await launched(tmp_path, world, chosen)
    assert starter.models == [chosen]


@pytest.mark.parametrize("chosen", [MODEL, None])
async def test_a_launched_role_record_keeps_the_model_it_started_on(tmp_path, world, chosen):  # noqa: F811
    _, held = await launched(tmp_path, world, chosen)
    assert "model" in held and held["model"] == chosen


# -- cv up ---------------------------------------------------------------------------------


def role_up_state():
    from pathlib import Path

    return Path.home() / role_up.STATE / "bridge.db"


def test_cv_up_wakes_a_role_started_on_no_chosen_model_while_none_is_chosen(place):  # noqa: F811
    live = []
    claude = Claude(live)
    role_up.up("builder", machine(place, claude=claude, live=live))
    assert len(claude.starts) == 1


def test_cv_up_wakes_a_role_only_on_the_model_it_was_started_on(place):  # noqa: F811
    keep(place, model=MODEL)
    live = []
    claude = Claude(live)
    m = machine(place, claude=claude, live=live)
    m.model = "claude-other-9-9"
    assert "model changed since it started" in refused_with(m)
    assert claude.starts == []
    m.model = MODEL
    role_up.up("builder", m)
    assert len(claude.starts) == 1


def test_a_role_started_before_model_pins_is_not_woken(place):  # noqa: F811
    held = Store(role_up_state()).get_setting("role:builder")
    held.pop("model")
    Store(role_up_state()).set_setting("role:builder", held)
    live = []
    claude = Claude(live)
    said = refused(place, claude=claude, live=live)
    assert "started before model pins; start it fresh with start_role" in said
    assert claude.starts == []


def refused_with(m):
    with pytest.raises(role_up.Refused) as caught:
        role_up.up("builder", m)
    return str(caught.value)


# -- drift between the two sources ---------------------------------------------------------


def own_settings(tmp_path, model):
    f = tmp_path / "settings.json"
    f.write_text(json.dumps({"model": model} if model else {}), encoding="utf-8", newline="")
    return f


def test_a_bridge_model_that_differs_from_the_claude_code_model_is_named(tmp_path):
    found = doctor.model_drift(MODEL, own_settings(tmp_path, "claude-other-9-9"))
    assert not found["ok"] and MODEL in found["detail"] and "claude-other-9-9" in found["detail"]
    assert "nothing is changed" in found["fix"]


@pytest.mark.parametrize(
    ("bridge_model", "own"), [(MODEL, MODEL), (None, "claude-other-9-9"), (MODEL, None), (None, None)]
)
def test_no_drift_is_named_unless_both_are_set_and_differ(tmp_path, bridge_model, own):
    assert doctor.model_drift(bridge_model, own_settings(tmp_path, own))["ok"]


def test_unreadable_claude_code_settings_are_no_drift(tmp_path):
    bad = tmp_path / "settings.json"
    bad.write_text("{not json", encoding="utf-8", newline="")
    assert doctor.model_drift(MODEL, bad)["ok"]
    assert doctor.model_drift(MODEL, tmp_path / "missing.json")["ok"]
