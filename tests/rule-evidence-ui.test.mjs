import test from "node:test";
import assert from "node:assert/strict";
import * as teams from "../web/teams.js";

const esc=value=>String(value ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const ui={esc,time:x=>x,btn:(_,name)=>name,isOwner:()=>true,canEdit:()=>true};
const role={id:"product",name:"产品经理",output:"产品规格",roles:["产品"],fields:[{id:"rules",label:"业务规则",hint:"规则"}]};
const ctx={team:{id:"line",name:"门店售后",positions:[]},requirement:{id:"R",title:"门店订单部分取消"},
  revision:{number:5,status:"confirmed",source:"# 术语\n冲销时点指支付回执时间。\n不应出现在证据面板的段落\n# 业务规则\n优惠券按冲销时点判断。<img>"},
  role,roles:[role],project:{id:"p",name:"门店"},projects:[{id:"p",name:"门店"}]};
const stage={role:"product",status:"empty",revision:0,can_edit:true,can_share:false,history:[],
  blocked:"请先裁决规则冲突",suggestions:{},sources:[],references:[]};
const conflict={id:"C",subject:"券有效期",origin:"订单 v4",old:"按首次受理时间",new:"按支付回执时间",
  kind:"跨段术语",lines:[2,5],evidence:["冲销时点指支付回执时间。","优惠券按冲销时点判断。<img>"],can_decide:true,can_propose:false,decision:null};
const view={product:"line",project:"p",requirement:"R",version:5,latest:true,editable:true,stages:[stage],
  memory:{items:[],reviews:[]},governance:{token:"server-bound",conflicts:[conflict],targets:[],promotions:[],history:[]}};

test("跨段术语在对照和裁决时可直接展开对应行，隐藏无关段落",()=>{
  for (const html of [teams.teamOutput(view,ctx,ui),teams.ruleForm("resolve",conflict,view,ctx,ui)]) {
    assert.match(html,/跨段术语/);
    assert.match(html,/第 2、5 行/);
    assert.match(html,/冲销时点指支付回执时间。/);
    assert.match(html,/优惠券按冲销时点判断。&lt;img>/);
    assert.doesNotMatch(html,/不应出现|<img>|server-bound/);
  }
});

test("无证据或无权读取原文时不能从其他需求或历史版本查找原文",()=>{
  const row={...conflict,lines:[-1,0,3.5,999,"3"]};
  const hidden={...conflict,evidence:[]};
  assert.doesNotMatch(teams.ruleForm("resolve",row,view,ctx,ui),/第 .* 行|不应出现|&lt;img>/);
  assert.doesNotMatch(teams.ruleForm("resolve",hidden,view,ctx,ui),/冲销时点指|undefined|null/);
});

test("填入裁决时只替换独立提案行并保留无关段落",()=>{
  const pending={...conflict,proposal:"优惠券按冲销时点判断。",decision:{choice:"old",rule:conflict.old}};
  const draft="退款\n- "+pending.proposal+"\n例如："+pending.proposal;
  assert.equal(teams.insertRuling(draft,pending),"退款\n- "+pending.old+"\n例如："+pending.proposal);
});

const finding={repo:"orders",path:"src/<service>.py",line:47,commit:"a".repeat(40),actual:"paid_at",expected:"accepted_at",
  original:'action = request["paid_at"] < expires',replacement:'action = request["accepted_at"] < expires'};
const repair={run:"req-v5",rule:"首次受理时间",status:"repair",model:"local-qwen",token:"private-impl-token",
  can_scan:false,can_retest:false,blocked:"待联调通过",findings:[finding],checked:4,limited:false,
  tasks:[{role:"engineering",label:"按受理时点修复",status:"待处理"},{role:"qa",label:"回归跨期场景",status:"待复验"}]};
const show=(changes={},other={})=>teams.teamOutput({...view,implementation:{...repair,...changes},...other},ctx,ui);

test("实现差异可定位到仓、提交和行，代码对照按文本呈现，标明研发和测试动作",()=>{
  const html=show();
  for(const v of ["orders","src/&lt;service>.py","47",finding.commit,"paid_at","accepted_at","&lt; expires","按受理时点修复",
    "回归跨期场景","待处理","待复验","#delivery/req-v5","待联调通过"]) assert.ok(html.includes(v),v);
  assert.doesNotMatch(html,/private-impl-token|data-code="scan"|data-code="retest"|<service>|< expires/);
});

test("只有当前可操作版本可发起核对或复验，发送的标识仅来自实现快照",()=>{
  const ready={...repair,status:"ready",findings:[],can_scan:true};
  assert.match(show(ready),/本机 Qwen 核对实现/);
  assert.match(show({can_retest:true}),/data-code="retest"/);
  for (const other of [{latest:false},{editable:false},{implementation:null}]) {
    assert.doesNotMatch(show(ready,other),/data-code="scan"/);
    assert.doesNotMatch(show({can_retest:true},other),/data-code="retest"/);
  }
  assert.deepEqual(teams.implementationPayload({...view,implementation:ready}),
    {requirement:"R",version:5,token:ready.token});
  assert.doesNotMatch(teams.teamOutput(view,ctx,ui),/data-code=|本机 Qwen 核对实现|paid_at/);
});

test("扫描受限或未匹配不能显示复验通过，成功可核对同组各仓完整标识",()=>{
  for(const status of ["unknown","matched","stale"]) {
    const html=show({status,limited:true});
    assert.match(html,/扫描范围受限/);
    assert.doesNotMatch(html,/复验通过/);
  }
  const fixed={status:"verified",group:"CG-123",blocked:"",commits:[{repo:"stock",commit:"b".repeat(64)}]};
  const html=show(fixed);
  assert.match(html,/复验通过/);
  for(const v of [fixed.group,"stock",fixed.commits[0].commit]) assert.ok(html.includes(v));
});

test("复验展开实际提交的行号，只显示属于本组的修正记录，单仓不声称有双岗联调",()=>{
  const commit="e".repeat(40);
  const fixed={status:"verified",group:"CG-321",blocked:"",commits:[{repo:"orders",commit}],corrections:[
    {repo:"orders",commit,path:"api.py",line:17,original:"actual < accepted_at"},
    {repo:"orders",commit:finding.commit,path:"api.py",line:42,original:"wrong_commit"}]};
  const html=show(fixed);
  assert.match(html,/api.py:17/);
  assert.match(html,/actual &lt; accepted_at/);
  assert.doesNotMatch(html,/wrong_commit|同组研发和测试回执/);
});

const hop={repo:"store",commit:"d".repeat(40),path:"Store.java",line:5,method:"Store.cancel"};
const leaf={repo:"orders",commit:"e".repeat(40),path:"Order.java",line:12,method:"Order.refundDays"};
const trace={...leaf,kind:"refund",chain:[hop,leaf],actual:"14",original:"return 14;",replacement:"return 7;"};
const multi={locations:[trace],policies:{refund:{value:"7",subject:"BR-01",proposed:"14",lines:[2,3,10],
  evidence:["退款期指14天。","退款窗口指退款期。","退款时限为退款窗口。<svg>"]}},findings:[trace]};

test("多层规则可从本版原文和裁决值追溯到每个跨仓调用点",()=>{
  const html=show(multi);
  assert.match(html,/class="tm-trace"/);
  for (const s of ["退款时限","BR-01","2、3、10","退款期指14天。","&lt;svg>","Store.cancel","Store.java:5",
      "Order.refundDays","Order.java:12",hop.commit,leaf.commit,"return 14;","return 7;","7 天"])
    assert.ok(html.includes(s),s);
  assert.doesNotMatch(html,/undefined|<svg>|private-impl-token/);
});

test("复验显示本组调用链，丢弃任一跳提交不符的复验信息",()=>{
  const fixed={...multi,status:"verified",commits:[hop,leaf],group:"CG-4",corrections:[
    {...trace,actual:"7",original:"return 7; // fixed"},
    {...trace,actual:"7",original:"bad_hop",chain:[{...hop,commit:"outside"},leaf]}]};
  const html=show(fixed);
  assert.match(html,/return 7; \/\/ fixed/);
  assert.doesNotMatch(html,/bad_hop|outside/);
});

test("首版术语循环没有历史冲突时仍需提示修订，结果受限时显示原因",()=>{
  const issues=[{subject:"BR-01",reason:"循环引用 <a>",lines:[2],evidence:["退款窗口指自身。"]}];
  const html=show({status:"unknown",limited:true,reason:"JDK 不可用",findings:[]},
    {governance:{...view.governance,conflicts:[],issues}});
  assert.match(html,/循环引用 &lt;a>/);
  assert.match(html,/退款窗口指自身/);
  assert.match(html,/JDK 不可用/);
  assert.doesNotMatch(html,/复验通过|循环引用 <a>/);
});
