import test from "node:test";
import assert from "node:assert/strict";
import {teamContext} from "../web/teams.js";
import * as cards from "../web/project-repair.js";

const ui={esc:x=>String(x??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;")};
const sha=c=>c.repeat(40), group=c=>"CG-"+c.repeat(64);
const approve="approve_network_skill", rollback="rollback_network_skill";
const authorize="authorize_project_network", cancel="cancel_project_network";
const roles=["intake","product","engineering","qa"].map(id=>({id,name:id}));
const projects=["orders","stock","settle","notify"];
const titles=["门店订单","库存","清结算","售后提醒"];
const files=["Limit.java","Reminder.java"];
const skill={id:"hidden-skill",version:2,status:"review",guidance:"同步检查多个条件及分摊金额",failures:1,successes:1,uses:0};

function fixture(phase="available"){
  const finished=phase==="passed";
  const ws={workspace:"lab",team_roles:roles,actor:{role:"owner"},product_teams:[{id:"team",projects}],
    requirements:{},projects:{},runs:{}};
  const nodes=projects.map((project,i)=>{
    const run=project+"-run",requirement="r-"+project,version=6,repo=project;
    const commit={repo,base:sha("a"),commit:sha(String(i+1))};
    const criterion=["AC-04","AC-02","AC-03","AC-21"][i];
    const n={project,requirement,version,run,criterion,project_name:titles[i],title:titles[i]+"本期规则",
      requires:[[],["orders"],["orders"],["stock","settle"]][i],level:[1,2,2,3][i],
      paths:{[repo]:i===3?[...files]:["Policy.java"]},approved:finished,status:finished?"verified":"pending",
      commits:finished?[commit]:[],group:finished?group(String(i+1)):""};
    ws.projects[project]={id:project,name:n.project_name};
    ws.requirements[requirement]={id:requirement,project,title:n.title,active:version,revisions:[{number:version,source:"条款\n"+criterion+" 规则"}]};
    ws.runs[run]={key:run,version,requirement,tasks:[{...commit,change:commit}],status:finished?"tracked_verified":"tracked",
      validation:[{...commit,passed:true,returncode:0}],workflow:finished?{status:"completed"}:null};
    return n;
  });
  const here=nodes[3];
  const trial=(id,passed)=>({digest:id.repeat(64),groups:Object.fromEntries(nodes.map(n=>[n.project,n.group])),
    passed,results:[{id:"within",inputs:[2,3],expected:[[1],[2],[2],[1,50]],actual:[[1],[2],[2],passed?[1,50]:[0,20]],passed,trace:id.repeat(32)}]});
  const row={id:"secret-plan",token:"secret-token",side:here.project,phase,limited:false,nodes,
    trials:finished?[trial("a",false),trial("b",true)]:[],receipts:finished?[trial("c",true)]:[],
    repair_project:finished?here.project:"",skill:finished?{...skill}:null,actions:[approve,authorize,cancel,rollback]};
  if(finished)row.trials[0].groups.notify=group("f");
  const view={product:"team",project:here.project,requirement:here.requirement,version:here.version,
    stages:roles.map(({id})=>({role:id,status:"shared"})),latest:true,editable:true,networks:[row]};
  const ctx=(role="qa")=>teamContext(ws,["teams","team",view.requirement,"6",role]);
  return {view,row,ws,ctx,here,nodes,render:role=>cards.repairCards(view,ctx(role),ui),
    command:action=>cards.networkCommand(view,ctx(),0,action)};
}

test("按依赖顺序展示并行项目、本项目的授权范围和四岗入口",()=>{
  const f=fixture(),html=f.render();
  assert.match(html,/多项目协同/);
  for(const name of titles)assert.ok(html.includes(name));
  assert.equal((html.match(/data-pn-level=/g)||[]).length,3);
  assert.match(html,/并行/);
  assert.match(html,/#requirements\/r-notify\/6\/source\/2/);
  assert.match(html,/#teams\/team\/r-stock\/6\/qa/);
  for(const path of files)assert.ok(html.includes(path));
  assert.equal(new Set(roles.map(r=>/data-pn-guide[^>]*>([^<]+)/.exec(f.render(r.id))?.[1])).size,4);
  assert.doesNotMatch(html,/secret-plan|secret-token|data-network-action="approve|data-network-action="cancel/);
});

test("限定操作类型与授权人，只回传本项目令牌，已授权时只能撤销",()=>{
  const f=fixture();
  const payload={requirement:"r-notify",version:6,id:"secret-plan",token:"secret-token"};
  assert.deepEqual(f.command(authorize),payload);
  for(const key of [cancel,approve,"toString","start_workflow"])assert.equal(f.command(key),undefined);
  f.row.phase="authorizing";
  f.here.approved=true;
  assert.equal(f.command(authorize),undefined);
  assert.deepEqual(f.command(cancel),payload);
  f.row.phase="running";
  assert.equal(f.command(cancel),undefined);
  f.row.phase="authorizing";
  for(const key of [()=>{f.row.actions=[]},()=>{f.row.token=""},()=>{f.view.editable=false},()=>{f.ws.actor.role="editor"}]){
    key();
    assert.equal(f.command(cancel),undefined);
  }
});

test("过期、跨团队、项目越权、基线仓库和依赖不一致时不授权",()=>{
  for(const change of [f=>f.ws.actor.role="editor",f=>f.row.actions=[],f=>f.view.editable=false,f=>f.view.latest=false,
    f=>f.view.product="other",f=>f.row.side="stock",f=>f.view.stages[1].status="restricted",
    f=>delete f.ws.projects.stock,f=>f.ws.projects.stock.delivery_repositories_accessible=false,
    f=>f.ws.runs["orders-run"].status="scope_limited",f=>f.ws.requirements["r-orders"].active++,
    f=>f.here.paths.notify=["../Other.java"],f=>f.here.paths.other=["Other.java"],
    f=>f.nodes[0].requires=["notify"],f=>f.here.requires=["unknown"],f=>f.here.requires=["settle","settle"],
    f=>f.row.nodes.push(f.nodes[0]),f=>f.row.phase="stale",f=>f.here.level=2]){
    const f=fixture();
    change(f);
    assert.equal(f.command(authorize),undefined,String(change));
    assert.doesNotMatch(f.render(),/data-network-action="authorize/);
  }
});

test("单侧权限只显示自己的项目，遮蔽另一方的状态、文件、摘要、Skill 和联合结果",()=>{
  const f=fixture("passed");
  f.row.limited=true;
  f.row.reason="隐藏项目机密";
  const html=f.render();
  assert.match(html,/售后提醒/);
  assert.doesNotMatch(html,/订单|清结算|库存|orders|settle|AC-02|within|Policy.java|联合通过|同步检查|隐藏项目机密|data-network-action=/);
  assert.equal(f.command(approve),undefined);
  f.row.nodes=[f.here];
  assert.match(f.render(),/仅.*本项目/);
  f.row.limited=false;
  assert.equal(f.command(approve),undefined);
});

test("验收展示三轮各项目实际值，标出返修项目、旧组和新组，不把预验计入正式通过",()=>{
  const f=fixture("passed");
  const html=f.render();
  assert.match(html,/联合通过/);
  assert.match(html,/重新提交/);
  assert.match(html,/正式核验/);
  assert.match(html,/预验/);
  assert.match(html,/AC-21/);
  assert.match(html,/0、20/);
  assert.match(html,/1、50/);
  assert.match(html,/#delivery\/notify-run\/section\/workflow/);
  assert.ok(html.includes(group("f").slice(0,12)));
  for(const change of [f=>f.row.receipts=[],f=>f.row.trials=[],f=>f.nodes[0].approved=false,
    f=>f.nodes[1].status="retest",f=>f.row.receipts[0].groups.stock=group("f"),
    f=>f.row.receipts[0].results[0].expected[1][0]++,f=>f.row.receipts[0].results[0].inputs[1]++,
    f=>f.row.receipts[0].digest=f.row.trials[1].digest,f=>f.ws.runs["stock-run"].validation[0].passed=false,
    f=>f.row.trials[1].results[0].actual.pop(),f=>f.row.receipts[0].results[0].actual[3][0]--]){
    const q=fixture("passed");
    change(q);
    assert.doesNotMatch(q.render(),/联合通过|批准并启用/,String(change));
    assert.equal(q.command(approve),undefined);
  }
});

test("Skill 审批与回退分离，说明经转义，不下发 Skill 或协同令牌",()=>{
  const f=fixture("passed");
  f.row.skill.guidance="<script>校验</script>";
  const html=f.render();
  assert.match(html,/批准并启用/);
  assert.match(html,/&lt;script>/);
  assert.doesNotMatch(html,/hidden-skill|secret-|<script>|data-network-action="rollback/);
  assert.equal(f.command(approve).id,f.row.id);
  assert.equal(f.command(rollback),undefined);
  f.row.skill.status="active";
  assert.equal(f.command(approve),undefined);
  assert.equal(f.command(rollback).token,f.row.token);
  assert.match(f.render(),/回退/);
  f.row.skill.status="rolled_back";
  assert.equal(f.command(rollback),undefined);
  f.row.phase="blocked";f.row.skill.status="review";f.row.actions=[approve];
  assert.equal(f.command(approve),undefined);
  assert.doesNotMatch(f.render(),/联合通过/);
  f.row.phase="stale";
  assert.doesNotMatch(f.render(),/校验|批准并启用/);
});

test("交付页只展示对应仓库多个已授权文件与结构化失败样本",()=>{
  const f=fixture("passed"),run=f.ws.runs["notify-run"];
  run.workflow.development={paths:files};
  const prior_group={id:f.here.group,commits:f.here.commits};
  const failure={failure_kind:"network_rpc",suite:"project-network/v1",digest:"f".repeat(64),repo:"notify",criterion:"AC-21",
    commits:f.here.commits,group:f.here.group,paths:[...files],examples:[{inputs:[1,3],expected:[1,50],actual:[0,20]}],output:"禁止展示"};
  const display=changes=>cards.projectFailure(run,{prior_group,failure:{...failure,...changes}},ui);
  assert.match(display({}),/0、20/);
  for(const path of files)assert.ok(display({}).includes(path));
  for(const invalid of [{group:group("2")},{paths:["Limit.java","other.java"]},{examples:[{inputs:[1],expected:[1],actual:["1"]}]}])
    assert.doesNotMatch(display(invalid),/0、20|其他|other|Limit.java|AC-21/);
  assert.doesNotMatch(display({}),/禁止展示/);
});

test("失效的旧授权不能启动新交付，有全量访问权的负责人仍能停用已启用版本",()=>{
  const f=fixture("passed");
  f.row.phase="stale";
  f.row.skill.status="active";
  assert.equal(f.command(rollback).id,f.row.id);
  assert.match(f.render(),/回退 Skill/);
  assert.doesNotMatch(f.render(),/within|data-pn-log=|联合通过|批准并启用/);
  f.row.limited=true;
  assert.equal(f.command(rollback),undefined);
});

test("每轮实测保留每项输入定义，预验失败时优先展示未通过的项目",()=>{
  const f=fixture("passed");
  f.row.phase="repairing";
  f.row.receipts=[];
  f.row.trials.pop();
  f.row.parameters=["quantity","days"];
  f.row.skill=null;
  assert.match(f.render(),/quantity = 2/);
  assert.match(f.render(),/days = 3/);
  assert.match(f.render(),/data-matched="false"/);
  assert.doesNotMatch(f.render(),/联合通过/);
});

test("无效的依赖层级、验收编号或测试文件不能带入授权",()=>{
  for(const change of [f=>f.here.requires=["notify"],f=>f.here.criterion="",f=>f.here.paths.notify=["Test.java"],
    f=>f.here.paths.notify=["invalid/../New.java"], f=>f.here.paths.notify=["PolicyTest.java"]]){
    const f=fixture();
    change(f);
    assert.equal(f.command(authorize),undefined);
  }
});

test("首屏先核对本项目的文件与授权，避免滚过其他项目才知道下一步",()=>{
  const f=fixture(),html=f.render();
  const control=html.indexOf('data-network-action="authorize_project_network"');
  assert.ok(control>0 && control<html.indexOf("data-pn-level="));
  assert.ok(html.slice(0,control).includes("Reminder.java"));
  assert.ok(html.slice(0,control).includes("售后提醒"));
  assert.doesNotMatch(html.slice(0,control),/Policy.java/);
});

test("开始联调后，当事项目只按已签名路径呈现失败回执",()=>{
  const f=fixture("passed"),run=f.ws.runs["notify-run"];
  run.workflow.development={paths:[...files,"Extra.java"]};
  const prior_group={id:f.here.group,commits:f.here.commits};
  const failure={failure_kind:"network_rpc",suite:"project-network/v1",digest:"f".repeat(64),repo:"notify",criterion:"AC-21",
    commits:f.here.commits,group:f.here.group,paths:[...files],examples:[{inputs:[1,3],expected:[1,50],actual:[0,20]}]};
  assert.doesNotMatch(cards.projectFailure(run,{prior_group,failure},ui),/0、20|AC-21/);
});

test("本项目尚未签署时提示签署，其他项目已签署也不能显示成等待他人",()=>{
  const f=fixture();
  f.row.phase="authorizing";
  f.nodes.slice(0,3).forEach(n=>n.approved=true);
  assert.match(f.render(),/售后提醒待授权/);
  assert.doesNotMatch(f.render(),/等待其余项目/);
  f.row.actions=[];
  assert.doesNotMatch(f.render(),/授权本项目/);
});

test("四方已复核时等待正式核验，不再提示仍需复核",()=>{
  const f=fixture("passed");
  f.row.phase="review";
  f.row.receipts=[];
  f.row.skill=null;
  assert.match(f.render(),/待正式核验/);
  assert.doesNotMatch(f.render(),/等待各项目完成研发和测试复核/);
});

test("交付页区分内置多文件返修策略与实际使用的 Skill 版本",()=>{
  const f=fixture("passed"),run=f.ws.runs["notify-run"];
  run.workflow.development={paths:files};
  const prior_group={id:f.here.group,commits:f.here.commits};
  const display=skill=>cards.projectFailure(run,{prior_group,skill:{version:"project-network/v1"},
    failure:{failure_kind:"network_rpc",suite:"project-network/v1",digest:"f".repeat(64),repo:"notify",criterion:"AC-21",
      commits:f.here.commits,group:f.here.group,paths:files,skill,examples:[{inputs:[1,3],expected:[1,50],actual:[0,20]}]}},ui);
  assert.match(display(null),/未引用 Skill/);
  assert.doesNotMatch(display(null),/已引用 Skill/);
  assert.match(display(skill),/已引用 Skill v2/);
  assert.doesNotMatch(display(skill),/隐藏|hidden-skill|未引用 Skill/);
});
