"""The quality ratchet: a change may make the code better or leave it as it is, never worse unless it says why."""

import json
import pathlib
import sys
import textwrap

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "scripts"))

import ratchet

BASE = {
    "coverage": 85.0,
    "mutation": {"killed": 20, "total": 20},
    "tests": 400,
    "lint_errors": 0,
    "type_errors": 0,
    "cycles": 0,
    "complexity": {"pkg/a.py": 10, "pkg/b.py": 5},
    "test_seconds": 40.0,
}


def measured(**changes):
    return {**json.loads(json.dumps(BASE)), **changes}


def problems(base, now, exceptions=()):
    return ratchet.compare(base, now, set(exceptions))


# -- what gets worse ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "metric"),
    [
        ({"coverage": 83.0}, "coverage"),
        ({"mutation": {"killed": 19, "total": 20}}, "mutation"),
        ({"tests": 399}, "tests"),
        ({"lint_errors": 1}, "lint_errors"),
        ({"type_errors": 2}, "type_errors"),
        ({"cycles": 1}, "cycles"),
        ({"complexity": {"pkg/a.py": 11, "pkg/b.py": 5}}, "complexity"),
    ],
)
def test_a_measure_that_gets_worse_fails_the_check(change, metric):
    found = problems(BASE, measured(**change))
    assert found and all(metric in p for p in found)


def test_coverage_may_wobble_a_little_between_machines():
    assert problems(BASE, measured(coverage=84.7)) == []


def test_a_new_module_starts_its_own_baseline():
    now = measured(complexity={"pkg/a.py": 10, "pkg/b.py": 5, "pkg/c.py": 12})
    assert problems(BASE, now) == []


def test_a_measure_may_get_worse_when_the_change_says_why():
    now = measured(coverage=80.0, tests=390)
    assert problems(BASE, now, exceptions={"coverage", "tests"}) == []
    assert problems(BASE, now, exceptions={"coverage"}) != []


def test_an_exception_is_written_in_the_pull_request_as_a_line_of_its_own():
    body = (
        "Some text.\n\nRatchet-Exception: coverage - the old module was deleted\nratchet-exception: tests: merged two\n"
    )
    assert ratchet.exceptions(body) == {"coverage", "tests"}
    assert ratchet.exceptions("We talked about a Ratchet-Exception: coverage once.") == set()


# -- the baseline moves with the code ----------------------------------------------------


def test_a_pull_request_need_not_record_the_levels_it_reached():
    better = measured(coverage=88.0, tests=410, complexity={"pkg/a.py": 8, "pkg/b.py": 5})
    assert problems(BASE, better) == []


def test_the_time_the_suite_takes_never_fails_the_check():
    """The suite has no time cap: a slow run is shown, never judged."""
    assert problems(BASE, measured(test_seconds=5000.0, test_cpu_seconds=4000.0)) == []
    [said] = ratchet.notes(measured(test_seconds=5000.0, test_cpu_seconds=4000.0))
    assert "5000.0 s on the clock" in said and "4000.0 s" in said


# CPU time comes from resource.getrusage, which Windows lacks; there the ratchet only reports
# wall time, as test_without_cpu_time_the_wall_time_is_only_reported shows on every system.
NO_CPU_TIME = pytest.mark.skipif(sys.platform == "win32", reason="Windows has no resource module for CPU time")


@NO_CPU_TIME
def test_cpu_time_counts_the_work_of_a_suite_run_through_a_waiting_wrapper():
    """The suite runs as `uv run pytest`; its work counts because uv waits for it, and the ratchet for uv.

    A Python process stands in for uv, so the test needs no uv on PATH; the bridge's update has none.
    The work is counted in CPU seconds, so a busy machine makes it slower but never smaller.
    """
    burn = "import time\nend = time.process_time() + 0.3\nwhile time.process_time() < end: pass"
    wrapper = f"import subprocess, sys\nsubprocess.run([sys.executable, '-c', {burn!r}], check=True)"
    _, _, cpu = ratchet.timed(lambda: ratchet._run(sys.executable, "-c", wrapper))
    assert cpu is not None and cpu >= 0.25


def test_without_cpu_time_the_wall_time_is_only_reported(monkeypatch):
    monkeypatch.setitem(sys.modules, "resource", None)  # as on Windows: no such module
    assert ratchet.children_cpu() is None
    now = measured(test_seconds=500.0, test_cpu_seconds=None)
    assert problems(BASE, now) == []
    assert any("CPU time cannot be read on this system" in n for n in ratchet.notes(now))


def test_measured_levels_are_written_for_main_to_keep(tmp_path):
    out = tmp_path / "levels.json"
    ratchet.write_levels(out, measured())
    assert json.loads(out.read_text(encoding="utf-8")) == BASE


def test_mains_kept_levels_are_the_base_when_they_are_there(tmp_path):
    kept = tmp_path / "levels.json"
    kept.write_text(json.dumps(BASE), encoding="utf-8", newline="")
    asked = []
    assert ratchet.base_levels(kept, lambda: asked.append(1) or {}) == BASE
    assert asked == []


