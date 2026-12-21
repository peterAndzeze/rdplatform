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

function multi(){
  const f=fixture("passed");
  f.row.repair_projects=["stock","notify"];
  f.row.repair_project="";
  f.nodes[1].paths.stock=["Policy.java","Hold.java"];
  const first=f.row.trials[0];
  first.groups.stock=group("e");
  first.results[0].actual[1]=[7];
  for(const i of [1,3]){
    const n=f.nodes[i];
    Object.assign(n,{repair_status:"passed",failed_cases:1,prior_group:first.groups[n.project]});
  }
  return f;
}

test("先定位两处责任仓，再按仓比较同一条失败样本、修复和正式回执",()=>{
  const f=multi(),html=f.render();
  assert.equal(f.command(approve).id,f.row.id);
  assert.match(html,/联合通过/);
  assert.equal((html.match(/data-pn-repair=/g)||[]).length,2);
  assert.ok(html.indexOf("data-pn-repair=")<html.indexOf("data-pn-level="));
  assert.match(html,/2 个责任仓/);
  assert.match(html,/2\/2 已重新提交/);
  for(const key of ["stock","notify"]){
    const i=projects.indexOf(key);
    const block=html.split('data-pn-repair="passed"')[i===1?1:2].split("</details>")[0];
    for(const entry of [key,f.nodes[i].criterion,f.nodes[i].prior_group.slice(0,12),f.nodes[i].group.slice(0,12),
      "within","原实测","返修后","正式核验","#delivery/"+key+"-run/section/workflow"]){
      assert.ok(block.includes(entry),entry);
    }
    assert.ok(!block.includes(i===1?"AC-21":"AC-02"));
  }
  assert.equal(new Set(roles.map(r=>/data-pn-next[^>]*>([^<]+)/.exec(f.render(r.id))?.[1])).size,4);
});

test("多仓返修未全部提交时区分排队、执行中、已提交和阻塞，不误报全组通过",()=>{
  const f=multi();
  f.row.phase="repairing";
  f.row.receipts=[]; f.row.trials.pop();
  f.nodes[1].repair_status="submitted";
  f.here.group=f.here.prior_group;
  for(const phase of ["queued","running","blocked"]){
    f.here.repair_status=phase;
    const html=f.render();
    assert.ok(html.includes('data-pn-repair="'+phase+'"'));
    assert.match(html,/1\/2 已重新提交/);
    assert.doesNotMatch(html,/联合通过|批准并启用/);
    assert.equal(f.command(approve),undefined);
  }
});

test("责任集合、旧提交、失败行数和样本必须一致，漏修和额外改仓均阻止审批",()=>{
  for(const change of [f=>f.row.repair_projects=["notify"],f=>f.row.repair_projects=["stock","notify","stock"],
    f=>f.row.repair_projects=["stock","notify","unknown"],f=>f.row.trials[0].groups.stock=f.nodes[1].group,
    f=>f.row.trials[0].groups.orders=group("a"),f=>f.nodes[1].failed_cases=2,
    f=>f.nodes[1].prior_group=group("a"),f=>f.nodes[1].repair_status="running",
    f=>f.row.trials[0].results[0].inputs[0]++,f=>f.row.trials[0].results[0].expected[0][0]++,
    f=>f.row.trials[0].results[0].actual[1]=[2],f=>f.row.trials[0].results[0].id="other"]){
    const f=multi();
    change(f);
    assert.equal(f.command(approve),undefined,String(change));
    assert.doesNotMatch(f.render(),/联合通过|批准并启用|data-pn-repair=/,String(change));
  }
});

test("受限和过期视图不泄露跨仓返修数、其他项目失败样本、签署范围或提交",()=>{
  for(const change of [f=>f.row.limited=true,f=>f.row.phase="stale"]){
    const f=multi();
    change(f);
    const html=f.render();
    assert.doesNotMatch(html,/责任仓|data-pn-repair=|库存|stock|AC-02|Hold.java|CG-eee|within|联合通过|批准并启用/);
  }
});

test("同一项目的现场样本只展示本项目数值，异步消息的标识须按文本输出",()=>{
  const f=multi();
  for(const round of [...f.row.trials,...f.row.receipts])round.results[0].id="<img src=x onerror=1>";
  const html=f.render();
  assert.ok(html.includes("&lt;img"));
  assert.doesNotMatch(html,/<img /);
  const stock=html.split('data-pn-repair="passed"')[1].split("</details>")[0];
  assert.match(stock,/&lt;img/);
  assert.doesNotMatch(stock,/0、20|1、50|AC-21/);
});

test("按岗位突出原文、责任项目需求、可写文件或失败输入，避免全仓检索",()=>{
  const f=multi();
  f.row.parameters=["quantity","days"];
  const part=id=>f.render(id).split('data-pn-repair="passed"')[1].split("</details>")[0];
  assert.match(part("intake"),/AC-02 规则/);
  assert.match(part("product"),/库存本期规则/);
  assert.match(part("engineering"),/Hold.java/);
  assert.match(part("qa"),/quantity = 2/);
  assert.doesNotMatch(part("qa"),/Hold.java|Reminder.java/);
  f.ws.requirements["r-stock"].revisions[0].source="AC-02 <script>库存规则</script>";
  assert.doesNotMatch(part("intake"),/<script>/);
});

