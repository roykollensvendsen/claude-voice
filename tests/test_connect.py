"""ADR-CV-030: only the apps the owner names may sign in from outside; reported first."""

import logging

import pytest
from mcp.server.auth.provider import AuthorizationParams
from mcp.shared.auth import OAuthClientInformationFull

from claude_voice import api, config, connect, server
from claude_voice.oauth import NAME_KEPT, OAuthProvider
from claude_voice.store import Store

SECRET = "the-owners-login-secret-0123456789abcdef"
CLAUDE = connect.CLAUDE_REDIRECT
OTHER = "https://voice.example.invalid/oauth/callback"


def parsed(text: str, tmp_path) -> config.Config:
    file = tmp_path / "config.toml"
    file.write_text(text, encoding="utf-8", newline="")
    return config.load(file, env={"HOME": str(tmp_path)})


def app(client_id: str, redirect: str, name: str = "Voice") -> OAuthClientInformationFull:
    return OAuthClientInformationFull(client_id=client_id, client_name=name, redirect_uris=[redirect])


def provider(tmp_path, allowed: connect.Connect | None = None) -> OAuthProvider:
    return OAuthProvider(Store(tmp_path / "b.db"), SECRET, "http://127.0.0.1:1", connect=allowed)


def refusals(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "would be refused" in r.getMessage()]


def test_the_default_list_is_the_claude_app_with_its_documented_return_address(tmp_path):
    assert connect.CLAUDE_REDIRECT == "https://claude.ai/api/mcp/auth_callback"
    assert parsed("", tmp_path).connect.names() == ["claude"]
    assert parsed("[connect]\napps = []\n", tmp_path).connect.names() == []


def test_a_return_address_no_allowed_app_names_would_be_refused():
    allowed = connect.Connect()
    assert allowed.refusal([CLAUDE], here=False) is None
    # One character changed, another path on the same host, and another host are all refused.
    for uri in (CLAUDE + "x", "https://claude.ai/api/mcp/other", "http://claude.ai/api/mcp/auth_callback", OTHER):
        assert allowed.refusal([uri], here=False) is not None
    assert allowed.refusal([CLAUDE, OTHER], here=False) is not None
    assert "voice.example.invalid" in (allowed.refusal([OTHER], here=False) or "")


def test_a_defined_app_named_in_apps_is_allowed_and_one_not_named_is_not(tmp_path):
    table = f'[[connect.app]]\nname = "other"\nredirect = "{OTHER}"\n'
    named = parsed(f'[connect]\napps = ["claude", "other"]\n{table}', tmp_path).connect
    assert named.refusal([OTHER], here=False) is None
    unnamed = parsed(f'[connect]\napps = ["claude"]\n{table}', tmp_path).connect
    assert unnamed.refusal([OTHER], here=False) is not None


def test_loopback_is_allowed_only_for_a_registration_from_this_computer(tmp_path):
    uri = "http://127.0.0.1:6274/oauth/callback"
    default = connect.Connect()
    assert default.refusal([uri], here=True) is not None  # off unless listed
    listed = parsed('[connect]\napps = ["claude", "loopback"]\n', tmp_path).connect
    assert listed.refusal([uri], here=True) is None
    assert listed.refusal(["http://localhost:9/back"], here=True) is None
    # Through the public address, a loopback return address is refused even with loopback listed.
    assert listed.refusal([uri], here=False) is not None
    assert listed.refusal(["http://127.0.0.1.example.invalid/back"], here=True) is not None
    # The host is the one the address really names, and an address with a user part is not loopback.
    assert listed.refusal(["http://[::1]:6274/oauth/callback"], here=True) is None
    assert listed.refusal(["http://LOCALHOST:9/back"], here=True) is None
    assert listed.refusal(["http://127.0.0.1:80@app.example.invalid/back"], here=True) is not None
    assert listed.refusal(["http://someone@127.0.0.1:6274/back"], here=True) is not None


@pytest.mark.parametrize("names", ['["nobody"]', '[""]', '["claude", "nobody"]'])
def test_an_unknown_or_empty_name_in_connect_apps_stops_the_bridge(tmp_path, names):
    with pytest.raises(config.ConfigError, match="which is not an app"):
        parsed(f"[connect]\napps = {names}\n", tmp_path)


@pytest.mark.parametrize("name", sorted(connect.BUILT_IN))
def test_a_defined_app_may_not_take_a_built_in_name(tmp_path, name):
    with pytest.raises(config.ConfigError, match="takes a built-in name"):
        parsed(f'[[connect.app]]\nname = "{name}"\nredirect = "{OTHER}"\n', tmp_path)


