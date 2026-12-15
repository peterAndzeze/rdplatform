import assert from "node:assert/strict";
import test from "node:test";
import * as maintenance from "../web/maintenance.js";
import {accessDialog, projectAccessCard} from "../web/access.js";

const esc = value => String(value ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const ui = {
  esc, card: (title,body) => title + body, empty: esc, badge: esc,
  table: (headers,rows) => headers.join("") + rows.flat().join(""),
  btn: (label, action, payload, theme, visible=true) => visible ? '<button data-action="'+action+'">'+label+'</button>' : "",
};
const org = {department:"门店<财务>",position:"值班专员",active:true,blocked_projects:[]};
const member = {id:"sso-one",name:"小李",status:"active",role:"editor",organization:org};
const directory = {label:"企业<研发>",version:5,synced_at:"2026-12-15T01:00:00Z",active:3,disabled:1,
  changes:{added:1,transferred:2,disabled:1,restored:0},
  history:[{version:5,at:"2026-12-15T01:00:00Z",added:1,transferred:2,disabled:1,restored:0}]};
const grant = {repos:["orders"],write_repos:["orders"],environments:{test:["read","deploy"],preproduction:["request"]}};
const target = {subject:member.id,project:"P1"};
function world(item=member, grants={}) {
  return {actor:{role:"owner",id:"operator"},activity:[],
    maintenance:{members:[item],can_manage:true,id:"north",name:"华北",directory},
    projects:{P1:{id:"P1",name:"门店<订单>",repos:[{name:"orders"}]}},
    access:{grants:{P1:{member:grants}},employees:[{id:"engineer",role:"研发",name:"李工"}]}};
}

test("enterprise login is explicit and safely labelled, access token login remains available",()=>{
  const off=maintenance.loginCard({enabled:false,label:"private"}, {}, ui);
  assert.doesNotMatch(off,/private|enterprise\/start/);
  assert.match(off,/name="token"/);
  const on=maintenance.loginCard({enabled:true,label:"<img src=x>"},{failed:true},ui);
  assert.match(on,/href="\/api\/enterprise\/start"/);
  assert.match(on,/企业统一登录/);
  assert.match(on,/role="alert"/);
  assert.match(on,/&lt;img/);
  assert.doesNotMatch(on,/<img src=x>/);
  assert.match(on,/name="token"/);
  assert.match(maintenance.loginCard(null,{expired:true},ui),/会话已失效/);
});

test("directory history distinguishes active staff from departures, protected from markup",()=>{
  const output=maintenance.maintenanceCard(world(),ui);
  for (const snippet of ["组织同步","企业&lt;研发>","调岗 2","门店&lt;财务>","值班专员","data-directory-history","禁用"])
    assert.ok(output.includes(snippet), snippet);
  assert.doesNotMatch(output,/改角色|<财务>|<研发>/);
  const stale=world();
  stale.maintenance.directory={...directory,version:0,synced_at:null,history:[]};
  const empty=maintenance.maintenanceCard(stale,ui);
  assert.match(empty,/等待首次同步/);
  assert.doesNotMatch(empty,/Invalid Date|1970/);
  stale.maintenance.can_manage=false;
  assert.doesNotMatch(maintenance.maintenanceCard(stale,ui),/data-directory|企业&lt;研发>|调岗 2/);
});

test("departed people cannot be locally enabled or assigned a new role",()=>{
  const data=world({...member,status:"unconfigured",organization:{...org,active:false}});
  const html=maintenance.maintenanceCard(data,ui);
  assert.match(html,/目录停用/);
  assert.doesNotMatch(html,/ui:maintenance:status|ui:maintenance:role/);
  for (const name of ["status","role"]) {
    maintenance.handleMaintenanceDialog("ui:maintenance:"+name,{member:member.id}, data,
      {...ui,dialog:()=>assert.fail("directory member was editable")});
  }
  const access=projectAccessCard(data,target,ui);
  assert.doesNotMatch(access,/保存授权|恢复组织授权|撤销授权/);
});

test("local suspension is reversible only for an active directory member",()=>{
  const data=world({...member,status:"disabled"});
  const popups=[];
  maintenance.handleMaintenanceDialog("ui:maintenance:status",{member:member.id},data,
    {...ui,dialog:(...args)=>popups.push(args)});
  assert.equal(popups[0][1],"set_member_status");
  assert.deepEqual(popups[0][3],{member:member.id,status:"active"});
  assert.doesNotMatch(popups[0][2],/原访问令牌/);
  assert.match(popups[0][2],/统一登录/);
});

test("directory grants display project scope without editable controls",()=>{
  const html=projectAccessCard(world(member,{[member.id]:grant}),target,ui);
  for(const label of ["directory-grant","orders","执行部署","申请发布","撤销授权"])assert.ok(html.includes(label),label);
  assert.doesNotMatch(html,/保存授权|set_access_grant|恢复组织授权|type="checkbox"/);
  const ungranted=projectAccessCard(world(),target,ui);
  assert.doesNotMatch(ungranted,/保存授权|撤销授权|恢复组织授权/);
});

test("only a blocked organization project may be restored, and only after confirmation",()=>{
  const blocked=world({...member,organization:{...org,blocked_projects:["P1"]}});
  assert.match(projectAccessCard(blocked,target,ui),/恢复组织授权/);
  const rows=[];
  const ask=data=>accessDialog("ui:restore_directory_grant",target,data,{...ui,dialog:(...args)=>rows.push(args)});
  ask(blocked);
  ask(world());
  ask({...blocked,actor:{role:"editor"}});
  ask(world({...member,organization:{...org,active:false,blocked_projects:["P1"]}}));
  assert.equal(rows.length,1);
  assert.equal(rows[0][1],"restore_directory_grant");
  assert.deepEqual(rows[0][3],target);
  assert.match(rows[0][2],/门店&lt;订单>/);
  assert.doesNotMatch(rows[0][2],/<订单>/);
});

test("local members and AI employees retain existing permission controls",()=>{
  const local=world({...member,organization:undefined});
  assert.match(maintenance.maintenanceCard(local,ui),/改角色/);
  assert.match(projectAccessCard(local,target,ui),/保存授权/);
  const employee=projectAccessCard(world(),{project:"P1",kind:"employee",subject:"engineer"},ui);
  assert.match(employee,/保存授权/);
  assert.doesNotMatch(employee,/恢复组织授权|申请发布|审批发布/);
});

test("login avoids redundant label and legacy maintenance entries without an actor are readable",()=>{
  const html=maintenance.loginCard({enabled:true,label:"企业统一登录"},{},ui);
  assert.equal(html.match(/企业统一登录/g).length,1);
  const data=world();
  data.activity.push({kind:"maintenance",at:directory.synced_at,title:"同步企业目录",detail:"历史事件"});
  assert.match(maintenance.maintenanceCard(data,ui),/历史事件/);
});

test("directory administrators cannot issue local tokens or modify local personnel",()=>{
  const data=world(member,{[member.id]:grant});
  data.maintenance.members.push({...member,id:data.actor.id,role:"owner"},
    {...member,id:"local-user",organization:undefined});
  const card=maintenance.maintenanceCard(data,ui);
  assert.doesNotMatch(card,/邀请成员|新建空白空间|改角色/);
  assert.match(card,/禁用/);
  const local={...target,subject:"local-user"};
  assert.doesNotMatch(projectAccessCard(data,local,ui),/local-user|保存授权/);
  assert.match(projectAccessCard(data,target,ui),/撤销授权/);
  const actions=[];
  const invoke=(name,id)=>maintenance.handleMaintenanceDialog("ui:maintenance:"+name,
    {member:id},data,{...ui,dialog:(...args)=>actions.push(args[1])});
  for(const item of ["create","invite","status","role"]) invoke(item,"local-user");
  invoke("status",member.id);
  assert.deepEqual(actions,["set_member_status"]);
});