test("不同项目冒用同一责任仓库或返修集合类型异常时不得批准",()=>{
  const f=multi();
  f.ws.runs["stock-run"].tasks[0].repo="notify";
  f.nodes[1].paths={notify:["Policy.java","Hold.java"]};
  f.nodes[1].commits[0].repo="notify";
  assert.equal(f.command(approve),undefined);
  const one=fixture("passed");
  one.row.repair_projects="notify";
  assert.equal(one.command(approve),undefined);
  const other=multi();
  other.row.repair_projects=["stock","notify"];
  other.row.repair_project="stock";
  assert.equal(other.command(approve),undefined);
});

test("首轮全过只展示直接验收，旧失败痕迹或多出的未登记提交均使结果失效",()=>{
  const clean=()=>{
    const f=fixture("passed");
    f.row.trials.shift();
    f.row.repair_projects=[];
    f.row.repair_project="";
    f.row.skill=null;
    return f;
  };
  const f=clean();
  assert.match(f.render(),/联合通过/);
  assert.doesNotMatch(f.render(),/责任仓|重新提交|返修项目/);
  for(const change of [x=>x.row.repair_project="stock",x=>x.nodes[1].repair_status="blocked",
    x=>x.row.trials[0].groups.unknown=group("a"),x=>x.row.receipts[0].groups.unknown=group("b")]){
    const q=clean();
    change(q);
    assert.doesNotMatch(q.render(),/联合通过/,String(change));
  }
});

test("失效范围内的缺失字段不能被当作旧单仓格式放行",()=>{
  const f=fixture("passed");
  f.here.repair_status="submitted";
  f.here.prior_group=group("f");
  f.here.failed_cases=1;
  assert.equal(f.command(approve),undefined);
  assert.doesNotMatch(f.render(),/联合通过/);
});

function handoffFixture(){
  const f=multi();
  for(const r of [...f.row.trials,...f.row.receipts]){
    r.results.push({...r.results[0],id:"边界 <b>",actual:r.results[0].expected,passed:true});
  }
  f.row.handoffs=[3,1].map(i=>{
    const n=f.nodes[i];
    return {project:n.project,criterion:n.criterion,run:n.run,from_role:"qa",to_role:"engineering",
      next_role:"product",stage:"verified",failed_cases:["within"],preserved_cases:["边界 <b>"],
      prior_group:n.prior_group,current_group:n.group,receipt:f.row.trials[0].digest,skill_version:1};
  });
  return f;
}

test("岗位交接与首轮差异按项目绑定，区分实际使用的 Skill 和待审批版本",()=>{
  const f=handoffFixture();
  const guides=new Set();
  for(const role of roles){
    const html=f.render(role.id);
    guides.add(html.match(/data-pn-guide>([^<]+)/)?.[1]);
    assert.equal((html.match(/data-pn-handoff="verified"/g)||[]).length,2);
    assert.match(html,/测试 → 研发/);
    assert.match(html,/产品复盘/);
    assert.match(html,/返修使用 Skill v1/);
    assert.match(html,/返修 Skill · v2/);
    assert.match(html,/边界 &lt;b>/);
    assert.doesNotMatch(html,/边界 <b>/);
    assert.match(html,/回执 aaaaaaaaaaaa/);
    assert.match(html,/<summary[^>]*>[\s\S]*?data-pn-handoff="verified"[\s\S]*?<\/summary>/);
  }
  assert.equal(guides.size,4);
  assert.equal(f.command(approve).id,f.row.id);
  f.row.limited=true;
  assert.doesNotMatch(f.render(),/data-pn-handoff|边界|stock-run/);
});

test("跨仓错配、篡改回执、冒用接收岗位、漏保留原样本均停止展示与审批",()=>{
  for(const patch of [{run:"stock-run"},{current_group:group("8")},{receipt:"x".repeat(64)},
    {preserved_cases:[]},{failed_cases:["边界 <b>"]},{to_role:"admin"},{stage:"repair"},{skill_version:-1}]){
    const f=handoffFixture();
    Object.assign(f.row.handoffs[0],patch);
    assert.match(f.render(),/依据已失效/,JSON.stringify(patch));
    assert.doesNotMatch(f.render(),/data-pn-handoff|data-pn-repair|stock-run/);
    assert.equal(f.command(approve),undefined);
  }
});

