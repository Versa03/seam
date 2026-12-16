"""Strategy synthesis and repair loop with a fake model and fake probe. CONTRACTS 11.4 and 11.5."""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import subprocess
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import seed as hyp_seed

from seam_diff.llm import FakeClient, LLMError
from seam_diff.model import Config, FunctionPair, Span, UnreachedBranch
from seam_diff.probe import ProbeResult
from seam_diff.strategy import NoStrategy, StrategyPlan
from seam_diff.synth import (
    SynthContext,
    cache_key,
    gather_context,
    seed_for,
    synthesize,
)

GOOD = '{"x": "st.integers()"}'
GOOD_2 = '{"x": "st.integers(min_value=0, max_value=5)"}'


def make_pair(old_src: str, qualname: str = "f", path: str = "fx.py") -> FunctionPair:
    lines = old_src.count("\n") + 1
    return FunctionPair(
        id=f"{path}::{qualname}", path=path, old_path=path, qualname=qualname,
        old_src=old_src, new_src=old_src, old_span=Span(1, lines), new_span=Span(1, lines),
        status="modified", signature_compat="same", callable_kind="function", complexity=1,
    )


def make_ctx(old_src: str, qualname: str = "f") -> SynthContext:
    tree = ast.parse(old_src)
    func = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == qualname)
    clone = copy.deepcopy(func)
    clone.decorator_list = []
    clone.body = []
    return SynthContext(signature=ast.unparse(clone).strip(), old_src=old_src, docstring=None)


class FakeProbe:
    def __init__(self, results: list[ProbeResult] | None = None) -> None:
        self.results = list(results or [])
        self.plans: list[StrategyPlan] = []

    def __call__(self, plan: StrategyPlan) -> ProbeResult:
        self.plans.append(plan)
        if self.results:
            return self.results.pop(0)
        return ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)


def run_synth(tmp_path: Path, old_src: str, replies: list[str],
              probe_results: list[ProbeResult] | None = None, *,
              overrides: dict[str, str] | None = None, synth_rounds: int = 3,
              client: FakeClient | None = None, cache_dir: Path | None = None):
    pair = make_pair(old_src)
    ctx = make_ctx(old_src)
    probe_fn = FakeProbe(probe_results)
    if client is None:
        client = FakeClient(list(replies))
    cfg = Config(synth_rounds=synth_rounds, probe_examples=200)
    target = cache_dir or (tmp_path / "cache" / "strategies")
    outcome = synthesize(pair, ctx, overrides or {}, client=client, probe_fn=probe_fn,
                         cache_dir=target, cfg=cfg)
    return outcome, client, probe_fn, pair, ctx, target


def draw(plan: StrategyPlan, count: int = 10, seed: int = 1):
    seen = []

    @hyp_seed(seed)
    @given(ca=plan.hypothesis())
    @settings(max_examples=count, database=None, deadline=None,
              suppress_health_check=list(HealthCheck))
    def collect(ca):
        seen.append(ca)

    collect()
    return seen


