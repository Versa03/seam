# Seam

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](pyproject.toml)
[![Live Demo](https://img.shields.io/badge/demo-versa03.github.io%2Fseam-f59e0b.svg)](https://versa03.github.io/seam/)

Differential fuzzing receipts for Python refactor pull requests. [Try the live demo](https://versa03.github.io/seam/).

Seam checks refactor PRs that claim "no behavior change". For every changed Python function between two git refs, it runs the old and new versions side by side on generated inputs and writes a structured receipt (`receipt.json` and `receipt.md`).

## Verdicts

Every checked function receives exactly one of three verdicts:

- `DIVERGENCE`: a minimized counterexample, both observations, a local `seam repro` command, and a copy-pasteable `pytest` snippet pinning the old behavior.
- `NO DIVERGENCE FOUND`: the number of inputs run, branch coverage on old and new code, any unreached branches, and optional advisory resource profiling (peak memory via `tracemalloc`, median CPU time, and empirical scaling observations across 3 fixed input sizes).
- `UNVERIFIABLE`: an explicit reason code explaining why Seam could not check the function (`io_static`, `io_observed`, `time_or_random`, `global_state`, `needs_receiver`, `nondeterministic`, `signature_changed`, `no_strategy`, `insufficient_inputs`, `import_failed`, `budget_exhausted`).

Functions whose AST did not change (comments, docstrings, or formatting only) receive the status `SKIPPED`.

> NO DIVERGENCE FOUND means these inputs found no difference. It is not proof of equivalence.

## Example receipt

```markdown
<!-- seam:v1 -->
## Behavior Receipt · `abc1234` → `def5678`

**1 divergence** · 1 no divergence found · 1 unverifiable · 0 skipped · 4 s

| Function | Verdict | Inputs | Branch cov (old→new) |
|---|---|---|---|
| `textkit/slug.py::slugify` | 🔴 DIVERGENCE | 137 | 88% → 91% |
| `textkit/io.py::save_words` | ⚪ UNVERIFIABLE: Calls file, network, or process APIs. | | |
| `textkit/slug.py::initials` | 🟢 NO DIVERGENCE FOUND | 500 | 94% → 94% |
```

## Installation

Requires Python 3.11 or newer and `git`. Runtime dependencies are `hypothesis` and `coverage` only.

```bash
pip install "git+https://github.com/Versa03/seam.git"
```

For local development with `uv`:

```bash
uv venv
uv pip install -e ".[dev]"
pytest
```

## Quickstart

Run Seam between two git refs in any Python repository:

```bash
seam check --base HEAD~1 --head HEAD --seed 1729
```

This writes `receipt.json` and `receipt.md` to `--out` (default `.`) and prints a summary table.

Reproduce a recorded divergence locally:

```bash
seam repro --receipt receipt.json --fn path/to/mod.py::func
```

Exit codes:

- `seam check`: `0` no divergence, `1` at least one `DIVERGENCE`, `2` tool error.
- `seam repro`: `1` divergence reproduces, `0` divergence did not reproduce, `2` tool error.

## How it works

1. **AST pairing**: diffs `base..head` with rename detection, ignoring comments, docstrings, and formatting.
2. **Purity gate**: static AST scan (one level into same-module helpers) plus a `sys.addaudithook` dynamic guard in worker subprocesses.
3. **Strategy synthesis**: uses user overrides first, then `st.from_type` on type annotations, then optional coverage-guided LLM strategy synthesis (with `FIREWORKS_API_KEY`, AST-validated and resource-bounded) cached under `.seam-cache/strategies/`.
4. **Isolated differential workers**: runs old and new code in separate git worktrees and persistent worker subprocesses with deterministic `PYTHONHASHSEED`, per-call timeouts, and parent-death watchdogs.
5. **Nondeterminism self-check**: compares `old` against `old` across separate hash seeds before differential fuzzing.
6. **Comparison and shrinking**: compares outcome kind, exception type, return value (with exact float/NaN semantics or `float_tol`), and post-call argument mutation, then shrinks counterexamples with Hypothesis.
7. **Deterministic resource profiling (advisory)**: for functions with `NO DIVERGENCE FOUND`, runs a separate `profile` worker op (after coverage tracing stops) on the largest observed inputs plus a 3-size empirical scaling probe (`64 -> 256 -> 1024` for collections/strings/bytes, `16 -> 64 -> 256` for positive integers). Peak memory (`tracemalloc`) runs isolated from CPU timing (`process_time_ns` on Linux/macOS, `perf_counter_ns` on Windows) so neither distorts the other. Behavioral verdicts are never altered; resource regressions are advisory unless `fail_on_resource_regression = true` is enabled.

## Configuration

Add an optional `seam.toml` at your repository root:

```toml
max_examples = 500
time_budget_s = 20.0
timeout_s = 2.0
fail_on_divergence = false
profile_resources = true
mem_regression_ratio = 3.0
cpu_regression_ratio = 5.0
min_mem_delta_bytes = 65536
min_cpu_us = 500.0
fail_on_resource_regression = false
always = false
pure = ["pkg/mod.py::known_pure_fn"]
exclude = ["tests/*"]

[strategies."pkg/mod.py::custom_fn"]
x = "st.integers(min_value=0, max_value=100)"
```

Unknown keys fail fast.

## GitHub Action (two-workflow security model)

Seam splits CI into two workflows so untrusted PR code never runs with write tokens:

1. **Workflow A (`pull_request`, read-only `contents: read`)**: checks trigger rules (`refactor` label, `refactor:` or `chore(refactor)` title prefix, or `always = true`), runs `seam check`, and uploads `receipt.json` as an artifact. On fork PRs without `FIREWORKS_API_KEY`, Seam falls back to `st.from_type`, overrides, and cached strategies.
2. **Workflow B (`workflow_run`, `pull-requests: write`, `checks: write`)**: downloads the artifact without checking out or running PR code, strictly validates `receipt.json`, renders Markdown, upserts the sticky PR comment (`<!-- seam:v1 -->`), and posts a check run.

## Limitations

- Python only (3.11+). Module-level functions and `@staticmethod`s only; instance methods report `UNVERIFIABLE(needs_receiver)` and `async def` functions report `UNVERIFIABLE(no_strategy)`.
- Resource profiling reports empirical peak memory (`tracemalloc`), median CPU time, and 3-size scaling observations; it is not a formal Big-O complexity proof, and CPU timings vary with host load (while `peak_mem_bytes` stays deterministic for a fixed seed).
- Dynamic `sys.addaudithook` detects accidental IO; it is not a security sandbox. Isolation comes from the CI runner and the two-workflow split.
- `seam repro` replays JSON-encodable builtin argument types; divergences on types such as `Decimal`, `Fraction`, or `datetime` print the recorded call and observations instead of auto-replaying.

## Prior work

Differential testing of refactors builds on earlier research and tooling:

- arXiv 2602.15761 studies differential fuzzing of LLM-generated refactors.
- DIFUZZI applies differential fuzzing across program versions.
- Prefactory checks refactorings for behavior preservation.

Seam focuses on the pull-request review workflow: sticky PR receipts, an explicit `UNVERIFIABLE` taxonomy, coverage-guided strategy repair, and one-command local reproduction.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE).