test("交接区分研发返修、测试复验、暂停交接与撤权后回退",()=>{
  const f=handoffFixture();
  f.row.phase="repairing";
  f.row.receipts=[];
  f.row.trials.pop();
  f.nodes[1].repair_status="submitted";
  f.here.repair_status="running";
  f.here.group=f.here.prior_group;
  Object.assign(f.row.handoffs[0],{stage:"repair",next_role:"engineering",current_group:f.here.group});
  Object.assign(f.row.handoffs[1],{stage:"recheck",next_role:"qa"});
  assert.match(f.render(),/研发返修/);
  assert.match(f.render(),/测试复验/);
  f.row.handoffs[1].next_role="product";
  assert.doesNotMatch(f.render(),/data-pn-handoff/);
  f.row.phase="blocked";
  f.row.reason="等待授权复核";
  for(const h of f.row.handoffs)Object.assign(h,{stage:"blocked",next_role:""});
  assert.match(f.render(),/暂停交接/);
  assert.match(f.render(),/等待授权复核/);
  f.row.phase="stale";
  f.row.skill.status="active";
  for(const h of f.row.handoffs)h.stage="stale";
  assert.doesNotMatch(f.render(),/data-pn-handoff|边界|stock-run/);
  assert.equal(f.command(approve),undefined);
  assert.equal(f.command(rollback).id,f.row.id);
});

function sourceHandoff(){
  const f=handoffFixture();
  for(const h of f.row.handoffs){
    const node=f.nodes.find(n=>n.project===h.project);
    h.source_edits=node.paths[h.project].map((path,i)=>({
      path,method:i?"amount":"withinLimit",start_line:i+5,end_line:i+13
    }));
  }
  return f;
}

test("研发岗从原文件、方法与起止行核对本仓返修，可直接回交付",()=>{
  const f=sourceHandoff();
  const html=f.render("engineering");
  assert.equal((html.match(/data-pn-source=/g)||[]).length,4);
  const stock=html.split('data-pn-repair="passed"')[1].split("</details>")[0];
  for(const s of ["Policy.java","Hold.java","withinLimit","amount","第 5–13 行","第 6–14 行",
    "原文件","返修记录","#delivery/stock-run/section/workflow"])assert.ok(stock.includes(s),s);
  assert.doesNotMatch(stock,/Limit\.java|Reminder\.java/);
  assert.ok(f.command(approve));
  for(const id of ["intake","product","qa"])assert.doesNotMatch(f.render(id),/withinLimit|data-pn-source=/);
  for(const h of f.row.handoffs)h.source_edits=[];
  assert.doesNotMatch(f.render("engineering"),/data-pn-source=/);
  assert.ok(f.command(approve));
});

test("外仓与伪造方法、行号、缺失或重复文件不能用于返修展示及经验批准",()=>{
  for(const alter of [s=>s.pop(),s=>s.push(s[0]),s=>s[1]=s[0],s=>s[1]=null,
    s=>s[0].path="Policy.java",s=>s[0].path="../Limit.java",s=>s[0].method="<img>",
    s=>s[0].method="",s=>s[0].start_line=0,s=>s[0].end_line=4,s=>s[0].end_line="12",
    s=>s[0].end_line=Number.MAX_VALUE]){
    const f=sourceHandoff();
    alter(f.row.handoffs[0].source_edits);
    assert.match(f.render("engineering"),/依据已失效/);
    assert.doesNotMatch(f.render("engineering"),/data-pn-source|withinLimit|批准并启用/);
    assert.equal(f.command(approve),undefined);
  }
  const f=sourceHandoff();
  f.row.limited=true;
  assert.doesNotMatch(f.render("engineering"),/data-pn-source|withinLimit|stock-run/);
  f.row.limited=false;
  f.row.handoffs[0].source_edits={};
  assert.equal(f.command(approve),undefined);
  f.row.skill.status="active";
  assert.ok(f.command(rollback));
});

test("产品和需求查看原文与影响，测试岗复核每个保留样本，长清单可逐仓展开",()=>{
  const f=sourceHandoff();
  for(const id of ["intake","product"])assert.match(f.render(id),/AC-02 规则/);
  for(const r of [...f.row.trials,...f.row.receipts]){
    for(let i=0;i<4;i++)r.results.push({...r.results[0],id:"new-"+i});
  }
  for(const h of f.row.handoffs){
    h.failed_cases.push("new-0","new-1","new-2","new-3");
    f.nodes.find(n=>n.project===h.project).failed_cases=5;
  }
  const html=f.render("qa");
  assert.match(html,/复核原通过用例/);
  assert.match(html,/边界 &lt;b>/);
  assert.match(html,/其余 3 项差异/);
  assert.equal((html.match(/class="pn-diff"/g)||[]).length,10);
  assert.match(html,/正式核验一致/);
  assert.doesNotMatch(html,/<b>边界 <b>/);
});

test("交付页面对长回执只预览前两条差异，其余可展开，不显示原始提示",()=>{
  const f=fixture("passed"),run=f.ws.runs["notify-run"];
  run.workflow.development={paths:files};
  const prior_group={id:f.here.group,commits:f.here.commits};
  const failure={failure_kind:"network_rpc",suite:"project-network/v1",digest:"f".repeat(64),repo:"notify",criterion:"AC-21",
    commits:f.here.commits,group:f.here.group,paths:files,business_rule:"不可直接显示",
    examples:Array.from({length:7},(_,i)=>({inputs:[i,4],expected:[i,20],actual:[0,20]}))};
  const html=cards.projectFailure(run,{prior_group,failure},ui);
  assert.match(html,/6 项差异/);
  assert.match(html,/其余 4 项差异/);
  assert.equal((html.split("其余 4 项差异")[0].match(/输入 /g)||[]).length,2);
  assert.match(html,/输入 6、4/);
  assert.doesNotMatch(html,/不可直接显示|输入 0、4/);
});

