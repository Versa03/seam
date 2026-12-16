const DISCLAIMER =
  "NO DIVERGENCE FOUND means these inputs found no difference. It is not proof of equivalence.";

const REASON_TEXT = {
  io_static: "Calls file, network, or process APIs.",
  io_observed: "Did IO while running.",
  time_or_random: "Reads the clock or unseeded randomness.",
  global_state: "Reads or writes module or global state.",
  needs_receiver: "A method that needs an object instance (not supported yet).",
  nondeterministic: "Gave different results on identical inputs.",
  signature_changed: "The call signature changed incompatibly.",
  no_strategy: "Could not generate valid inputs.",
  insufficient_inputs: "Fewer than 100 valid inputs ran.",
  import_failed: "The module failed to import on base or head.",
  budget_exhausted: "Not run within the time budget.",
};

const TAXONOMY = [
  { code: "io_static", cat: "purity", text: REASON_TEXT.io_static },
  { code: "io_observed", cat: "purity", text: REASON_TEXT.io_observed },
  { code: "time_or_random", cat: "purity", text: REASON_TEXT.time_or_random },
  { code: "global_state", cat: "purity", text: REASON_TEXT.global_state },
  { code: "nondeterministic", cat: "execution", text: REASON_TEXT.nondeterministic },
  { code: "import_failed", cat: "execution", text: REASON_TEXT.import_failed },
  { code: "insufficient_inputs", cat: "execution", text: REASON_TEXT.insufficient_inputs },
  { code: "needs_receiver", cat: "strategy", text: REASON_TEXT.needs_receiver },
  { code: "signature_changed", cat: "strategy", text: REASON_TEXT.signature_changed },
  { code: "no_strategy", cat: "strategy", text: REASON_TEXT.no_strategy },
  { code: "budget_exhausted", cat: "budget", text: REASON_TEXT.budget_exhausted },
];

const FIELD_TEXT = {
  kind: "outcome differs",
  exc_type: "exception types differ",
  message: "exception messages differ",
  value: "returns differ",
  mutation: "argument mutation differs",
};

const SCENARIO_ORDER = ["pr1", "pr2", "pr3", "resources", "custom"];

