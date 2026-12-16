import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from seam_diff.cli import needs_hash_seed_reexec

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SLUGIFY = "textkit/slug.py::slugify"
INITIALS = "textkit/slug.py::initials"
SAVE_WORDS = "textkit/io.py::save_words"


@pytest.mark.parametrize("value", [None, "1", "random"])
def test_needs_hash_seed_reexec_true(value):
    env = {} if value is None else {"PYTHONHASHSEED": value}
    assert needs_hash_seed_reexec(env) is True


def test_needs_hash_seed_reexec_false():
    assert needs_hash_seed_reexec({"PYTHONHASHSEED": "0"}) is False


def _run(args, seed):
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONHASHSEED": seed}
    return subprocess.run(
        [sys.executable, *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )


def _seam(repo, *args):
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONHASHSEED": "0"}
    return subprocess.run(
        [sys.executable, "-m", "seam_diff.cli", *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )


def _repro(repo, receipt, fn):
    return _seam(repo, "repro", "--receipt", str(receipt), "--fn", fn, "--repo", str(repo))


def test_cli_help_reexecs_with_seed():
    proc = _run(["-m", "seam_diff.cli", "--help"], "1")
    assert proc.returncode == 0, proc.stderr
    assert "usage: seam" in proc.stdout


def test_pinned_set_iteration_matches_across_processes():
    code = "print(''.join({'ab', 'cd', 'ef', 'gh'}))"
    first = _run(["-c", code], "0")
    second = _run(["-c", code], "0")
    assert first.returncode == 0 and second.returncode == 0
    assert first.stdout == second.stdout


# ---------------------------------------------------------------- seam repro e2e


@pytest.fixture(scope="module")
def toy(tmp_path_factory):
    """Toy repo with a real slugify divergence plus a clean receipt.json."""
    from tools.make_toy_repo import make

    repo = make(tmp_path_factory.mktemp("cli-toy") / "repo")
    out = tmp_path_factory.mktemp("cli-toy-out")
    proc = _seam(repo, "check", "--repo", str(repo), "--out", str(out), "--quiet")
    assert proc.returncode == 1, proc.stderr
    return repo, out


def _load_receipt(out):
    return json.loads((out / "receipt.json").read_text(encoding="utf-8"))


def _write_receipt(tmp_path, data, name="receipt.json"):
    path = tmp_path / name
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _entry(data, fn):
    return next(r for r in data["results"] if r["id"] == fn)


def test_repro_replays_divergence_from_fresh_clone(toy, tmp_path):
    repo, out = toy
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(repo), str(clone)], check=True, capture_output=True)
    proc = _repro(clone, out / "receipt.json", SLUGIFY)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "divergence reproduces" in proc.stdout
    assert "input:" in proc.stdout and "old:" in proc.stdout and "new:" in proc.stdout


def test_repro_does_not_reproduce_when_refs_identical(toy, tmp_path):
    repo, out = toy
    data = _load_receipt(out)
    data["base_sha"] = data["head_sha"]
    receipt = _write_receipt(tmp_path, data)
    proc = _repro(repo, receipt, SLUGIFY)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "divergence did not reproduce" in proc.stdout


def test_repro_reports_recorded_call_when_args_not_encoded(toy, tmp_path):
    repo, out = toy
    data = _load_receipt(out)
    div = _entry(data, SLUGIFY)["divergence"]
    assert div["args_encoded"] is not None
    recorded_old = div["old"]
    recorded_new = div["new"]
    div["args_encoded"] = None
    receipt = _write_receipt(tmp_path, data)
    proc = _repro(repo, receipt, SLUGIFY)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "input:" in proc.stdout
    assert "old:" in proc.stdout and "new:" in proc.stdout
    for obs in (recorded_old, recorded_new):
        shown = obs.get("value_repr") or obs.get("exc_type") or obs.get("kind")
        assert shown in proc.stdout
    assert "non-replayable" in proc.stderr
    assert "custom objects" in proc.stderr
    assert "Decimal" not in proc.stderr