def test_when_main_s_levels_are_missing_the_base_is_measured(tmp_path):
    for kept in (None, tmp_path / "missing.json", tmp_path / "broken.json"):
        (tmp_path / "broken.json").write_text("{not json", encoding="utf-8", newline="")
        assert ratchet.base_levels(kept, lambda: BASE) == BASE


# -- what is measured --------------------------------------------------------------------


def test_complexity_is_counted_per_function_and_a_nested_function_counts_on_its_own(tmp_path):
    source = textwrap.dedent(
        """
        def outer(x):
            if x:
                return 1
            def inner(y):
                for i in y:
                    if i and y:
                        return i
            return inner

        def flat():
            return 0
        """
    )
    (tmp_path / "m.py").write_text(source, encoding="utf-8", newline="")
    assert ratchet.complexity(tmp_path) == {"m.py": 4}  # inner: 1 + for + if + and


def test_a_cycle_among_the_modules_is_counted_and_a_lazy_import_is_not(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8", newline="")
    (pkg / "a.py").write_text("from . import b\n", encoding="utf-8", newline="")
    (pkg / "b.py").write_text("from .a import thing\n", encoding="utf-8", newline="")
    (pkg / "c.py").write_text("def later():\n    from . import a\n", encoding="utf-8", newline="")
    (pkg / "d.py").write_text("from . import c\n", encoding="utf-8", newline="")
    assert ratchet.cycles(pkg) == 1


# -- layers, duplication and new modules -------------------------------------------------


def test_a_module_that_imports_from_a_higher_layer_is_a_breach(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8", newline="")
    (pkg / "low.py").write_text("from . import high\n", encoding="utf-8", newline="")
    (pkg / "high.py").write_text("from . import low\n", encoding="utf-8", newline="")
    (pkg / "loose.py").write_text("", encoding="utf-8", newline="")
    found = ratchet.layer_breaches(pkg, {"low": 0, "high": 1})
    assert set(found) == {"low (layer 0) imports high (layer 1)", "loose has no layer"}


def _package_with_a_part(tmp_path, part_source: str):
    """A package with two top modules and a sub-package `serve` holding one module."""
    pkg = tmp_path / "pkg"
    (pkg / "serve").mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8", newline="")
    (pkg / "serve" / "__init__.py").write_text("", encoding="utf-8", newline="")
    (pkg / "low.py").write_text("", encoding="utf-8", newline="")
    (pkg / "server.py").write_text("from .serve import part\n", encoding="utf-8", newline="")
    (pkg / "serve" / "part.py").write_text(part_source, encoding="utf-8", newline="")
    return pkg


SUB_LAYERS = {"low": 0, "serve": 1, "server": 2}


def test_a_module_in_a_sub_package_is_held_to_its_sub_package_s_layer(tmp_path):
    spellings = [
        "from .. import server",
        "from ..server import build",
        "from pkg import server",
        "from pkg.server import build",
        "import pkg.server",
    ]
    for text in spellings:
        pkg = _package_with_a_part(tmp_path / str(spellings.index(text)), text + "\n")
        found = ratchet.layer_breaches(pkg, SUB_LAYERS)
        assert found == ["serve.part (layer 1) imports server (layer 2)"], text


def test_a_sub_package_module_that_imports_below_it_is_no_breach(tmp_path):
    pkg = _package_with_a_part(tmp_path, "from .. import low\nfrom ..low import x\nimport pkg.low\n")
    assert ratchet.layer_breaches(pkg, SUB_LAYERS) == []


def test_a_sub_package_module_with_no_layer_is_named(tmp_path):
    pkg = _package_with_a_part(tmp_path, "")
    assert ratchet.layer_breaches(pkg, {"low": 0, "server": 2}) == ["serve.part has no layer"]


def test_a_cycle_through_a_sub_package_is_counted(tmp_path):
    pkg = _package_with_a_part(tmp_path, "from .. import server\n")
    assert ratchet.cycles(pkg) == 1


def test_a_tracker_or_workflow_module_that_imports_server_is_a_breach(tmp_path):
    """The sub-package entries sit low, so none of them lets a module reach up to server."""
    pkg = tmp_path / "claude_voice"
    for folder in (pkg, pkg / "tracker", pkg / "workflow", pkg / "workflow" / "core", pkg / "harness", pkg / "serve"):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "__init__.py").write_text("", encoding="utf-8", newline="")
    (pkg / "server.py").write_text("", encoding="utf-8", newline="")
    inner = [name for name in ratchet.LAYERS if "." in name]
    for name in inner:
        (pkg / (name.replace(".", "/") + ".py")).write_text(
            "from claude_voice import server\n", encoding="utf-8", newline=""
        )
    found = ratchet.layer_breaches(pkg, ratchet.LAYERS)
    server = ratchet.LAYERS["server"]
    assert sorted(found) == sorted(f"{n} (layer {ratchet.LAYERS[n]}) imports server (layer {server})" for n in inner)


def test_the_harness_contract_sits_below_every_harness_adapter(tmp_path):
    """An adapter may use the contract, but the contract may never reach up into an adapter."""
    pkg = tmp_path / "claude_voice"
    for folder in (pkg, pkg / "harness"):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "__init__.py").write_text("", encoding="utf-8", newline="")
    (pkg / "harness" / "base.py").write_text("from . import claude_code\n", encoding="utf-8", newline="")
    (pkg / "harness" / "claude_code.py").write_text("from . import base\n", encoding="utf-8", newline="")
    layers = {"harness.base": ratchet.LAYERS["harness.base"], "harness": ratchet.LAYERS["harness"]}
    assert ratchet.layer_breaches(pkg, layers) == [
        f"harness.base (layer {layers['harness.base']}) imports harness.claude_code (layer {layers['harness']})"
    ]


