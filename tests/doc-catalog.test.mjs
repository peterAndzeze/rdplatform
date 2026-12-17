import test from "node:test";
import assert from "node:assert/strict";
import {catalogBrowser, classification, draftForm, draftSelection, filterCatalog} from "../web/doc-catalog.js";

const esc=v=>String(v ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;");
const ui={esc,time:stamp=>stamp?.slice(0,10)};
const filters={domain:"",kind:"",systems:[],query:""};
const filing={domain:"bd1",system:"s1",related:["s2"],type:"prd",revision:2,restricted:false};
const order={id:"BUY",title:"门店部分取消",version:4,project:"p1",can_edit:true,updated_at:"2026-12-16",
  source:{requirement:"REQ-42",version:1},catalog:filing,links:[
    {title:"取消按钮",requirement:"REQ-42",version:2,status:"confirmed",document_version:3,run:"req-42-v2"}]};
const view={
  domains:[{id:"bd1",name:"门店交易"},{id:"bd2",name:"企业服务"}],
  projects:[{id:"p1",name:"交易中台",repos:["orders","ledger"]},{id:"p2",name:"营销项目",repos:["cash"]}],
  systems:[{id:"s1",domain:"bd1",project:"p1",name:"订单",repos:["orders"]},
    {id:"s2",domain:"bd1",project:"p2",name:"营销权益",repos:["cash"]},
    {id:"s3",domain:"bd2",project:"p1",name:"企业账单",repos:["ledger"]}],
  types:[{id:"prd",name:"需求说明"},{id:"test",name:"验收与测试"}],
  documents:[order,
    {...order,id:"BILL",title:"企业账单清单",catalog:{...filing,domain:"bd2",system:"s3",related:[],type:"test"},source:null,links:[]},
    {...order,id:"NEW",title:"历史图文",catalog:null,source:null,links:[]}],
  can_manage:true,proof:"internal token",
};
const selection=params=>filterCatalog(view,params).map(d=>d.id);

test("browse a domain by primary and linked systems without duplicate results",()=>{
  assert.deepEqual(selection({domain:"bd1",systems:["s2"]}),["BUY"]);
  assert.deepEqual(selection({domain:"bd1",systems:["s1","s2"]}),["BUY"]);
  assert.deepEqual(selection({systems:["s2","s3"]}),["BUY","BILL"]);
  assert.deepEqual(selection({systems:["s1"],kind:"test"}),[]);
  assert.deepEqual(selection({domain:"unfiled"}),["NEW"]);
  assert.deepEqual(selection({}),["BUY","BILL","NEW"]);
});

test("search visible system metadata and associated requirement using all terms",()=>{
  assert.deepEqual(selection({query:"  CASH   交易   取消按钮  "} ),["BUY"]);
  assert.deepEqual(selection({query:"req-42 门店"}),["BUY"]);
  assert.deepEqual(selection({query:"账单  ledger"}),["BILL"]);
  assert.deepEqual(selection({query:"营销项目"}),["BUY"]);
  assert.deepEqual(selection({query:"历史图文"}),["NEW"]);
  assert.deepEqual(selection({query:"营销权益  企业账单"}),[]);
});

test("draft source, latest text and confirmed requirement keep different versions",()=>{
  const html=catalogBrowser(view,{...filters,domain:"bd1"},ui);
  assert.match(html,/data-catalog-open="BUY"/);
  assert.match(html,/交易中台 · v4/);
  assert.match(html,/data-catalog-snapshot="BUY" data-version="3"/);
  assert.match(html,/起草来源.+#requirements\/REQ-42\/1/);
  assert.match(html,/#requirements\/REQ-42\/2/);
  assert.match(html,/#delivery\/req-42-v2/);
  assert.match(html,/已确认/);
  assert.doesNotMatch(html,/internal token|data-catalog-open="BILL"|data-catalog-filter-system="s3"/);
});

test("classification keeps the main system in the document project but allows other projects in the same domain",()=>{
  const html=classification(view,order,filing,esc);
  const choices=html.match(/<select required name="system">([^]*?)<\/select>/)[1];
  assert.match(choices,/value="s1" selected/);
  assert.doesNotMatch(choices,/s2|s3/);
  assert.match(html,/name="related" value="s2" checked/);
  assert.doesNotMatch(html,/name="related" value="s[13]"/);
  assert.match(html,/正文 v4 · 归类 v2/);
  assert.match(html,/归类独立记录/);
});

test("management and classification controls follow the visible projection",()=>{
  const actor={...view,can_manage:false};
  assert.doesNotMatch(catalogBrowser(actor,filters,ui),/data-catalog-new/);
  assert.doesNotMatch(classification(actor,order,filing,esc),/data-catalog-new/);
  for (const doc of [{...order,can_edit:false},{...order,catalog:{...filing,restricted:true}}]) {
    const html=classification(actor,doc,filing,esc);
    assert.match(html,/权限不足/);
    assert.match(html,/disabled>保存归类/);
    assert.doesNotMatch(html,/name="system"|name="related"/);
  }
  const copy={...order,catalog:{...filing,related:["gone"]}};
  assert.deepEqual(filterCatalog({...actor,documents:[copy]},{systems:["gone"]}),[]);
  assert.doesNotMatch(catalogBrowser({...actor,documents:[copy]},filters,ui),/gone/);
});

test("new workspaces and system-less domains keep visible entry points",()=>{
  const empty={...view,documents:[],systems:[],domains:[]};
  const directory=catalogBrowser(empty,filters,ui);
  assert.match(directory,/data-catalog-new="domain"/);
  assert.doesNotMatch(directory,/data-catalog-new="system"/);
  assert.match(directory,/还没有文档/);
  const noHome=classification({...view,systems:[]},order,filing,esc);
  assert.match(noHome,/当前项目暂无可选系统/);
  assert.match(noHome,/data-catalog-new="system"/);
  assert.match(noHome,/disabled>保存归类/);
});

test("directory output escapes names and links without leaking document bodies or credentials",()=>{
  const unsafe='"><img src=x onerror=alert(1)>';
  const row={...order,title:unsafe,blocks:[{text:"body-hidden"}],links:[{...order.links[0],title:unsafe,run:unsafe}]};
  const dirty={...view,documents:[row],domains:[{id:"bd1",name:unsafe}],
    systems:view.systems.map(s=>({...s,name:unsafe})),projects:view.projects.map(p=>({...p,name:unsafe}))};
  const html=catalogBrowser(dirty,filters,ui)+classification(dirty,row,filing,esc);
  assert.doesNotMatch(html,/<img |body-hidden|internal token/);
  assert.match(html,/&lt;img /);
  assert.match(html,/#delivery\/%22%3E%3Cimg/);
});

const editable={...view,types:[...view.types,{id:"requirement",name:"需求说明"}],can_edit:true};
const controls={...ui,draft:()=>{},plain:()=>{}};

test("creation from a system filter carries its project and same-domain links into the draft",()=>{
  assert.match(catalogBrowser(editable,filters,controls),/data-catalog-draft/);
  assert.doesNotMatch(catalogBrowser({...editable,can_edit:false},filters,controls),/data-catalog-draft/);
  const fields=draftSelection(editable,{project:"p1",domain:"bd1",system:"s2",related:["s1","s2","s3","gone"]});
  assert.deepEqual(fields,{project:"p2",domain:"bd1",system:"s2",related:["s1"],type:"requirement"});
  const html=draftForm(editable,fields,controls);
  assert.match(html,/data-catalog-form="draft"/);
  assert.match(html,/value="p2" selected/);
  assert.match(html,/value="s2" selected/);
  assert.match(html,/value="requirement" selected/);
  assert.match(html,/name="related" value="s1" checked/);
  assert.doesNotMatch(html,/internal token|data-catalog-plain|value="s3"/);
});

test("a requirement-bound draft cannot change project but can link a same-domain peer",()=>{
  const fields=draftSelection(editable,{project:"p1",domain:"bd1",system:"s2",type:"test"},true);
  assert.deepEqual(fields,{project:"p1",domain:"bd1",system:"s1",related:[],type:"test"});
  const html=draftForm(editable,fields,{...controls,draftFixed:true});
  assert.match(html,/name="project" required disabled/);
  assert.doesNotMatch(html,/value="p2"|<option value="s2"/);
  assert.match(html,/name="related" value="s2"/);
  assert.match(html,/value="test" selected/);
  const missing=draftSelection(editable,{project:"p2",domain:"bd2"},true);
  assert.equal(missing.system,"");
  assert.equal(missing.project,"p2");
});

test("a blank directory allows adding a domain or writing an ordinary draft first",()=>{
  const empty={...editable,domains:[],systems:[],documents:[]};
  const html=draftForm(empty,draftSelection(empty),controls);
  assert.match(html,/data-catalog-new="domain"/);
  assert.match(html,/data-catalog-plain/);
  assert.match(html,/disabled>开始编写/);
});

test("only managers see system changes, and only with a source system",()=>{
  assert.match(catalogBrowser(view,filters,ui),/data-catalog-manage/);
  for (const restricted of [{can_manage:false},{systems:[]}])
    assert.doesNotMatch(catalogBrowser({...view,...restricted},filters,ui),/data-catalog-manage/);
});

test("system change limits merge targets and escapes impact and historical labels",async()=>{
  const {changeForm,changeImpact}=await import("../web/doc-catalog.js");
  const merge={kind:"merge",system:"s1"};
  const empty=changeForm(view,merge,esc);
  assert.match(empty,/没有可合并/);
  assert.match(empty,/type="submit"[^>]*disabled/);
  const other={...view.systems[0],id:"same",name:"<订单>"};
  const updated={...view,systems:[...view.systems,other]};
  const form=changeForm(updated,merge,esc);
  const targets=form.match(/name="target"[^>]*>([\s\S]*?)<\/select>/)[1];
  assert.match(targets,/&lt;订单&gt;/);
  assert.doesNotMatch(targets,/s[123]/);
  const preview=changeImpact(updated,{...merge,name:other.name,preview:"not-in-dom",repos:["<a>"],documents:[
    {title:"<svg>",links:3,trashed:true,before:["<script>","x"],after:[other.name],version:4,revision:2}
  ]},esc);
  assert.doesNotMatch(preview,/<svg>|<script>|<订单>|<a>|not-in-dom/);
  assert.match(preview,/回收站/);
  assert.match(preview,/3 个需求版本/);
  assert.match(preview,/正文 v4/);
});