@pytest.mark.parametrize(
    "redirect", ['"http://voice.example.invalid/back"', '"voice.example.invalid/back"', '"https:///back"', "3"]
)
def test_a_connect_redirect_that_is_not_a_whole_https_address_stops_the_bridge(tmp_path, redirect):
    with pytest.raises(config.ConfigError, match="is not a whole https address"):
        parsed(f'[[connect.app]]\nname = "other"\nredirect = {redirect}\n', tmp_path)


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ('[[connect.app]]\nname = "other"\n', "is not a whole https address"),
        (f'[[connect.app]]\nname = "other"\nredirect = "{OTHER}"\nwhere = 1\n', "where is not a setting"),
        ("[connect]\nmode = 1\n", "mode is not a setting"),
        (f'[[connect.app]]\nname = "other"\nredirect = "{OTHER}"\nfrom = ["nowhere"]\n', "not an address range"),
        (f'[[connect.app]]\nname = "other"\nredirect = "{OTHER}"\nfrom_mode = "maybe"\n', "not report or enforce"),
    ],
)
def test_a_connect_table_the_record_does_not_allow_stops_the_bridge(tmp_path, text, words):
    with pytest.raises(config.ConfigError, match=words):
        parsed(text, tmp_path)


async def test_a_registration_that_would_be_refused_is_logged_and_let_through(tmp_path, caplog):
    oauth = provider(tmp_path)
    with caplog.at_level(logging.WARNING, logger="claude_voice.oauth"):
        await oauth.register_client(app("ours", CLAUDE))
        await oauth.register_client(app("theirs", OTHER, name="Odd\n" + "n" * 100))
    assert refusals(caplog) == [
        f"oauth registration would be refused (report only): {('Odd' + chr(10) + 'n' * 100)[:NAME_KEPT]!r}, "
        "voice.example.invalid is not the return address of an allowed app (claude)"
    ]
    assert await oauth.get_client("theirs") is not None


def params(redirect: str) -> AuthorizationParams:
    return AuthorizationParams(
        state="s",
        scopes=None,
        code_challenge="c" * 43,
        redirect_uri=redirect,
        redirect_uri_provided_explicitly=True,
    )


async def test_a_sign_in_returning_to_an_address_no_longer_allowed_would_be_refused(tmp_path, caplog):
    """An app registered while it was allowed, and removed since, is reported at sign-in."""
    oauth = provider(tmp_path, connect.Connect(()))
    with caplog.at_level(logging.WARNING, logger="claude_voice.oauth"):
        url = await oauth.authorize(app("ours", CLAUDE), params(CLAUDE))
    assert "/oauth/consent?request=" in url
    assert [m.split(":")[0] for m in refusals(caplog)] == ["oauth sign-in would be refused (report only)"]
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="claude_voice.oauth"):
        await provider(tmp_path).authorize(app("ours", CLAUDE), params(CLAUDE))
    assert refusals(caplog) == []


async def heard(scope) -> bool:
    seen = []

    async def inner(scope, receive, send):  # noqa: ARG001
        seen.append(connect.CALLER_HERE.get())

    await api.CallerHere(inner)(scope, None, None)
    return seen[0]


async def test_a_request_counts_as_from_this_computer_only_by_its_connection():
    here = {"type": "http", "client": ("127.0.0.1", 5), "headers": []}
    funnel = {**here, "headers": [(b"x-forwarded-for", b"203.0.113.9")]}
    faked = {"type": "http", "client": ("203.0.113.9", 5), "headers": [(b"x-forwarded-for", b"127.0.0.1")]}
    assert await heard(here) is True
    assert await heard(funnel) is False
    assert await heard(faked) is False
    assert connect.CALLER_HERE.get() is False


def test_the_bridge_signs_in_with_the_connect_list_of_the_settings_it_read_at_start(tmp_path, monkeypatch):
    """The start reads the settings file once; sign-in uses that list, not a second reading."""
    listed = connect.Connect((connect.BUILT_IN["claude"], connect.BUILT_IN["loopback"]))
    loads: list[object] = []

    def load(*args, **kwargs):
        loads.append(args)
        return config.Config(config.Repos(), config.Paths(None, None, None, None), None, connect=listed)

    class Stop(Exception):
        pass

    built: list[dict] = []

    def builder(manager, **kwargs):
        built.append(kwargs)
        raise Stop  # nothing after the build runs, so nothing reaches the owner's state folder

    monkeypatch.setattr(config, "load", load)
    monkeypatch.setattr(config, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(server.restarts, "restart_info", lambda *a, **k: {})
    monkeypatch.setattr(server, "build_server", builder)
    env = {
        "CLAUDE_VOICE_ROOT": str(tmp_path),
        "CLAUDE_VOICE_DB": str(tmp_path / "b.db"),
        "CLAUDE_VOICE_TOKEN": "t" * 40,
        "CLAUDE_VOICE_PROOF": "1",
    }
    cfg = server.load_config(env, "http")
    with pytest.raises(Stop):
        server.serve_forever(cfg)
    assert len(loads) == 1 and built[0]["oauth"].connect is listed