def test_a_serve_part_may_rest_on_the_bridge_record_but_not_on_another_part(tmp_path):
    """The record sits a layer below serve's parts, so a part may load it; one part loading
    another is still a breach."""
    pkg = _package_with_a_part(tmp_path, "from . import bridge, other\n")
    (pkg / "serve" / "bridge.py").write_text("from .. import low\n", encoding="utf-8", newline="")
    (pkg / "serve" / "other.py").write_text("", encoding="utf-8", newline="")
    layers = {
        "low": 0,
        "serve.bridge": ratchet.LAYERS["serve.bridge"],
        "serve": ratchet.LAYERS["serve"],
        "server": ratchet.LAYERS["server"],
    }
    assert ratchet.layer_breaches(pkg, layers) == [
        f"serve.part (layer {layers['serve']}) imports serve.other (layer {layers['serve']})"
    ]


def test_a_watch_that_imports_another_watch_is_a_breach(tmp_path):
    """serve/watches/ holds serve's layer too: a watch may rest on the record, never on another watch."""
    pkg = _package_with_a_part(tmp_path, "")
    watches = pkg / "serve" / "watches"
    watches.mkdir()
    (watches / "__init__.py").write_text("", encoding="utf-8", newline="")
    (pkg / "serve" / "bridge.py").write_text("from .. import low\n", encoding="utf-8", newline="")
    (watches / "one.py").write_text("from .. import bridge\nfrom . import two\n", encoding="utf-8", newline="")
    (watches / "two.py").write_text("", encoding="utf-8", newline="")
    layers = {"low": 0, "serve.bridge": ratchet.LAYERS["serve.bridge"], "serve": ratchet.LAYERS["serve"]}
    layers["server"] = ratchet.LAYERS["server"]
    level = layers["serve"]
    assert ratchet.layer_breaches(pkg, layers) == [
        f"serve.watches.one (layer {level}) imports serve.watches.two (layer {level})"
    ]


def test_the_bridge_record_loads_nothing_from_serve():
    """The record is what serve's parts are given, so it may never rest on one of them."""
    path = ratchet.PACKAGE / "serve" / "bridge.py"
    names = set(ratchet._modules(ratchet.PACKAGE))
    loaded = ratchet._imports(path, ratchet.PACKAGE.name, names, "serve.bridge")
    assert [name for name in loaded if name.startswith("serve")] == []


def test_each_sub_package_entry_sits_below_every_module_that_loads_it():
    """A new entry may not let a module import higher than today's tree does: each sits
    below the lowest layer of what loads it from outside its sub-package, the command line."""
    inner = {name: layer for name, layer in ratchet.LAYERS.items() if "." in name}
    assert inner and all(layer < ratchet.LAYERS["cli"] for layer in inner.values())
    assert all(layer < ratchet.LAYERS["server"] for layer in inner.values())


def test_the_bridge_keeps_to_its_layers():
    assert ratchet.layer_breaches(ratchet.PACKAGE, ratchet.LAYERS) == []


def test_duplicated_code_is_the_share_of_lines_in_blocks_that_appear_twice(tmp_path):
    block = "\n".join(f"x{i} = compute({i})" for i in range(6))
    (tmp_path / "a.py").write_text(
        block + "\n\nunique_a = 1\n" + "\n".join(f"y{i} = {i}" for i in range(3)) + "\n", encoding="utf-8", newline=""
    )
    (tmp_path / "b.py").write_text(
        "    " + block.replace("\n", "\n    ") + "\nunique_b = 2\n", encoding="utf-8", newline=""
    )
    assert ratchet.duplication(tmp_path) == round(100 * 12 / 17, 2)  # 12 of 17 non-blank lines


@pytest.mark.parametrize(
    ("change", "metric"), [({"layer_violations": 1}, "layer_violations"), ({"duplication": 3.0}, "duplication")]
)
def test_layering_and_duplication_may_not_get_worse(change, metric):
    base = {**BASE, "layer_violations": 0, "duplication": 2.0}
    found = problems(base, {**base, **change})
    assert found and all(metric in p for p in found)


