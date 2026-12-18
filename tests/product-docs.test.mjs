import test from "node:test";
import assert from "node:assert/strict";
import {projectLibraryRoute,projectLibraryPage,productDocumentLink} from "../web/doc-library.js";

const data={
  projects:{P1:{name:"门店库存"},P2:{name:"订单 & 退款"},P3:{name:"仅有部分仓库授权"}},
  document_projects:["P1","P2"],actor:{role:"editor"},
  product_teams:[{id:"T/2",name:"<门店产品>",projects:["P2"]}],
  documents:[
    {id:"A",project:"P1",version:1,title:"其他系统"},
    {id:"B",project:"P2",title:"部分取消 <em>",version:2,updated_at:"2026-12-18",updated_by:"王 & 李"},
  ],
  requirements:{
    "REQ-A":{project:"P1",revisions:[{number:1}]},
    "REQ-B":{project:"P2",revisions:[{number:1},{number:2}]},
  },
  document_links:{
    current:{document:"B",version:2,requirement:"REQ-B",number:2},
    old:{document:"B",version:1,requirement:"REQ-B",number:1},
    other:{document:"B",version:2,requirement:"REQ-A",number:1},
  },
};
const ui={esc:t=>String(t).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;"),time:t=>t};

test("按显式授权进入项目文档，不默认打开第一篇或其他项目草稿",()=>{
  assert.deepEqual(projectLibraryRoute(data,"#documents/project/P%32"),{id:"P2",create:false});
  assert.deepEqual(projectLibraryRoute(data,"#documents/project/P2/new"),{id:"P2",create:true});
  for (const path of ["","#documents","#documents/new","#documents/new/LOCAL-1","#documents/REQ-042/2","#documents/DOC-A/v/1"])
    assert.equal(projectLibraryRoute(data,path),null);
});

test("项目列表不能用项目名称可见性替代文档授权，拒绝失效或畸形路径",()=>{
  for (const id of ["","P3","__proto__","constructor","P2/extra","P2/new/extra","%E0%A4%A","P%252"]) {
    assert.deepEqual(projectLibraryRoute(data,"#documents/project/"+id),{blocked:true});
  }
  assert.deepEqual(projectLibraryRoute(data,"#documents/project"),{blocked:true});
  const revoked={...data,document_projects:["P1"]};
  assert.deepEqual(projectLibraryRoute(revoked,"#documents/project/P2"),{blocked:true});
  assert.equal(productDocumentLink(revoked,"P2",ui.esc),"");
  assert.equal(projectLibraryPage(revoked,"P2",ui),"");
});

test("项目页只展示本项目文档与准确转入的需求版本，业务线链接使用授权投影并转义",()=>{
  const html=projectLibraryPage(data,"P2",ui);
  assert.match(html,/href="#teams\/T%2F2\/space\/P2"/);
  assert.match(html,/href="#requirements\/REQ-B\/2"/);
  assert.match(html,/data-doc="new"/);
  assert.match(html,/部分取消 &lt;em&gt;/);
  assert.match(html,/&lt;门店产品&gt;/);
  assert.doesNotMatch(html,/其他系统|REQ-A|REQ-B\/1|<em>|<门店产品>/);
  assert.equal(productDocumentLink(data,"P1",ui.esc),"");
});

test("有读权限的观察员可回到产品空间，不能新建或编辑项目文档",()=>{
  const viewer={...data,actor:{role:"viewer"},document_projects:[]};
  assert.deepEqual(projectLibraryRoute(viewer,"#documents/project/P2"),{id:"P2",create:false});
  assert.deepEqual(projectLibraryRoute(viewer,"#documents/project/P2/new"),{blocked:true});
  const html=projectLibraryPage(viewer,"P2",ui);
  assert.match(html,/部分取消/);
  assert.doesNotMatch(html,/data-doc="(?:new|new-board|pick-template)"/);
  assert.match(productDocumentLink(viewer,"P2",ui.esc),/#teams\/T%2F2\/space\/P2/);
});