def test_repro_rejects_non_divergence_fn(toy):
    repo, out = toy
    proc = _repro(repo, out / "receipt.json", INITIALS)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "did not diverge" in proc.stderr
    assert "NO_DIVERGENCE_FOUND" in proc.stderr


def test_repro_rejects_unverifiable_fn(toy):
    repo, out = toy
    proc = _repro(repo, out / "receipt.json", SAVE_WORDS)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "did not diverge" in proc.stderr
    assert "UNVERIFIABLE" in proc.stderr


def test_repro_rejects_unknown_fn(toy, tmp_path):
    repo, out = toy
    proc = _repro(repo, out / "receipt.json", "textkit/slug.py::nope")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "no result for" in proc.stderr


def test_repro_rejects_missing_receipt(toy, tmp_path):
    repo, _ = toy
    proc = _repro(repo, tmp_path / "missing.json", SLUGIFY)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "cannot read receipt" in proc.stderr


@pytest.mark.parametrize("text", ["{not json", '{"schema": "other/v9", "results": []}'])
def test_repro_rejects_invalid_receipt(toy, tmp_path, text):
    repo, _ = toy
    receipt = tmp_path / "bad.json"
    receipt.write_text(text, encoding="utf-8")
    proc = _repro(repo, receipt, SLUGIFY)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "invalid receipt" in proc.stderr


def test_repro_rejects_corrupt_args_encoded(toy, tmp_path):
    repo, out = toy
    data = _load_receipt(out)
    _entry(data, SLUGIFY)["divergence"]["args_encoded"] = {"t": "bogus", "v": None}
    receipt = _write_receipt(tmp_path, data)
    proc = _repro(repo, receipt, SLUGIFY)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "cannot decode" in proc.stderr


def test_repro_rejects_malformed_rich_args_encoded(toy, tmp_path):
    repo, out = toy
    data = _load_receipt(out)
    _entry(data, SLUGIFY)["divergence"]["args_encoded"] = {"t": "decimal", "v": "not-a-decimal"}
    receipt = _write_receipt(tmp_path, data)
    proc = _repro(repo, receipt, SLUGIFY)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "cannot decode" in proc.stderr


# ------------------------------------------------------------ rich types e2e

RICHKIT_BASE = {
    "richkit/__init__.py": "",
    "richkit/money.py": '''from decimal import ROUND_UP, Decimal


def round_cents(amount: Decimal) -> Decimal:
    return (amount * Decimal("0.2")).quantize(Decimal("0.01"), rounding=ROUND_UP)
''',
    "richkit/ratio.py": '''from fractions import Fraction


def third(x: Fraction) -> Fraction:
    return x / 3
''',
    "richkit/clock.py": '''from datetime import datetime, timedelta


def add_ms(dt: datetime, delta: timedelta) -> datetime:
    return dt + delta
''',
    "richkit/ident.py": '''import uuid


def short_id(u: uuid.UUID) -> str:
    return u.hex[:12]
''',
    "richkit/blob.py": '''def hex_id(data: bytearray) -> str:
    return data.hex()
''',
    "richkit/spans.py": '''def size(r: range) -> int:
    return len(r)
''',
    "seam.toml": '''pure = ["richkit/ident.py::short_id"]

[strategies."richkit/spans.py::size"]
r = "st.tuples(st.integers(-5, 5), st.integers(-5, 10), st.one_of(st.just(1), st.just(2), st.just(3))).map(lambda t: range(t[0], t[1], t[2]))"
''',
}

RICHKIT_HEAD = {
    "richkit/money.py": '''from decimal import ROUND_DOWN, Decimal


def round_cents(amount: Decimal) -> Decimal:
    return (amount * Decimal("0.2")).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
''',
    "richkit/ratio.py": '''from fractions import Fraction


def third(x: Fraction) -> Fraction:
    return Fraction(float(x) / 3)
''',
    "richkit/clock.py": '''from datetime import datetime, timedelta


def add_ms(dt: datetime, delta: timedelta) -> datetime:
    return dt + timedelta(days=delta.days, seconds=delta.seconds)
''',
    "richkit/ident.py": '''import uuid


def short_id(u: uuid.UUID) -> str:
    return u.hex[-12:]
''',
    "richkit/blob.py": '''def hex_id(data: bytearray) -> str:
    return data.hex().upper()
''',
    "richkit/spans.py": '''def size(r: range) -> int:
    return max(0, r.stop - r.start)
''',
}