def test_a_base_without_a_new_measure_has_nothing_to_compare_with():
    now = {**BASE, "layer_violations": 0, "duplication": 2.0}
    assert problems(BASE, now) == []


def test_a_new_module_must_keep_every_function_at_fifteen_or_below():
    now = measured(complexity={"pkg/a.py": 10, "pkg/b.py": 5, "pkg/new.py": 16})
    found = problems(BASE, now)
    assert found and "pkg/new.py" in found[0]
    assert problems(BASE, measured(complexity={"pkg/a.py": 10, "pkg/b.py": 5, "pkg/new.py": 15})) == []


STOPPED_RATCHET = """
import sys, tempfile, time
sys.path.insert(0, sys.argv[1])
import ratchet
ratchet.stop_cleanly()
with tempfile.TemporaryDirectory(dir=sys.argv[2]):
    print("ready", flush=True)
    time.sleep(60)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no polite stop signal to send")
def test_a_stopped_ratchet_still_removes_its_copy_of_main(tmp_path):
    """The ratchet measures main in a copy of it, and a stop signal used to leave that copy.

    Python runs no `finally` and no `with` exit on a stop signal unless it is told to, which is
    how whole copies of the repository piled up in the temporary folder.
    """
    import signal
    import subprocess

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    script = tmp_path / "stopped.py"
    script.write_text(STOPPED_RATCHET, encoding="utf-8", newline="")
    where = str(pathlib.Path(ratchet.__file__).parent)
    run = subprocess.Popen([sys.executable, str(script), where, str(scratch)], stdout=subprocess.PIPE, text=True)
    try:
        assert run.stdout.readline().strip() == "ready"
        run.send_signal(signal.SIGTERM)
        assert run.wait(60) == 128 + signal.SIGTERM
    finally:
        run.kill()
    assert list(scratch.iterdir()) == []


def test_the_ratchet_turns_a_stop_into_an_exit_before_it_starts(monkeypatch):
    seen = []
    monkeypatch.setattr(ratchet, "stop_cleanly", lambda: seen.append("stop"))
    monkeypatch.setattr(sys, "argv", ["ratchet.py", "check"])
    assert ratchet.main() == 1  # no --base: it stops before measuring anything
    assert seen == ["stop"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no hang-up signal")
def test_a_second_stop_cannot_cut_the_cleanup_short():
    """GitHub sends an interrupt and then a stop; the second must not end the cleanup halfway."""
    import signal

    kept = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
    try:
        ratchet.stop_cleanly()
        with pytest.raises(SystemExit):
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
        assert {s: signal.getsignal(s) for s in kept} == dict.fromkeys(kept, signal.SIG_IGN)
    finally:
        for s, handler in kept.items():
            signal.signal(s, handler)


def test_a_stop_while_main_is_being_copied_still_removes_the_copy(monkeypatch, tmp_path):
    """The copy is made inside the ratchet's own folder, which goes whatever stops the run."""
    monkeypatch.setattr(ratchet.tempfile, "tempdir", str(tmp_path))

    def run(*args, **kwargs):
        if "fetch" in args:
            raise SystemExit(143)  # a stop the moment the copy has begun
        return ratchet.subprocess.CompletedProcess(args, 0, "abc123\n", "")

    monkeypatch.setattr(ratchet, "_run", run)
    with pytest.raises(SystemExit):
        ratchet.measure_at("main")
    assert list(tmp_path.iterdir()) == []


def test_a_quick_check_measures_the_base_without_its_mutation_run(monkeypatch, tmp_path):
    """The mutation run is by far the slowest step; a quick look on a busy machine skips it on both sides."""
    monkeypatch.setattr(ratchet.tempfile, "tempdir", str(tmp_path))
    asked = []

    def run(*args, **kwargs):
        if "measure" in args:
            asked.append(args)
            pathlib.Path(args[args.index("--out") + 1]).write_text(json.dumps(BASE), encoding="utf-8", newline="")
        return ratchet.subprocess.CompletedProcess(args, 0, "abc123\n", "")

    monkeypatch.setattr(ratchet, "_run", run)
    ratchet.measure_at("main", skip_mutation=True)
    ratchet.measure_at("main")
    assert ["--skip-mutation" in a for a in asked] == [True, False]


def test_a_quick_measure_with_no_recorded_figures_runs_no_mutation(monkeypatch):
    ran = []
    monkeypatch.setattr(ratchet, "_run", lambda *args, **kwargs: ran.append(args))
    assert ratchet.mutation_figures(True, None, None) is None
    assert ratchet.mutation_figures(True, {"mutation": {"killed": 3, "total": 4}}, None) == {"killed": 3, "total": 4}
    assert ran == []