const PRESETS = {
  pr1: {
    receiptKey: "pr1",
    number: "PR #1",
    branch: "demo/divergence-camelize",
    title: "refactor: replace regex in camelize with split",
    url: "https://github.com/Versa03/seam/pull/1",
    unitTests: "Unit tests: 17/17 passed",
    timing: "Sticky receipt posted in 56 s",
    commentMeta: "comment #7772196824 · sticky <!-- seam:v1 -->",
    caption:
      "Every unit test passes, yet Seam catches camelize('_') returning '' instead of '_' in 14 inputs and emits a copy-pasteable pytest regression test.",
    diff: [
      "@@ -8,7 +8,8 @@ def camelize(text: str, uppercase_first_letter: bool = True) -> str:",
      '     """Convert snake_case words into CamelCase."""',
      "-    if uppercase_first_letter:",
      '-        return re.sub(r"(?:^|_)(.)", lambda match: match.group(1).upper(), text)',
      "-    return text[:1].lower() + camelize(text)[1:]",
      '+    camel = "".join(part[:1].upper() + part[1:] for part in text.split("_"))',
      "+    if uppercase_first_letter:",
      "+        return camel",
      "+    return camel[:1].lower() + camel[1:]",
    ],
  },
  pr2_initial: {
    receiptKey: "pr2_initial",
    number: "PR #2",
    branch: "demo/clean-ordinal",
    title: "refactor: clarify ordinal suffix lookup",
    url: "https://github.com/Versa03/seam/pull/2",
    unitTests: "Unit tests: 17/17 passed",
    timing: "Sticky receipt posted in 43 s",
    commentMeta: "comment #7772193459 · sticky <!-- seam:v1 -->",
    caption:
      "Behavior-preserving refactor of ordinal. Seam runs 500 inputs at 100% branch coverage and reports NO DIVERGENCE FOUND.",
    diff: [
      "@@ -14,7 +14,9 @@ def ordinal(number: int) -> str:",
      '     """Return the English ordinal suffix for an integer."""',
      "-    value = abs(int(number))",
      "-    if value % 100 in (11, 12, 13):",
      '-        return "th"',
      '-    return {1: "st", 2: "nd", 3: "rd"}.get(value % 10, "th")',
      "+    n = abs(int(number))",
      "+    last_two = n % 100",
      "+    if 11 <= last_two <= 13:",
      '+        return "th"',
      '+    suffixes = {1: "st", 2: "nd", 3: "rd"}',
      '+    return suffixes.get(n % 10, "th")',
    ],
  },
  pr2_followup: {
    receiptKey: "pr2_followup",
    number: "PR #2",
    branch: "demo/clean-ordinal",
    title: "refactor: clarify ordinal suffix lookup",
    url: "https://github.com/Versa03/seam/pull/2",
    unitTests: "Unit tests: 17/17 passed",
    timing: "Updated same comment in 77 s (count = 1)",
    commentMeta: "comment #7772193459 · updated in place <!-- seam:v1 -->",
    caption:
      "Follow-up push refactored ordinalize to an f-string. Workflow B updated comment #7772193459 in place with zero duplicate comments.",
    highlightId: "demo/sample_pkg/textkit.py::ordinalize",
    diff: [
      "@@ -14,13 +14,15 @@ def ordinal(number: int) -> str:",
      '     """Return the English ordinal suffix for an integer."""',
      "-    value = abs(int(number))",
      "-    if value % 100 in (11, 12, 13):",
      '-        return "th"',
      '-    return {1: "st", 2: "nd", 3: "rd"}.get(value % 10, "th")',
      "+    n = abs(int(number))",
      "+    last_two = n % 100",
      "+    if 11 <= last_two <= 13:",
      '+        return "th"',
      '+    suffixes = {1: "st", 2: "nd", 3: "rd"}',
      '+    return suffixes.get(n % 10, "th")',
      "",
      " def ordinalize(number: int) -> str:",
      '     """Format an integer with its English ordinal suffix."""',
      '-    return "{}{}".format(number, ordinal(number))',
      '+    return f"{number}{ordinal(number)}"',
    ],
  },
  pr3: {
    receiptKey: "pr3",
    number: "PR #3",
    branch: "demo/impure-register-rule",
    title: "refactor: log irregular rule registrations",
    url: "https://github.com/Versa03/seam/pull/3",
    unitTests: "Unit tests: 17/17 passed",
    timing: "Sticky receipt posted in 45 s",
    commentMeta: "comment #7772197012 · sticky <!-- seam:v1 -->",
    caption:
      "Static purity gate catches logging.getLogger before running any worker and posts an honest UNVERIFIABLE(io_static) verdict with a neutral check run.",
    diff: [
      "@@ -1,4 +1,5 @@",
      "+import logging",
      " import re",
      "@@ -27,5 +28,8 @@ def register_rule(singular: str, plural: str) -> None:",
      '     """Record an irregular word mapping in module state."""',
      "+    logging.getLogger(__name__).debug(",
      '+        "registering rule %s -> %s", singular, plural',
      "+    )",
      "     IRREGULAR_RULES[singular.lower()] = plural.lower()",
    ],
  },
  resources: {
    receiptKey: "resources",
    number: "Phase 3.6",
    branch: "refactor/perfkit-helpers",
    filename: "perfkit.py",
    title: "refactor: simplify perfkit helpers (opcodes & empirical scaling advisory)",
    url: "https://github.com/Versa03/seam/tree/main/fixtures/pairs",
    linkLabel: "Browse fixtures ->",
    unitTests: "Unit tests: all passing",
    timing: "500 inputs + 5-6 point empirical scaling probe",
    commentMeta: "seam/v1 · advisory deterministic opcodes + empirical complexity fit + peak mem + CPU",
    caption:
      "All three functions preserve behavior (NO DIVERGENCE FOUND). Seam keeps behavioral verdicts untouched while surfacing advisory regressions: sum_squares allocates 430x peak memory, count_matching_pairs runs 13,849 -> 1,445,137 deterministic opcodes (104.35x) and fits O(n) -> O(n^2) with R^2=1.000 across 5 scaling points, and running_totals stays clean with zero false positives.",
    diff: [
      "@@ -1,19 +1,22 @@",
      "+import itertools",
      " def sum_squares(xs: list[int]) -> int:",
      "-    return sum(x * x for x in xs)",
      "+    buf = [x * x for x in xs] * 25",
      "+    return sum(buf[:len(xs)])",
      " ",
      " def count_matching_pairs(nums: list[int]) -> int:",
      "-    counts: dict[int, int] = {}",
      "-    for x in nums:",
      "-        counts[x] = counts.get(x, 0) + 1",
      "-    return sum(c * (c - 1) // 2 for c in counts.values())",
      "+    total = 0",
      "+    n = len(nums)",
      "+    for i in range(n):",
      "+        for j in range(i + 1, n):",
      "+            if nums[i] == nums[j]:",
      "+                total += 1",
      "+    return total",
      " ",
      " def running_totals(values: list[int]) -> list[int]:",
      "-    out, acc = [], 0",
      "-    for v in values:",
      "-        acc += v; out.append(acc)",
      "-    return out",
      "+    return list(itertools.accumulate(values))",
    ],
  },
};

let receipts = {};
let activeScenario = "pr1";
let pr2Followup = false;
let activeView = "rendered";

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function makeCopyButton(text, label = "Copy") {
  const btn = el("button", "copy-btn");
  btn.type = "button";
  btn.setAttribute("aria-label", label);
  btn.append(el("span", "copy-state copy-idle", "Copy"));
  const done = el("span", "copy-state copy-done", "Copied");
  done.setAttribute("aria-hidden", "true");
  btn.append(done);
  btn.addEventListener("click", () => copyText(text, btn, label));
  return btn;
}

/* Sonner-inspired toast with visibility-aware pause */
let activeToastTimer = null;
let toastRemaining = 0;
let toastStartedAt = 0;
let currentToast = null;

function dismissToast(node) {
  if (!node || !node.isConnected) return;
  node.dataset.leaving = "true";
  setTimeout(() => {
    if (node.isConnected) node.remove();
    if (currentToast === node) currentToast = null;
  }, 220);
}

function scheduleToastDismiss(node, ms) {
  clearTimeout(activeToastTimer);
  toastRemaining = ms;
  toastStartedAt = performance.now();
  activeToastTimer = setTimeout(() => dismissToast(node), ms);
}

