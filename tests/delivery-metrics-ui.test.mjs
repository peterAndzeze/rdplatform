import assert from "node:assert/strict";
import test from "node:test";
import {summarize, selectRows, renderMetrics, duration, metricsRoute, readSelection} from "../web/delivery-metrics.js";

const row = {project: "P", requirement: "R", title: "<b>规则</b>", version: 1, run: "abc", first: false,
  failure: "gate", type: "feature", automated: true, day: "2026-12-03", lead: 120, rework: 2, reviews: 1,
  timing: {queue: 5, execution: 70, human: 30, other: 15}};
const filters = {project: "all", type: "all", period: "7", focus: "all"};

test("first result denominator and automation denominator are independent", () => {
  const stats = summarize([row, {...row, first: true, lead: 0, rework: 0, timing: null},
    {...row, first: null, automated: false, lead: null, rework: 0, timing: null}]);
  assert.equal(stats.first, 1);
  assert.equal(stats.checked, 2);
  assert.equal(stats.auto, 2);
  assert.equal(stats.total, 3);
  assert.equal(stats.median, 60);
  assert.equal(stats.rework, 2);
  assert.equal(stats.timing.human, 30);
  assert.equal(summarize([]).median, null);
  assert.equal(duration(null), "—");
  assert.equal(duration(0), "0 秒");
});

test("time window includes today in Beijing and excludes missing dates except in all history", () => {
  const rows = [row, {...row, day:"2026-12-02"}, {...row, day:null}, {...row, day:"2026-12-10"}];
  assert.deepEqual(selectRows(rows, filters, "2026-12-09"), [row]);
  assert.equal(selectRows(rows, {...filters, period:"all"}, "2026-12-09").length, 4);
  for (const params of [{project:"other"}, {type:"technical"}]) {
    assert.deepEqual(selectRows(rows, {...filters, ...params}, "2026-12-09"), []);
  }
});

test("bookmark restores filters and a revoked project cannot fall back to all projects", () => {
  const selection = {...filters, project:"P /A", focus:"gate"};
  assert.deepEqual(readSelection(metricsRoute(selection).slice(1).split("/")), selection);
  assert.equal(selectRows([row], selection, "2026-12-09").length, 0);
});

test("report escapes labels and links to exact version and delivery", () => {
  const esc = v => String(v).replaceAll("<","&lt;").replaceAll(">","&gt;");
  const workspace = {delivery_metrics:[row], projects:{P:{name:"<script>"}}, workbench:{projects:[{id:"P", name:"<script>"}]}};
  const html = renderMetrics(workspace, {...filters,period:"all"}, {esc, heading:()=>"heading"});
  assert.ok(html.includes("href=\"#requirements/R/1\"") && html.includes("href=\"#delivery/abc\""));
  assert.ok(!html.includes("<script>") && !html.includes("<b>规则") && html.includes("&lt;b&gt;规则"));
  const empty = renderMetrics({...workspace, delivery_metrics:[]}, filters, {esc,heading:()=>"heading"});
  assert.doesNotMatch(empty, /NaN|Infinity|未定义|undefined/);
});

test("conversation adoption uses only reviewed items from matching visible deliveries", () => {
  const view = {workbench:{projects:[{id:"P",name:"项目"}]}, delivery_metrics:[row], runs:{
    abc:{improvement:{conversation_review:{reviewed:0, pending:3, adopted:0}, conversation_outcomes:{measured:0}}},
    other:{improvement:{conversation_review:{reviewed:100, adopted:98}, conversation_outcomes:{measured:42}}}
  }};
  const show = () => renderMetrics(view, {...filters,period:"all"}, {esc:String, heading:()=>""});
  assert.match(show(), /待复核 3 条/);
  assert.match(show(), /暂无复核结果/);
  assert.doesNotMatch(show(), /98%|42 条/);
  view.runs.abc.improvement.conversation_review = {reviewed:3,pending:1,adopted:2};
  view.runs.abc.improvement.conversation_outcomes.measured = 1;
  assert.match(show(), /采纳率 66.7%/);
  assert.match(show(), /已核验返工回执 1 条/);
  assert.match(show(), /#delivery\/abc\/section\/improve/);
});
