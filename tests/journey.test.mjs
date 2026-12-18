import test from "node:test";
import assert from "node:assert/strict";
import {renderJourney} from "../web/journey.js";

const esc = x=>String(x??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const context = {page:"requirements", requirement:"R", version:2};
const render = (data,ctx={})=>renderJourney(data,{...context,...ctx},{esc});

function workspace() {
  const tasks=[{repo:"orders",change:{commit:"111"}},{repo:"stock",change:null}];
  return {
    actor:{role:"owner"},
    projects:{P:{id:"P",delivery_repositories_accessible:true}},
    requirements:{R:{id:"R",project:"P",active:2,revisions:[{number:1,status:"confirmed"},{number:2,status:"confirmed"}]}},
    product_teams:[
      {id:"OTHER",projects:["B"]},
      {id:"TEAM",projects:["P"],reviews:[{requirement:"R",version:1,role:"intake"},{requirement:"Q",version:2,role:"qa"}]}
    ],
    runs:{
      old:{kind:"tracked",key:"old",requirement:"R",version:1,status:"superseded",tasks:[],completion:{history:[{}]}},
      current:{kind:"tracked",key:"current",requirement:"R",version:2,status:"tracked_started",tasks,
        completion:{},workflow:{status:"active",stages:[{id:"development",status:"developing"}]}}
    }
  };
}

test("四岗跳转只保留选中项目和同一需求版本，旧复核不会改变当前入口",()=>{
  const data=workspace();
  const html=render(data);
  assert.match(html,/href="#teams\/TEAM\/R\/2"/);
  assert.match(html,/href="#delivery\/current\/section\/workflow"/);
  assert.doesNotMatch(html,/OTHER|old|待复核|已上线/);
  data.product_teams[1].reviews.push({requirement:"R",version:2,role:"engineering"});
  const review=render(data);
  assert.match(review,/href="#teams\/TEAM\/R\/2\/engineering"/);
  assert.match(review,/待复核/);
  assert.match(render(data,{page:"teams"}),/href="#requirements\/R\/2"/);
});

test("缺失或错误的空间、项目、版本和运行标识不可回落到其他记录",()=>{
  const data=workspace();
  for (const ctx of [{run:"old"},{run:"missing"},{run:"constructor"},{requirement:"Q"},{version:3},
    {requirement:"constructor"},{version:"2"},{run:"current",version:1}]) assert.equal(render(data,ctx),"");
  delete data.projects.P;
  assert.equal(render(data),"");
});

test("历史运行保留本版只读回执，不出现启动、确认或新版链接",()=>{
  const html=render(workspace(),{page:"delivery",run:"old",version:1});
  assert.match(html,/历史版本/);
  assert.match(html,/href="#requirements\/R\/1"/);
  assert.doesNotMatch(html,/\/current\/|data-journey-go|待确认上线|已上线/);
});

test("无测试授权时隐藏模型执行、门禁及联调状态，仓库不齐时隐藏团队入口",()=>{
  const data=workspace();
  data.actor.role="viewer";
  data.access={effective:{P:{repos:["orders","stock"],environments:{}}}};
  data.projects.P.delivery_repositories_accessible=false;
  data.runs.current.quality_gate={status:"failed"};
  data.runs.current.release_evidence={passed:false};
  const html=render(data);
  assert.match(html,/href="#delivery\/current\/section\/overview"/);
  assert.doesNotMatch(html,/teams\/|section\/(?:tests|workflow|approval|acceptance)|门禁失败|AI 开发|data-journey-go/);
});

test("评审更新时仅返回该版本的文档，草稿未确认不能推断执行进度",()=>{
  const data=workspace();
  data.requirements.R.revisions.push({number:3,status:"draft"});
  data.document_links={"R/3":{document:"D-03",requires_review:true},"R/2":{document:"D-OLD"}};
  const html=render(data,{version:3});
  assert.match(html,/href="#documents\/D-03"/);
  assert.doesNotMatch(html,/D-OLD|#delivery\/|已提交|data-action/);
  data.document_links["R/3"]={document:"D-03",facts:[],check_stale:true};
  assert.match(render(data,{version:3}),/data-journey-go="review"/);
  delete data.document_links;
  assert.match(render(data,{version:3}),/data-journey-go="confirm"/);
});

test("产品确认后可转到本版设计，不能直接触发启动或提交",()=>{
  const data=workspace();
  delete data.runs.current;
  assert.match(render(data),/data-journey-go="design"/);
  assert.doesNotMatch(render(data),/start_delivery|#delivery\/|data-action/);
  assert.match(render(data,{page:"teams"}),/href="#requirements\/R\/2"/);
});

test("阻塞时指向实际执行或门禁页，未通过不能误报上线",()=>{
  const data=workspace(),run=data.runs.current;
  run.workflow.status="blocked";
  run.workflow.stages[0].status="failed";
  const blocked=render(data,{page:"teams"});
  assert.match(blocked,/已阻塞/);
  assert.match(blocked,/href="#delivery\/current\/section\/workflow"/);
  run.quality_gate={status:"reviewed"};
  run.status="tracked_verified";
  const gate=render(data);
  assert.match(gate,/href="#delivery\/current\/section\/approval"/);
  assert.match(gate,/门禁/);
  assert.doesNotMatch(gate,/已上线|联调通过/);
});

test("同组验收、待人工确认、已上线三者独立，未使用演练代替上线",()=>{
  const data=workspace(),run=data.runs.current;
  run.workflow.status="completed";
  run.status="tracked_verified";
  run.tasks[1].change={commit:"222"};
  run.commit_group={id:"CG"};
  run.release_evidence={group:"CG",passed:true,releases:[{status:"passed"}]};
  const verified=render(data,{page:"delivery",run:"current",section:"acceptance"});
  assert.match(verified,/href="#delivery\/current\/section\/acceptance"[^>]+aria-current="location"/);
  assert.match(verified,/联调通过/);
  assert.doesNotMatch(verified,/已上线|待确认上线/);
  run.release_evidence.group="old";
  assert.doesNotMatch(render(data),/联调通过/);
  run.release_evidence.group="CG";
  run.completion={confirmation:{version:2,run:"current",group:"CG"}};
  assert.match(render(data),/待确认上线/);
  assert.doesNotMatch(render(data),/已上线|complete_delivery/);
  run.completion={current:{version:2,revision:0,group:{id:"CG"},note:"private"}};
  assert.match(render(data),/已上线/);
  assert.doesNotMatch(render(data),/private|待确认上线/);
});

test("门店案例保留选中的验收场景，发布演练不等于人工上线",()=>{
  const data=workspace();
  data.requirements.R.sample=true;
  data.case_catalog={scenarios:[{id:"AC-03"}],tasks:[{id:"T-04",repo:null}]};
  data.runs.current={key:"current",requirement:"R",version:2,status:"released",tasks:[],tests:[{passed:true}]};
  const html=render(data,{page:"task",scenario:"AC-03"});
  assert.match(html,/href="#requirements\/R\/2\/scenarios\/AC-03"/);
  assert.match(html,/href="#task\/current\/T-04\/AC-03"/);
  assert.match(html,/href="#release\/current\/AC-03"/);
  assert.doesNotMatch(html,/已上线|\/section\//);
  assert.doesNotMatch(render(data,{scenario:"AC-99"}),/AC-99/);
});

test("案例成员未获写权限时不提供启动定位，仓库写授权仅对指定项目生效",()=>{
  const data=workspace();
  data.actor.role="editor";
  data.requirements.R.sample=true;
  data.case_catalog={};
  delete data.runs.current;
  data.access={effective:{P:{write_repos:["store-order"]},Q:{write_repos:["store-order","stock-service"]}}};
  assert.doesNotMatch(render(data),/data-journey-go="start"/);
  data.access.effective.P.write_repos.push("stock-service");
  assert.match(render(data),/data-journey-go="start"/);
});

test("仅能查仓库时，交付概览仍指示当前库，不能把范围限制显示为待联调",()=>{
  const data=workspace();
  data.actor.role="viewer";
  data.runs.current.status="scope_limited";
  const html=render(data,{page:"delivery",section:"overview",run:"current"});
  assert.match(html,/href="#delivery\/current\/section\/overview"[^>]+aria-current="location"/);
  assert.doesNotMatch(html,/待联调|联调通过|待上线/);
});

test("活动需求上的弹窗控件不会隐式启动交付，失败复核不能替代门禁通过",()=>{
  const data=workspace();
  const run=data.runs.current;
  run.workflow={status:"blocked",stages:[{id:"test",status:"failed"}]};
  run.status="tracked_failed";
  run.release_evidence={passed:false};
  const html=render(data);
  assert.match(html,/href="#delivery\/current\/section\/workflow" class="jr-next"/);
  assert.match(html,/href="#delivery\/current\/section\/acceptance"/);
  assert.doesNotMatch(html,/data-action|已上线|联调通过/);
});

test("案例当前页不会出现指回同一地址且没有定位节的主按钮",()=>{
  const data=workspace();
  data.requirements.R.sample=true;
  data.runs.current={key:"current",requirement:"R",version:2,status:"paused",tasks:[],tests:[]};
  const html=render(data,{page:"delivery",hash:"#delivery/current"});
  assert.doesNotMatch(html,/class="jr-next"/);
  assert.match(html,/等待接棒/);
});

test("别的运行或提交组的人工回执、确认单不能挂到本版导航",()=>{
  const data=workspace(),run=data.runs.current;
  run.workflow.status="completed";
  run.status="tracked_verified";
  run.commit_group={id:"CG"};
  run.completion={current:{version:2,revision:0,group:{id:"wrong"}}};
  assert.doesNotMatch(render(data),/已上线/);
  for (const confirmation of [{run:"old",version:2,group:"CG"},{run:"current",version:1,group:"CG"},{run:"current",version:2,group:"wrong"}]){
    run.completion={confirmation};
    assert.doesNotMatch(render(data),/待确认上线|核对上线/);
  }
});

test("从门店验收任务返回同一场景，联调步骤标示为所处位置",()=>{
  const data=workspace();
  data.requirements.R.sample=true;
  data.case_catalog={scenarios:[{id:"AC-03"}],tasks:[{id:"T-04",repo:null}]};
  data.runs.current={key:"current",requirement:"R",version:2,status:"validated",tasks:[],tests:[{passed:true}]};
  const html=render(data,{page:"task",scenario:"AC-03",hash:"#task/current/T-04/AC-03"});
  assert.match(html,/href="#task\/current\/T-04\/AC-03" aria-current="location"/);
  assert.doesNotMatch(html,/已上线/);
});
