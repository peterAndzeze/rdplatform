import assert from "node:assert/strict";
import test from "node:test";
import * as events from "../web/improvement-events.js";

const esc = value => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
const ui = {
  esc, time: value => value,
  canEdit: true,
  card: (title, body, trailing = "", subtitle = "") => `<section><h2>${title}</h2>${subtitle}${trailing}${body}</section>`,
  badge: value => `<span>${esc(value)}</span>`,
  table: (head, rows) => `<table>${[...head, ...rows.flat()].join(" ")}</table>`,
  empty: value => `<p>${esc(value)}</p>`,
  link: (label, route) => `<a href="#${route}">${label}</a>`,
  btn: (label, action, payload, _style, visible = true) => visible
    ? `<button data-action="${action}" data-payload='${JSON.stringify(payload)}'>${label}</button>` : "",
  dialog: (title, action, body, payload, submit) => ({title, action, body, payload, submit}),
};
const runKey = "req-quality-v1";
const failed = (extras = {}) => ({
  id: "QG-FAILED", policy: "quality-v1", group: "CG-FAILED", round: 1, passed: false,
  commits: [{repo: "orders", base: "1".repeat(40), commit: "a".repeat(40)},
    {repo: "stock", base: "2".repeat(64), commit: "b".repeat(64)}],
  checks: [],
  findings: [],
  at: "2026-12-10",
  ...extras,
});
const review = {actor: {id: "reviewer", name: "具名测试复核"}, reason: "核对规则与提交", at: "2026-12-10"};
const run = (gate, extra = {}) => ({key: runKey, quality_gate: {policy: "quality-v1", ...gate}, ...extra});

test("frozen policy can be pending without an execution receipt or mutation controls", () => {
  const html = events.qualityGateCard(run({status: "pending", current: null, history: [], can_review: false, can_retry: false}), ui);
  assert.match(html, /质量门禁/);
  assert.match(html, /quality-v1/);
  assert.match(html, /待执行/);
  assert.doesNotMatch(html, /data-action|CG-FAILED/);
  assert.equal(events.qualityGateCard({key: "legacy"}, ui), "");
});

test("machine failure stays blocked after human review, with separate retry controls", () => {
  const result = failed({review});
  const initial = run({status: "failed", current: failed(), history: [failed()], can_review: true, can_retry: false});
  const reviewed = run({status: "reviewed", current: result, history: [result], can_review: false, can_retry: true});
  const html = events.qualityGateCard(reviewed, ui);
  assert.match(html, /阻塞/);
  assert.match(html, /具名测试复核/);
  assert.match(html, /核对规则与提交/);
  assert.match(html, /重试质量门禁/);
  assert.doesNotMatch(html, /data-action="ui:review_quality_gate"/);
  const action = events.qualityGateReviewDialog({run: runKey, gate: "QG-FAILED"}, initial, ui);
  assert.equal(action.action, "review_quality_gate");
  assert.deepEqual(action.payload, {run: runKey, gate: "QG-FAILED"});
  assert.match(action.body, /name="reason"/);
  assert.equal(events.qualityGateReviewDialog({run: runKey, gate: "QG-STALE"}, initial, ui), undefined);
  assert.equal(events.qualityGateReviewDialog({run: runKey, gate: "QG-FAILED"}, reviewed, ui), undefined);
});

test("verified replacement keeps the failed first group's full evidence and links the later fixed group", () => {
  const replacement = failed({id: "QG-PASSED", group: "CG-NEW", round: 2, passed: true, commits: [
    {repo: "orders", base: "1".repeat(40), commit: "c".repeat(40)},
    {repo: "stock", base: "2".repeat(64), commit: "d".repeat(64)},
  ]});
  const html = events.qualityGateCard(run({status: "passed", current: replacement, history: [
    failed({review, replacement: {gate: "QG-PASSED", group: "CG-NEW", at: "2026-12-10"}}), replacement,
  ]}), ui);
  for (const value of ["CG-FAILED", "CG-NEW", "a".repeat(40), "d".repeat(64), "具名测试复核"]) assert.ok(html.includes(value));
  assert.match(html, /#delivery\/req-quality-v1\/quality-gates\/QG-PASSED/);
  assert.equal((html.match(/data-quality-gate="QG-PASSED"/g) ?? []).length, 1);
});

test("per-repository scan totals and escaped findings are separate from native test receipts", () => {
  const first = failed({checks: [{repo: "orders", passed: false, scanned_files: 3, binary_files: 1, scanned_bytes: 812}],
    findings: [{repo: "orders", path: "<touched>.py", line: 22, rule: "unreviewed-delivery-placeholder", message: "<待核对标记>"}],
    findings_truncated: true});
  const gate = {status: "failed", current: first, history: [first]};
  const html = events.qualityGateCard(run(gate, {validation: [{repo: "orders", commit: "a".repeat(40), passed: true}]}), ui);
  assert.match(html, /安全扫描/);
  assert.match(html, /扫描文件 跳过的二进制文件 扫描字节 orders <span>failed<\/span> 3 1 812/);
  assert.match(html, /&lt;touched>\.py<\/code> · 第 22 行/);
  assert.match(html, /unreviewed-delivery-placeholder/);
  assert.match(html, /&lt;待核对标记>/);
  assert.doesNotMatch(html, /<touched>|<待核对标记>/);
  assert.match(html, /回执仅保留部分发现/);
  assert.match(html, /#delivery\/req-quality-v1\/quality-gates\/tests/);
});

test("improvement board records failure, the human reviewer, and verified replacement without generic resolve", () => {
  const activity = {
    id: "event-quality", source: "security_quality_gate", state: "done", at: "2026-12-10", active: true,
    evidence: {gate: "QG-FAILED", policy: "quality-v1", group: "CG-FAILED", commits: {orders: "a".repeat(40)},
      suite: "security-scan", review},
    resolved_by: {gate: "QG-PASSED", group: "CG-NEW", commits: {orders: "c".repeat(40)}},
  };
  const record = (item, status) => ({key: runKey, improvement: {
    status: "active", summary: {open: 1, done: 0, withdrawn: 0},
    children: [{id: "quality-child", kind: "quality_gate_review", label: "安全与质量门禁", status, events: [item],
      decisions: [], revision: 1, manual_resolution_available: true}],
  }});
  const completed = events.improvementCard(record(activity, "done"), ui);
  assert.match(completed, /CG-FAILED/);
  assert.match(completed, /CG-NEW/);
  assert.match(completed, /具名测试复核/);
  assert.match(completed, /#delivery\/req-quality-v1\/quality-gates\/QG-PASSED/);
  const open = events.improvementCard(record({...activity, state: "open", resolved_by: null}, "open"), ui);
  assert.doesNotMatch(open, /标记已处理/);
});