def test_a_check_given_merged_figures_runs_no_mutation_and_fails_when_they_are_missing(monkeypatch, tmp_path, capsys):
    """CI's shards ran the rows and their merge wrote the figures; the ratchet only reads them."""
    ran = []
    monkeypatch.setattr(ratchet, "_run", lambda *args, **kwargs: ran.append(args))
    merged = tmp_path / "mutations.json"
    merged.write_text(json.dumps({"killed": 4, "total": 4, "rules": []}), encoding="utf-8", newline="")
    assert ratchet.mutation_figures(False, None, merged, "base", merged=True) == {"killed": 4, "total": 4}
    gone = tmp_path / "none.json"
    assert ratchet.mutation_figures(False, None, gone, "base", merged=True) == {"killed": 0, "total": 1}
    assert "mutation: no merged figures from the mutation shards" in capsys.readouterr().err
    assert ran == []
    assert ratchet.not_killed({"killed": 0, "total": 1}) == ["mutation: 1 of 1 selected rules not killed"]


RUN_WITH_A_SURVIVOR = """KILLED   a guarded rule: 2
SURVIVED a weak rule: 0
BY LUCK  a lucky rule: 1

1/3 rules turned off the test that names them
SURVIVED, so nothing protects them: a weak rule
KILLED BY ANOTHER TEST, so the evidence is not about them: a lucky rule
"""


def test_a_mutation_run_that_is_not_clean_names_its_weak_rules_in_the_log(monkeypatch, capsys):
    done = ratchet.subprocess.CompletedProcess([], 1, RUN_WITH_A_SURVIVOR, "")
    monkeypatch.setattr(ratchet, "_run", lambda *args, **kwargs: done)
    assert ratchet.mutation_figures(False, None, None) == {"killed": 1, "total": 3}
    said = capsys.readouterr().err
    assert "SURVIVED, so nothing protects them: a weak rule" in said
    assert "KILLED BY ANOTHER TEST, so the evidence is not about them: a lucky rule" in said
    assert "a guarded rule" not in said


def test_a_clean_mutation_run_adds_nothing_to_the_log(monkeypatch, capsys):
    clean = "KILLED   a guarded rule: 2\n\n1/1 rules turned off the test that names them\n"
    done = ratchet.subprocess.CompletedProcess([], 0, clean, "")
    monkeypatch.setattr(ratchet, "_run", lambda *args, **kwargs: done)
    assert ratchet.mutation_figures(False, None, None) == {"killed": 1, "total": 1}
    assert capsys.readouterr().err == ""


STOPPED_ON_REMOVALS = """REMOVED  deletes the row 'a gone rule'
REMOVED  deletes the row 'another gone rule'
Name each on a line of the body: Row removed: <rule> - <reason>
"""


def test_a_mutation_run_stopped_on_unnamed_removed_rows_says_so_and_names_them(monkeypatch, capsys):
    """#613: the run stops before any rule, so no count of rules may be reported."""
    done = ratchet.subprocess.CompletedProcess([], 1, STOPPED_ON_REMOVALS, "")
    monkeypatch.setattr(ratchet, "_run", lambda *args, **kwargs: done)
    figures = ratchet.mutation_figures(False, None, None, since="abc1234")
    said = capsys.readouterr().err
    assert "mutation run stopped: removed rows not named in the body" in said
    assert "deletes the row 'a gone rule'" in said and "deletes the row 'another gone rule'" in said
    [found] = ratchet.compare(BASE, measured(mutation=figures), set(), selected=True)
    assert found == "mutation run stopped: removed rows not named in the body"


def test_a_mutation_run_is_left_out_only_when_the_check_was_asked_to_skip_it():
    worse = measured(mutation={"killed": 1, "total": 20})
    assert ratchet.compare(measured(mutation=None), worse, set(), skip_mutation=True) == []
    assert ratchet.compare(BASE, measured(mutation=None), set(), skip_mutation=True) == []
    assert ratchet.compare(BASE, worse, set(), skip_mutation=True) != []
    assert ratchet.compare(BASE, measured(mutation=None), set()) != []


def test_a_selected_mutation_run_fails_on_any_rule_not_killed_and_compares_no_total():
    """batch-only-checks v1.3: CI mutates only the rules a change reaches, so its total is a subset."""
    subset = measured(mutation={"killed": 3, "total": 3})
    assert ratchet.compare(BASE, subset, set(), selected=True) == []
    assert (
        ratchet.compare(measured(mutation=None), measured(mutation={"killed": 0, "total": 0}), set(), selected=True)
        == []
    )
    [survivor] = ratchet.compare(BASE, measured(mutation={"killed": 2, "total": 3}), set(), selected=True)
    assert "1 of 3 selected rules" in survivor
    [missing] = ratchet.compare(BASE, measured(mutation=None), set(), selected=True)
    assert "mutation" in missing
    # a full check still compares with the base's figure, and wants one
    assert ratchet.compare(measured(mutation=None), subset, set(), selected=True) == []
    assert ratchet.compare(measured(mutation=None), subset, set()) != []


def test_a_selected_run_still_fails_a_measure_missing_on_either_side():
    for base, now in ((BASE, measured(coverage=None)), (measured(coverage=None), BASE)):
        [found] = ratchet.compare(base, now, set(), selected=True)
        assert "coverage" in found and "no figure" in found


