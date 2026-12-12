import assert from "node:assert/strict";
import test from "node:test";
import * as improvements from "../web/improvement-events.js";

const esc = value => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
const ui = {
  esc, time: value => value,
  card: (title, body, trailing = "") => `<section><h2>${title}</h2>${trailing}${body}</section>`,
  badge: value => `<span>${esc(value)}</span>`,
  empty: value => `<p>${esc(value)}</p>`,
  table: (head, rows) => `<table>${[...head, ...rows.flat()].join(" ")}</table>`,
  link: (label, route) => `<a href="#${route}">${esc(label)}</a>`,
  btn: (label, action, payload, _style, visible = true) => visible
    ? `<button data-action="${action}" data-payload='${JSON.stringify(payload)}'>${label}</button>` : "",
  dialog: (title, action, body, payload, submit) => ({title, action, body, payload, submit}),
};

const project = "P-GATE";
const primary = {run: "req-issue-5-v1", requirement: "REQ-ISSUE-5", version: 1,
  gate: "QG-ISSUE-FAIL", group: "CG-FAIL", fixed_gate: "QG-ISSUE-PASS", fixed_group: "CG-PASS", deployment: "TD-5",
  issue: {repository: "fixtures/platform", number: 5, url: "https://github.com/fixtures/platform/issues/5"}};
const other = {run: "req-holdout-v1", requirement: "REQ-HOLDOUT", version: 1, gate: "QG-HOLDOUT", group: "CG-HOLDOUT"};
const skill = (updates = {}) => ({
  id: "QS-1", version: 1, status: "pending_evaluation", source: primary, evaluation: null,
  can_evaluate: true, can_approve: false, can_rollback: false, ...updates,
});
const evaluation = (updates = {}) => ({
  id: "QE-1", status: "passed", run: other.run, gate: other.gate, requirement: other.requirement,
  budget: {max_calls: 2, max_output_tokens: 2400},
  report: {eligible: true, verdict: "improved", report_sha256: "e".repeat(64), arms: {
    ordinary: {attempts: [], reworks: 1, elapsed_ms: 3867, first_round_passed: false, calls: 2, output_tokens: 201},
    candidate: {attempts: [], reworks: 0, elapsed_ms: 1881, first_round_passed: true, calls: 2, output_tokens: 110},
  }},
  ...updates,
});
const state = ({entry = skill(), active = "baseline", holdouts = [primary, other]} = {}) => ({
  runs: {[primary.run]: {key: primary.run}, [other.run]: {key: other.run}},
  quality_gate_skills: {[project]: {active, generation: 1, versions: [entry], holdouts}},
});