RICH_FUNCTIONS = [
    ("richkit/money.py::round_cents", "decimal"),
    ("richkit/ratio.py::third", "fraction"),
    ("richkit/clock.py::add_ms", "datetime"),
    ("richkit/ident.py::short_id", "uuid"),
    ("richkit/blob.py::hex_id", "bytearray"),
    ("richkit/spans.py::size", "range"),
]


def _git(repo, *args):
    subprocess.run(
        ["git", "-c", "user.name=rich", "-c", "user.email=rich@example.invalid", "-C", str(repo), *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture(scope="module")
def richkit(tmp_path_factory):
    repo = tmp_path_factory.mktemp("cli-richkit") / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    for files, message in ((RICHKIT_BASE, "base"), (RICHKIT_HEAD, "head")):
        for rel, text in files.items():
            path = repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "--allow-empty", "-m", message)
    out = tmp_path_factory.mktemp("cli-richkit-out")
    proc = _seam(repo, "check", "--repo", str(repo), "--out", str(out), "--quiet")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    return repo, out


def test_check_and_repro_cover_rich_argument_types(richkit):
    repo, out = richkit
    data = _load_receipt(out)
    for fn, tag in RICH_FUNCTIONS:
        entry = _entry(data, fn)
        assert entry["verdict"] == "DIVERGENCE", fn
        div = entry["divergence"]
        assert div["args_encoded"] is not None, fn
        assert f'"t": "{tag}"' in json.dumps(div["args_encoded"]), fn
        proc = _repro(repo, out / "receipt.json", fn)
        assert proc.returncode == 1, fn + proc.stdout + proc.stderr
        assert "divergence reproduces" in proc.stdout, fn


def test_rich_range_counterexample_decodes_to_range(richkit):
    from seam_diff.codec import decode

    _, out = richkit
    div = _entry(_load_receipt(out), "richkit/spans.py::size")["divergence"]
    args, kwargs = decode(div["args_encoded"])
    assert len(args) == 1 and isinstance(args[0], range)
    assert kwargs == {}
    assert args[0].step != 0


# ------------------------------------------------------------ resources advisory


def _pair_for_cli():
    from seam_diff.model import FunctionPair

    return FunctionPair(
        id="textkit/slug.py::slugify",
        path="textkit/slug.py",
        old_path="textkit/slug.py",
        qualname="slugify",
        old_src=None,
        new_src=None,
        old_span=None,
        new_span=None,
        status="modified",
        signature_compat="same",
        callable_kind="function",
        complexity=1,
    )


def _resource_profile(
    *,
    mem: bool = False,
    cpu: bool = False,
    scaling: bool = False,
    opcode: bool = False,
    old_class: str | None = None,
    new_class: str | None = None,
    param: str = "items",
    mem_ratio: float = 5.0,
    cpu_ratio: float = 9.0,
):
    from seam_diff.model import ResourceProfile, ScalingProbe

    return ResourceProfile(
        samples_profiled=3,
        old_peak_mem_bytes=100_000,
        new_peak_mem_bytes=500_000,
        mem_ratio=mem_ratio if mem else 1.0,
        mem_regression=mem,
        old_cpu_median_us=100.0,
        new_cpu_median_us=900.0,
        cpu_ratio=cpu_ratio if cpu else 1.0,
        cpu_regression=cpu,
        opcode_ratio=5.0 if opcode else 1.0,
        opcode_regression=opcode,
        scaling=ScalingProbe(
            param=param,
            sizes=(64, 256, 1024),
            points=(),
            old_cpu_growth=1.2,
            new_cpu_growth=4.8,
            old_mem_growth=1.0,
            new_mem_growth=1.0,
            scaling_regression=scaling,
            old_class=old_class,
            new_class=new_class,
        ),
    )


def _model_receipt(*, resources=None, verdict=None, fail_on_resource_regression: bool = False):
    from seam_diff.model import Config, FunctionResult, Receipt, Verdict

    if verdict is None:
        verdict = Verdict.NO_DIVERGENCE_FOUND
    result = FunctionResult(
        pair=_pair_for_cli(),
        verdict=verdict,
        inputs_run=250,
        resources=resources,
    )
    return Receipt(
        repo="owner/name",
        base_sha="a" * 40,
        head_sha="b" * 40,
        seed=1729,
        config=Config(fail_on_resource_regression=fail_on_resource_regression),
        results=(result,),
        started_at="2026-12-16T00:00:00Z",
        elapsed_s=1.2,
    )


def _wire_check(monkeypatch, receipt, cfg):
    import seam_diff.check as check_module
    import seam_diff.config as config_module
    import seam_diff.receipt as receipt_module

    calls = []

    def fake_run_check(repo, base, head, *, seed, cfg, fn_pattern=None, progress=None):
        calls.append((repo, base, head, seed, cfg, fn_pattern))
        return receipt

    monkeypatch.setattr(check_module, "run_check", fake_run_check)
    monkeypatch.setattr(config_module, "load_config", lambda repo: cfg)
    monkeypatch.setattr(receipt_module, "to_json", lambda r: '{"schema": "seam/v1"}\n')
    monkeypatch.setattr(receipt_module, "to_markdown", lambda r, **kwargs: "receipt\n")
    return calls


def test_table_resource_advisory_is_below_function_row_within_100_columns():
    from seam_diff.cli import _table

    profile = _resource_profile(mem=True, cpu=True, scaling=True)
    text = _table(_model_receipt(resources=profile))
    lines = text.splitlines()
    assert all(len(line) <= 100 for line in lines), [len(line) for line in lines]
    row_index = next(
        index for index, line in enumerate(lines) if line.startswith("textkit/slug.py::slugify")
    )
    advisory = lines[row_index + 1]
    assert advisory.startswith("    ")
    assert "resource advisory" in advisory
    assert "peak memory 5.0x" in advisory
    assert "median CPU 9.0x" in advisory
    assert "scaling items CPU growth 1.2x→4.8x" in advisory
    assert not re.search(r"equivalent|proven|verified|guaranteed", text, re.IGNORECASE)


@pytest.mark.parametrize(
    "kwargs,shown,hidden",
    [
        ({"mem": True}, ["peak memory 5.0x"], ["median CPU", "scaling"]),
        ({"cpu": True}, ["median CPU 9.0x"], ["peak memory", "scaling"]),
        ({"scaling": True}, ["scaling items CPU growth 1.2x→4.8x"], ["peak memory", "median CPU"]),
    ],
)
def test_table_resource_advisory_lists_only_triggered_metrics(kwargs, shown, hidden):
    from seam_diff.cli import _table

    text = _table(_model_receipt(resources=_resource_profile(**kwargs)))
    advisory = next(line for line in text.splitlines() if "resource advisory" in line)
    for needle in shown:
        assert needle in advisory
    for needle in hidden:
        assert needle not in advisory


def test_table_resource_advisory_shows_opcode_ratio_and_scaling_classes():
    from seam_diff.cli import _table

    opcode_text = _table(_model_receipt(resources=_resource_profile(opcode=True)))
    opcode_advisory = next(line for line in opcode_text.splitlines() if "resource advisory" in line)
    assert "opcodes 5.0x" in opcode_advisory
    assert "class" not in opcode_advisory

    class_text = _table(
        _model_receipt(resources=_resource_profile(scaling=True, old_class="linear", new_class="quadratic"))
    )
    lines = class_text.splitlines()
    assert all(len(line) <= 100 for line in lines)
    class_advisory = next(line for line in lines if "resource advisory" in line)
    assert "scaling items class linear→quadratic" in class_advisory
    assert "opcodes" not in class_advisory

    quiet = _table(_model_receipt(resources=_resource_profile(scaling=True)))
    quiet_advisory = next(line for line in quiet.splitlines() if "resource advisory" in line)
    assert "opcodes" not in quiet_advisory
    assert "class" not in quiet_advisory


def test_table_omits_resource_advisory_without_regression():
    from seam_diff.cli import _table

    for resources in (None, _resource_profile()):
        text = _table(_model_receipt(resources=resources))
        assert "resource advisory" not in text


def test_table_resource_advisory_truncates_to_100_columns():
    from seam_diff.cli import _table

    profile = _resource_profile(mem=True, cpu=True, scaling=True, param="x" * 180)
    text = _table(_model_receipt(resources=profile))
    lines = text.splitlines()
    assert all(len(line) <= 100 for line in lines)
    advisory = next(line for line in lines if "resource advisory" in line)
    assert len(advisory) == 100
    assert advisory.endswith("…")


@pytest.mark.parametrize(
    "fail_on_resource_regression,resources,expected",
    [
        (False, _resource_profile(mem=True), 0),
        (False, _resource_profile(cpu=True), 0),
        (False, _resource_profile(scaling=True), 0),
        (True, _resource_profile(mem=True), 1),
        (True, _resource_profile(cpu=True), 1),
        (True, _resource_profile(scaling=True), 1),
        (True, _resource_profile(), 0),
        (True, None, 0),
    ],
)
def test_seam_check_exit_code_with_resource_regressions(
    monkeypatch, tmp_path, capsys, fail_on_resource_regression, resources, expected
):
    from seam_diff import cli
    from seam_diff.model import Config

    cfg = Config(fail_on_resource_regression=fail_on_resource_regression)
    receipt = _model_receipt(
        resources=resources,
        fail_on_resource_regression=fail_on_resource_regression,
    )
    calls = _wire_check(monkeypatch, receipt, cfg)
    out_dir = tmp_path / "out"
    code = cli.main(
        ["check", "--repo", str(tmp_path), "--out", str(out_dir), "--quiet"],
        _reexec=False,
    )
    out = capsys.readouterr().out
    assert calls and calls[0][3] == 1729
    assert code == expected
    assert (out_dir / "receipt.json").exists()
    assert (out_dir / "receipt.md").exists()
    if resources is not None and resources.has_regression:
        assert "resource advisory" in out
    else:
        assert "resource advisory" not in out


def test_seam_check_divergence_still_exits_1(monkeypatch, tmp_path, capsys):
    from seam_diff import cli
    from seam_diff.model import Config, Verdict

    receipt = _model_receipt(verdict=Verdict.DIVERGENCE)
    _wire_check(monkeypatch, receipt, Config())
    code = cli.main(
        ["check", "--repo", str(tmp_path), "--out", str(tmp_path / "out"), "--quiet"],
        _reexec=False,
    )
    assert code == 1
    assert "DIVERGENCE" in capsys.readouterr().out


@pytest.mark.parametrize(
    "extra,expected",
    [
        ([], False),
        (["--fail-on-resource-regression"], True),
        (["--fail-on-resource-regression", "--fail-on-divergence"], True),
    ],
)
def test_seam_publish_forwards_fail_on_resource_regression(
    monkeypatch, tmp_path, capsys, extra, expected
):
    import seam_diff.publish as publish_module
    from seam_diff import cli
    from seam_diff.publish import PublishResult

    receipt = tmp_path / "receipt.json"
    receipt.write_text('{"schema": "seam/v1"}\n', encoding="utf-8")
    calls = []

    def fake_publish(path, **kwargs):
        calls.append((path, kwargs))
        return PublishResult(
            comment=None,
            check_run=None,
            conclusion="neutral",
            title="No divergence found (1 checked; 1 resource regression)",
            markdown_chars=12,
        )

    monkeypatch.setattr(publish_module, "publish_receipt", fake_publish)
    code = cli.main(
        [
            "publish",
            "--receipt",
            str(receipt),
            "--repo",
            "owner/name",
            "--pr",
            "7",
            "--dry-run",
            *extra,
        ],
        _reexec=False,
    )
    assert code == 0
    assert len(calls) == 1
    path, kwargs = calls[0]
    assert path == receipt
    assert kwargs["fail_on_resource_regression"] is expected
    assert kwargs["fail_on_divergence"] is ("--fail-on-divergence" in extra)
    assert kwargs["dry_run"] is True
    payload = json.loads(capsys.readouterr().out)
    assert payload["conclusion"] == "neutral"


# ---------------------------------------------------------------- watchdog


def test_reexec_watchdog_exits_when_parent_dies(tmp_path):
    """A process spawned by `parent` arms the watchdog on the parent's pid.

    On POSIX the watchdog checks ``os.getppid()``, so the watched process must
    really be a child of the watched parent: `parent` spawns `child` directly
    and reports the child pid on stdout. `child` records the watchdog's exit
    code to a file (os._exit is patched before _start_watchdog runs) so the
    test can assert code 3 on both Windows and Linux.
    """
    child_py = tmp_path / "watchdog_child.py"
    child_py.write_text(
        "import os\n"
        "import time\n"
        "real_exit = os._exit\n"
        "def recording_exit(code):\n"
        "    try:\n"
        "        target = os.environ['SEAM_EXIT_FILE']\n"
        "        tmp = target + '.tmp'\n"
        "        with open(tmp, 'w') as fh:\n"
        "            fh.write(str(code))\n"
        "        os.replace(tmp, target)\n"
        "    finally:\n"
        "        real_exit(code)\n"
        "os._exit = recording_exit\n"
        "from seam_diff.worker import _start_watchdog\n"
        "_start_watchdog(int(os.environ['SEAM_PARENT_PID']))\n"
        "with open(os.environ['SEAM_READY_FILE'], 'w') as fh:\n"
        "    fh.write('ready')\n"
        "time.sleep(300)\n",
        encoding="utf-8",
    )
    parent_py = tmp_path / "watchdog_parent.py"
    parent_py.write_text(
        "import os\n"
        "import subprocess\n"
        "import sys\n"
        "import time\n"
        "child_py, root, exit_file, ready_file = sys.argv[1:5]\n"
        "env = dict(os.environ)\n"
        "env['PYTHONPATH'] = root\n"
        "env['SEAM_PARENT_PID'] = str(os.getpid())\n"
        "env['SEAM_EXIT_FILE'] = exit_file\n"
        "env['SEAM_READY_FILE'] = ready_file\n"
        "child = subprocess.Popen([sys.executable, child_py], env=env, stdin=subprocess.DEVNULL)\n"
        "print(child.pid, flush=True)\n"
        "time.sleep(300)\n",
        encoding="utf-8",
    )
    exit_file = tmp_path / "child_exit.txt"
    ready_file = tmp_path / "child_ready.txt"
    parent = subprocess.Popen(
        [
            sys.executable,
            str(parent_py),
            str(child_py),
            str(ROOT),
            str(exit_file),
            str(ready_file),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    child_pid = None
    try:
        line = parent.stdout.readline().strip()
        child_pid = int(line)
        deadline = time.monotonic() + 30
        while not ready_file.exists():
            assert time.monotonic() < deadline, "child never armed the watchdog"
            assert parent.poll() is None, "parent exited before spawning child"
            time.sleep(0.05)
        parent.kill()
        parent.wait(timeout=10)
        deadline = time.monotonic() + 30
        while not exit_file.exists():
            assert time.monotonic() < deadline, "child did not exit after parent death"
            time.sleep(0.1)
        assert exit_file.read_text(encoding="utf-8").strip() == "3"
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=10)
        if child_pid is not None:
            try:
                os.kill(child_pid, 9)
            except OSError:
                pass
        for stream in (parent.stdout, parent.stderr):
            if stream is not None:
                stream.close()
