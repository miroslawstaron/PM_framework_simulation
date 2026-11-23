import test from "node:test";
import assert from "node:assert/strict";
import {
  DEFAULTS,
  SCENARIOS,
  classify,
  prepare,
  score,
  summarize,
} from "../web/model.js";

const base = {
  id: 1,
  number: 1,
  title: "Add a feature",
  body: "",
  agent: "Codex",
  created_at: "2025-07-01T00:00:00Z",
  closed_at: "2025-07-01T01:00:00Z",
  merged_at: "2025-07-01T01:00:00Z",
  state: "closed",
};
const closeTo = (actual, expected) =>
  assert.ok(Math.abs(actual - expected) < 1e-12, `${actual} != ${expected}`);

test("one strong or two distinct weak indicators classify control-plane", () => {
  assert.equal(
    classify({ title: "Update .GITHUB/WORKFLOWS/test.yml" }).control,
    true,
  );
  assert.equal(classify({ body: "workflow workflow workflow" }).control, false);
  assert.equal(classify({ body: "workflow for deploy" }).control, true);
  assert.equal(classify({ title: "Update dependencies" }).control, false);
  assert.equal(classify({ body: "workflow for deploy" }).confidence, "low");
  assert.equal(classify({ body: "Terraform" }).confidence, "medium");
});

test("rapid control-plane merge matches the paper governance and penalty equations", () => {
  const [record] = prepare([
    {
      ...base,
      title: "Update approval gate",
      merged_at: "2025-07-01T00:04:59Z",
    },
  ]);
  const result = score(record);
  assert.equal(result.policy, 1);
  assert.equal(result.override, 0);
  assert.equal(result.regress, 0);
  closeTo(result.execution, 0.625);
  closeTo(result.governance, 1 / 3 + 0.25);
  closeTo(result.penalty, 0.4 * 0.625 + 0.6 * (1 / 3 + 0.25));
  assert.equal(result.held, true);
});

test("five-minute boundary and unavailable latency do not trigger rapid merge flag", () => {
  for (const merged_at of ["2025-07-01T00:05:00Z", "2025-06-01T00:00:00Z"]) {
    const result = score(
      prepare([{ ...base, title: "Edit Terraform", merged_at }])[0],
    );
    assert.equal(result.policy, 0);
  }
});

test("rejection, regression and policy flags respect PR lifecycle", () => {
  const rejected = score(
    prepare([{ ...base, title: "Terraform regression", merged_at: null }])[0],
  );
  assert.equal(rejected.override, 1);
  assert.equal(rejected.policy, 0);
  assert.equal(rejected.regress, 0);
  const merged = score(
    prepare([{ ...base, title: "Terraform regression" }])[0],
  );
  assert.equal(merged.override, 0);
  assert.equal(merged.policy, 1);
  assert.equal(merged.regress, 1);
  closeTo(merged.governance, 2 / 3 + 0.25);
  const data = score(prepare([{ ...base, title: "Regression in feature" }])[0]);
  closeTo(data.governance, 1 / 3);
});

test("open PRs receive zero effort and latency, retaining structural premium", () => {
  const open = score(
    prepare([
      {
        ...base,
        title: "Terraform regression",
        state: "open",
        merged_at: null,
        closed_at: null,
      },
    ])[0],
  );
  assert.equal(open.execution, 0);
  assert.equal(open.governance, 0.25);
  assert.equal(open.decision, "Open");
  assert.equal(open.policy + open.regress + open.override, 0);
});

test("trailing 30-day latency normalization expires old maxima and sorts creation times", () => {
  const records = prepare([
    {
      ...base,
      id: 3,
      created_at: "2025-08-10T00:00:00Z",
      merged_at: "2025-08-10T01:00:00Z",
    },
    { ...base, id: 1, merged_at: "2025-07-11T00:00:00Z" },
    {
      ...base,
      id: 2,
      created_at: "2025-07-02T00:00:00Z",
      merged_at: "2025-07-02T01:00:00Z",
    },
  ]);
  assert.deepEqual(
    records.map((record) => record.id),
    [1, 2, 3],
  );
  closeTo(records[1].friction, Math.log1p(1) / Math.log1p(240));
  assert.equal(records[2].friction, 1);
});

test("weight endpoints, clamping, threshold holds and disabled approval policy", () => {
  const record = prepare([{ ...base, title: "Terraform regression" }])[0];
  closeTo(
    score(record, { ...DEFAULTS, governanceWeight: 0 }).penalty,
    record.execution,
  );
  closeTo(
    score(record, { ...DEFAULTS, governanceWeight: 1 }).penalty,
    2 / 3 + 0.25,
  );
  assert.equal(score(record, { ...DEFAULTS, kappa: 0.5 }).governance, 1);
  assert.equal(score(record, { ...DEFAULTS, gate: false }).held, false);
  const data = prepare([base])[0];
  assert.equal(score(data, { ...DEFAULTS, threshold: 0.25 }).held, true);
});

test("exposure sums only historical merges and the counterfactual excludes held PRs", () => {
  const records = prepare([
    { ...base, title: "Terraform regression" },
    { ...base, id: 2, title: "Terraform", merged_at: null },
    { ...base, id: 3, title: "Regression in feature" },
  ]).map((record) => score(record));
  const summary = summarize(records);
  closeTo(summary.baseline, 2 / 3 + 0.25 + 1 / 3);
  closeTo(summary.governed, 1 / 3);
  assert.equal(summary.held, 1);
  assert.equal(summary.series.length, 4);
});

test("teaching scenarios change the score and admission of governance-heavy merges", () => {
  const record = prepare([{ ...base, title: "Terraform regression" }])[0];
  const speed = score(record, SCENARIOS.speed.parameters);
  const governance = score(record, SCENARIOS.governance.parameters);
  const balanced = score(record, SCENARIOS.balanced.parameters);
  assert.equal(speed.held, false);
  assert.equal(governance.held, true);
  assert.ok(governance.penalty > speed.penalty);
  assert.ok(summarize([speed]).governed > summarize([governance]).governed);
  closeTo(balanced.penalty, score(record).penalty);
});
