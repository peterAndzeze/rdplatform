import test from "node:test";
import assert from "node:assert/strict";
import {spaceContext, spacePage, spaceLink, libraryRows} from "../web/product-space.js";
import {contextProject} from "../web/workspace.js";

const roles=["intake","product","engineering","qa"].map(id=>({id, name:id, output:id+"产出",duty:"职责"}));
const team={id:"B",name:"<门店>",projects:["P","Q"],memory_counts:{P:2,Q:1},
  positions:roles.map(r=>({...r,employees:[{name:"其他员工"}],projects:{
    P:{employees:[{name:"当前岗"}],draft_ready:true,execution_ready:false,blocked:"待授权"},
    Q:{employees:[],draft_ready:false,execution_ready:false,blocked:"需测试环境读取权限"}}}))};
const data={actor:{role:"owner"},team_roles:roles,product_teams:[team],
 projects:Object.fromEntries(["P","Q","X"].map(id=>[id,{id,name:id+"项目",delivery_repositories_accessible:true}])),
 requirements:{R:{id:"R",project:"P",active:1,title:"订单取消",revisions:[{number:1,status:"confirmed"},{number:2,status:"draft"}]},
    S:{id:"S",project:"Q",title:"其他项目需求",revisions:[{number:1,status:"draft"}]}},
 runs:{k:{key:"k",kind:"tracked",version:1,requirement:"R",tasks:[{repo:"order",change:{commit:"a".repeat(40)}}],
    status:"tracked_verified",commit_group:{id:"C"},release_evidence:{passed:true,group:"C"}},
    stale:{key:"stale",kind:"tracked",version:9,requirement:"R",tasks:[{repo:"stale-repository"}]}},
 document_projects:["P","Q"],documents:[{project:"P",id:"D",title:"订单原稿",version:2},{project:"P",id:"T",title:"删除稿",trashed_at:1},
   {project:"Q",id:"Z",title:"其他项目文档"}],document_links:{"R/1":{document:"D"}}};
const ui={esc:v=>String(v??"").replaceAll("<","&lt;"),time:()=>"",isOwner:()=>true,canEdit:()=>true,btn:()=>"",link:()=>""};
const ctx=(path,ws=data)=>spaceContext(ws,path.split("/"));
const render=(tab,ws=data)=>spacePage(ws,ctx("teams/B/space/P/"+tab,ws),ui);
test("项目禁用或地址伪造时不跳转到首个产品、项目或版本",()=>{
 for(const path of ["teams/no","teams/B/space/X","teams/B/space/toString","teams/B/space/%","teams/B/space/Q/tests/R/1",
   "teams/B/space/P/library","teams/B/space/P/tests/R/9","teams/B/space/P/tests/R/1/x","teams/B/space/P/tests/R"]){
   assert.ok(ctx(path).invalid,path);
 }
 assert.ok(ctx("teams/B/space/P",{...data,projects:{Q:data.projects.Q}}).invalid);
 assert.equal(spaceLink("B","P","tests","R",1),"teams/B/space/P/tests/R/1");
 assert.equal(contextProject(data,["teams","B","space","Q"]),"Q");
 assert.equal(contextProject(data,["documents","project","P"]),"P");
});
test("四岗与文档、需求、任务只显示当前项目，旧回执不能贴到新草稿",()=>{
 const s=render("overview");
 assert.equal((s.match(/data-ps-role=/g)||[]).length,4);
 assert.match(s,/当前岗/);assert.match(s,/订单取消/);
 assert.doesNotMatch(s,/其他员工|其他项目需求|其他项目文档|<门店>|删除稿/);
 assert.match(render("documents"),/订单原稿/);
 assert.match(render("development"),/order/);
 assert.doesNotMatch(render("development"),/stale-repository/);
 assert.match(render("tests/R/1"),/联调通过/);
 assert.doesNotMatch(render("tests/R/2"),/联调通过|#delivery\/k/);
 assert.match(render("documents/R/1"),/订单原稿/);
 assert.doesNotMatch(render("documents/R/2"),/订单原稿/);
});
test("缺测试权限或同组证据不匹配时不展示测试通过和上线",()=>{
 const ws=structuredClone(data);ws.actor.role="viewer";
 assert.doesNotMatch(render("tests",ws),/联调通过|#delivery\/k|待确认上线/);
 ws.actor.role="owner";ws.runs.k.release_evidence.group="old";
 assert.doesNotMatch(render("tests",ws),/联调通过/);
 ws.runs.k.completion={current:{version:1,revision:0,group:{id:"other"}}};
 assert.doesNotMatch(render("delivery",ws),/已上线/);
});
test("知识读取绑定产品和项目，只允许当前范围，不能显示其他项目和无效版本的内容",()=>{
 const c=ctx("teams/B/space/P/knowledge");
 const r={product:"B",project:"P",items:[{project:"P",requirement:"R",version:1},{project:"Q",requirement:"S",version:1},
 {project:"P",requirement:"S",version:1},{project:"P",requirement:"R",version:4},{project:"P",kind:"promotion"}]};
 assert.deepEqual(libraryRows(c,r),[r.items[0],r.items[4]]);
 assert.throws(()=>libraryRows(c,{...r,product:"no"}));
 assert.throws(()=>libraryRows(c,{...r,project:"Q"}));
});

test("同组联调必须核对脚本、基线和每个仓库的提交，异组回执不可冒充本轮",()=>{
 const ws=structuredClone(data),run=ws.runs.k;
 const sha="e".repeat(64),commits=[{repo:"order",base:"b".repeat(40),commit:"a".repeat(40)}];
 run.commit_group.commits=commits;
 run.integration={sha256:sha};
 run.integration_review={script_sha256:sha,commits,group:"C",passed:true,returncode:0};
 run.integration_validation=structuredClone(run.integration_review);
 assert.match(render("tests",ws),/测试联调通过/);
 for(const change of [{group:"D"},{script_sha256:"d".repeat(64)},{commits:[{...commits[0],base:"c".repeat(40)}]}]){
   run.integration_validation={...run.integration_review,...change};
   const page=render("tests",ws);
   assert.match(page,/回执待核对/);
   assert.doesNotMatch(page,/联调通过/);
 }
});