def test_a_selected_run_asks_the_mutation_run_for_the_rules_changed_since_the_base():
    assert ratchet.mutation_command(None, since="abc1234") == [
        "uv",
        "run",
        "python",
        "scripts/mutate.py",
        "--files-changed-since",
        "abc1234",
    ]
    assert "--files-changed-since" not in ratchet.mutation_command(None)


@pytest.mark.parametrize(
    ("base", "now", "metric"),
    [
        (BASE, measured(coverage=None), "coverage"),
        (measured(tests=None), BASE, "tests"),
        (BASE, measured(mutation=None), "mutation"),
        (measured(mutation=None), BASE, "mutation"),
    ],
)
def test_a_measure_missing_on_either_side_fails_the_check(base, now, metric):
    """A figure that could not be read never passes as unchanged, nor does a skipped run the check was not told of."""
    for skip in (False, True) if metric != "mutation" else (False,):
        [found] = ratchet.compare(base, now, set(), skip_mutation=skip)
        assert metric in found and "no figure" in found


def _git(where, *args):
    import subprocess

    return subprocess.run(["git", *args], cwd=where, capture_output=True, text=True, check=True).stdout.strip()


def test_the_base_is_measured_where_no_other_branch_can_be_seen(monkeypatch, tmp_path):
    """A worktree shares every branch of the clone, and git keeps a record of it that a kill leaves."""
    here = tmp_path / "clone"
    here.mkdir()
    _git(here, "init", "-q", "-b", "main")
    _git(here, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "base")
    _git(here, "branch", "under-review")
    monkeypatch.setattr(ratchet, "ROOT", here)
    copy = tmp_path / "copy"
    ratchet.copy_of("main", copy)
    assert _git(copy, "rev-parse", "HEAD") == _git(here, "rev-parse", "main")
    assert _git(copy, "for-each-ref") == ""
    assert _git(here, "worktree", "list").count("\n") == 0  # no record of the copy in the clone


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no flock; there the sweep does nothing")
def test_a_killed_ratchet_s_copy_is_removed_at_the_next_start(tmp_path):
    import os

    left = ratchet.hold(dir=tmp_path)
    os.close(left._lock)
    left._lock = None
    ratchet.sweep(tmp_path)
    assert not left.path.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no flock; there the sweep does nothing")
def test_a_ratchet_copy_still_in_use_is_never_removed(tmp_path):
    import os
    import time

    held = ratchet.hold(dir=tmp_path)
    young, old = tmp_path / f"{ratchet.RUN_PREFIX}young", tmp_path / f"{ratchet.RUN_PREFIX}old"
    young.mkdir()
    old.mkdir()
    an_hour_ago = time.time() - 2 * 60 * 60
    os.utime(old, (an_hour_ago, an_hour_ago))
    try:
        ratchet.sweep(tmp_path)
        assert (held.path.exists(), young.exists(), old.exists()) == (True, True, False)
    finally:
        held.remove()
    assert not held.path.exists()


def test_the_ratchet_sweeps_before_it_measures(monkeypatch):
    seen = []
    monkeypatch.setattr(ratchet, "stop_cleanly", lambda: seen.append("stop"))
    monkeypatch.setattr(ratchet, "sweep", lambda: seen.append("sweep"))
    monkeypatch.setattr(sys, "argv", ["ratchet.py", "check"])
    assert ratchet.main() == 1
    assert seen == ["stop", "sweep"]


def test_measuring_never_needs_the_held_folder_module():
    """`measure` runs this script in a copy of main, whose package may not have it yet."""
    import subprocess

    probe = (
        "import sys; sys.modules['claude_voice.held_folder'] = None\n"  # importing it now fails
        f"sys.path.insert(0, {str(pathlib.Path(__file__).parent.parent / 'scripts')!r})\n"
        "import ratchet\n"
        "ratchet.measure = lambda *a, **k: {}\n"
        "sys.argv = ['ratchet.py', 'measure']\n"
        "sys.exit(ratchet.main())\n"
    )
    ran = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=False)
    assert ran.returncode == 0, ran.stderr[-1500:]


def test_the_ratchet_s_git_never_reaches_the_repository_git_s_own_variables_name(monkeypatch, tmp_path):
    """`git rebase --exec` in a worktree hands its command GIT_DIR, and the copy's git init, fetch and
    checkout then worked in the caller's repository."""
    who = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    here, caller = tmp_path / "clone", tmp_path / "caller"
    for repo, message in ((here, "base"), (caller, "the caller's")):
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, *who, "commit", "-q", "--allow-empty", "-m", message)
    callers_head = _git(caller, "rev-parse", "HEAD")
    monkeypatch.setattr(ratchet, "ROOT", here)
    monkeypatch.setenv("GIT_DIR", str(caller / ".git"))
    ratchet.forget_the_callers_repository()
    copy = tmp_path / "copy"
    try:
        ratchet.copy_of("main", copy)
    finally:
        monkeypatch.delenv("GIT_DIR", raising=False)
    assert _git(copy, "rev-parse", "HEAD") == _git(here, "rev-parse", "main")
    assert _git(caller, "rev-parse", "HEAD") == callers_head and _git(caller, "status", "--porcelain") == ""


