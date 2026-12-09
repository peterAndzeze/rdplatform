import assert from "node:assert/strict";
import test from "node:test";
import * as design from "../web/requirement-design.js";

const esc = value => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
const ui = {
  esc, time: value => value,
  pre: value => `<pre>${esc(value)}</pre>`,
  card: (title, content, trailing = "") => `<section><h2>${title}</h2>${trailing}${content}</section>`,
  badge: value => `<span>${esc(value)}</span>`,
  empty: value => `<p>${esc(value)}</p>`,
  link: (label, route) => `<a href="#${route}">${label}</a>`,
  btn: (label, action, payload, _style, enabled = true) => enabled
    ? `<button data-action="${action}" data-payload='${JSON.stringify(payload)}'>${label}</button>` : "",
  dialog: (title, action, content, payload, submit) => ({title, action, content, payload, submit}),
};
const subscription = (overrides = {}) => ({
  source: "orders", issue: 42, project: "P-ORDER", enabled: true, status: "available", can_import: true,
  url: "https://github.com/company/orders/issues/42",
  title: "加入验收回执", revision: "rev-new",
  snapshot: {title: "加入验收回执", body: "<script>doNotExecute()</script>\n验收通过"},
  ...overrides,
});
const state = ({canManage = true, rows = [subscription()]} = {}) => ({
  actor: {id: "registered-owner", role: "owner"},
  projects: {"P-ORDER": {name: "订单"}, "P-STOCK": {name: "库存"}},
  requirements: {"REQ-ISSUE": {id: "REQ-ISSUE", project: "P-ORDER", active: 1}},
  github_issues: {can_manage: canManage, sources: [
    {alias: "orders", project: "P-ORDER", repository: "company/orders"},
    {alias: "stock", project: "P-STOCK", repository: "company/stock"},
    {alias: "hidden", project: "P-HIDDEN", repository: "private/outside"},
  ], subscriptions: rows},
});
const target = {source: "orders", issue: 42, revision: "rev-new"};

test("registered intake only offers visible configured repository choices and a numeric issue number", () => {
  const dialog = design.githubIssueDialog("ui:subscribe_github_issue", {project: "P-ORDER"}, state(), ui);
  assert.equal(dialog.action, "subscribe_github_issue");
  assert.match(dialog.content, /company\/orders/);
  assert.doesNotMatch(dialog.content, /company\/stock|private\/outside|name="url"|name="token"/);
  assert.match(dialog.content, /name="issue"[^>]*inputmode="numeric"/);
  assert.equal(design.githubIssueDialog("ui:subscribe_github_issue", {project: "P-ORDER"}, state({canManage: false}), ui), undefined);
});

test("import confirmation shows escaped issue text and is bound to the newest exact snapshot", () => {
  const data = state();
  const board = design.githubIssuesBoard(data, ui, "P-ORDER");
  assert.match(board, /核对并导入/);
  assert.doesNotMatch(board, /<script>/);
  const dialog = design.githubIssueDialog("ui:import_github_issue", target, data, ui);
  assert.equal(dialog.action, "import_github_issue");
  assert.deepEqual(dialog.payload, target);
  assert.match(dialog.content, /&lt;script>doNotExecute\(\)&lt;\/script>/);
  assert.match(dialog.content, /rev-new/);
  assert.equal(design.githubIssueDialog("ui:import_github_issue", {...target, revision: "rev-old"}, data, ui), undefined);
  assert.equal(design.githubIssueDialog("ui:import_github_issue", target, state({canManage: false}), ui), undefined);
});

test("updated and stopped rows preserve their imported evidence while blocking accidental writes", () => {
  const changed = subscription({status: "update_pending", requirement: "REQ-ISSUE", imported_revision: "rev-old",
    imported_snapshot: {title: "已导入标题", body: "已导入正文"}});
  const stopped = subscription({enabled: false, status: "stopped", requirement: "REQ-ISSUE", imported_revision: "rev-old"});
  const waiting = subscription({issue: 12, status: "waiting", title: null, revision: null});
  const board = design.githubIssuesBoard(state({rows: [changed, stopped, waiting]}), ui);
  assert.match(board, /远端更新待核对/);
  assert.match(board, /需求已确认 v1/);
  assert.match(board, /rev-old/);
  assert.match(board, /rev-new/);
  assert.match(board, /核对 Issue 版本差异/);
  assert.match(board, /已导入正文/);
  assert.match(board, /恢复订阅/);
  assert.match(board, /等待首次读取/);
  assert.doesNotMatch(board, /核对并导入/);
  assert.equal(design.githubIssueDialog("ui:import_github_issue", target, state({rows: [stopped]}), ui), undefined);
});

test("requirement and delivery details can follow only the canonical issue and its scoped writeback", () => {
  const linked = subscription({requirement: "REQ-ISSUE", requirement_version: 1, status: "imported", imported_revision: "rev-new",
    writeback: {status: "posted", stage: "deployed", id: 96, url: "https://github.com/company/orders/issues/42#issuecomment-96"},
  });
  const view = state({canManage: false, rows: [linked]});
  const html = design.githubIssueEvidence(view, "REQ-ISSUE", ui, 1);
  assert.match(html, /GitHub Issue 来源/);
  assert.match(html, /https:\/\/github\.com\/company\/orders\/issues\/42#issuecomment-96/);
  assert.match(html, /测试部署已回写/);
  assert.doesNotMatch(html, /data-action|doNotExecute/);
  assert.match(design.githubIssueEvidence(view, "REQ-ISSUE", ui, 2), /回写记录对应导入的需求 v1/);
  assert.match(design.githubIssuesBoard(view, ui), /#requirements\/REQ-ISSUE\/1/);
  assert.equal(design.githubIssueEvidence(view, "REQ-OTHER", ui), "");
  const unsafe = state({rows: [{...linked, url: "javascript:alert(1)", writeback: {
    ...linked.writeback, url: "https://github.com/another/private/issues/3#issuecomment-96",
  }}]});
  const rendered = design.githubIssueEvidence(unsafe, "REQ-ISSUE", ui);
  assert.doesNotMatch(rendered, /javascript:|another\/private/);
});
