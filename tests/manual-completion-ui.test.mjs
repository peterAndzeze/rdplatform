import assert from "node:assert/strict";
import test from "node:test";
import {projectAccessCard} from "../web/access.js";
import {completionCard, completionDialog, completionLabel, rehearsalOptions, rehearsalPanel}
  from "../web/manual-completion.js";

const esc = value => String(value ?? "").replaceAll("&", "&amp;").replaceAll('"', "&quot;").replaceAll("<", "&lt;");
const ui = {esc, btn: (label, action) => action + " " + label, time: t => t};
const confirmation = {run:"r", version:2, group:"CG-12", snapshot:"nonce"};
const run = {key:"r", version:2, requirement:"REQ-1", status:"tracked_ready",
  tasks:[{repo:"ledger",change:{commit:"1".repeat(40)}}, {repo:"orders",change:{commit:"2".repeat(64)}}],
  completion:{confirmation, current:null, reason:"", history:[]}};

test("manual action only on a confirmable group and dialog binds both full commits", () => {
  assert.match(completionCard(run, ui), /ui:complete_delivery 完成/);
  assert.match(completionLabel(run), /待确认上线/);
  const dialog = (...args) => args;
  const [title, action, body, payload] = completionDialog(run, "<title>", dialog, esc);
  assert.match(title, /确认上线/);
  assert.equal(action, "complete_delivery");
  assert.deepEqual(payload, confirmation);
  assert.ok(body.includes("1".repeat(40)) && body.includes("2".repeat(64)));
  assert.match(body, /&lt;title>/);
  assert.match(body, /v2/);
  assert.match(body, /name="pipeline"/);
  assert.match(body, /name="note"/);
  assert.doesNotMatch(body, /name="(group|run|version|actor|snapshot)"/);
  const blocked = {...run, completion:{...run.completion, confirmation:null, reason:"验证失败"}};
  assert.match(completionCard(blocked, ui), /验证失败/);
  assert.doesNotMatch(completionCard(blocked, ui), /ui:complete_delivery|已上线/);
  assert.equal(completionDialog(blocked, "", dialog, esc), undefined);
});

test("receipt has its own human provenance, safe link and prior editions", () => {
  const group = {id:"CG-12", commits:run.tasks.map(row => ({repo:row.repo,commit:row.change.commit}))};
  const current = {group, version:2, actor:{name:"产品甲"}, at:"2026-01-01", pipeline:"https://ci.example/run/5",
    note:"<img src=bad>"};
  const data = {...run, completion:{current, history:[{...current,actor:{name:"旧记录"},pipeline:"javascript:alert(1)"}]}};
  const html = completionCard(data, ui);
  assert.match(html, /产品甲/);
  assert.match(html, /旧记录/);
  assert.match(html, /https:\/\/ci\.example\/run\/5/);
  assert.match(html, /noopener noreferrer/);
  assert.doesNotMatch(html, /<img|javascript:|ui:complete_delivery|验收通过/);
  assert.match(completionLabel(data), /已上线/);
  assert.equal(completionCard({kind:"sample"}, ui), "");
});

test("deployment is an optional collapsed action with no automatic defaults", () => {
  assert.equal(rehearsalPanel("", "r", esc), "");
  const html = rehearsalPanel("部署到测试环境", "r", esc);
  assert.match(html, /<details/);
  assert.doesNotMatch(html, / open/);
  const options = rehearsalOptions("<section>分步发布</section>", false);
  assert.match(options, /name="deploy_to_test"/);
  assert.match(options, /分步发布/);
  assert.doesNotMatch(options, / checked| open/);
  assert.match(rehearsalOptions("", true), / disabled/);
});

test("access settings explain manual confirmation to members without exposing the action to AI employees", () => {
  const actor = {role:"owner"};
  const grant = {repos:["orders"], environments:{preproduction:["read","approve"]}};
  const data = {actor, projects:{P:{id:"P",name:"订单",repos:[{name:"orders"}]}},
    maintenance:{members:[{id:"dev",name:"编辑甲",role:"editor"}]},
    access:{employees:[{id:"bot",name:"助手",role:"测试"}],effective:{P:grant}}};
  const tools = {...ui, badge:esc, card:(title,body)=>title+body, table:(_,rows)=>rows.join("")};
  const member = projectAccessCard(data, {project:"P",subject:"dev"}, tools);
  assert.match(member,/确认上线/);
  assert.match(member,/全部仓库/);
  assert.match(member,/预发布环境/);
  const bot = projectAccessCard(data, {project:"P",subject:"bot",kind:"employee"}, tools);
  assert.doesNotMatch(bot,/确认上线|审批发布/);
  const editor = projectAccessCard({...data,actor:{role:"editor"}}, {}, tools);
  assert.match(editor,/确认上线/);
  const viewer = projectAccessCard({...data,actor:{role:"viewer"}}, {}, tools);
  assert.doesNotMatch(viewer,/确认上线/);
});