test("源码授权先说明可改范围与复验要求，四岗执行中保持模式可见",()=>{
  const f=fixture();
  for(const mode of [undefined,"candidate"]){
    f.row.repair_mode=mode;
    assert.doesNotMatch(f.render(),/源码返修|方法体/);
    assert.ok(f.command(authorize));
  }
  f.row.repair_mode="source";
  const html=f.render("product");
  const before=html.slice(0,html.indexOf('data-network-action="authorize_project_network"'));
  assert.match(before,/源码返修/);
  assert.match(before,/授权文件内实测定位到的方法体/);
  assert.match(before,/保留原通过用例/);
  assert.match(before,/重新复验/);
  assert.doesNotMatch(before,/Policy.java/);
  assert.ok(f.command(authorize));
  f.row.repair_mode="unexpected";
  assert.equal(f.command(authorize),undefined);
  const live=sourceHandoff();
  live.row.repair_mode="source";
  for(const {id} of roles)assert.match(live.render(id),/源码返修/);
  live.row.limited=true;
  assert.doesNotMatch(live.render(),/源码返修|方法体/);
});

function diagnostic(mode="diagnostic"){
  const f=sourceHandoff();
  f.row.repair_mode=mode;
  for(const h of f.row.handoffs){
    const files=h.source_edits.map(({path,method})=>({path,method,status:"passed",reason:"ok",failed:0,preserved:1,regressions:0}));
    h.repair_rounds=[
      {round:1,files:[{...files[0],status:"blocked",reason:"regression",failed:1,preserved:0,regressions:1},files[1]]},
      {round:2,files:[files[0]]}
    ];
    if(mode==="spring")h.source_edits[0].chain=["entry",files[0].method];
  }
  return f;
}

