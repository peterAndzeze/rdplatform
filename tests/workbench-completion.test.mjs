import assert from "node:assert/strict";
import test from "node:test";
import {renderWorkbench} from "../web/workbench.js";

const ui = {
  esc:value => String(value ?? "").replaceAll("<", "&lt;"),
  heading:title => title, card:(title,body) => title + body, empty:message => message, time:value => value,
};
const projects = [{id:"a", name:"订单"}, {id:"b", name:"库存"}];

test("workbench separates a manual confirmation from acceptance and filters by project", () => {
  const workspace = {
    workbench:{projects, items:[{id:"completion:run1", kind:"confirmation", path:"delivery/run1",
      project:"a", title:"订单修订", detail:"待确认上线"}]},
    requirements:{req1:{id:"req1", title:"订单<修订>"}},
    runs:{run1:{requirement:"req1", version:2, completion:{confirmation:{}}}},
    delivery_metrics:[],
  };
  const render = (project = "all") => renderWorkbench(workspace, {project}, ui);
  assert.match(render(), /待确认上线/);
  assert.match(render(), /确认上线 →/);
  assert.match(render(), /#delivery\/run1\/section\/overview/);
  assert.doesNotMatch(render("b"), /待确认上线/);
  workspace.workbench.items = [];
  workspace.workbench.recent_completions = [{run:"run1", project:"a", at:"2026-12-15"}];
  workspace.runs.run1.completion = {current:{note:"private"}};
  const page = render("a");
  assert.match(page, /最近人工确认上线/);
  assert.match(page, /订单&lt;修订>/);
  assert.match(page, /req1 · v2 · 2026-12-15/);
  assert.match(page, /#delivery\/run1\/section\/overview/);
  assert.doesNotMatch(page, /private|待确认上线|最近通过验收|测试部署通过/);
  assert.doesNotMatch(render("b"), /最近人工确认上线/);
  delete workspace.runs.run1;
  assert.doesNotMatch(render(), /最近人工确认上线/);
});
