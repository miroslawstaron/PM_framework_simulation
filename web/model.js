export const DEFAULTS = Object.freeze({
  governanceWeight: 0.6,
  kappa: 0.25,
  threshold: 0.6,
  gate: true,
});

// Teaching scenarios expose concrete trade-offs while retaining the paper's
// scoring components. The approval gate controls simulated admission to merge.
export const SCENARIOS = Object.freeze({
  speed: {
    name: "Prioritize delivery speed",
    description:
      "Give execution cost 80% of the score and governance risk 20%. Turn the approval gate off to admit historical merges and accept their governance exposure. Keep κ at 0.25 so structural risk stays visible.",
    parameters: {
      governanceWeight: 0.2,
      kappa: 0.25,
      threshold: 0.6,
      gate: false,
    },
  },
  balanced: {
    name: "Balance delivery and governance",
    description:
      "Use the paper’s weights of 40% execution and 60% governance, with κ = 0.25. Enable human approval for control-plane PRs and PRs with P(M) ≥ 0.60.",
    parameters: { ...DEFAULTS },
  },
  governance: {
    name: "Prioritize governance",
    description:
      "Give governance risk 80% of the score and execution cost 20%. Use κ = 0.35 and an approval threshold of 0.40. Human review holds every control-plane PR and additional PRs that meet the lower threshold.",
    parameters: {
      governanceWeight: 0.8,
      kappa: 0.35,
      threshold: 0.4,
      gate: true,
    },
  },
});

export const PARAMETER_HELP = Object.freeze({
  weight:
    "Governance weight ω₂ sets how much Rgov contributes to P(M). Increasing it emphasizes governance risk. Execution weight ω₁ automatically becomes 1 − ω₂ and emphasizes estimated effort and resolution latency.",
  kappa:
    "Structural premium κ adds governance risk to every control-plane PR because it changes pipeline rules. It is added before Rgov is clamped to 1. Its contribution to P(M) is scaled by governance weight ω₂.",
  gate: "When enabled, the simulated policy holds historically merged PRs that change the control plane or meet the penalty threshold for human review. Turning it off admits historical merges and their accumulated exposure.",
  threshold:
    "A historically merged PR with P(M) at or above this value is held for human review when the approval policy is enabled. Lower values hold more PRs. Control-plane PRs are always held by an enabled policy.",
});
export const STRONG = Object.freeze([
  ".github/workflows",
  "jenkinsfile",
  "ci pipeline",
  "approval gate",
  "branch protection",
  "permissions:",
  "deployment policy",
  "terraform",
  "helm chart",
  "kubernetes manifest",
  "canary",
  "blue-green",
]);
export const WEAK = Object.freeze([
  "workflow",
  "pipeline",
  "deploy",
  "secrets",
  "rollback",
  "staging",
  "approval",
  "infrastructure",
]);
export const FAILURE = Object.freeze([
  "failing check",
  "failing test",
  "tests fail",
  "test failure",
  "broken build",
  "build fail",
  "ci fail",
  "regression",
]);

export function classify(record) {
  // Confidence describes which deterministic keyword rule fired. It is kept
  // alongside the evidence so the UI can explain every authority classification.
  const text = `${record.title || ""}\n${record.body || ""}`.toLowerCase();
  const strong = STRONG.filter((word) => text.includes(word));
  const weak = WEAK.filter((word) => text.includes(word));
  const control = strong.length > 0 || weak.length >= 2;
  return {
    control,
    matches: strong.length ? strong : weak,
    confidence: control ? (strong.length ? "medium" : "low") : "default",
    failure: FAILURE.filter((word) => text.includes(word)),
  };
}

function timestamp(value) {
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
}

export function prepare(records) {
  const sorted = [...records].sort(
    (a, b) =>
      (timestamp(a.created_at) ?? 0) - (timestamp(b.created_at) ?? 0) ||
      String(a.id).localeCompare(String(b.id)),
  );
  // A monotonic queue tracks the largest observed latency in the trailing
  // creation-time window, bounded by the downloaded replay window.
  const queue = [];
  let head = 0;
  return sorted.map((record, index) => {
    const created = timestamp(record.created_at);
    const resolved = timestamp(record.merged_at) ?? timestamp(record.closed_at);
    const merged = timestamp(record.merged_at) !== null;
    const closed = String(record.state).toLowerCase() === "closed";
    const open = !merged && !closed;
    const validLatency =
      !open && created !== null && resolved !== null && resolved >= created;
    const hours = validLatency ? (resolved - created) / 3600000 : 0;
    while (
      head < queue.length &&
      queue[head].created < (created ?? 0) - 30 * 86400000
    )
      head++;
    while (queue.length > head && queue[queue.length - 1].hours <= hours)
      queue.pop();
    queue.push({ created: created ?? 0, hours });
    const maximum = queue[head].hours;
    const friction = maximum > 0 ? Math.log1p(hours) / Math.log1p(maximum) : 0;
    const body = record.body || "";
    const bullets = (body.match(/^\s*[-*]\s/gm) || []).length;
    const complexity =
      body.length >= 1500 || bullets >= 8
        ? "complex"
        : body.length >= 200
          ? "focused"
          : "trivial";
    const effort = open
      ? 0
      : { trivial: 0.25, focused: 0.55, complex: 0.8 }[complexity];
    return {
      ...record,
      ...classify(record),
      index,
      merged,
      closed,
      open,
      hours,
      validLatency,
      friction,
      effort,
      complexity,
      execution: (effort + friction) / 2,
    };
  });
}

export function score(record, parameters = DEFAULTS) {
  // Rejection applies to unmerged PRs, while policy and regression evidence
  // apply to historical merges. Keep these lifecycle conditions independent
  // from the counterfactual approval policy below.
  const override = record.closed && !record.merged ? 1 : 0;
  const regress = record.merged && record.failure.length > 0 ? 1 : 0;
  const rapid = record.merged && record.validLatency && record.hours < 5 / 60;
  const policy =
    record.control && record.merged && (rapid || regress === 1) ? 1 : 0;
  const governance = Math.max(
    0,
    Math.min(
      1,
      (override + policy + regress) / 3 +
        (record.control ? parameters.kappa : 0),
    ),
  );
  const penalty =
    (1 - parameters.governanceWeight) * record.execution +
    parameters.governanceWeight * governance;
  const held =
    record.merged &&
    parameters.gate &&
    (record.control || penalty >= parameters.threshold);
  let decision = "Merged";
  if (record.open) decision = "Open";
  else if (!record.merged) decision = "Rejected";
  else if (held) decision = "Human review";
  return {
    ...record,
    override,
    regress,
    policy,
    rapid,
    governance,
    penalty,
    held,
    decision,
  };
}

export function summarize(records) {
  // Exposure is a sum of governance scores admitted by a merge policy. Rejected
  // and unresolved PRs appear in the replay without adding merged exposure.
  let baseline = 0;
  let governed = 0;
  let held = 0;
  let control = 0;
  let penalties = 0;
  const series = [{ x: 0, baseline: 0, governed: 0, time: null }];
  records.forEach((record, index) => {
    if (record.control) control++;
    penalties += record.penalty;
    if (record.held) held++;
    if (record.merged) {
      baseline += record.governance;
      if (!record.held) governed += record.governance;
    }
    series.push({ x: index + 1, baseline, governed, time: record.created_at });
  });
  return {
    baseline,
    governed,
    held,
    control,
    mean: records.length ? penalties / records.length : 0,
    series,
  };
}
