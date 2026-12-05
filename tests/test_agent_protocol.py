"""The agent protocol as written down: docs/agent-protocol.md and its schemas.

The schemas are checked three ways. Each is a valid JSON schema and its own examples
fit it. The parts version 0 already speaks, pairing and refusals, fit what the agent in
this package really sends. And a version, once frozen, has the same bytes it was frozen
with, because a frozen version is never edited.
"""

import hashlib
import json
import re
import subprocess
from pathlib import Path

import httpx
import jsonschema
import pytest
from referencing import Registry, Resource

from claude_voice import agent

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "agent-protocol.md"
SCHEMAS = ROOT / "docs" / "agent-protocol"
FROZEN = SCHEMAS / "frozen.json"
HUB, HUB_NODE, HERE = "100.64.0.1", "nHUBstable", "100.64.0.10"


def versions():
    return sorted(p for p in SCHEMAS.iterdir() if p.is_dir() and re.fullmatch(r"v\d+", p.name))


def schema_files():
    return [f for v in versions() for f in sorted(v.glob("*.json"))]


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def schema(name, version="v1"):
    return load(SCHEMAS / version / f"{name}.json")


def validator(body):
    """A validator that finds the other schemas a schema points at, by their $id."""
    registry = Registry().with_resources((load(p)["$id"], Resource.from_contents(load(p))) for p in schema_files())
    return jsonschema.Draft202012Validator(body, registry=registry, format_checker=jsonschema.FormatChecker())


def validate(instance, body):
    validator(body).validate(instance)


def test_the_protocol_has_a_version_one_with_schemas():
    assert DOC.exists()
    assert [v.name for v in versions()][:1] == ["v1"]
    assert schema_files()


