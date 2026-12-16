"""Shared data shapes. PLAN section 3.5, PRD sections 6 and 7. Owned by the orchestrator.

Every module exchanges these types. Do not add fields without updating docs/CONTRACTS.md.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal

TOOL_VERSION = "0.1.0"
SCHEMA = "seam/v1"
DISCLAIMER = (
    "NO DIVERGENCE FOUND means these inputs found no difference. "
    "It is not proof of equivalence."
)


class Verdict(str, Enum):
    DIVERGENCE = "DIVERGENCE"
    NO_DIVERGENCE_FOUND = "NO_DIVERGENCE_FOUND"
    UNVERIFIABLE = "UNVERIFIABLE"


class Reason(str, Enum):
    IO_STATIC = "io_static"
    IO_OBSERVED = "io_observed"
    TIME_OR_RANDOM = "time_or_random"
    GLOBAL_STATE = "global_state"
    NEEDS_RECEIVER = "needs_receiver"
    NONDETERMINISTIC = "nondeterministic"
    SIGNATURE_CHANGED = "signature_changed"
    NO_STRATEGY = "no_strategy"
    INSUFFICIENT_INPUTS = "insufficient_inputs"
    IMPORT_FAILED = "import_failed"
    BUDGET_EXHAUSTED = "budget_exhausted"


REASON_TEXT: dict[Reason, str] = {
    Reason.IO_STATIC: "Calls file, network, or process APIs.",
    Reason.IO_OBSERVED: "Did IO while running.",
    Reason.TIME_OR_RANDOM: "Reads the clock or unseeded randomness.",
    Reason.GLOBAL_STATE: "Reads or writes module or global state.",
    Reason.NEEDS_RECEIVER: "A method that needs an object instance (not supported yet).",
    Reason.NONDETERMINISTIC: "Gave different results on identical inputs.",
    Reason.SIGNATURE_CHANGED: "The call signature changed incompatibly.",
    Reason.NO_STRATEGY: "Could not generate valid inputs.",
    Reason.INSUFFICIENT_INPUTS: "Fewer than 100 valid inputs ran.",
    Reason.IMPORT_FAILED: "The module failed to import on base or head.",
    Reason.BUDGET_EXHAUSTED: "Not run within the time budget.",
}

PairStatus = Literal["modified", "moved", "new", "deleted", "skipped"]
SignatureCompat = Literal["same", "compatible", "breaking"]
CallableKind = Literal["function", "staticmethod", "method", "async"]
ObservationKind = Literal["return", "raise", "timeout", "crash", "io"]
DivergenceField = Literal["kind", "exc_type", "message", "value", "mutation"]
Side = Literal["old", "new"]


@dataclass(frozen=True)
class Span:
    """1-based inclusive line range of a def, from its first decorator to end_lineno."""

    start: int
    end: int


@dataclass(frozen=True)
class FunctionPair:
    id: str  # "<posix path>::<qualname>", path is the head path (base path when deleted)
    path: str
    old_path: str | None
    qualname: str
    old_src: str | None
    new_src: str | None
    old_span: Span | None
    new_span: Span | None
    status: PairStatus
    signature_compat: SignatureCompat | None  # None when either side is missing
    callable_kind: CallableKind
    complexity: int  # cyclomatic complexity of the head version (base when deleted)
    queued_via: str | None = None  # changed private helper that caused an unchanged caller to be queued


@dataclass(frozen=True)
class PurityFlag:
    code: Reason  # one of IO_STATIC, TIME_OR_RANDOM, GLOBAL_STATE
    side: Side
    line: int  # absolute line number in that side's file
    detail: str  # short text such as "calls open()"


@dataclass(frozen=True)
class PurityReport:
    static_flags: tuple[PurityFlag, ...] = ()
    dynamic_flags: tuple[str, ...] = ()  # audit event names seen at run time
    override: bool = False  # function listed in config `pure`
    pure: bool = True  # False when a flag applies (static flags are ignored under override)


@dataclass(frozen=True)
class Strategy:
    source: Literal["from_type", "override", "mixed", "model"]
    expr: str  # human-readable, e.g. "s=st.text(max_size=20), n=st.integers()"
    model: str | None = None
    rounds: int = 0
    rejection_rate: float | None = None
    cache_key: str | None = None


@dataclass(frozen=True)
class Observation:
    kind: ObservationKind
    value_nf: Any = None  # normalized form of the return value, see docs/CONTRACTS.md
    value_repr: str | None = None
    exc_type: str | None = None  # qualified name, e.g. "builtins.ValueError"
    exc_msg: str | None = None
    mutated_nf: Any = None  # normalized form of the post-call (args, kwargs)
    mutated_repr: str | None = None
    io_event: str | None = None  # audit event name when kind == "io"
    duration_ms: float = 0.0


@dataclass(frozen=True)
class Divergence:
    args_repr: tuple[str, ...]
    kwargs_repr: dict[str, str]
    args_encoded: Any  # seam_diff.codec.encode((args, kwargs)), or None when not encodable
    field: DivergenceField
    old: Observation
    new: Observation
    shrunk: bool


@dataclass(frozen=True)
class UnreachedBranch:
    line: int
    cond: str


@dataclass(frozen=True)
class Coverage:
    old_branch_pct: float | None
    new_branch_pct: float | None
    old_unreached: tuple[UnreachedBranch, ...] = ()
    tests_branch_pct: float | None = None


@dataclass(frozen=True)
class ScalingPoint:
    size: int
    old_peak_mem_bytes: int
    new_peak_mem_bytes: int
    old_cpu_us: float
    new_cpu_us: float
    old_opcodes: int | None = None
    new_opcodes: int | None = None


@dataclass(frozen=True)
class ScalingProbe:
    param: str
    sizes: tuple[int, ...]
    points: tuple[ScalingPoint, ...]
    old_cpu_growth: float | None = None
    new_cpu_growth: float | None = None
    old_mem_growth: float | None = None
    new_mem_growth: float | None = None
    scaling_regression: bool = False
    old_opcode_growth: float | None = None
    new_opcode_growth: float | None = None
    old_class: str | None = None
    new_class: str | None = None
    old_r_squared: float | None = None
    new_r_squared: float | None = None
    fit_metric: str | None = None


@dataclass(frozen=True)
class ResourceProfile:
    samples_profiled: int
    old_peak_mem_bytes: int
    new_peak_mem_bytes: int
    mem_ratio: float | None
    mem_regression: bool
    old_cpu_median_us: float
    new_cpu_median_us: float
    cpu_ratio: float | None
    cpu_regression: bool
    old_cpu_iqr_us: float | None = None
    new_cpu_iqr_us: float | None = None
    old_opcodes: int | None = None
    new_opcodes: int | None = None
    opcode_ratio: float | None = None
    opcode_regression: bool = False
    scaling: ScalingProbe | None = None
    note: str | None = None

    @property
    def has_regression(self) -> bool:
        return (
            self.mem_regression
            or self.cpu_regression
            or self.opcode_regression
            or (self.scaling is not None and self.scaling.scaling_regression)
        )


@dataclass(frozen=True)
class FunctionResult:
    pair: FunctionPair
    verdict: Verdict | None  # None only for status "skipped" and "new"
    reason: Reason | None = None  # set only for UNVERIFIABLE
    detail: str | None = None  # plain-text elaboration of the reason
    inputs_run: int = 0
    inputs_rejected: int = 0
    inconclusive: int = 0
    coverage: Coverage | None = None
    strategy: Strategy | None = None
    divergence: Divergence | None = None
    purity: PurityReport | None = None
    resources: ResourceProfile | None = None
    repro: str | None = None
    elapsed_s: float = 0.0


@dataclass(frozen=True)
class Config:
    max_examples: int = 500
    time_budget_s: float = 20.0
    job_budget_s: float = 600.0
    timeout_s: float = 2.0
    float_tol: float | None = None
    compare_messages: bool = False
    fail_on_divergence: bool = False
    always: bool = False
    install: str | None = None
    pure: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    strategies: dict[str, dict[str, str]] = field(default_factory=dict)  # id -> param -> expr
    max_functions: int = 15
    self_check_inputs: int = 50
    shrink_cap_s: float = 15.0
    min_inputs: int = 100
    synthesis: bool = True  # ask the fast model for a strategy when annotations do not give one
    fast_model: str | None = None  # None means seam_diff.config.FAST_MODEL (or SEAM_FAST_MODEL)
    synth_rounds: int = 3  # repair rounds after round 0
    probe_examples: int = 200
    synth_reasoning_effort: str | None = "none"  # sent to the router; see docs/CONTRACTS.md 11.1
    cache_dir: str = ".seam-cache"  # relative to the repo root
    profile_resources: bool = True
    mem_regression_ratio: float = 3.0
    cpu_regression_ratio: float = 5.0
    opcode_regression_ratio: float = 5.0
    min_mem_delta_bytes: int = 65536
    min_cpu_us: float = 500.0
    min_opcodes: int = 500
    fail_on_resource_regression: bool = False
    profile_budget_s: float = 3.0
    worker_sandbox: bool = True
    worker_mem_limit_mb: int = 1024

    def public(self) -> dict[str, Any]:
        """The config subset written into receipt.json."""
        return {
            "max_examples": self.max_examples,
            "time_budget_s": self.time_budget_s,
            "timeout_s": self.timeout_s,
            "float_tol": self.float_tol,
            "compare_messages": self.compare_messages,
        }


@dataclass(frozen=True)
class Receipt:
    repo: str
    base_sha: str
    head_sha: str
    seed: int
    config: Config
    results: tuple[FunctionResult, ...]
    started_at: str  # ISO 8601 UTC, excluded from determinism checks
    elapsed_s: float  # excluded from determinism checks
    schema: str = SCHEMA
    tool_version: str = TOOL_VERSION

    @property
    def totals(self) -> dict[str, int]:
        verdicts = [r.verdict for r in self.results]
        return {
            "divergence": verdicts.count(Verdict.DIVERGENCE),
            "no_divergence_found": verdicts.count(Verdict.NO_DIVERGENCE_FOUND),
            "unverifiable": verdicts.count(Verdict.UNVERIFIABLE),
            "skipped": sum(1 for r in self.results if r.pair.status == "skipped"),
        }


def module_name(path: str) -> str:
    """Import name for a repo-relative posix path: "src/pkg/mod.py" -> "pkg.mod"."""
    p = path[:-3] if path.endswith(".py") else path
    if p.startswith("src/"):
        p = p[4:]
    if p.endswith("/__init__"):
        p = p[: -len("/__init__")]
    return p.replace("/", ".")