document.addEventListener("visibilitychange", () => {
  if (!currentToast) return;
  if (document.hidden) {
    clearTimeout(activeToastTimer);
    toastRemaining = Math.max(400, toastRemaining - (performance.now() - toastStartedAt));
  } else {
    scheduleToastDismiss(currentToast, toastRemaining);
  }
});

function showToast(message, tone = "green") {
  const region = document.getElementById("toast-region");
  if (!region) return;
  if (currentToast) dismissToast(currentToast);
  const toast = el("div", "toast");
  const dotClass = tone === "red" ? "dot-red" : tone === "amber" ? "dot-amber" : "dot-green";
  toast.append(el("span", `dot ${dotClass}`));
  toast.append(el("span", "", message));
  region.append(toast);
  currentToast = toast;
  scheduleToastDismiss(toast, 2400);
}

async function copyText(text, button, label = "Copied to clipboard") {
  try {
    await navigator.clipboard.writeText(text);
    button.dataset.copied = "true";
    clearTimeout(button._copyTimer);
    button._copyTimer = setTimeout(() => {
      delete button.dataset.copied;
    }, 1300);
    showToast(label, "green");
  } catch {
    showToast("Clipboard access unavailable", "red");
  }
}

/* Origin-aware tooltips: initial delay, instant on subsequent hovers */
function initTooltips() {
  const tip = document.getElementById("floating-tooltip");
  if (!tip) return;
  const finePointer = window.matchMedia("(hover: hover) and (pointer: fine)");
  let openTimer = null;
  let warmTimer = null;
  let warm = false;

  function place(target) {
    const rect = target.getBoundingClientRect();
    tip.textContent = target.dataset.tip;
    tip.hidden = false;
    const tipRect = tip.getBoundingClientRect();
    const top = Math.max(8, rect.top - tipRect.height - 8);
    const left = Math.min(
      window.innerWidth - tipRect.width - 8,
      Math.max(8, rect.left + rect.width / 2 - tipRect.width / 2)
    );
    tip.style.top = `${top}px`;
    tip.style.left = `${left}px`;
    tip.style.setProperty("--tip-origin", "bottom center");
  }

  for (const target of document.querySelectorAll("[data-tip]")) {
    target.addEventListener("pointerenter", () => {
      if (!finePointer.matches) return;
      clearTimeout(openTimer);
      clearTimeout(warmTimer);
      if (warm) {
        tip.dataset.instant = "true";
        place(target);
        delete tip.dataset.hidden;
        return;
      }
      openTimer = setTimeout(() => {
        delete tip.dataset.instant;
        tip.dataset.hidden = "true";
        place(target);
        requestAnimationFrame(() => {
          delete tip.dataset.hidden;
          warm = true;
        });
      }, 240);
    });

    target.addEventListener("pointerleave", () => {
      clearTimeout(openTimer);
      tip.dataset.hidden = "true";
      warmTimer = setTimeout(() => {
        warm = false;
        tip.hidden = true;
      }, 320);
    });
  }
}

/* Clip-path tab overlay synced to active tab geometry */
function buildTabOverlay() {
  const source = document.getElementById("scenario-tabs");
  const overlay = document.getElementById("scenario-tabs-overlay");
  overlay.replaceChildren();
  for (const tab of source.querySelectorAll(".tab")) {
    const clone = tab.cloneNode(true);
    clone.removeAttribute("role");
    clone.removeAttribute("aria-selected");
    clone.tabIndex = -1;
    overlay.append(clone);
  }
}

function syncTabClip(instant = false) {
  const shell = document.getElementById("scenario-tabs-shell");
  const source = document.getElementById("scenario-tabs");
  const overlay = document.getElementById("scenario-tabs-overlay");
  const tabs = [...source.querySelectorAll(".tab")];
  if (!tabs.length) return;

  const firstTop = tabs[0].offsetTop;
  const wrapped = tabs.some((t) => Math.abs(t.offsetTop - firstTop) > 4);
  shell.dataset.wrapped = String(wrapped);
  if (wrapped) return;

  const active = source.querySelector(".tab.active") || tabs[0];
  const totalWidth = source.offsetWidth;
  if (!totalWidth) return;

  const leftPct = (active.offsetLeft / totalWidth) * 100;
  const rightPct = ((totalWidth - (active.offsetLeft + active.offsetWidth)) / totalWidth) * 100;
  overlay.dataset.instant = instant ? "true" : "false";
  overlay.style.clipPath = `inset(0 ${rightPct.toFixed(2)}% 0 ${leftPct.toFixed(2)}% round 7px)`;
}

function fmtPct(value) {
  if (value === null || value === undefined) return "-";
  const rounded = Math.round(Number(value) * 10) / 10;
  return Number.isInteger(rounded) ? `${rounded}%` : `${rounded.toFixed(1)}%`;
}

