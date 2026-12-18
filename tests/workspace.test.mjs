import test from "node:test";
import assert from "node:assert/strict";
import {collectDestinations, matchDestinations, contextProject} from "../web/workspace.js";

const req={id:"R1",title:"部分取消",project:"A",revisions:[{number:1},{number:2}]};
const data={projects:{A:{id:"A",name:"上海门店"}},requirements:{R1:req},
  runs:{k:{key:"k",version:1,requirement:"R1"},other:{key:"other",version:8,requirement:"R1"}},
  documents:[{id:"a/b",title:"订单评审",project:"A"},{id:"b",title:"删除项",project:"A",trashed_at:1}],
  document_projects:["A"],product_teams:[{id:"t",name:"门店团队",projects:["A"]}]};

test("search keeps a historical run on its own version and supports multiple keywords",()=>{
  const rows=collectDestinations(data,{home:["交付工作台"]});
  assert.deepEqual(matchDestinations(rows,"上海 取 消").map(r=>r.path),
    ["#requirements/R1/2","#requirements/R1/1","#delivery/k"]);
  assert.equal(matchDestinations(rows,"R1 v1 交付")[0].path,"#delivery/k");
  assert.equal(matchDestinations(rows,"订单")[0].path,"#documents/a%2Fb");
  assert.equal(matchDestinations(rows,"删除").length,0);
  assert.equal(matchDestinations(rows,"团队")[0].path,"#teams/t");
});
test("scope changes discard detached records, including stale project context",()=>{
  const removed={...data,projects:{}};
  assert.deepEqual(collectDestinations(removed,{}),[]);
  for (const [parts,want] of [[["requirements","R1","2"],"A"],[["delivery","k"],"A"],
    [["home","project","A"],"A"],[["home","project","%xx"],undefined],
    [["requirements","R1","3"],undefined],[["delivery","other"],undefined],[["documents","a%2Fb"],"A"]]){
    assert.equal(contextProject(data,parts),want);
    assert.equal(contextProject(removed,parts),undefined);
  }
  assert.equal(matchDestinations(collectDestinations({...data,document_projects:[]},{}),"订单评审").length,0);
});