test("纠正只重试前轮失败文件，研发核对方法，测试核对退化数和原通过用例",()=>{
  for(const mode of ["diagnostic","spring"]){
    const f=diagnostic(mode);
    const r=f.render("engineering"),qa=f.render("qa");
    assert.ok(f.command(approve));
    assert.match(r,/联合通过/);
    assert.match(r,/withinLimit\(\)/);
    assert.equal(r.includes("entry() → withinLimit()"),mode==="spring");
    for(const html of [r,qa]){
      const stock=html.split('data-pn-repair="passed"')[1].split('data-pn-repair=')[0];
      assert.equal((stock.match(/data-pn-file=/g)||[]).length,3);
      assert.match(stock,/第 1 轮[\s\S]*?Policy.java[\s\S]*?退化 1[\s\S]*?第 2 轮[\s\S]*?Policy.java[\s\S]*?保留 1/);
      assert.doesNotMatch(stock.split("</section>")[0],/Limit.java|Reminder.java|第 2 轮[\s\S]*Hold.java/);
    }
    assert.match(qa,/正式核验一致/);
    for(const id of ["intake","product","qa"])assert.doesNotMatch(f.render(id),/entry\(|withinLimit\(/);
    for(const id of ["intake","product"])assert.doesNotMatch(f.render(id),/data-pn-file=/);
    f.row.limited=true;
    assert.doesNotMatch(f.render("engineering"),/data-pn-file|诊断|退化|entry\(|withinLimit|Spring Boot/);
  }
});

test("暂停时展示文件原因，无回放数据不误报已通过，不渲染提案或原始日志",()=>{
  const f=diagnostic();
  Object.assign(f.row,{phase:"blocked",receipts:[],skill:null});
  f.row.trials.pop();
  for(const h of f.row.handoffs){
    const n=f.nodes.find(n=>n.project===h.project);
    Object.assign(h,{stage:"blocked",next_role:"",source_edits:[],current_group:h.prior_group});
    Object.assign(n,{group:n.prior_group,repair_status:"blocked"});
    Object.assign(h.repair_rounds[1].files[0],{status:"blocked",reason:"missing_return",preserved:0,raw:"PRIVATE_REPLY"});
  }
  const html=f.render("engineering");
  assert.match(html,/缺少返回值/);
  assert.match(html,/暂停交接/);
  assert.doesNotMatch(html,/联合通过|PRIVATE_REPLY|改写 2 个方法|批准并启用/);
});

test("诊断回执拒绝漏报、重复、越权、改写通过文件、伪造计数及不一致结论",()=>{
  for(const change of [
    h=>delete h.repair_rounds,h=>h.repair_rounds=[],(h,r)=>r.pop(),(h,r)=>r[1].round=3,
    (h,r)=>r[1].files=null,(h,r)=>r[0].files[0]=null,(h,r)=>r[0].files.pop(),
    (h,r)=>r[1].files.push(r[0].files[1]),(h,r)=>r[0].files[1]=r[0].files[0],
    (h,r,d)=>d.path="Policy.java",(h,r,d)=>d.method="other",(h,r,d)=>d.reason="constructor",
    (h,r,d)=>d.failed=0,(h,r,d)=>d.regressions=-1,(h,r,d)=>d.preserved="1",
    (h,r,d)=>d.failed=3,(h,r,d)=>d.status="passed",h=>h.source_edits[0].chain=["<img>"],
    (h,r)=>r[1].files[0].failed=1,(h,r,d)=>d.reason="syntax",(h,r,d)=>d.reason="scope",
    (h,r,d)=>d.regressions=0,(h,r,d)=>d.reason="mismatch",
    (h,r)=>r[1].files[0].preserved=0,h=>h.source_edits[0].chain=["entry","other"],
    (h,r,d)=>r.splice(1,1,{round:2,files:[d]},{round:3,files:[d]},{round:4,files:r[1].files})
  ]){
    const f=diagnostic("spring"),h=f.row.handoffs[0],r=h.repair_rounds;
    change(h,r,r[0].files[0]);
    assert.equal(f.command(approve),undefined,String(change));
    assert.doesNotMatch(f.render("engineering"),/联合通过|批准并启用|data-pn-file|withinLimit|<img>/,String(change));
  }
});

test("授权前区分按文件诊断和 Spring Boot 跨方法，旧方案忽略新增诊断数据",()=>{
  for(const mode of ["diagnostic","spring"]){
    const f=fixture();
    f.row.repair_mode=mode;
    assert.ok(f.command(authorize));
    const consent=f.render().split('data-network-action="authorize_project_network"')[0];
    assert.ok(consent.includes(mode==="spring"?"Spring Boot":"诊断"));
    assert.match(consent,/最多 3 轮/);
    assert.match(consent,/仅重试未通过的文件/);
    assert.doesNotMatch(consent,/Policy.java/);
  }
  for(const mode of ["source","candidate"]){
    const f=diagnostic("spring");
    f.row.repair_mode=mode;
    assert.ok(f.command(approve));
    assert.doesNotMatch(f.render("engineering"),/data-pn-file|entry\(|退化/);
  }
});

test("第三轮仍仅纠正失败文件，等待开发时允许空回执并保留交接",()=>{
  const f=diagnostic();
  for(const h of f.row.handoffs){
    const [first,last]=h.repair_rounds;
    h.repair_rounds.push({...last,round:3});
    last.files=[{...first.files[0],reason:"mismatch",regressions:0,preserved:1}];
  }
  assert.ok(f.command(approve));
  assert.match(f.render(),/第 3 轮/);
  Object.assign(f.row,{phase:"repairing",receipts:[],skill:null});
  f.row.trials.pop();
  for(const h of f.row.handoffs){
    const n=f.nodes.find(n=>n.project===h.project);
    Object.assign(h,{stage:"repair",next_role:"engineering",source_edits:[],current_group:h.prior_group,repair_rounds:[]});
    Object.assign(n,{group:n.prior_group,repair_status:"queued"});
  }
  assert.match(f.render("engineering"),/等待返修/);
  assert.doesNotMatch(f.render("engineering"),/data-pn-file|联合通过|第 3 轮/);
});

function beans(start=false){
  const f=start?fixture():diagnostic("beans");
  f.row.repair_mode="beans";
  for(const n of f.nodes)n.bean_paths=["src/"+n.project+"Facade.java"];
  for(const h of f.row.handoffs||[])for(const e of h.source_edits)
    e.chain=[h.project+"Facade.preview",e.path.slice(0,-5)+"."+e.method];
  return f;
}

test("跨 Bean 签署前分别列明本项目可写方法和只读调用方，不扩大提交载荷",()=>{
  const f=beans(true);
  const html=f.render().split('data-network-action="authorize_project_network"')[0];
  assert.match(html,/跨 Bean/);
  assert.match(html,/可写[\s\S]*Limit.java[\s\S]*Reminder.java/);
  assert.match(html,/只读调用方[\s\S]*src\/notifyFacade.java/);
  assert.doesNotMatch(html,/stockFacade|Policy.java/);
  assert.deepEqual(f.command(authorize),{id:f.row.id,token:f.row.token,requirement:f.here.requirement,version:6});
  for(const paths of [undefined,{},["../foreign.java"],["Limit.java"],["src/Limit.java"],["ServiceTest.java"],
    ["Main.java","Main.java"],["<img>.java"],[null]]){
    f.here.bean_paths=paths;
    assert.equal(f.command(authorize),undefined);
    assert.doesNotMatch(f.render(),/data-network-action="authorize|foreign|<img>/);
  }
});

test("研发按授权追溯调用链，测试看样本保留，产品和需求只看本岗位重点",()=>{
  const f=beans();
  assert.ok(f.command(approve));
  const block=id=>f.render(id).split('data-pn-repair="passed"')[1].split('data-pn-repair=')[0];
  const eng=block("engineering");
  assert.match(eng,/stockFacade.preview\(\) → Policy.withinLimit\(\)/);
  assert.match(eng,/只读调用方[\s\S]*src\/stockFacade.java/);
  assert.match(eng,/2\/2 文件通过/);
  assert.match(eng,/原通过用例退化/);
  assert.doesNotMatch(eng,/notifyFacade|Reminder.java/);
  assert.match(block("intake"),/验收条款[\s\S]*AC-02 规则/);
  assert.match(block("product"),/业务影响[\s\S]*库存本期规则/);
  assert.match(block("qa"),/原通过用例[\s\S]*1\/1 保留/);
  for(const role of ["qa","product","intake"])assert.doesNotMatch(block(role),/stockFacade|withinLimit/);
  f.row.limited=true;
  assert.doesNotMatch(f.render("engineering"),/Facade|Bean|调用方|2\/2 文件通过|原通过用例退化/);
});

test("链路的调用方和叶方法必须属于本仓授权，不能冒用其他仓、只读类或错误方法",()=>{
  for(const chain of [null,[],["Policy.a","Limit.withinLimit"],["notifyFacade.preview","Limit.other"],
    ["notifyFacade.preview","Reminder.withinLimit"],["stockFacade.preview","Limit.withinLimit"],
    ["notifyFacade.preview","notifyFacade.withinLimit"],["notifyFacade.preview","Private.hop","Limit.withinLimit"],
    ["notifyFacade.preview","notifyFacade.preview","Limit.withinLimit"],["<img>.bad","Limit.withinLimit"]]){
    const f=beans();
    f.row.handoffs[0].source_edits[0].chain=chain;
    assert.equal(f.command(approve),undefined);
    assert.doesNotMatch(f.render("engineering"),/联合通过|data-pn-source|<img>|批准并启用/);
  }
});

test("反馈纠错仅重试未通过文件，并区分文件通过与样本复验",()=>{
  const f=diagnostic("guided");
  assert.ok(f.command(approve));
  assert.match(f.render("engineering"),/反馈纠错/);
  assert.match(f.render("engineering"),/2\/2 文件通过/);
  assert.match(f.render("qa"),/1\/1 已修复/);
  f.row.phase="repairing";f.row.trials.pop();f.row.receipts=[];
  for(const h of f.row.handoffs)Object.assign(h,{stage:"recheck",next_role:"qa"});
  assert.match(f.render("qa"),/待复验/);
  assert.doesNotMatch(f.render("qa"),/1\/1 已修复|联合通过/);
  f.row.handoffs[0].repair_rounds[1].files[0].method="foreign";
  assert.doesNotMatch(f.render("engineering"),/2\/2 文件通过|foreign/);
});

test("沿多个只读调用方进入唯一可写类，拒绝离开后再返回或调用未关联类",()=>{
  const f=beans(),edit=f.row.handoffs[0].source_edits[0];
  f.here.bean_paths.unshift("src/Bridge.java");
  edit.chain=["notifyFacade.preview","Bridge.test","Limit.route","Limit.withinLimit"];
  assert.ok(f.command(approve));
  assert.match(f.render("engineering"),/Bridge.test\(\) → Limit.route\(\) → Limit.withinLimit\(\)/);
  edit.chain=["notifyFacade.preview","Limit.route","Bridge.test","Limit.withinLimit"];
  assert.equal(f.command(approve),undefined);
  delete edit.chain;
  assert.equal(f.command(approve),undefined);
});

test("待复验时研发仍能看到已解决的原因，测试不把通过的文件误报为通过的业务样本",()=>{
  const f=beans();
  f.row.phase="repairing";f.row.trials.pop();f.row.receipts=[];
  for(const h of f.row.handoffs)Object.assign(h,{stage:"recheck",next_role:"qa"});
  assert.match(f.render("engineering"),/文件已纠正/);
  assert.match(f.render("qa"),/待复验/);
  assert.doesNotMatch(f.render("qa"),/1\/1 保留|1\/1 已修复/);
  f.row.phase="blocked";
  for(const h of f.row.handoffs){
    const n=f.nodes.find(n=>n.project===h.project);
    Object.assign(h,{stage:"blocked",next_role:"",source_edits:[],current_group:h.prior_group});
    Object.assign(n,{group:n.prior_group,repair_status:"blocked"});
    Object.assign(h.repair_rounds[1].files[0],{status:"blocked",reason:"missing_return",preserved:0});
  }
  const html=f.render("engineering");
  assert.match(html,/1\/2 文件通过/);
  assert.ok(html.indexOf("缺少返回值")<html.indexOf("逐文件诊断 · 2 轮"));
  assert.doesNotMatch(html,/文件已纠正|联合通过/);
});

test("跨 Bean 拒绝过长链、重复进入只读类及未经授权的目录",()=>{
  for(const chain of [
    ["notifyFacade.preview","notifyFacade.again","Limit.withinLimit"],
    ["notifyFacade.preview","Limit.a","Limit.b","Limit.c","Limit.d","Limit.e","Limit.f","Limit.g","Limit.withinLimit"]
  ]){
    const f=beans();
    f.row.handoffs[0].source_edits[0].chain=chain;
    assert.equal(f.command(approve),undefined);
    assert.doesNotMatch(f.render("engineering"),/联合通过|notifyFacade/);
  }
  for(const paths of [["unitTests/Caller.java"],["src/Bad\nPath/Caller.java"],["Z.java","A.java"],
    Array.from({length:11},(_,i)=>"Source"+String(i).padStart(2,"0")+".java")]){
    const f=beans(true);
    f.here.bean_paths=paths;
    assert.equal(f.command(authorize),undefined);
    assert.doesNotMatch(f.render("engineering"),/只读调用方|Caller.java/);
  }
});

function proxyFixture(start=false){
  const f=start?fixture():diagnostic("proxy");
  f.row.repair_mode="proxy";
  const routes={};
  const file=name=>"src/main/java/"+name.replaceAll(".","/")+".java";
  for(const n of f.nodes){
    const h=f.row.handoffs?.find(h=>h.project===n.project);
    const readers=[];
    routes[n.project]={};
    n.paths[n.project]=n.paths[n.project].map((original,i)=>{
      const type=original.slice(0,-5);
      const project="rd."+n.project+".";
      const route={caller:project+"app."+type+"Facade",interface:project+"api."+type+"Query",
        method:"estimate",target:project+"impl."+type,proxy:i?"spring-cglib":"jdk",alternatives:[project+"other."+type+"Preview"]};
      readers.push(...[route.caller,route.interface,...route.alternatives].map(file));
      const path=file(route.target);
      routes[n.project][path]=route;
      if(h){
        const e=h.source_edits.find(e=>e.path===original);
        Object.assign(e,{route:{...route},path,chain:[route.caller+".apply",route.target+".estimate",route.target+"."+e.method]});
        for(const r of h.repair_rounds)for(const item of r.files)if(item.path===original)item.path=path;
      }
      return path;
    });
    n.bean_paths=readers.sort();
  }
  for(const trial of [...f.row.trials,...f.row.receipts])trial.routes=structuredClone(routes);
  return f;
}

test("动态代理签署只展示本项目读写范围，实测后研发可查接口、命中实现和备选实现",()=>{
  const before=proxyFixture(true);
  assert.ok(before.command(authorize));
  const scope=before.render().split('data-network-action="authorize_project_network"')[0];
  assert.match(scope,/可写文件[\s\S]*Limit.java[\s\S]*只读[\s\S]*LimitQuery.java[\s\S]*LimitPreview.java/);
  assert.doesNotMatch(scope,/Policy.java|实际执行/);
  const f=proxyFixture();
  assert.ok(f.command(approve));
  const block=id=>f.render(id).split('data-pn-repair="passed"')[1].split('data-pn-repair=')[0];
  const eng=block("engineering");
  assert.match(eng,/JDK 动态代理/);
  assert.match(eng,/CGLIB/);
  for(const label of ["rd.stock.app.PolicyFacade.apply()","rd.stock.api.PolicyQuery.estimate()",
    "rd.stock.impl.Policy.withinLimit()","rd.stock.other.PolicyPreview","第 5–13 行"])assert.ok(eng.includes(label),label);
  assert.doesNotMatch(eng,/LimitQuery|notify/);
  assert.match(block("qa"),/1\/1 保留/);
  for(const role of ["qa","intake","product"])assert.doesNotMatch(block(role),/withinLimit|rd\.stock|CGLIB/);
  f.row.limited=true;
  assert.doesNotMatch(f.render("engineering"),/data-pn-source|PolicyFacade|LimitQuery|CGLIB|JDK 动态代理/);
});

test("拒绝错包同名实现、不符的代理绑定、越权读写及复验时目标漂移",()=>{
  for(const change of [
    (e,n)=>n.bean_paths.push(e.path),(_,n)=>n.bean_paths=n.bean_paths.map(p=>p.replace("other","foreign")).sort(),
    (_,n)=>n.bean_paths=n.bean_paths.map(p=>p.replace("src/main","foreign/main")),
    e=>delete e.route,e=>e.route.target="rd.other.impl.Limit",e=>e.route.proxy="unknown",e=>e.route.alternatives=[],
    e=>e.route.alternatives=[e.route.target],e=>e.route.alternatives=[e.route.caller],
    e=>e.route.caller="rd.foreign.app.LimitFacade",e=>e.route.method="different",
    e=>e.chain[0]="rd.notify.other.LimitPreview.apply",e=>e.chain[1]="rd.notify.api.LimitQuery.estimate",
    e=>e.chain[1]="rd.notify.impl.Limit.different",e=>e.chain.push("rd.notify.impl.Limit.other"),
    (e,n,row)=>delete row.trials[0].routes,(e,n,row)=>delete row.receipts[0].routes[n.project][e.path],
    (e,n,row)=>row.trials[1].routes[n.project][e.path].proxy="direct",
    (e,n,row)=>row.receipts[0].routes[n.project][e.path].target=e.route.alternatives[0],
    (e,n,row)=>{e.route.interface="rd.unowned.api.Policy";
      for(const r of [...row.trials,...row.receipts])r.routes[n.project][e.path].interface=e.route.interface}
  ]){
    const f=proxyFixture();
    change(f.row.handoffs[0].source_edits[0],f.here,f.row);
    assert.equal(f.command(approve),undefined,String(change));
    assert.doesNotMatch(f.render("engineering"),/联合通过|data-pn-source|批准并启用|rd\.unowned/,String(change));
  }
});

function truncated(mode="adaptive"){
  const f=mode==="proxy"?proxyFixture():diagnostic(mode);
  const h=f.row.handoffs[0],r=h.repair_rounds;
  const [file]=r[1].files;
  r[1]={round:2,files:[{...file,status:"blocked",reason:"truncated",preserved:0,body:"PRIVATE_TRUNCATED_OUTPUT"}]};
  r.push({round:3,files:[file]});
  return f;
}

test("截断轮整批丢弃，后续只复查未通过文件，不把截断计为回放成功或展示半截源码",()=>{
  for(const mode of ["adaptive","proxy"]){
    const f=truncated(mode);
    assert.ok(f.command(approve));
    for(const role of ["engineering","qa"]){
      const html=f.render(role);
      assert.match(html,/第 2 轮[\s\S]*输出截断[\s\S]*无回放结果[\s\S]*第 3 轮/);
      assert.match(html,/已重新生成/);
      assert.doesNotMatch(html,/PRIVATE_TRUNCATED_OUTPUT/);
    }
  }
  for(const mode of ["guided","beans","diagnostic","spring"]){
    assert.equal(truncated(mode).command(approve),undefined);
  }
});

test("截断后仍失败或授权失效不展示已恢复，拒绝伪造截断轮、通过计数和复验覆盖",()=>{
  const f=truncated(),h=f.row.handoffs[0];
  Object.assign(f.row,{phase:"blocked",receipts:[],skill:null});
  f.row.trials.pop();
  for(const item of f.row.handoffs){
    const n=f.nodes.find(n=>n.project===item.project);
    Object.assign(item,{stage:"blocked",next_role:"",source_edits:[],current_group:item.prior_group});
    Object.assign(n,{group:n.prior_group,repair_status:"blocked"});
    item.repair_rounds.pop();
  }
  assert.match(f.render("engineering"),/输出截断/);
  assert.doesNotMatch(f.render("engineering"),/已重新生成|联合通过|文件已纠正|PRIVATE_TRUNCATED_OUTPUT/);
  h.repair_rounds[1].files[0].failed=1;
  assert.doesNotMatch(f.render("engineering"),/输出截断/);
  for(const alter of [
    r=>r[1].files[0].preserved=1,r=>r[1].files[0].status="passed",r=>r[1].files[0].path="Other.java",
    r=>r.pop(),r=>r[2].files.push(r[0].files[1]),r=>r[0].files[0]={...r[1].files[0]}
  ]){
    const f=truncated();
    alter(f.row.handoffs[0].repair_rounds);
    assert.equal(f.command(approve),undefined,String(alter));
  }
});

test("接口绑定按阶段复核，测试岗位可见逐轮一致性，尚未复验不显示通过",()=>{
  const f=proxyFixture();
  assert.match(f.render("qa"),/接口绑定 · 2 个方法 · 正式核验一致/);
  f.row.receipts.pop();f.row.phase="repairing";
  for(const h of f.row.handoffs)Object.assign(h,{stage:"recheck",next_role:"qa"});
  assert.match(f.render("qa"),/接口绑定 · 2 个方法 · 预验一致/);
  f.row.trials.pop();
  assert.match(f.render("qa"),/接口绑定 · 2 个方法 · 待复验/);
  assert.doesNotMatch(f.render("qa"),/预验一致|正式核验一致|联合通过/);
});

test("多层跨包只读依赖必须逐个授权，签署或审批拒绝命名冲突与未关联实现",()=>{
  const f=proxyFixture(),edit=f.row.handoffs[0].source_edits[0];
  f.here.bean_paths.push("src/main/java/rd/notify/channel/Dispatcher.java");
  f.here.bean_paths.sort();
  assert.equal(f.command(approve),undefined);
  edit.chain.unshift("rd.notify.channel.Dispatcher.invoke");
  assert.ok(f.command(approve));
  assert.match(f.render("engineering"),/rd.notify.channel.Dispatcher.invoke\(\)/);
  f.here.bean_paths=undefined;
  assert.equal(f.command(approve),undefined);
  const before=proxyFixture(true);
  before.here.bean_paths.push("src/main/java/rd/notify/zz/limit.java");
  assert.equal(before.command(authorize),undefined);
});

test("首次截断可整批重发，之前通过文件不能被后续截断回执重置",()=>{
  const f=truncated();
  const r=f.row.handoffs[0].repair_rounds;
  r.unshift({round:1,files:r[0].files.map(file=>({...file,status:"blocked",reason:"truncated",failed:0,regressions:0,preserved:0}))});
  r.splice(2,1);r[1].round=2;
  assert.ok(f.command(approve));
  assert.match(f.render("engineering"),/第 1 轮输出截断/);
  r[2].files.push(r[0].files[1]);
  assert.equal(f.command(approve),undefined);
});