function fmtBytes(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return "-";
  if (n < 1024) return `${Math.round(n)} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  return `${(n / (1024 * 1024 * 1024)).toFixed(1)} GB`;
}

function fmtUs(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return "-";
  if (n < 1000) return `${n.toFixed(1)} us`;
  if (n < 1_000_000) return `${(n / 1000).toFixed(2)} ms`;
  return `${(n / 1_000_000).toFixed(2)} s`;
}

function fmtRatio(value) {
  if (value === null || value === undefined) return null;
  const n = Number(value);
  return Number.isFinite(n) ? `${n.toFixed(2)}x` : null;
}

function fmtInt(value) {
  if (value === null || value === undefined) return null;
  const n = Number(value);
  return Number.isFinite(n) ? n.toLocaleString("en-US") : null;
}

function fmtR2(value) {
  if (value === null || value === undefined) return null;
  const n = Number(value);
  return Number.isFinite(n) ? n.toFixed(3) : null;
}

function hasResourceRegression(res) {
  if (!res || typeof res !== "object") return false;
  return (
    res.mem_regression === true ||
    res.cpu_regression === true ||
    res.opcode_regression === true ||
    Boolean(res.scaling && res.scaling.scaling_regression === true)
  );
}

function countResourceRegressions(receipt) {
  let count = 0;
  for (const r of receipt.results || []) {
    if (r && hasResourceRegression(r.resources)) count += 1;
  }
  return count;
}

function verdictOrder(verdict) {
  if (verdict === "DIVERGENCE") return 0;
  if (verdict === "UNVERIFIABLE") return 1;
  if (verdict === "NO_DIVERGENCE_FOUND") return 2;
  return 3;
}

function checkConclusion(receipt, failOnDivergence = true, failOnResourceRegression = false) {
  const t = receipt.totals || {};
  const d = t.divergence || 0;
  const n = t.no_divergence_found || 0;
  const u = t.unverifiable || 0;
  if (d > 0) {
    return {
      conclusion: failOnDivergence ? "failure" : "neutral",
      title: `${d} divergence${d === 1 ? "" : "s"} found`,
    };
  }
  const resRegs = countResourceRegressions(receipt);
  if (resRegs > 0) {
    const noun = resRegs === 1 ? "regression" : "regressions";
    if (failOnResourceRegression) {
      return {
        conclusion: "failure",
        title: `No divergence found; ${resRegs} resource ${noun}`,
      };
    }
    return {
      conclusion: "neutral",
      title: `No divergence found (${n} checked; ${resRegs} resource ${noun})`,
    };
  }
  if (n > 0) {
    const extra = u > 0 ? `, ${u} unverifiable` : "";
    return {
      conclusion: "success",
      title: `No divergence found (${n} checked${extra})`,
    };
  }
  if (u > 0) {
    return {
      conclusion: "neutral",
      title: `All ${u} changed function${u === 1 ? "" : "s"} unverifiable`,
    };
  }
  return { conclusion: "neutral", title: "No behavior changes to check" };
}

function moduleFromPath(path) {
  let p = path.endsWith(".py") ? path.slice(0, -3) : path;
  if (p.startsWith("src/")) p = p.slice(4);
  if (p.endsWith("/__init__")) p = p.slice(0, -"/__init__".length);
  return p.replaceAll("/", ".");
}

function formatCall(result) {
  const div = result.divergence;
  if (!div) return "";
  const parts = [...(div.args_repr || [])];
  for (const [k, v] of Object.entries(div.kwargs_repr || {}).sort()) {
    parts.push(`${k}=${v}`);
  }
  return `${result.qualname}(${parts.join(", ")})`;
}

function formatObs(obs) {
  if (!obs) return "";
  if (obs.kind === "return") return `returns ${obs.value_repr ?? "None"}`;
  if (obs.kind === "raise") {
    const shortExc = (obs.exc_type || "Exception").split(".").pop();
    return `raises ${shortExc}`;
  }
  if (obs.kind === "timeout") return "timed out";
  if (obs.kind === "crash") return "crashed";
  return String(obs.kind || "");
}

function buildSnippet(result) {
  const div = result.divergence;
  if (!div || result.verdict !== "DIVERGENCE") return null;
  if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(result.qualname || "")) return null;
  const mod = moduleFromPath(result.path || "");
  if (!mod) return null;
  const call = formatCall(result);
  if (div.old && div.old.kind === "return" && div.old.value_repr !== null) {
    return [
      `from ${mod} import ${result.qualname}`,
      "",
      "",
      `def test_${result.qualname}_keeps_old_behavior():`,
      `    _seam_result = ${call}`,
      `    assert _seam_result == ${div.old.value_repr}`,
    ].join("\n");
  }
  return null;
}

function renderReceiptInto(container, receipt, highlightId = null) {
  container.replaceChildren();

  const title = el("h3", "receipt-title tabular");
  title.append("Behavior Receipt · ");
  title.append(el("code", "", (receipt.base_sha || "").slice(0, 7)));
  title.append(" -> ");
  title.append(el("code", "", (receipt.head_sha || "").slice(0, 7)));
  container.append(title);

  const t = receipt.totals || {};
  const divCount = t.divergence || 0;
  const totals = el(
    "p",
    "receipt-totals tabular",
    `${divCount} divergence${divCount === 1 ? "" : "s"} · ${t.no_divergence_found || 0} no divergence found · ${t.unverifiable || 0} unverifiable · ${t.skipped || 0} skipped · ${Math.round(receipt.elapsed_s || 0)} s`
  );
  container.append(totals);

  const ordered = [...(receipt.results || [])].sort(
    (a, b) => verdictOrder(a.verdict) - verdictOrder(b.verdict) || a.id.localeCompare(b.id)
  );

  const tableWrap = el("div", "receipt-table-wrap");
  const table = el("table", "receipt-table tabular");
  const thead = document.createElement("thead");
  const headRow = document.createElement("tr");
  for (const h of ["Function", "Verdict", "Inputs", "Branch cov (old -> new)"]) {
    headRow.append(el("th", "", h));
  }
  thead.append(headRow);
  table.append(thead);

  const tbody = document.createElement("tbody");
  for (const r of ordered) {
    const tr = document.createElement("tr");
    if (highlightId && r.id === highlightId) tr.className = "row-highlight";
    const fnTd = document.createElement("td");
    fnTd.append(el("code", "", r.id));
    tr.append(fnTd);

    let label = `- ${(r.status || "skipped").toUpperCase()}`;
    if (r.verdict === "DIVERGENCE") label = "🔴 DIVERGENCE";
    else if (r.verdict === "NO_DIVERGENCE_FOUND") {
      label = hasResourceRegression(r.resources)
        ? "🟢 NO DIVERGENCE FOUND (⚠️ resource)"
        : "🟢 NO DIVERGENCE FOUND";
    } else if (r.verdict === "UNVERIFIABLE") {
      const text = REASON_TEXT[r.reason] || "";
      label = text ? `⚪ UNVERIFIABLE: ${text}` : "⚪ UNVERIFIABLE";
    }
    tr.append(el("td", "", label));
    tr.append(el("td", "", r.inputs_run ? String(r.inputs_run) : ""));
    const cov = r.coverage;
    const covText =
      cov && (cov.old_branch_pct !== null || cov.new_branch_pct !== null)
        ? `${fmtPct(cov.old_branch_pct)} -> ${fmtPct(cov.new_branch_pct)}`
        : "";
    tr.append(el("td", "", covText));
    tbody.append(tr);
  }
  table.append(tbody);
  tableWrap.append(table);
  container.append(tableWrap);

  for (const r of ordered) {
    if (!r.verdict) continue;
    const resReg = r.verdict === "NO_DIVERGENCE_FOUND" && hasResourceRegression(r.resources);
    const details = el("details", resReg ? "receipt-details details-resource-warn" : "receipt-details");
    if (r.verdict === "DIVERGENCE" || resReg) details.open = true;

    const summary = document.createElement("summary");
    if (r.verdict === "DIVERGENCE" && r.divergence) {
      summary.textContent = `🔴 ${r.qualname}: ${FIELD_TEXT[r.divergence.field] || "differs"}`;
    } else if (r.verdict === "NO_DIVERGENCE_FOUND") {
      const pct = r.coverage ? fmtPct(r.coverage.old_branch_pct) : "";
      const warnSuffix = resReg ? ", ⚠️ resource" : "";
      summary.textContent = `🟢 ${r.qualname}: ${r.inputs_run} inputs${pct ? `, ${pct} branches` : ""}${warnSuffix}`;
    } else if (r.verdict === "UNVERIFIABLE") {
      summary.textContent = `⚪ ${r.qualname}: ${REASON_TEXT[r.reason] || r.reason || ""}`;
    }
    details.append(summary);

    const kv = el("div", "detail-kv");
    if (r.verdict === "DIVERGENCE" && r.divergence) {
      const rows = [
        ["Input", formatCall(r)],
        ["Old", formatObs(r.divergence.old)],
        ["New", formatObs(r.divergence.new)],
        ["Field", r.divergence.field],
      ];
      if (r.strategy && r.strategy.expr) {
        rows.push(["Strategy", `${r.strategy.expr} (${r.strategy.source})`]);
      }
      for (const [k, v] of rows) {
        const row = el("div", "detail-row");
        row.append(el("span", "k", `${k}:`));
        row.append(el("code", "", v));
        kv.append(row);
      }

      const reproCmd = r.repro || `seam repro --receipt receipt.json --fn ${r.id}`;
      const reproRow = el("div", "detail-row");
      reproRow.append(el("span", "k", "Repro:"));
      reproRow.append(el("code", "", reproCmd));
      reproRow.append(makeCopyButton(reproCmd, "Copied seam repro command"));
      kv.append(reproRow);

      const snippet = buildSnippet(r);
      if (snippet) {
        const wrap = el("div", "snippet-wrap");
        const head = el("div", "snippet-head");
        head.append(el("span", "", "pytest regression snippet"));
        head.append(makeCopyButton(snippet, "Copied pytest snippet"));
        wrap.append(head);
        wrap.append(el("pre", "snippet-code", snippet));
        kv.append(wrap);
      }
    } else if (r.verdict === "NO_DIVERGENCE_FOUND") {
      const row = el("div", "detail-row tabular");
      row.append(el("span", "k", "Inputs:"));
      row.append(el("span", "", `${r.inputs_run} run, ${r.inputs_rejected || 0} rejected, ${r.inconclusive || 0} inconclusive`));
      kv.append(row);
      if (r.coverage) {
        const covRow = el("div", "detail-row tabular");
        covRow.append(el("span", "k", "Coverage:"));
        covRow.append(el("span", "", `${fmtPct(r.coverage.old_branch_pct)} old -> ${fmtPct(r.coverage.new_branch_pct)} new`));
        kv.append(covRow);
      }
      if (r.resources && typeof r.resources === "object") {
        const res = r.resources;
        if (hasResourceRegression(res)) {
          const tripped = [];
          if (res.mem_regression) tripped.push("peak memory");
          if (res.cpu_regression) tripped.push("CPU time");
          if (res.opcode_regression) tripped.push("deterministic opcodes");
          if (res.scaling && res.scaling.scaling_regression) tripped.push("empirical scaling");
          const adv = el("div", "resource-advisory");
          adv.append(el("strong", "", "⚠️ Resource regression advisory: "));
          adv.append(document.createTextNode(`${tripped.join(", ")} exceeded threshold (advisory by default).`));
          kv.append(adv);
        }
        const memRatio = fmtRatio(res.mem_ratio);
        const memRow = el("div", "detail-row tabular");
        memRow.append(el("span", "k", "Peak mem:"));
        memRow.append(
          el(
            "code",
            "",
            `${fmtBytes(res.old_peak_mem_bytes)} -> ${fmtBytes(res.new_peak_mem_bytes)}${memRatio ? ` (${memRatio})` : ""}`
          )
        );
        kv.append(memRow);

        const cpuRatio = fmtRatio(res.cpu_ratio);
        const cpuRow = el("div", "detail-row tabular");
        cpuRow.append(el("span", "k", "Median CPU:"));
        cpuRow.append(
          el(
            "code",
            "",
            `${fmtUs(res.old_cpu_median_us)} -> ${fmtUs(res.new_cpu_median_us)}${cpuRatio ? ` (${cpuRatio})` : ""}`
          )
        );
        kv.append(cpuRow);

        if (res.old_opcodes !== null && res.old_opcodes !== undefined) {
          const oldOps = fmtInt(res.old_opcodes);
          const newOps = fmtInt(res.new_opcodes);
          const opRatio = fmtRatio(res.opcode_ratio);
          const opcodeRow = el("div", "detail-row tabular");
          opcodeRow.append(el("span", "k", "Deterministic opcodes:"));
          opcodeRow.append(
            el(
              "code",
              "",
              `${oldOps ?? "-"} -> ${newOps ?? "-"}${opRatio ? ` (${opRatio})` : ""}`
            )
          );
          kv.append(opcodeRow);
        }

        if (res.scaling && Array.isArray(res.scaling.points) && res.scaling.points.length) {
          const sc = res.scaling;
          const parts = [];
          const oc = fmtRatio(sc.old_cpu_growth);
          const nc = fmtRatio(sc.new_cpu_growth);
          if (oc && nc) parts.push(`CPU growth ${oc} -> ${nc}`);
          const oo = fmtRatio(sc.old_opcode_growth);
          const no = fmtRatio(sc.new_opcode_growth);
          if (oo && no) parts.push(`opcode growth ${oo} -> ${no}`);
          const om = fmtRatio(sc.old_mem_growth);
          const nm = fmtRatio(sc.new_mem_growth);
          if (om && nm) parts.push(`mem growth ${om} -> ${nm}`);
          const oldClass = sc.old_class || "-";
          const newClass = sc.new_class || "-";
          const oldR2 = fmtR2(sc.old_r_squared);
          const newR2 = fmtR2(sc.new_r_squared);
          if (sc.old_class || sc.new_class) {
            const r2Text =
              oldR2 && newR2 && oldR2 !== newR2
                ? `R^2=${oldR2} -> ${newR2}`
                : `R^2=${oldR2 ?? newR2 ?? "-"}`;
            const metric = sc.fit_metric ? ` [${sc.fit_metric}]` : "";
            parts.push(`class ${oldClass} -> ${newClass}, ${r2Text}${metric}`);
          }
          const scRow = el("div", "detail-row tabular");
          scRow.append(el("span", "k", "Scaling:"));
          scRow.append(
            el(
              "code",
              "",
              `${sc.param} (${(sc.sizes || []).join(" -> ")})${parts.length ? `: ${parts.join("; ")}` : ""}`
            )
          );
          kv.append(scRow);
        }
        if (res.note) {
          const noteRow = el("div", "detail-row");
          noteRow.append(el("span", "k", "Note:"));
          noteRow.append(el("span", "mono-dim", res.note));
          kv.append(noteRow);
        }
      }
    } else if (r.verdict === "UNVERIFIABLE") {
      const rRow = el("div", "detail-row");
      rRow.append(el("span", "k", "Reason:"));
      rRow.append(el("code", "", r.reason || ""));
      rRow.append(el("span", "", REASON_TEXT[r.reason] || ""));
      kv.append(rRow);
      if (r.detail) {
        const dRow = el("div", "detail-row");
        dRow.append(el("span", "k", "Detail:"));
        dRow.append(el("code", "", r.detail));
        kv.append(dRow);
      }
    }
    details.append(kv);
    container.append(details);
  }

  const footer = el("div", "receipt-footer tabular");
  footer.append(el("div", "", DISCLAIMER));
  footer.append(el("div", "", `Seed ${receipt.seed} · seam ${receipt.tool_version || "0.1.0"}`));
  container.append(footer);
}

function validateReceiptClient(data) {
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    throw new Error("root must be a JSON object");
  }
  if (data.schema !== "seam/v1") {
    throw new Error("schema must be 'seam/v1'");
  }
  if (!/^[0-9a-fA-F]{7,64}$/.test(String(data.base_sha || ""))) {
    throw new Error("base_sha must be 7-64 hex characters");
  }
  if (!/^[0-9a-fA-F]{7,64}$/.test(String(data.head_sha || ""))) {
    throw new Error("head_sha must be 7-64 hex characters");
  }
  if (!Array.isArray(data.results)) {
    throw new Error("results must be a list");
  }
  if (data.results.length > 500) {
    throw new Error("results exceeds 500 entry cap");
  }
  const counts = { divergence: 0, no_divergence_found: 0, unverifiable: 0, skipped: 0 };
  for (const r of data.results) {
    if (!r || typeof r !== "object") throw new Error("result entry must be an object");
    if (r.verdict === "DIVERGENCE") counts.divergence += 1;
    else if (r.verdict === "NO_DIVERGENCE_FOUND") counts.no_divergence_found += 1;
    else if (r.verdict === "UNVERIFIABLE") counts.unverifiable += 1;
    if (r.status === "skipped") counts.skipped += 1;
    if (r.resources !== undefined && r.resources !== null) {
      if (typeof r.resources !== "object" || Array.isArray(r.resources)) {
        throw new Error("result.resources must be null or an object");
      }
      if (r.verdict !== "NO_DIVERGENCE_FOUND") {
        throw new Error("result.resources is only allowed when verdict is NO_DIVERGENCE_FOUND");
      }
    }
  }
  const t = data.totals || {};
  for (const key of Object.keys(counts)) {
    if (t[key] !== counts[key]) {
      throw new Error(`totals.${key} (${t[key]}) does not match results count (${counts[key]})`);
    }
  }
  return data;
}

function renderDiff(lines) {
  const pre = document.getElementById("pr-diff");
  pre.replaceChildren();
  for (const line of lines) {
    let cls = "diff-ctx";
    if (line.startsWith("+")) cls = "diff-add";
    else if (line.startsWith("-")) cls = "diff-del";
    else if (line.startsWith("@@")) cls = "diff-hunk";
    pre.append(el("span", `diff-line ${cls}`, line));
  }
}

function blurCrossfadeStage(updateFn, animate = true) {
  const stage = document.getElementById("receipt-stage");
  if (!animate || !stage) {
    updateFn();
    return;
  }
  stage.classList.add("is-transitioning");
  setTimeout(() => {
    updateFn();
    requestAnimationFrame(() => {
      stage.classList.remove("is-transitioning");
    });
  }, 95);
}

function renderActiveScenario({ animate = false } = {}) {
  const presetPane = document.getElementById("workbench-presets");
  const customPane = document.getElementById("workbench-custom");

  if (activeScenario === "custom") {
    presetPane.classList.add("hidden");
    customPane.classList.remove("hidden");
    return;
  }
  presetPane.classList.remove("hidden");
  customPane.classList.add("hidden");

  const presetKey = activeScenario === "pr2" ? (pr2Followup ? "pr2_followup" : "pr2_initial") : activeScenario;
  const spec = PRESETS[presetKey];
  const receipt = receipts[spec.receiptKey];
  if (!receipt) return;

  document.getElementById("pr-number").textContent = spec.number;
  document.getElementById("pr-branch").textContent = spec.branch;
  document.getElementById("pr-title").textContent = spec.title;
  const prLink = document.getElementById("pr-link");
  prLink.href = spec.url;
  prLink.textContent = spec.linkLabel || "Open PR ->";
  document.getElementById("diff-filename").textContent = spec.filename || "demo/sample_pkg/textkit.py";
  document.getElementById("pr-unit-tests").textContent = spec.unitTests;
  document.getElementById("pr-timing").textContent = spec.timing;
  document.getElementById("comment-meta").textContent = spec.commentMeta;
  document.getElementById("diff-sha").textContent = `${receipt.base_sha.slice(0, 7)} -> ${receipt.head_sha.slice(0, 7)}`;
  document.getElementById("pr-caption").textContent = spec.caption;

  const followupBanner = document.getElementById("followup-banner");
  const followupToggle = document.getElementById("followup-toggle");
  if (activeScenario === "pr2") {
    followupBanner.classList.remove("hidden");
    followupToggle.textContent = pr2Followup ? "Reset to initial PR commit" : "Simulate follow-up push";
  } else {
    followupBanner.classList.add("hidden");
  }

  renderDiff(spec.diff);

  const check = checkConclusion(receipt, true);
  const pill = document.getElementById("check-pill");
  pill.className = `check-pill check-${check.conclusion}`;
  pill.textContent = `Seam Behavior Receipt: ${check.conclusion} (${check.title})`;

  blurCrossfadeStage(() => {
    renderReceiptInto(document.getElementById("receipt-rendered"), receipt, spec.highlightId || null);
    document.getElementById("receipt-json").textContent = JSON.stringify(receipt, null, 2);
    document.getElementById("receipt-rendered").classList.toggle("hidden", activeView !== "rendered");
    document.getElementById("receipt-json").classList.toggle("hidden", activeView !== "json");
  }, animate);
}

function selectScenario(scenario, { viaKeyboard = false } = {}) {
  if (activeScenario === scenario) return;
  activeScenario = scenario;
  const tabs = document.querySelectorAll("#scenario-tabs .tab");
  for (const tab of tabs) {
    const isMe = tab.dataset.scenario === scenario;
    tab.classList.toggle("active", isMe);
    tab.setAttribute("aria-selected", String(isMe));
  }
  syncTabClip(viaKeyboard);
  renderActiveScenario({ animate: !viaKeyboard });
}

function renderTaxonomy(filter = "all", animate = false) {
  const grid = document.getElementById("taxonomy-grid");
  grid.replaceChildren();
  const items = filter === "all" ? TAXONOMY : TAXONOMY.filter((i) => i.cat === filter);
  items.forEach((item, index) => {
    const card = el("div", "tax-card");
    const top = el("div", "tax-top");
    top.append(el("code", "tax-code", item.code));
    top.append(el("span", "tax-cat", item.cat));
    card.append(top);
    card.append(el("p", "", item.text));
    if (animate) {
      card.dataset.entering = "true";
      card.style.transitionDelay = `${Math.min(index * 30, 180)}ms`;
    }
    grid.append(card);
    if (animate) {
      requestAnimationFrame(() => {
        delete card.dataset.entering;
      });
    }
  });
}

function wireEvents() {
  for (const btn of document.querySelectorAll("#scenario-tabs .tab")) {
    btn.addEventListener("click", (event) => {
      const viaKeyboard = event.detail === 0;
      selectScenario(btn.dataset.scenario, { viaKeyboard });
    });
  }

  /* Instant keyboard shortcuts 1-4 (zero animation on keyboard actions) */
  document.addEventListener("keydown", (event) => {
    const tag = (event.target && event.target.tagName) || "";
    if (tag === "TEXTAREA" || tag === "INPUT" || event.metaKey || event.ctrlKey || event.altKey) {
      return;
    }
    const idx = Number(event.key) - 1;
    if (idx >= 0 && idx < SCENARIO_ORDER.length) {
      selectScenario(SCENARIO_ORDER[idx], { viaKeyboard: true });
    }
  });

  const viewSwitch = document.getElementById("view-switch");
  for (const btn of viewSwitch.querySelectorAll(".switch-btn")) {
    btn.addEventListener("click", (event) => {
      const viaKeyboard = event.detail === 0;
      activeView = btn.dataset.view;
      viewSwitch.dataset.active = activeView;
      for (const other of viewSwitch.querySelectorAll(".switch-btn")) {
        other.classList.toggle("active", other === btn);
      }
      renderActiveScenario({ animate: !viaKeyboard });
    });
  }

  document.getElementById("followup-toggle").addEventListener("click", (event) => {
    const viaKeyboard = event.detail === 0;
    pr2Followup = !pr2Followup;
    renderActiveScenario({ animate: !viaKeyboard });
    if (pr2Followup) {
      showToast("Updated comment #7772193459 in place (count = 1, 0 duplicates)", "green");
    } else {
      showToast("Reset PR #2 to initial commit c38a8d2", "amber");
    }
  });

  for (const btn of document.querySelectorAll(".filter-btn")) {
    btn.addEventListener("click", (event) => {
      const viaKeyboard = event.detail === 0;
      for (const other of document.querySelectorAll(".filter-btn")) {
        other.classList.toggle("active", other === btn);
      }
      renderTaxonomy(btn.dataset.filter, !viaKeyboard);
    });
  }

  for (const btn of document.querySelectorAll("[data-copy-target]")) {
    btn.addEventListener("click", () => {
      const target = document.getElementById(btn.dataset.copyTarget);
      if (target) copyText(target.textContent.trim(), btn, "Copied to clipboard");
    });
  }

  document.getElementById("load-sample-json").addEventListener("click", () => {
    if (!receipts.pr1) return;
    document.getElementById("custom-json-input").value = JSON.stringify(receipts.pr1, null, 2);
    runCustomValidation();
  });

  const loadResourceBtn = document.getElementById("load-resource-json");
  if (loadResourceBtn) {
    loadResourceBtn.addEventListener("click", () => {
      if (!receipts.resources) return;
      document.getElementById("custom-json-input").value = JSON.stringify(receipts.resources, null, 2);
      runCustomValidation();
    });
  }

  document.getElementById("render-custom-btn").addEventListener("click", runCustomValidation);
  window.addEventListener("resize", () => syncTabClip(true));
}

function runCustomValidation() {
  const raw = document.getElementById("custom-json-input").value.trim();
  const msg = document.getElementById("custom-validation-msg");
  const pill = document.getElementById("custom-check-pill");
  const out = document.getElementById("custom-receipt-rendered");
  if (!raw) {
    msg.className = "validation-msg validation-err";
    msg.textContent = "Paste JSON first.";
    return;
  }
  try {
    const parsed = JSON.parse(raw);
    const valid = validateReceiptClient(parsed);
    const check = checkConclusion(valid, false);
    msg.className = "validation-msg validation-ok";
    msg.textContent = "Valid seam/v1 schema.";
    pill.className = `check-pill check-${check.conclusion}`;
    pill.textContent = `Check run: ${check.conclusion} (${check.title})`;
    renderReceiptInto(out, valid);
    showToast("Schema check passed (seam/v1)", "green");
  } catch (err) {
    msg.className = "validation-msg validation-err";
    msg.textContent = `Rejected: ${err.message}`;
    pill.className = "check-pill check-failure";
    pill.textContent = "Validation failed";
    showToast(`Invalid receipt: ${err.message}`, "red");
  }
}

async function init() {
  buildTabOverlay();
  renderTaxonomy("all", false);
  wireEvents();
  initTooltips();
  syncTabClip(true);
  try {
    const resp = await fetch("receipts.json");
    receipts = await resp.json();
    renderActiveScenario({ animate: false });
    syncTabClip(true);
  } catch {
    document.getElementById("receipt-rendered").textContent =
      "Unable to load receipts.json. Serve site/ over HTTP or open the deployed GitHub Pages URL.";
  }
}

init();