def test_the_base_may_be_a_commit_no_branch_points_at(monkeypatch, tmp_path):
    """CI's base is main's commit when the pull request began, which main may since have moved on from.

    git's newer protocol fetches such a commit by its id; the older one refuses it, so the test
    sets the older one, as an old git or a person's own settings would."""
    settings = tmp_path / "gitconfig"
    settings.write_text("[protocol]\n\tversion = 0\n", encoding="utf-8", newline="")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(settings))
    here = tmp_path / "clone"
    here.mkdir()
    _git(here, "init", "-q", "-b", "main")
    for message in ("base", "later"):
        who = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        _git(here, *who, "commit", "-q", "--allow-empty", "-m", message)
    behind = _git(here, "rev-parse", "main~1")
    monkeypatch.setattr(ratchet, "ROOT", here)
    copy = tmp_path / "copy"
    ratchet.copy_of(behind, copy)
    assert _git(copy, "rev-parse", "HEAD") == behind


def red_check(monkeypatch, tmp_path, *extra):
    """A check whose suite is red and whose lint finds one error; returns the commands it ran."""
    base = {
        "coverage": 90.0,
        "mutation": {"killed": 10, "total": 10},
        "tests": 100,
        "lint_errors": 0,
        "type_errors": 0,
        "cycles": 0,
        "layer_violations": 0,
        "duplication": 0.0,
        "complexity": {},
        "test_seconds": 60.0,
        "test_budget": None,
    }
    kept = tmp_path / "levels.json"
    kept.write_text(json.dumps(base), encoding="utf-8", newline="")
    ran = []

    def run(*args, **kwargs):
        ran.append(args)
        if "pytest" in args:
            return ratchet.subprocess.CompletedProcess(args, 1, "FAILED tests/test_x.py::test_flaky\n1 failed", "")
        if "ruff" in args:
            return ratchet.subprocess.CompletedProcess(args, 1, json.dumps([{"code": "F401"}]), "")
        return ratchet.subprocess.CompletedProcess(args, 0, "Success: no issues found", "")

    monkeypatch.setattr(ratchet, "_run", run)
    monkeypatch.setattr(ratchet, "sweep", lambda: None)
    monkeypatch.setattr(ratchet, "stop_cleanly", lambda: None)
    monkeypatch.setattr(ratchet, "cycles", lambda _: 0)
    monkeypatch.setattr(ratchet, "layer_breaches", lambda *_: [])
    monkeypatch.setattr(ratchet, "duplication", lambda _: 0.0)
    monkeypatch.setattr(ratchet, "complexity", lambda _: {})
    monkeypatch.setattr(sys, "argv", ["ratchet.py", "check", "--base", "main", "--levels", str(kept), *extra])
    assert ratchet.main() == 1
    return ran


def test_a_red_suite_is_listed_with_every_other_check_that_fails(monkeypatch, tmp_path, capsys):
    """One flaky test must not hide a lint error behind it: the check goes on and lists both."""
    ran = red_check(monkeypatch, tmp_path)
    said = capsys.readouterr().err
    assert "test_flaky" in said and "lint_errors" in said, said
    assert not any("mutate.py" in " ".join(a) for a in ran)  # a red suite would let every mutant look killed


def test_a_red_suite_never_writes_new_levels(monkeypatch, tmp_path):
    out = tmp_path / "new-levels.json"
    red_check(monkeypatch, tmp_path, "--out", str(out))
    assert not out.exists()


def test_the_copy_of_the_base_carries_its_history(monkeypatch, tmp_path):
    """Main's own tests prove some things from git history, and fail in a shallow copy (#632)."""
    here = tmp_path / "clone"
    here.mkdir()
    _git(here, "init", "-q", "-b", "main")
    who = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    for message in ("first", "base"):
        _git(here, *who, "commit", "-q", "--allow-empty", "-m", message)
    monkeypatch.setattr(ratchet, "ROOT", here)
    copy = tmp_path / "copy"
    ratchet.copy_of("main", copy)
    assert _git(copy, "rev-parse", "--is-shallow-repository") == "false"
    assert _git(copy, "rev-parse", "HEAD~1") == _git(here, "rev-parse", "main~1")


def test_a_fast_measure_gives_only_what_the_code_shows(monkeypatch, capsys):
    """measure --fast used to drop the flag and run the suite and every mutation, in silence."""
    ran = []
    monkeypatch.setattr(ratchet, "_run", lambda *args, **kwargs: ran.append(args))
    monkeypatch.setattr(ratchet, "stop_cleanly", lambda: None)
    monkeypatch.setattr(ratchet, "static_measures", lambda source: {"cycles": 0, "source": str(source)})
    monkeypatch.setattr(sys, "argv", ["ratchet.py", "measure", "--fast"])
    assert ratchet.main() == 0
    assert ran == []  # no suite, no lint, no types, no mutation run
    assert json.loads(capsys.readouterr().out) == {"cycles": 0, "source": str(ratchet.SOURCE)}


