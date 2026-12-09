import assert from "node:assert/strict";
import test from "node:test";
import * as access from "../web/access.js";

const esc = value => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
const ui = {
  esc,
  time: value => value,
  card: (title, body, control) => `<section><h2>${esc(title)}</h2>${control}${body}</section>`,
  badge: label => `<span>${esc(label)}</span>`,
  table: (head, rows) => [...head, ...rows.flat()].join(" "),
  link: (label, href) => `<a href="#${href}">${esc(label)}</a>`,
  btn: (label, action, payload, _style, show = true) => show
    ? `<button data-action="${action}" data-payload='${JSON.stringify(payload)}'>${label}</button>` : "",
  dialog: (title, action, body, payload, submit) => ({title, action, body, payload, submit}),
};
const firstKey = "req-982cfbc7-v1";
const secondKey = "req-iteration-v1";
const first = (fields = {}) => ({
  key: firstKey, version: 1,
  managed_baseline: {generation: 0, eligible: true, can_request: false, can_decide: false, deployment: "TD-1", ...fields},
});
const request = (status, fields = {}) => ({
  id: "MB-1", status, deployment: "TD-1", group: "CG-1", generation: 0,
  requested_by: {id: "requester", name: "项目负责人"}, requested_at: "2026-12-09",
  repositories: [
    {repo: "orders", base: "a".repeat(40), commit: "b".repeat(40)},
    {repo: "inventory", base: "c".repeat(64), commit: "d".repeat(64)},
  ],
  ...fields,
});
const workspace = (actor, ...runs) => ({actor, runs: Object.fromEntries(runs.map(run => [run.key, run]))});
const owner = {id: "requester", role: "owner"};
const independentOwner = {id: "reviewer", role: "owner"};

test("requesting a baseline only uses the service's current eligible deployment", () => {
  const own = first({can_request: true});
  const action = access.managedBaselineDialog("request_managed_baseline", {run: own.key, deployment: "TD-1"}, own,
    independentOwner, ui);
  assert.deepEqual(action.payload, {run: own.key, deployment: "TD-1"});
  assert.equal(access.managedBaselineDialog("request_managed_baseline", {run: own.key, deployment: "TD-old"}, own,
    independentOwner, ui), undefined);
  const html = access.managedBaselineCard(own, workspace(owner, own), ui);
  assert.match(html, /申请采用托管基线/);
  const stale = first({can_request: false, reason: "测试部署已变化"});
  assert.doesNotMatch(access.managedBaselineCard(stale, workspace(owner, stale), ui), /data-action/);
  assert.match(access.managedBaselineCard(stale, workspace(owner, stale), ui), /测试部署已变化/);
  assert.equal(access.managedBaselineDialog("request_managed_baseline", {run: stale.key}, stale, owner, ui), undefined);
});

test("only an eligible independent approver can submit exact pending decisions", () => {
  const own = first({can_decide: true, request: request("pending")});
  const reviewer = access.managedBaselineCard(own, workspace(independentOwner, own), ui);
  assert.match(reviewer, /批准基线更新/);
  assert.match(reviewer, /驳回基线更新/);
  assert.match(reviewer, /a{40}/);
  assert.match(reviewer, /d{64}/);
  assert.doesNotMatch(access.managedBaselineCard(own, workspace(owner, own), ui), /data-action/);
  assert.equal(access.managedBaselineDialog("approve_managed_baseline", {baseline_request: "MB-old"}, own,
    independentOwner, ui), undefined);
  for (const verb of ["approve_managed_baseline", "reject_managed_baseline"]) {
    const action = access.managedBaselineDialog(verb, {baseline_request: "MB-1"}, own, independentOwner, ui);
    assert.deepEqual(action.payload, {run: own.key, baseline_request: "MB-1"});
  }
});

test("registered editors use projected grants and stable identity for approval", () => {
  const editor = {id: "reviewer", role: "editor", name: "项目负责人"};
  const ready = first({can_request: true});
  assert.match(access.managedBaselineCard(ready, workspace(editor, ready), ui), /申请采用托管基线/);
  const application = access.managedBaselineDialog("request_managed_baseline", {deployment: "TD-1"}, ready, editor, ui);
  assert.match(application.body, /已登记且具备审批权限的成员/);

  const pending = first({can_decide: true, request: request("pending")});
  const reader = {id: "requester", role: "editor", name: "变更后的显示名"};
  const decision = {baseline_request: "MB-1"};
  assert.match(access.managedBaselineCard(pending, workspace(editor, pending), ui), /批准基线更新/);
  assert.equal(access.managedBaselineDialog("approve_managed_baseline", decision, pending, editor, ui).action,
    "approve_managed_baseline");
  assert.doesNotMatch(access.managedBaselineCard(pending, workspace(reader, pending), ui), /data-action/);
  assert.equal(access.managedBaselineDialog("approve_managed_baseline", decision, pending, reader, ui), undefined);
  assert.equal(access.managedBaselineDialog("approve_managed_baseline", decision, pending, {role: "editor"}, ui), undefined);

  const denied = first({request: request("pending")});
  assert.doesNotMatch(access.managedBaselineCard(denied, workspace(editor, denied), ui), /data-action/);
  assert.equal(access.managedBaselineDialog("approve_managed_baseline", decision, denied, editor, ui), undefined);
});

test("approved baseline history keeps exact author, decision, and visibility-scoped two-cycle links", () => {
  const own = first({generation: 1, eligible: false, request: request("approved", {
    decided_at: "2026-12-10", decided_by: {id: "reviewer", name: "另一负责人"},
  })});
  const second = {key: secondKey, version: 2, managed_baseline: {
    generation: 1, eligible: false, source_run: firstKey, source_request: "MB-1",
  }};
  const unrelated = {key: "irrelevant", managed_baseline: {source_run: firstKey, source_request: "MB-0"}};
  const view = workspace(independentOwner, own, second, unrelated);
  const html = access.managedBaselineCard(own, view, ui);
  assert.match(html, /已更新项目基线/);
  assert.match(html, /另一负责人/);
  assert.match(html, /#delivery\/req-iteration-v1/);
  assert.doesNotMatch(html, /irrelevant/);
  assert.match(access.managedBaselineCard(second, view, ui), /#delivery\/req-982cfbc7-v1/);
  assert.doesNotMatch(access.managedBaselineCard(second, workspace(owner, second), ui), /#delivery\/req-982cfbc7-v1/);
  assert.equal(access.managedBaselineCard({key: "legacy-delivery"}, view, ui), "");
});

test("stale pending and rejected requests keep their audit history without decision actions", () => {
  for (const status of ["pending", "rejected"]) {
    const own = first({eligible: false, can_decide: false, request: request(status), reason: "测试部署或基线已变化"});
    const html = access.managedBaselineCard(own, workspace(independentOwner, own), ui);
    assert.match(html, /MB-1/);
    assert.match(html, /项目负责人/);
    assert.doesNotMatch(html, /data-action/);
    assert.match(html, status === "pending" ? /测试部署或基线已变化/ : /已驳回/);
  }
});