def test_valid_round_0_stops_at_zero_rounds(tmp_path):
    src = "def f(x):\n    return x * 2"
    outcome, client, probe_fn, pair, ctx, cache_dir = run_synth(
        tmp_path, src, [GOOD], [ProbeResult(inputs_run=200, rejected=10, branch_pct=100.0)]
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert outcome.cache_hit is False
    assert len(outcome.rounds) == 1
    assert outcome.rounds[0].round == 0
    assert outcome.rounds[0].exprs == {"x": "st.integers()"}
    assert outcome.rounds[0].error is None
    assert outcome.rounds[0].probe.rejected == 10
    info = outcome.result.info
    assert info.source == "model"
    assert info.expr == "x=st.integers()"
    assert info.model == "fake-model"
    assert info.rounds == 0
    assert info.rejection_rate == 10 / 200
    assert info.cache_key == cache_key(ctx)
    assert len(client.calls) == 1
    assert len(probe_fn.plans) == 1
    entry = json.loads((cache_dir / f"{cache_key(ctx)}.json").read_text(encoding="utf-8"))
    assert entry["schema"] == 1
    assert entry["key"] == cache_key(ctx)
    assert entry["exprs"] == {"x": "st.integers()"}
    assert entry["detail"] is None
    assert entry["model"] == "fake-model"
    assert entry["rounds"] == 0
    assert entry["rejection_rate"] == 10 / 200
    assert entry["branch_pct"] == 100.0


def test_high_rejection_triggers_repair_and_second_reply_is_used(tmp_path):
    src = "def f(x):\n    return x * 2"
    first_probe = ProbeResult(
        inputs_run=200, rejected=150, branch_pct=50.0,
        unreached=(UnreachedBranch(3, "if x > 5:"),),
        rejected_samples=("f(-1) -> builtins.ValueError: bad",),
    )
    second_probe = ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)
    outcome, client, probe_fn, *_ = run_synth(
        tmp_path, src, [GOOD, GOOD_2], [first_probe, second_probe]
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert len(outcome.rounds) == 2
    assert outcome.rounds[0].error is None
    assert outcome.rounds[0].probe.rejected == 150
    assert outcome.rounds[1].exprs == {"x": "st.integers(min_value=0, max_value=5)"}
    assert len(client.calls) == 2
    assert len(probe_fn.plans) == 2
    info = outcome.result.info
    assert info.expr == "x=st.integers(min_value=0, max_value=5)"
    assert info.rounds == 1
    assert info.rejection_rate == 0.0
    feedback = client.calls[1][-1]["content"]
    assert "st.integers()" in feedback
    assert "Rejection rate: 0.750" in feedback
    assert "Branch coverage: 50.0%" in feedback
    assert "line 3: if x > 5:" in feedback
    assert "f(-1) -> builtins.ValueError: bad" in feedback


def test_parse_garbage_then_good_reply(tmp_path):
    src = "def f(x):\n    return x"
    good = "<think>use integers</think>\n```json\n" + GOOD + "\n```"
    outcome, client, probe_fn, *_ = run_synth(
        tmp_path, src, ["I would use st.integers() here", good],
        [ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)],
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert len(outcome.rounds) == 2
    assert outcome.rounds[0].exprs is None
    assert outcome.rounds[0].error is not None
    assert outcome.rounds[0].probe is None
    assert outcome.rounds[1].error is None
    assert outcome.rounds[1].exprs == {"x": "st.integers()"}
    assert len(client.calls) == 2
    assert len(probe_fn.plans) == 1
    feedback = client.calls[1][-1]["content"]
    assert "Error:" in feedback
    assert "I would use st.integers() here" in feedback
    assert outcome.result.info.rounds == 1


def test_unknown_builtin_rejected_by_validator_and_fed_back(tmp_path):
    src = "def f(x):\n    return x"
    bad = '{"x": "os.system(\'ls\')"}'
    outcome, client, probe_fn, *_ = run_synth(
        tmp_path, src, [bad, GOOD], [ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)]
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert len(outcome.rounds) == 2
    assert outcome.rounds[0].exprs == {"x": "os.system('ls')"}
    assert outcome.rounds[0].error is not None
    assert "not allowed" in outcome.rounds[0].error
    assert outcome.rounds[0].probe is None
    assert len(client.calls) == 2
    assert len(probe_fn.plans) == 1
    feedback = client.calls[1][-1]["content"]
    assert "Error:" in feedback
    assert "not allowed" in feedback
    assert outcome.result.info.rounds == 1


def test_user_override_wins_and_covered_param_may_be_omitted(tmp_path):
    src = "def f(x, y):\n    return x + y"
    both = '{"x": "st.integers(min_value=0, max_value=3)", "y": "st.integers(min_value=0, max_value=9)"}'
    outcome, client, *_ = run_synth(
        tmp_path, src, [both],
        [ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)],
        overrides={"y": "st.just(5)"},
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert outcome.result.info.source == "mixed"
    assert outcome.result.info.expr == "x=st.integers(min_value=0, max_value=3), y=st.just(5)"
    calls = draw(outcome.result)
    assert calls and all(ca.args[1] == 5 for ca in calls)

    outcome2, client2, *_ = run_synth(
        tmp_path, src, ['{"x": "st.integers()"}'],
        [ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)],
        overrides={"y": "st.just(5)"}, cache_dir=tmp_path / "cache2" / "strategies",
    )
    assert isinstance(outcome2.result, StrategyPlan)
    assert outcome2.result.info.source == "mixed"
    assert outcome2.result.info.expr == "x=st.integers(), y=st.just(5)"
    assert len(client2.calls) == 1