def drive(monkeypatch, *argv):
    """Run the ratchet's command line with its cleanup and sweep stubbed out."""
    monkeypatch.setattr(ratchet, "stop_cleanly", lambda: None)
    monkeypatch.setattr(ratchet, "sweep", lambda: None)
    monkeypatch.setattr(sys, "argv", ["ratchet.py", *argv])
    return ratchet.main()


def test_a_full_measure_writes_and_prints_its_levels(monkeypatch, tmp_path, capsys):
    calls = []
    monkeypatch.setattr(ratchet, "measure", lambda *args: calls.append(args) or {"tests": 1})
    out = tmp_path / "levels.json"
    assert drive(monkeypatch, "measure", "--skip-mutation", "--out", str(out)) == 0
    assert calls == [(True,)]
    assert json.loads(capsys.readouterr().out) == {"tests": 1}
    assert out.exists()


def test_a_fast_check_says_what_its_comparison_found(monkeypatch, capsys):
    monkeypatch.setattr(ratchet, "fast", lambda base: [f"worse than {base}"])
    assert drive(monkeypatch, "check", "--base", "main", "--fast") == 1
    assert capsys.readouterr().err == "worse than main\n"
    monkeypatch.setattr(ratchet, "fast", lambda base: [])
    assert drive(monkeypatch, "check", "--base", "main", "--fast") == 0
    assert capsys.readouterr().out == "The ratchet holds: nothing got worse than the base.\n"


def test_a_selected_mutation_run_cannot_also_skip_the_mutation_run(monkeypatch):
    with pytest.raises(SystemExit) as refused:
        drive(monkeypatch, "check", "--base", "main", "--mutation", "selected", "--skip-mutation")
    assert refused.value.code == 2


def test_an_unmeasurable_base_gives_its_own_exit_code_and_measures_nothing_now(monkeypatch, capsys):
    def red(levels, load):
        raise ratchet.BaseUnmeasured("main", "1 failed")

    monkeypatch.setattr(ratchet, "base_levels", red)
    monkeypatch.setattr(ratchet, "measure", lambda *args: pytest.fail("measured the change"))
    assert drive(monkeypatch, "check", "--base", "main") == ratchet.BASE_UNMEASURED
    assert str(ratchet.BaseUnmeasured("main", "1 failed")) in capsys.readouterr().err


def test_a_green_check_passes_each_setting_on_writes_levels_and_prints_notes(monkeypatch, tmp_path, capsys):
    seen = {}
    monkeypatch.setattr(ratchet, "measure_at", lambda ref, skip: seen.setdefault("base", (ref, skip)) and {"b": 1})
    monkeypatch.setattr(ratchet, "base_levels", lambda levels, load: seen.setdefault("levels", levels) or load())
    monkeypatch.setattr(ratchet, "commit_of", lambda ref: f"sha of {ref}")
    monkeypatch.setattr(ratchet, "measure", lambda *args: seen.setdefault("now", args) and {"n": 1})
    monkeypatch.setattr(ratchet, "notes", lambda now: [f"note on {sorted(now)}"])
    monkeypatch.setattr(ratchet, "compare", lambda *args: seen.setdefault("compare", args) and [])
    monkeypatch.setenv("RATCHET_EXCEPTIONS", "")
    out, report = tmp_path / "levels.json", tmp_path / "mutations.md"
    argv = ("check", "--base", "main", "--mutation", "selected", "--out", str(out), "--mutations", str(report))
    assert drive(monkeypatch, *argv) == 0
    assert seen["levels"] is None and seen["base"] == ("main", True)
    assert seen["now"] == (False, {"b": 1}, report, "sha of main", [], False)
    assert seen["compare"] == ({"b": 1}, {"n": 1}, ratchet.exceptions(""), False, True)
    assert json.loads(out.read_text(encoding="utf-8")) == {"n": 1}
    assert capsys.readouterr().out == "note on ['n']\nThe ratchet holds: nothing got worse than the base.\n"


def test_a_fast_measure_never_writes_levels(monkeypatch, tmp_path):
    """Levels from part of the measures would later read as a full record."""
    out = tmp_path / "levels.json"
    monkeypatch.setattr(ratchet, "_run", lambda *args, **kwargs: pytest.fail("ran " + " ".join(args)))
    monkeypatch.setattr(ratchet, "stop_cleanly", lambda: None)
    monkeypatch.setattr(sys, "argv", ["ratchet.py", "measure", "--fast", "--out", str(out)])
    with pytest.raises(SystemExit) as refused:
        ratchet.main()
    assert refused.value.code == 2
    assert not out.exists()
