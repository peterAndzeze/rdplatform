import assert from "node:assert/strict";
import test from "node:test";
import * as events from "../web/improvement-events.js";

const esc = value => String(value ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const ui = {esc, card:(title, body) => title + body};
const github = {
  polls:23, failures:3, recoveries:1, last_failure:1735689618, last_recovery:1735689683, last_gap_seconds:65,
  history:[{at:1735689683,status:"active",repositories:2}, {at:1735689618,status:"retrying",repositories:1}],
};
const conversation = {
  managed:true, enabled:2, semantic:1, received:12, classified:7, queued:3, retrying:1,
  delivered:8, stopped:2, recovered:4, next_attempt:1735689690,
  history:[{at:1735689660,status:"retrying",attempts:2,acknowledged:1},
    {at:1735689650,status:"delivered",attempts:1,acknowledged:3}],
};
function show(monitor, extra = {}) {
  assert.equal(typeof events.subscriptionMonitorCard, "function");
  return events.subscriptionMonitorCard({key:"run-2",subscription_monitor:monitor,...extra},ui);
}

test("no monitor or no authorized streams adds no section",()=>{
  assert.equal(show(undefined),"");
  assert.equal(show({github:null,conversation:null}),"");
});

test("independent sources keep PR recovery, forwarder delivery and analysis separate",()=>{
  const html=show({github,conversation},{github_subscription:{status:"active"}});
  for (const label of ["订阅与补收","读取 23 轮","失败 3 轮","恢复 1 次","1 分 5 秒","读取 2 个 PR",
    "启用 2 个来源","本机研判授权 1 个","收到 12 轮","已研判 7 轮","已送达 8","其中补收 4",
    "排队 3","待重试 1","已停止 2","下次尝试","尝试 2 次","已确认 1 个请求"])
    assert.ok(html.includes(label),label);
  assert.equal((html.match(/<details /g) ?? []).length,2);
  assert.ok(html.indexOf("读取 2 个 PR")<html.indexOf("读取 1 个 PR"));
  assert.match(html,/datetime="2025-01-01T00:01:23.000Z"/);
  assert.doesNotMatch(html,/data-action|<button/);
});

test("shared cooldown is distinct from an attempted read and a stopped subscription keeps its history",()=>{
  const html=show({github:{...github,history:[{at:1735689700,status:"cooldown",repositories:0}]}},
    {github_subscription:{status:"stopped"}});
  assert.match(html,/订阅已停止/);
  assert.match(html,/共享限流/);
  assert.doesNotMatch(html,/读取 0 个 PR|授权会话/);
});

test("conversation-only delivery shows grants without inferring a queue from receiver counts",()=>{
  const html=show({conversation:{managed:false, enabled:1, semantic:0,received:2,classified:0}});
  assert.match(html,/授权会话/);
  assert.match(html,/未托管/);
  assert.match(html,/已研判 0 轮/);
  assert.doesNotMatch(html,/GitHub|已送达|下次尝试|排队/);
});

test("empty streams do not imply successful delivery, authorization or an epoch retry",()=>{
  const html=show({github:{polls:0,failures:0,recoveries:0,history:[]},
    conversation:{...conversation,enabled:0,semantic:0,history:[],next_attempt:null}},
    {github_subscription:{status:"active"}});
  assert.match(html,/尚无读取记录/);
  assert.match(html,/当前没有启用的会话来源/);
  assert.doesNotMatch(html,/下次尝试|<details|1970|Invalid Date|undefined/);
});

test("unsupported or malicious values cannot create markup, false successes or leak sender metadata",()=>{
  const attack='"><img src=x onerror=throw(1)>';
  const html=show({github:{...github,polls:attack,last_failure:1e30,last_gap_seconds:-8,
      history:[{status:"__proto__",at:attack,repositories:attack}]},
    conversation:{...conversation,classified:attack,history:[{status:attack,attempts:attack,acknowledged:attack,at:null,
      excerpt:"private text",secret_env:"private key"}]}},
    {key:attack,github_subscription:{status:attack}});
  assert.doesNotMatch(html,/<img|private|__proto__|Invalid Date|读取成功|-8 秒|1970/);
  assert.match(html,/待核实/);
});

test("unavailable local sender cannot be mistaken for an empty or healthy queue",()=>{
  const html=show({conversation:{...conversation,available:false}});
  assert.match(html,/队列暂不可读/);
  assert.match(html,/已研判 7 轮/);
  assert.doesNotMatch(html,/下次尝试|已送达|待重试|排队|<details/);
});

test("stopping a subscription is a state change, not a read with zero PRs",()=>{
  const html=show({github:{...github,history:[{at:1735689700,status:"stopped",repositories:0}]}},
    {github_subscription:{status:"stopped"}});
  assert.match(html,/读取已停止/);
  assert.doesNotMatch(html,/读取 0 个 PR/);
});