test("registered recovered Issue source links exact failed and fixed receipts and offers proposal by capability", () => {
  const run = {key: primary.run, quality_gate: {skill_source: {...primary, can_propose: true}}};
  const html = improvements.qualityGateSkillSource(run, ui);
  for (const value of ["Issue #5", "CG-FAIL", "CG-PASS", "TD-5", "生成待评测 Skill"]) assert.ok(html.includes(value), value);
  assert.match(html, /#delivery\/req-issue-5-v1\/quality-gates\/QG-ISSUE-FAIL/);
  assert.match(html, /#delivery\/req-issue-5-v1\/quality-gates\/QG-ISSUE-PASS/);
  const readOnly = {key: primary.run, quality_gate: {skill_source: {...primary, can_propose: false,
    issue: {...primary.issue, url: "javascript:invalid"}}}};
  const retained = improvements.qualityGateSkillSource(readOnly, ui);
  assert.doesNotMatch(retained, /生成待评测 Skill|javascript:/);
  assert.equal(improvements.qualityGateSkillSource({key: "legacy"}, ui), "");
});

test("evaluation action requires a different visible source and exact candidate and holdout IDs", () => {
  const data = state();
  const card = improvements.qualityGateSkillCard(project, data, ui);
  assert.match(card, /待独立评测/);
  assert.match(card, /REQ-HOLDOUT/);
  assert.equal((card.match(/运行独立评测/g) ?? []).length, 1);
  const payload = {project, skill: "QS-1", run: other.run, gate: other.gate};
  const dialog = improvements.qualityGateSkillDialog("evaluate_quality_gate_skill", payload, data, ui);
  assert.deepEqual(dialog.payload, payload);
  assert.equal(improvements.qualityGateSkillDialog("evaluate_quality_gate_skill", {...payload, gate: primary.gate,
    run: primary.run}, data, ui), undefined);
  assert.equal(improvements.qualityGateSkillDialog("evaluate_quality_gate_skill", {...payload, gate: "stale"}, data, ui), undefined);
});

test("only recorded eligible improvement renders approval separate from actual model metrics", () => {
  const entry = skill({status: "pending_approval", evaluation: evaluation(), can_evaluate: false, can_approve: true});
  const data = state({entry});
  const html = improvements.qualityGateSkillCard(project, data, ui);
  for (const value of ["待人工审批", "首轮通过", "返工次数", "3.867", "1.881", "本机 Qwen", "模型调用", "每次最多 2400 输出 Token"]) {
    assert.ok(html.includes(value), value);
  }
  assert.match(html, /批准并启用 Skill/);
  const payload = {project, skill: "QS-1", evaluation: "QE-1"};
  assert.deepEqual(improvements.qualityGateSkillDialog("approve_quality_gate_skill", payload, data, ui).payload, payload);
  assert.equal(improvements.qualityGateSkillDialog("approve_quality_gate_skill", {...payload, evaluation: "expired"}, data, ui), undefined);
  const noGain = state({entry: {...entry, evaluation: evaluation({report: {...evaluation().report, verdict: "equivalent", eligible: false}})}});
  assert.doesNotMatch(improvements.qualityGateSkillCard(project, noGain, ui), /批准并启用 Skill/);
  assert.match(improvements.qualityGateSkillCard(project, noGain, ui), /未达到晋升条件/);
  assert.equal(improvements.qualityGateSkillDialog("approve_quality_gate_skill", payload, noGain, ui), undefined);
});

test("approved and rolled back states show recorded attribution without exposing unauthorized controls", () => {
  const approved = {actor: {id: "qa", name: "本机验收审批测试员"}, at: "2026-12-10", evaluation: "QE-1"};
  const active = state({active: "QS-1", entry: skill({status: "active", evaluation: evaluation(), approval: approved, can_rollback: true})});
  const card = improvements.qualityGateSkillCard(project, active, ui);
  assert.match(card, /审批记录 · 本机验收审批测试员/);
  assert.match(card, /回退质量门禁修复 Skill/);
  const request = {project, skill: "QS-1"};
  assert.deepEqual(improvements.qualityGateSkillDialog("rollback_quality_gate_skill", request, active, ui).payload, request);
  const historical = state({entry: skill({status: "inactive", approval: approved, can_rollback: false,
    rollback: {actor: {id: "qa", name: "回退测试员"}, at: "2026-12-10", target: "baseline"}})});
  assert.doesNotMatch(improvements.qualityGateSkillCard(project, historical, ui), /回退质量门禁修复 Skill/);
  assert.match(improvements.qualityGateSkillCard(project, historical, ui), /回退记录 · 回退测试员/);
  assert.equal(improvements.qualityGateSkillDialog("rollback_quality_gate_skill", request, historical, ui), undefined);
});

test("separate strategy versions preserve v1 history and show observed two-repository v2 evidence", () => {
  const v1 = skill({id: "QS-v1", version: 1, status: "active", strategy: "scoped-quality-findings-v1",
    evaluation: evaluation({id: "QE-v1", status: "failed"})});
  const v2Report = {...evaluation().report, duration_delta_ms: 760, arms: {
    ordinary: evaluation().report.arms.ordinary,
    candidate: {...evaluation().report.arms.candidate, elapsed_ms: 4627,
      requests: [{elapsed_ms: 1010, input_tokens: 419}, {elapsed_ms: 1250, input_tokens: 424}],
      attempts: [{group: "CG-v2", gate: "QG-v2", passed: true, release: "TD-v2", constrained_repositories: ["audit", "orders"], commits: [
        {repo: "audit", commit: "a".repeat(40)}, {repo: "orders", commit: "b".repeat(40)},
      ]}]},
  }};
  const v2 = skill({id: "QS-v2", version: 2, strategy: "scoped-quality-findings-v2",
    status: "pending_approval", evaluation: evaluation({id: "QE-v2", report: v2Report})});
  const data = state({active: v1.id, entry: v2});
  data.quality_gate_skills[project].versions.unshift(v1);
  const html = improvements.qualityGateSkillCard(project, data, ui);
  for (const value of ['data-quality-gate-skill="QS-v1"', 'data-quality-gate-skill="QS-v2"', "修复策略 v1", "修复策略 v2",
    "QE-v1", "QE-v2", "逐仓评测证据", "audit", "orders", "CG-v2", "a".repeat(40), "单次耗时观察", "0.760 秒"]) {
    assert.ok(html.includes(value), value);
  }
  const [legacy, modern] = html.split('data-quality-gate-skill="QS-v2"');
  assert.doesNotMatch(legacy, /修复约束/);
  assert.match(modern, /修复约束/);
  assert.equal(modern.match(/已应用约束/g).length, 2);
  assert.match(modern, /模型耗时（秒）/);
  assert.match(modern, /其他环节（秒）/);
  assert.match(modern, /2\.260 2\.367 843/);
  assert.doesNotMatch(legacy, /其他环节（秒）/);
  v2Report.arms.candidate.requests.pop();
  assert.doesNotMatch(improvements.qualityGateSkillCard(project, data, ui), /其他环节（秒）/);
});

test("v2 offers only independently reviewed failures eligible for its two-repository constraints", () => {
  const allowed = {...other, v2_eligible: true};
  const excluded = {...other, run: "req-other-holdout-v1", requirement: "REQ-OTHER-HOLDOUT", group: "CG-OTHER", v2_eligible: false};
  const data = state({entry: skill({strategy: "scoped-quality-findings-v2"}), holdouts: [allowed, excluded]});
  data.runs[excluded.run] = {key: excluded.run};
  const card = improvements.qualityGateSkillCard(project, data, ui);
  assert.match(card, /REQ-HOLDOUT/);
  assert.doesNotMatch(card, /REQ-OTHER-HOLDOUT/);
  assert.equal(improvements.qualityGateSkillDialog("evaluate_quality_gate_skill",
    {project, skill: "QS-1", run: excluded.run, gate: excluded.gate}, data, ui), undefined);
});

test("the scoped source can propose v2 independently while retaining its registered v1", () => {
  const v1 = "scoped-quality-findings-v1";
  const v2 = "scoped-quality-findings-v2";
  const source = {...primary, can_propose: false, variants: [
    {strategy: v1, available: false, skill: "QS-v1"}, {strategy: v2, available: true, skill: null},
  ]};
  const run = {key: primary.run, requirement: primary.requirement, quality_gate: {skill_source: source}};
  const data = state();
  data.runs[run.key] = run;
  data.requirements = {[primary.requirement]: {project}};
  const ledger = data.quality_gate_skills[project];
  ledger.can_manage = true;

  const html = improvements.qualityGateSkillSource(run, ui, project, ledger);
  assert.match(html, /#capability\/P-GATE\/QS-v1/);
  assert.match(html, /data-quality-skill-strategy="scoped-quality-findings-v2"/);
  assert.match(html, /生成修复策略 v2候选/);
  assert.doesNotMatch(html, /生成修复策略 v1候选/);
  const payload = {run: run.key, gate: primary.gate, strategy: v2};
  assert.deepEqual(improvements.qualityGateSkillDialog("propose_quality_gate_skill", payload, data, ui).payload, payload);
  assert.equal(improvements.qualityGateSkillDialog("propose_quality_gate_skill", {...payload, strategy: v1}, data, ui), undefined);
  ledger.can_manage = false;
  assert.doesNotMatch(improvements.qualityGateSkillSource(run, ui, project, ledger), /生成修复策略 v2候选/);
  assert.equal(improvements.qualityGateSkillDialog("propose_quality_gate_skill", payload, data, ui), undefined);
});