def test_coverage_stop_at_ninety_percent(tmp_path):
    src = "def f(x):\n    return x"
    outcome, client, *_ = run_synth(
        tmp_path, src, [GOOD, GOOD_2],
        [ProbeResult(inputs_run=200, rejected=0, branch_pct=90.0)],
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert len(client.calls) == 1
    assert len(outcome.rounds) == 1


def test_none_branch_coverage_counts_as_full(tmp_path):
    src = "def f(x):\n    return x"
    outcome, client, *_ = run_synth(
        tmp_path, src, [GOOD, GOOD_2],
        [ProbeResult(inputs_run=200, rejected=0, branch_pct=None)],
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert len(client.calls) == 1


def test_under_two_point_improvement_stops(tmp_path):
    src = "def f(x):\n    return x"
    outcome, client, *_ = run_synth(
        tmp_path, src, [GOOD, GOOD_2, GOOD],
        [
            ProbeResult(inputs_run=200, rejected=20, branch_pct=50.0),
            ProbeResult(inputs_run=200, rejected=20, branch_pct=51.5),
            ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0),
        ],
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert len(client.calls) == 2
    assert len(outcome.rounds) == 2
    assert outcome.result.info.rounds == 1
    assert outcome.result.info.expr == "x=st.integers(min_value=0, max_value=5)"


def test_two_point_improvement_continues(tmp_path):
    src = "def f(x):\n    return x"
    outcome, client, *_ = run_synth(
        tmp_path, src, [GOOD, GOOD_2, GOOD],
        [
            ProbeResult(inputs_run=200, rejected=20, branch_pct=50.0),
            ProbeResult(inputs_run=200, rejected=20, branch_pct=52.0),
            ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0),
        ],
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert len(client.calls) == 3
    assert outcome.result.info.rounds == 2


def test_probe_error_is_fed_back_and_repaired(tmp_path):
    src = "def f(x):\n    return x"
    outcome, client, *_ = run_synth(
        tmp_path, src, [GOOD, GOOD_2],
        [
            ProbeResult(inputs_run=0, rejected=0, branch_pct=None, error="Unsatisfiable: nothing"),
            ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0),
        ],
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert len(client.calls) == 2
    assert outcome.rounds[0].probe.error == "Unsatisfiable: nothing"
    assert "Probe error: Unsatisfiable: nothing" in client.calls[1][-1]["content"]
    assert outcome.result.info.rounds == 1


def test_llm_error_is_fed_back_and_repaired(tmp_path):
    src = "def f(x):\n    return x"
    client = FakeClient(lambda messages: GOOD if len(client.calls) > 1 else (_ for _ in ()).throw(LLMError("boom")))
    outcome, _, probe_fn, *_ = run_synth(
        tmp_path, src, [], [ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)], client=client
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert len(client.calls) == 2
    assert len(outcome.rounds) == 2
    assert outcome.rounds[0].error == "model call failed: boom"
    assert outcome.rounds[0].probe is None
    assert outcome.rounds[1].error is None
    assert len(probe_fn.plans) == 1
    assert outcome.result.info.rounds == 1


def test_max_rounds_cap_is_one_plus_synth_rounds(tmp_path):
    src = "def f(x):\n    return x"
    replies = [GOOD, GOOD_2, GOOD, GOOD_2]
    probes = [ProbeResult(inputs_run=200, rejected=180, branch_pct=pct) for pct in (10.0, 20.0, 30.0, 40.0)]
    outcome, client, probe_fn, *_ = run_synth(
        tmp_path, src, replies, probes, synth_rounds=2
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert len(client.calls) == 3
    assert len(probe_fn.plans) == 3
    assert len(outcome.rounds) == 3
    assert len(client.replies) == 1
    assert outcome.result.info.rounds == 2
    assert outcome.result.info.expr == "x=st.integers()"


def test_failure_is_cached_and_cache_hit_makes_no_calls(tmp_path):
    src = "def f(x):\n    return x"
    cache_dir = tmp_path / "cache" / "strategies"
    outcome, client, probe_fn, pair, ctx, _ = run_synth(
        tmp_path, src, ["not a json object"], [], synth_rounds=0, cache_dir=cache_dir
    )
    assert isinstance(outcome.result, NoStrategy)
    assert outcome.cache_hit is False
    assert outcome.result.detail.startswith("strategy synthesis failed")
    assert len(client.calls) == 1
    assert len(probe_fn.plans) == 0
    entry = json.loads((cache_dir / f"{cache_key(ctx)}.json").read_text(encoding="utf-8"))
    assert entry["exprs"] is None
    assert entry["detail"] == outcome.result.detail

    client2 = FakeClient([])
    probe2 = FakeProbe()
    cfg = Config(synth_rounds=0)
    second = synthesize(pair, ctx, {}, client=client2, probe_fn=probe2, cache_dir=cache_dir, cfg=cfg)
    assert isinstance(second.result, NoStrategy)
    assert second.cache_hit is True
    assert second.rounds == ()
    assert second.result.detail == outcome.result.detail
    assert len(client2.calls) == 0
    assert len(probe2.plans) == 0


def test_llm_error_only_rounds_are_cached_as_failure(tmp_path):
    src = "def f(x):\n    return x"
    cache_dir = tmp_path / "cache" / "strategies"
    client = FakeClient([])
    outcome, _, probe_fn, pair, ctx, _ = run_synth(
        tmp_path, src, [], [], synth_rounds=0, client=client, cache_dir=cache_dir
    )
    assert isinstance(outcome.result, NoStrategy)
    assert "model call failed" in outcome.result.detail
    assert len(probe_fn.plans) == 0
    entry = json.loads((cache_dir / f"{cache_key(ctx)}.json").read_text(encoding="utf-8"))
    assert entry["exprs"] is None
    assert entry["detail"] == outcome.result.detail


def test_cache_hit_makes_zero_model_calls_and_identical_strategy(tmp_path):
    src = "def f(x):\n    return x * 2"
    cache_dir = tmp_path / "cache" / "strategies"
    first, client1, probe1, pair, ctx, _ = run_synth(
        tmp_path, src, [GOOD], [ProbeResult(inputs_run=200, rejected=10, branch_pct=100.0)],
        cache_dir=cache_dir,
    )
    assert isinstance(first.result, StrategyPlan)
    assert first.cache_hit is False
    client2 = FakeClient([])
    probe2 = FakeProbe()
    cfg = Config(synth_rounds=3, probe_examples=200)
    second = synthesize(pair, ctx, {}, client=client2, probe_fn=probe2, cache_dir=cache_dir, cfg=cfg)
    assert isinstance(second.result, StrategyPlan)
    assert second.cache_hit is True
    assert second.rounds == ()
    assert second.result.info == first.result.info
    assert len(client2.calls) == 0
    assert len(probe2.plans) == 0
    assert [repr(x) for x in draw(second.result, count=20, seed=7)] == [
        repr(x) for x in draw(first.result, count=20, seed=7)
    ]


def test_stale_cache_entry_is_ignored_and_replaced(tmp_path):
    src = "def f(x):\n    return x"
    ctx = make_ctx(src)
    key = cache_key(ctx)
    for i, bad_expr in enumerate(["os.system('ls')", "1 + 1"]):
        cache_dir = tmp_path / f"stale{i}" / "strategies"
        cache_dir.mkdir(parents=True)
        (cache_dir / f"{key}.json").write_text(
            json.dumps({
                "schema": 1, "key": key, "exprs": {"x": bad_expr}, "detail": None,
                "model": "old-model", "rounds": 0, "rejection_rate": 0.0, "branch_pct": 100.0,
            }),
            encoding="utf-8",
        )
        outcome, client, probe_fn, *_ = run_synth(
            tmp_path, src, [GOOD], [ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)],
            cache_dir=cache_dir,
        )
        assert isinstance(outcome.result, StrategyPlan)
        assert outcome.cache_hit is False
        assert len(client.calls) == 1
        assert len(probe_fn.plans) == 1
        assert outcome.result.info.expr == "x=st.integers()"
        entry = json.loads((cache_dir / f"{key}.json").read_text(encoding="utf-8"))
        assert entry["exprs"] == {"x": "st.integers()"}


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True,
        encoding="utf-8", errors="replace",
    )
    return proc.stdout.strip()


def _write_files(repo: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def test_gather_context_signature_docstring_call_sites_and_test_usages(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    calc = (
        'def add(x, y=2):\n'
        '    """Add two numbers."""\n'
        '    return x + y\n'
        '\n'
        '\n'
        'def caller():\n'
        '    return add(1, 2)\n'
        '\n'
        '\n'
        'def lonely(z):\n'
        '    return z\n'
    )
    _write_files(repo, {
        "pkg/__init__.py": "",
        "pkg/calc.py": calc,
        "pkg/use2.py": "import pkg.calc\n\n\ndef u2():\n    return pkg.calc.add(2)\n",
        "pkg/use3.py": "import pkg.calc\n\n\ndef u3():\n    return pkg.calc.add(3)\n",
        "pkg/use4.py": "import pkg.calc\n\n\ndef u4():\n    return pkg.calc.add(4)\n",
        "pkg/other_test.py": "import pkg.calc\n\n\ndef check():\n    return pkg.calc.add(0)\n",
        "src/test/helper.py": "import pkg.calc\n\n\ndef helper():\n    return pkg.calc.add(9)\n",
        "tests/test_calc.py": "import pkg.calc\n\n\ndef test_add():\n    assert pkg.calc.add(3, 4) == 5\n",
        "tests/test_extra.py": "import pkg.calc\n\n\ndef test_extra():\n    assert pkg.calc.add(1, 1) == 2\n",
    })
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base_sha = _git(repo, "rev-parse", "HEAD")

    add_src = "def add(x, y=2):\n    \"\"\"Add two numbers.\"\"\"\n    return x + y"
    ctx = gather_context(repo, base_sha, make_pair(add_src, qualname="add", path="pkg/calc.py"))
    assert ctx.signature == "def add(x, y=2):"
    assert ctx.old_src == add_src
    assert ctx.docstring == "Add two numbers."
    assert ctx.call_sites == (
        "pkg/calc.py:7: return add(1, 2)",
        "pkg/use2.py:5: return pkg.calc.add(2)",
        "pkg/use3.py:5: return pkg.calc.add(3)",
    )
    assert ctx.test_usages == (
        "pkg/other_test.py:5: return pkg.calc.add(0)",
        "src/test/helper.py:5: return pkg.calc.add(9)",
        "tests/test_calc.py:5: assert pkg.calc.add(3, 4) == 5",
    )

    lonely_src = "def lonely(z):\n    return z"
    lonely = gather_context(repo, base_sha, make_pair(lonely_src, qualname="lonely", path="pkg/calc.py"))
    assert lonely.signature == "def lonely(z):"
    assert lonely.docstring is None
    assert lonely.call_sites == ()
    assert lonely.test_usages == ()


def test_cache_key_and_seed_for_follow_documented_formula():
    ctx = SynthContext(signature="def f(x):", old_src="def f(x):\n    return x", docstring=None)
    expected = hashlib.sha256(
        b"seam-strategy-v1\x00def f(x):\x00def f(x):\n    return x"
    ).hexdigest()[:16]
    assert cache_key(ctx) == expected
    assert seed_for(expected) == int(expected[:8], 16)


def test_probe_error_round_is_never_chosen(tmp_path):
    src = "def f(x):\n    return x"
    cache_dir = tmp_path / "cache" / "strategies"
    outcome, client, probe_fn, pair, ctx, _ = run_synth(
        tmp_path, src, [GOOD],
        [ProbeResult(inputs_run=0, rejected=0, branch_pct=None, error="Unsatisfiable: nothing")],
        synth_rounds=0, cache_dir=cache_dir,
    )
    assert isinstance(outcome.result, NoStrategy)
    assert "Unsatisfiable" in outcome.result.detail
    assert outcome.cache_hit is False
    entry = json.loads((cache_dir / f"{cache_key(ctx)}.json").read_text(encoding="utf-8"))
    assert entry["exprs"] is None
    assert entry["detail"] == outcome.result.detail


def test_valid_round_is_chosen_over_higher_coverage_invalid_round(tmp_path):
    src = "def f(x):\n    return x"
    outcome, client, *_ = run_synth(
        tmp_path, src, [GOOD, GOOD_2],
        [
            ProbeResult(inputs_run=200, rejected=20, branch_pct=50.0),
            ProbeResult(inputs_run=200, rejected=160, branch_pct=100.0),
        ],
        synth_rounds=1,
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert outcome.result.info.expr == "x=st.integers()"
    assert outcome.result.info.rejection_rate == 0.1


def test_fallback_chooses_lowest_rejection_among_error_free_probes(tmp_path):
    src = "def f(x):\n    return x"
    outcome, client, *_ = run_synth(
        tmp_path, src, [GOOD, GOOD_2],
        [
            ProbeResult(inputs_run=200, rejected=180, branch_pct=90.0),
            ProbeResult(inputs_run=200, rejected=140, branch_pct=40.0),
        ],
        synth_rounds=1,
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert outcome.result.info.expr == "x=st.integers(min_value=0, max_value=5)"
    assert outcome.result.info.rejection_rate == 0.7


def test_invalid_round_does_not_stop_early(tmp_path):
    src = "def f(x):\n    return x"
    outcome, client, probe_fn, *_ = run_synth(
        tmp_path, src, [GOOD, GOOD_2, GOOD],
        [
            ProbeResult(inputs_run=200, rejected=20, branch_pct=50.0),
            ProbeResult(inputs_run=200, rejected=160, branch_pct=51.0),
            ProbeResult(inputs_run=200, rejected=0, branch_pct=95.0),
        ],
        synth_rounds=2,
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert len(client.calls) == 3
    assert len(probe_fn.plans) == 3
    assert outcome.result.info.expr == "x=st.integers()"
    assert outcome.result.info.rejection_rate == 0.0


def test_rounds_used_is_model_calls_minus_one_not_chosen_round(tmp_path):
    src = "def f(x):\n    return x"
    cache_dir = tmp_path / "cache" / "strategies"
    outcome, client, probe_fn, pair, ctx, _ = run_synth(
        tmp_path, src, [GOOD, GOOD_2],
        [
            ProbeResult(inputs_run=200, rejected=20, branch_pct=80.0),
            ProbeResult(inputs_run=200, rejected=0, branch_pct=70.0),
        ],
        synth_rounds=2, cache_dir=cache_dir,
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert len(client.calls) == 2
    assert outcome.result.info.expr == "x=st.integers()"
    assert outcome.result.info.rounds == 1
    entry = json.loads((cache_dir / f"{cache_key(ctx)}.json").read_text(encoding="utf-8"))
    assert entry["rounds"] == 1
    client2 = FakeClient([])
    probe2 = FakeProbe()
    second = synthesize(pair, ctx, {}, client=client2, probe_fn=probe2, cache_dir=cache_dir,
                        cfg=Config(synth_rounds=2))
    assert isinstance(second.result, StrategyPlan)
    assert second.cache_hit is True
    assert second.result.info.rounds == 1


def test_prompts_state_the_rejection_goal_and_unreached_branches(tmp_path):
    src = "def f(x):\n    return x"
    first_probe = ProbeResult(
        inputs_run=200, rejected=120, branch_pct=60.0,
        unreached=(UnreachedBranch(2, "if x > 5:"),),
    )
    outcome, client, *_ = run_synth(
        tmp_path, src, [GOOD, GOOD_2],
        [first_probe, ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)],
    )
    assert isinstance(outcome.result, StrategyPlan)
    system = client.calls[0][0]["content"]
    assert "50%" in system
    assert "raise" in system.lower()
    assert "branch" in system.lower()
    feedback = client.calls[1][-1]["content"]
    assert "Rejection rate: 0.600" in feedback
    assert "50%" in feedback
    assert "unreached" in feedback.lower()
    assert "if x > 5:" in feedback


def test_llm_error_keeps_conversation_unchanged(tmp_path):
    src = "def f(x):\n    return x"
    client = FakeClient(lambda messages: GOOD if len(client.calls) > 1 else (_ for _ in ()).throw(LLMError("boom")))
    outcome, _, probe_fn, *_ = run_synth(
        tmp_path, src, [], [ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)], client=client
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert len(client.calls) == 2
    assert client.calls[1] == client.calls[0]


def test_extract_json_scans_past_invalid_and_non_string_objects(tmp_path):
    src = "def f(x):\n    return x"
    reply = 'noise {oops} {"x": 1} then {"x": "st.integers()"}'
    outcome, client, *_ = run_synth(
        tmp_path, src, [reply], [ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)],
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert outcome.result.info.expr == "x=st.integers()"
    assert len(client.calls) == 1


def test_cache_write_failure_still_uses_in_memory_result(tmp_path, monkeypatch):
    src = "def f(x):\n    return x"
    cache_dir = tmp_path / "cache" / "strategies"

    def boom(src_path, dst_path):
        raise PermissionError("sharing violation")

    monkeypatch.setattr("seam_diff.synth.os.replace", boom)
    outcome, client, probe_fn, *_ = run_synth(
        tmp_path, src, [GOOD], [ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)],
        cache_dir=cache_dir,
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert outcome.result.info.expr == "x=st.integers()"
    assert list(cache_dir.glob("*.tmp")) == []


def test_unwritable_cache_dir_still_returns_result(tmp_path):
    src = "def f(x):\n    return x"
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    outcome, client, probe_fn, *_ = run_synth(
        tmp_path, src, [GOOD], [ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)],
        cache_dir=blocked / "strategies",
    )
    assert isinstance(outcome.result, StrategyPlan)


class RecordingClient(FakeClient):
    def __init__(self, replies):
        super().__init__(replies)
        self.max_tokens: list[int] = []

    def chat(self, messages, *, max_tokens=1024, temperature=0.0, timeout_s=60.0,
             reasoning_effort=None):
        self.max_tokens.append(max_tokens)
        return super().chat(messages, max_tokens=max_tokens, temperature=temperature,
                            timeout_s=timeout_s, reasoning_effort=reasoning_effort)


def test_reasoning_effort_and_max_tokens_are_sent_on_every_call(tmp_path):
    src = "def f(x):\n    return x"
    client = RecordingClient([GOOD, GOOD_2])
    outcome, _, probe_fn, *_ = run_synth(
        tmp_path, src, [],
        [
            ProbeResult(inputs_run=200, rejected=150, branch_pct=50.0),
            ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0),
        ],
        client=client,
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert len(client.calls) == 2
    assert client.efforts == ["none", "none"]
    assert client.max_tokens == [2048, 2048]
    assert len(probe_fn.plans) == 2


def test_reasoning_effort_follows_config(tmp_path):
    src = "def f(x):\n    return x"
    client = FakeClient([GOOD])
    pair = make_pair(src)
    ctx = make_ctx(src)
    outcome = synthesize(
        pair, ctx, {}, client=client,
        probe_fn=FakeProbe([ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)]),
        cache_dir=tmp_path / "cache" / "strategies",
        cfg=Config(synth_rounds=3, synth_reasoning_effort="low"),
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert client.efforts == ["low"]


def test_dict_literal_reply_is_accepted(tmp_path):
    src = "def f(x, y):\n    return x + y"
    for i, reply in enumerate([
        '{"x": st.integers(0, 9), "y": st.integers(0, 5)}',
        "{'x': st.integers(0, 9), 'y': st.integers(0, 5)}",
    ]):
        outcome, client, *_ = run_synth(
            tmp_path, src, [reply], [ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)],
            cache_dir=tmp_path / f"cache{i}" / "strategies",
        )
        assert isinstance(outcome.result, StrategyPlan)
        assert len(client.calls) == 1
        assert outcome.rounds[0].error is None
        assert outcome.rounds[0].exprs == {
            "x": "st.integers(0, 9)", "y": "st.integers(0, 5)",
        }
        calls = draw(outcome.result, count=20)
        assert calls and all(0 <= ca.args[0] <= 9 and 0 <= ca.args[1] <= 5 for ca in calls)


def test_empty_reply_is_fed_back_and_repaired(tmp_path):
    src = "def f(x):\n    return x"
    outcome, client, probe_fn, *_ = run_synth(
        tmp_path, src, ["", GOOD],
        [ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)],
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert len(outcome.rounds) == 2
    assert outcome.rounds[0].exprs is None
    assert outcome.rounds[0].error == "empty reply"
    assert outcome.rounds[0].probe is None
    assert outcome.rounds[1].error is None
    assert outcome.result.info.expr == "x=st.integers()"
    assert len(client.calls) == 2
    assert len(probe_fn.plans) == 1
    assert "empty reply" in client.calls[1][-1]["content"]


def test_cut_off_reply_is_fed_back_and_repaired(tmp_path):
    src = "def f(x):\n    return x"
    outcome, client, *_ = run_synth(
        tmp_path, src, ['{"x": "st.integers()"', GOOD],
        [ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)],
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert len(outcome.rounds) == 2
    assert outcome.rounds[0].error == "reply cut off"
    assert outcome.rounds[1].error is None
    assert "reply cut off" in client.calls[1][-1]["content"]


def test_fstring_and_conditional_replies_are_accepted(tmp_path):
    src = "def f(x):\n    return x"
    fstring_reply = json.dumps({
        "x": "st.builds(lambda a, b: f'{a}.{b}', st.integers(0, 9), st.integers(0, 9))",
    })
    outcome, client, *_ = run_synth(
        tmp_path, src, [fstring_reply], [ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)],
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert outcome.rounds[0].error is None
    values = [ca.args[0] for ca in draw(outcome.result, count=20)]
    assert values and all("." in v for v in values)

    conditional_reply = json.dumps({
        "x": "st.integers(0, 9).flatmap(lambda k: st.just('a') if k < 8 else st.just('b'))",
    })
    outcome2, client2, *_ = run_synth(
        tmp_path, src, [conditional_reply],
        [ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)],
        cache_dir=tmp_path / "cache2" / "strategies",
    )
    assert isinstance(outcome2.result, StrategyPlan)
    assert outcome2.rounds[0].error is None
    values2 = {ca.args[0] for ca in draw(outcome2.result, count=40)}
    assert values2 and values2 <= {"a", "b"}


def test_system_prompt_describes_allowed_syntax_and_length_limit(tmp_path):
    src = "def f(x):\n    return x"
    outcome, client, *_ = run_synth(
        tmp_path, src, [GOOD], [ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)],
    )
    assert isinstance(outcome.result, StrategyPlan)
    system = client.calls[0][0]["content"]
    assert "300 characters" in system
    assert "90%" in system
    assert "isoformat" in system
    assert "conditional" in system
    assert "f-strings" in system
    assert "Do not mix in wrong types" in system
    assert "no subscripting" not in system
    assert "no f-strings" not in system
    assert "st.<name>(...) calls and strategy methods .map, .filter, .flatmap" in system
    assert "public attributes on st" not in system
    assert ".example" not in system


def test_gather_context_skips_comments_and_imports(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    _write_files(repo, {
        "pkg/__init__.py": "",
        "pkg/calc.py": "def add(x, y):\n    return x + y\n",
        "pkg/use.py": (
            "# add is called below\n"
            "from pkg.calc import add\n"
            "import pkg.calc as add\n"
            "\n"
            "def use():\n"
            "    return add(1, 2)\n"
        ),
        "tests/test_use.py": (
            "# add tests\n"
            "from pkg.calc import add\n"
            "\n"
            "def test_add():\n"
            "    assert add(1, 2) == 3\n"
        ),
    })
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base_sha = _git(repo, "rev-parse", "HEAD")
    src = "def add(x, y):\n    return x + y"
    ctx = gather_context(repo, base_sha, make_pair(src, qualname="add", path="pkg/calc.py"))
    assert ctx.call_sites == ("pkg/use.py:6: return add(1, 2)",)
    assert ctx.test_usages == ("tests/test_use.py:5: assert add(1, 2) == 3",)

def test_deeply_nested_dict_literal_reply_does_not_crash(tmp_path):
    src = "def f(x):\n    return x"
    for i, reply in enumerate([
        '{"x": ' + "+" * 1500 + "1}",
        "{'x': " + "1 if True else " * 1500 + "0}",
    ]):
        outcome, client, probe_fn, *_ = run_synth(
            tmp_path=tmp_path, old_src=src, replies=[reply, GOOD],
            probe_results=[ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)],
            cache_dir=tmp_path / f"cache{i}" / "strategies",
        )
        assert isinstance(outcome.result, StrategyPlan)
        assert len(outcome.rounds) == 2
        assert outcome.rounds[0].error is not None
        assert outcome.rounds[0].exprs is None
        assert outcome.rounds[1].error is None
        assert outcome.result.info.expr == "x=st.integers()"


def test_deeply_nested_json_reply_is_parse_failure(tmp_path):
    from seam_diff.synth import _parse_reply

    reply = '{"x": ' + "[" * 1500 + "]" * 1500 + "}"
    data, error = _parse_reply(reply, ["x"], {})
    assert data is None
    assert error is not None
    outcome, client, probe_fn, *_ = run_synth(
        tmp_path=tmp_path, old_src="def f(x):\n    return x", replies=[reply, GOOD],
        probe_results=[ProbeResult(inputs_run=200, rejected=0, branch_pct=100.0)],
    )
    assert isinstance(outcome.result, StrategyPlan)
    assert len(outcome.rounds) == 2
    assert outcome.rounds[0].error is not None
    assert outcome.rounds[0].exprs is None
    assert outcome.rounds[1].error is None
    assert outcome.result.info.expr == "x=st.integers()"