@pytest.mark.parametrize("path", schema_files(), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_every_schema_is_valid_and_says_its_version(path):
    body = load(path)
    jsonschema.Draft202012Validator.check_schema(body)
    assert body["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert f"/agent-protocol/{path.parent.name}/{path.name}" in body["$id"]
    assert body.get("title") and body.get("description")


@pytest.mark.parametrize("path", schema_files(), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_every_schema_has_examples_that_fit_it(path):
    body = load(path)
    assert body.get("examples"), "an example shows a reader what the words mean"
    for example in body["examples"]:
        validate(example, body)


def test_every_schema_is_described_and_every_described_schema_exists():
    text = DOC.read_text(encoding="utf-8")
    named = set(re.findall(r"agent-protocol/(v\d+/[a-z-]+\.json)", text))
    present = {f"{p.parent.name}/{p.name}" for p in schema_files()}
    assert named == present


def test_the_version_one_schemas_name_version_one():
    info = schema("agent-info")
    assert info["properties"]["protocol"]["minimum"] == 1
    assert "protocol" in info["required"]
    assert "Claude-Voice-Protocol: 1" in DOC.read_text(encoding="utf-8")


def frozen_versions(frozen):
    """The frozen versions and their files' hashes, without the record of re-pins."""
    return {key: files for key, files in frozen.items() if re.fullmatch(r"v\d+", key)}


def test_a_frozen_version_is_never_edited():
    frozen = load(FROZEN)
    for version, files in frozen_versions(frozen).items():
        present = {p.name for p in (SCHEMAS / version).glob("*.json")}
        assert present == set(files), f"{version} is frozen: no file may be added or removed"
        for name, digest in files.items():
            assert hashlib.sha256((SCHEMAS / version / name).read_bytes()).hexdigest() == digest, (
                f"{version}/{name} is frozen; a change is a new version"
            )


#: Why the re-pin proof fails in a clone cut short. It fails rather than skips, so a CI job
#: that loses its full history is seen at once instead of passing quietly.
SHALLOW = "this clone is shallow, so git cannot prove the re-pins; the job needs fetch-depth: 0"


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout


def first_pins(version):
    """Each file's hash as the version was first frozen, read from git's history of frozen.json."""
    where = FROZEN.relative_to(ROOT).as_posix()
    for commit in git("log", "--reverse", "--format=%H", "--", where).decode().split():
        pinned = json.loads(git("show", f"{commit}:{where}"))
        if version in pinned:
            return pinned[version]
    raise AssertionError(f"{version} is in frozen.json but in none of its commits")


def wordless(body):
    """A schema with every description taken out."""
    if isinstance(body, dict):
        return {k: wordless(v) for k, v in body.items() if k != "description"}
    if isinstance(body, list):
        return [wordless(v) for v in body]
    return body


def test_a_frozen_file_changes_only_by_a_re_pin_of_its_descriptions_proved_from_git():
    """A frozen file may change only by a re-pin recorded with a reason. Git proves each one:
    the old file hashes to what was pinned, and without its descriptions it equals the new."""
    assert git("rev-parse", "--is-shallow-repository").strip() != b"true", SHALLOW
    frozen = load(FROZEN)
    re_pins = frozen.get("re-pins", [])
    for version, files in frozen_versions(frozen).items():
        first = first_pins(version)
        for name, digest in files.items():
            now, path = first[name], SCHEMAS / version / name
            mine = [r for r in re_pins if (r["version"], r["file"]) == (version, name)]
            for step, re_pin in enumerate(mine):
                assert re_pin["reason"].strip(), f"{version}/{name}: a re-pin says why"
                assert re_pin["was"] == now, f"{version}/{name}: a re-pin starts from the pin before it"
                old = git("cat-file", "blob", re_pin["blob"])
                assert hashlib.sha256(old).hexdigest() == now, f"{version}/{name}: the old file is the pinned one"
                new = git("cat-file", "blob", mine[step + 1]["blob"]) if step + 1 < len(mine) else path.read_bytes()
                assert wordless(json.loads(old)) == wordless(json.loads(new)), (
                    f"{version}/{name}: a re-pin changes descriptions only; anything else is a new version"
                )
                now = hashlib.sha256(new).hexdigest()
            assert digest == now, f"{version}/{name} is pinned anew with no re-pin that says why"


def test_in_a_shallow_clone_the_re_pin_proof_fails_naming_fetch_depth(monkeypatch):
    """Without the history, git cannot prove a re-pin; the test fails and names the fix."""
    monkeypatch.setitem(globals(), "git", lambda *args: b"true\n")
    with pytest.raises(AssertionError, match="fetch-depth: 0"):
        test_a_frozen_file_changes_only_by_a_re_pin_of_its_descriptions_proved_from_git()


def test_the_protocol_never_names_the_owner_he_his_or_him():
    """The protocol speaks of the owner by role, and of the owner as they."""
    found = [
        f"{path.relative_to(ROOT).as_posix()}: {word}"
        for path in sorted(SCHEMAS.rglob("*"))
        if path.is_file()
        for word in re.findall(r"\b(?:he|his|him)\b", path.read_text(encoding="utf-8"), re.IGNORECASE)
    ]
    assert found == []


def test_an_example_that_breaks_a_schema_is_refused():
    with pytest.raises(jsonschema.ValidationError):
        validate({"code": "short"}, schema("pair-request"))
    with pytest.raises(jsonschema.ValidationError):
        validate({**schema("agent-info")["examples"][0], "protocol": 0}, schema("agent-info"))


# What version 0, the agent in this package today, already sends must fit the schemas
# for the parts version 1 keeps unchanged.


def whois(address):
    return {HUB: (HUB_NODE, "laptop-a")}.get(address)


def gate(tmp_path):
    pairing = agent.Pairing(tmp_path / "agent")
    server = agent.build_agent("phone-a", pairing, address=HERE)
    return agent.build_agent_app(server, pairing, whois=whois, address=HERE), pairing


async def post(app, path, body, caller=HUB):
    transport = httpx.ASGITransport(app=app, client=(caller, 4321))
    async with httpx.AsyncClient(transport=transport, base_url=f"http://{HERE}:8812") as h:
        return await h.post(path, json=body)


async def test_the_agents_pairing_answer_fits_the_schemas(tmp_path):
    app, pairing = gate(tmp_path)
    code = pairing.start()
    validate({"code": code}, schema("pair-request"))
    answer = await post(app, "/pair", {"code": code})
    assert answer.status_code == 200
    validate(answer.json(), schema("pair-response"))


async def test_the_agents_refusals_fit_the_error_schema(tmp_path):
    app, pairing = gate(tmp_path)
    pairing.start()
    wrong = await post(app, "/pair", {"code": "AAAAAAAA"})
    unpaired = await post(app, "/mcp", {})
    stranger = await post(app, "/pair", {"code": "AAAAAAAA"}, caller="192.0.2.10")
    assert (wrong.status_code, unpaired.status_code, stranger.status_code) == (403, 401, 403)
    for answer in (wrong, unpaired, stranger):
        validate(answer.json(), schema("error"))


def test_a_plugin_that_uses_the_microphone_needs_a_microphone_setting():
    info = schema("agent-info")
    machine = {**info["examples"][0], "privacy": {"microphone": "none", "location_log": False}}
    machine["plugins"] = [{"name": "call", "tools": ["call_start"], "uses": ["microphone"]}]
    with pytest.raises(jsonschema.ValidationError):
        validate(machine, info)
    validate({**machine, "privacy": {"microphone": "must-answer", "location_log": False}}, info)


def test_every_machine_says_whether_it_logs_location():
    info = schema("agent-info")
    machine = {**info["examples"][0], "privacy": {"microphone": "none"}}
    with pytest.raises(jsonschema.ValidationError):
        validate(machine, info)


def test_a_plugin_that_reads_which_apps_are_used_says_so():
    data = {"name": "mobiledata", "tools": ["mobiledata_left"], "uses": ["usage"]}
    validate(data, schema("plugin"))
    assert "`usage`" in DOC.read_text(encoding="utf-8")


def test_a_plugin_that_reads_or_sends_text_messages_says_so():
    """Version 1 already carries the name, since `uses` is open; the next version names it."""
    data = {"name": "sms", "tools": ["sms_since"], "uses": ["messages"]}
    validate(data, schema("plugin"))
    assert "`messages`" in (SCHEMAS / "next-version.md").read_text(encoding="utf-8")


# A later version may add fields and values. A receiver of an older one ignores what it
# does not know, so a newer phone or hub never breaks an older one.


@pytest.mark.parametrize("path", schema_files(), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_every_message_lets_a_newer_sender_add_a_field(path):
    body = load(path)
    validate({**body["examples"][0], "added_later": 1}, body)


def test_a_newer_machine_may_report_what_an_older_hub_does_not_know():
    info = schema("agent-info")
    machine = {**info["examples"][0], "protocol": 2}
    machine["plugins"] = [{"name": "radio", "tools": ["radio_tune"], "uses": ["radio"]}]
    machine["privacy"] = {"microphone": "on-request", "location_log": False}
    validate(machine, info)


def test_a_refusal_says_what_went_wrong_in_a_code_a_hub_can_read():
    error = schema("error")
    validate({"error": "this agent speaks version 1", "code": "unsupported_version", "versions": [1]}, error)
    with pytest.raises(jsonschema.ValidationError):
        validate({"error": "bad", "code": "Not A Code"}, error)
    text = DOC.read_text(encoding="utf-8")
    assert "Claude-Voice-Protocol: 1,2" in text
    assert "`unsupported_version`" in text


@pytest.mark.parametrize("code", ["not_kept", "bad_request", "late", "not_run"])
def test_a_refusal_version_one_has_no_name_for_is_named_for_the_next(code):
    """Version 1's codes are open, so these may travel today; the next version names them."""
    validate({"error": "words a person can act on", "code": code}, schema("error"))
    assert f"`{code}`" in (SCHEMAS / "next-version.md").read_text(encoding="utf-8")


def test_the_next_version_names_the_caller_check_an_agent_makes():
    """A pinned address is the weaker check, so the owner should see which one a machine makes."""
    text = (SCHEMAS / "next-version.md").read_text(encoding="utf-8")
    assert "`tailscale-whois`" in text and "`pinned-address`" in text


def test_a_call_carries_an_id_so_a_repeat_is_never_run_twice():
    meta = schema("caller-meta")
    validate({"claude-voice/caller": "voice", "claude-voice/call_id": "c1example0call0id0"}, meta)
    with pytest.raises(jsonschema.ValidationError):
        validate({"claude-voice/call_id": "short"}, meta)
    text = DOC.read_text(encoding="utf-8")
    assert "`duplicate_call`" in text
    assert "may have happened" in text


def test_a_machine_that_has_spoken_version_one_is_never_taken_back_to_version_zero():
    text = DOC.read_text(encoding="utf-8")
    assert "never accepts an answer in a lower version from it again" in text


def test_a_yes_confirms_only_a_tool_of_the_plugin_that_asked_by_its_list_of_tools():
    text = " ".join(DOC.read_text(encoding="utf-8").split())
    assert "the same `<plugin>_` in front" not in text, "plugin names may hold _, so a prefix proves nothing"
    assert "in the `tools` of the same plugin's entry in `agent_info`" in text


def test_only_the_voice_can_confirm_a_spoken_yes():
    plugin = schema("plugin")
    phone = next(p for p in plugin["examples"] if p["name"] == "phone")
    assert set(phone["confirms"]) <= set(phone["tools"])
    with pytest.raises(jsonschema.ValidationError):
        validate({**phone, "confirms": ["Phone Confirm"]}, plugin)
    text = " ".join(DOC.read_text(encoding="utf-8").split())
    assert "only when its caller is `voice`" in text
    assert "the same caller that got the `needs_yes`" in text


def test_version_one_is_frozen():
    assert "v1" in load(FROZEN), "the owner froze version 1 on 2026-11-11"
    assert "**Status: frozen" in DOC.read_text(encoding="utf-8")


def test_a_frozen_file_has_the_same_bytes_on_every_checkout():
    """Git may turn line endings into CRLF on a Windows checkout, which would change the hash."""
    names = [str(p.relative_to(ROOT)) for p in schema_files()]
    out = subprocess.run(
        ["git", "check-attr", "text", "--", *names], cwd=ROOT, capture_output=True, text=True, check=True
    )
    assert all(line.endswith(": text: unset") for line in out.stdout.splitlines()), out.stdout


def test_a_plugin_may_say_whether_each_thing_it_uses_is_allowed_now():
    """`uses` is what the owner approved; whether the machine allows it now is apart from it.

    Version 1 already carries an added field, so a newer phone breaks no hub. The next version
    names it, with plain states only, so the voice can warn before a tool that cannot work.
    """
    data = {
        "name": "sms_send",
        "tools": ["sms_send_request"],
        "uses": ["messages", "contacts"],
        "access": {"messages": "granted", "contacts": "refused"},
    }
    validate(data, schema("plugin"))
    text = " ".join((SCHEMAS / "next-version.md").read_text(encoding="utf-8").split())
    for guard in (
        "`access`",
        '"granted", "refused" or "never_asked"',
        "never adds to `uses`",
        "never asks the owner for anything",
        "the tool's own answer stays the authority",
    ):
        assert guard in text, guard
