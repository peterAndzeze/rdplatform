import {navIcon} from "./navigation.js";

const groups=[
  ["工作区",["home","teams","projects"]],
  ["研发协作",["requirements","documents","delivery","metrics"]],
  ["智能与管理",["employees","knowledge","capability","settings"]],
];
const roles={owner:"管理员",editor:"编辑者",viewer:"查看者"};
const symbols={
  search:"M18 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0ZM16 16l5 5",
  sidebar:"M4 3.5h16A1.5 1.5 0 0 1 21.5 5v14a1.5 1.5 0 0 1-1.5 1.5H4A1.5 1.5 0 0 1 2.5 19V5A1.5 1.5 0 0 1 4 3.5ZM9 4v16",
  logout:"M10 4H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h5m-1-8h12m-5-5 5 5-5 5",
  more:"M4 4h6v6H4zM14 4h6v6h-6ZM4 14h6v6H4zM17 14v6m-3-3h6",
  close:"M6 6l12 12M18 6 6 18",
  next:"m9 6 6 6-6 6",
  plus:"M12 5v14M5 12h14",
  focus:"M8 4H4v4m12-4h4v4M4 16v4h4m12-4v4h-4M8 12h8",
  list:"M4 6h16M4 12h16M4 18h16",
};
export function icon(id){
  return symbols[id]?`<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="${symbols[id]}"/></svg>`:navIcon(id);
}

function visibleRevision(data,id,version){
  const req=Object.hasOwn(data.requirements,id)?data.requirements[id]:null;
  return req && Object.hasOwn(data.projects,req.project) &&
    (version==null || req.revisions.some(r=>String(r.number)===String(version))) ? req : undefined;
}

function documentVisible(data,doc){
  return !doc.trashed_at && Object.hasOwn(data.projects,doc.project) && data.document_projects?.includes(doc.project);
}

export function contextProject(data,[page,key,v,version]){
  let project;
  try {
    key=decodeURIComponent(key || "");
    if(page==="home" && key==="project")project=decodeURIComponent(v);
    if(page==="projects" && key==="project")project=decodeURIComponent(v);
    if(page==="requirements")project=visibleRevision(data,key,v)?.project;
    if(page==="teams"){
      const team=data.product_teams.find(t=>t.id===key);
      const candidate=v==="space" ? decodeURIComponent(version) : visibleRevision(data,v,version)?.project;
      if(team?.projects.includes(candidate))project=candidate;
    }
    if(["task","delivery","release"].includes(page)){
      const run=Object.hasOwn(data.runs,key)?data.runs[key]:null;
      if(run)project=visibleRevision(data,run.requirement,run.version)?.project;
    }
    if(page==="documents"){
      const doc=data.documents?.find(d=>d.id===key && documentVisible(data,d));
      project=key==="project" ? decodeURIComponent(v) : doc?.project??visibleRevision(data,key,v)?.project;
    }
  }catch{return undefined;}
  return project && Object.hasOwn(data.projects,project)?project:undefined;
}

// Index only the display metadata of this actor's authorized workspace.
// Do not keep a second, persistent copy of titles, document bodies or code.
export function collectDestinations(data,views){
  const rows=[];
  function add(kind,title,detail,path,glyph){
    rows.push({kind,title,detail,path:"#"+path,glyph});
  }
  const name=id=>data.projects[id].name;
  const encode=encodeURIComponent;
  for(const [id,[title]] of Object.entries(views))add("功能",title,"",id,id);
  for(const req of Object.values(data.requirements)){
    if(!Object.hasOwn(data.projects,req.project))continue;
    for(const {number} of [...req.revisions].reverse()){
      add("需求",req.title,`${name(req.project)} · ${req.id} · v${number}`,
        `requirements/${encode(req.id)}/${number}`,"requirements");
    }
  }
  for(const run of Object.values(data.runs)){
    const req=visibleRevision(data,run.requirement,run.version);
    if(!req)continue;
    add("交付",req.title,`${name(req.project)} · ${req.id} · v${run.version} · ${run.id||run.key}`,
      "delivery/"+encode(run.key),"delivery");
  }
  for(const d of data.documents??[]){
    if(documentVisible(data,d))add("文档",d.title,name(d.project),"documents/"+encode(d.id),"documents");
  }
  for(const t of data.product_teams??[]){
    const projects=t.projects.filter(id=>Object.hasOwn(data.projects,id));
    if(projects.length || !t.projects.length && data.actor?.role==="owner")add("团队",t.name,projects.map(name).join(" · "),"teams/"+encode(t.id),"teams");
  }
  for(const p of Object.values(data.projects)){
    add("项目",p.name,p.id,"projects/project/"+encode(p.id),"projects");
  }
  return rows;
}

const normalize=s=>s.normalize("NFKC").toLocaleLowerCase().trim();
export function matchDestinations(rows,query){
  const words=normalize(query).split(/\s+/);
  return rows.filter(row=>{
    const text=normalize(row.kind+" "+row.title+" "+row.detail);
    return words.every(word=>text.includes(word));
  });
}

export function workspaceShell(data,views,{page,section,content,project,collapsed,teamBadge},{esc,btn,canEdit}){
  const space=data.maintenance?.name??data.workspace;
  const member=data.actor;
  const team=project && data.product_teams?.find(t=>t.projects.includes(project));
  const portal=team?"teams/"+encodeURIComponent(team.id)+"/space/"+encodeURIComponent(project):"";
  function target(id){
    if(!portal)return id;
    if(id==="teams")return portal;
    if(page==="teams" && ["requirements","delivery","documents","knowledge"].includes(id))return portal+"/"+id;
    return id;
  }
  const navLink=id=>`<a href="#${target(id)}" data-view="${id}" title="${views[id][0]}" aria-label="${views[id][0]}"
      ${section===id?'class="active" aria-current="page"':""}>${navIcon(id)}<span>${views[id][0]}</span>${id==="teams"?teamBadge:""}</a>`;
  const secondary=!["home","requirements","delivery","documents"].includes(section);
  const find=`<button type="button" class="ws-find" data-find aria-label="快速查找" aria-haspopup="dialog" title="快速查找 (Ctrl / ⌘ K)">
      ${icon("search")}<span>查找需求、文档、交付…</span><kbd>${/Mac/.test(navigator.platform)?"⌘":"Ctrl"} K</kbd></button>`;
  const logout=`<button class="ws-logout" data-action="ui:logout" title="退出登录" aria-label="退出登录">${icon("logout")}</button>`;
  return `<div class="shell${collapsed?" is-compact":""}" data-page="${page}">
    <aside class="sidebar">
      <a class="brand" href="#home" aria-label="AI 研发平台"><img alt="" width="32" height="32" src="/mark.svg"><span>AI 研发平台</span></a>
      <div class="scope" title="${esc(space)}"><span class="scope-mark" aria-hidden="true">${esc(space.slice(0,1))}</span>
        <div><strong>${esc(space)}</strong><small>${esc(data.workspace)}</small></div></div>
      ${page==="documents"?find:""}
      <nav class="nav" aria-label="工作区">
        ${groups.map(([group,ids])=>`<div class="nav-group">${group}</div>${ids.map(navLink).join("")}`).join("")}
        <button class="ws-more${secondary?" active":""}" type="button" data-all aria-label="全部功能" aria-haspopup="dialog">${icon("more")}<span>更多</span></button>
      </nav>
      <div class="identity"><span class="avatar" aria-hidden="true">${esc(member.name.slice(0,1))}</span>
        <div><strong>${esc(member.name)}</strong><small>${esc(roles[member.role]||member.role)}</small></div>
        ${page==="documents"?"":logout}</div>
      ${page==="documents"?btn("退出登录","ui:logout",{},"small subtle doc-sign-out"):""}
    </aside>
    <main class="main">
      <header class="top">
        <div class="crumb">
          <button type="button" data-collapse title="${collapsed?"展开":"收起"}侧栏" aria-label="${collapsed?"展开":"收起"}侧栏" aria-expanded="${!collapsed}">${icon("sidebar")}</button>
          <a class="ws-mobile-logo" href="#home" aria-label="AI 研发平台"><img alt="" src="/mark.svg" width="27" height="27"></a>
          <a href="#home" class="ws-parent">工作区</a>${icon("next")}
          <strong>${views[section][0]}</strong>
          ${project?`<span class="ws-context">${icon("next")}<span>${esc(data.projects[project].name)}</span></span>`:""}
        </div>
        <div class="actions">${page!=="documents"?find:""}
          ${canEdit() && Object.keys(data.projects).length && (page!=="teams"||project)?`<button type="button" class="btn primary ws-new" data-action="ui:create" data-payload="${esc(JSON.stringify({project}))}">${icon("plus")}新建需求</button>`:""}
        </div>
      </header>
      <div class="content">${content}</div>
    </main>
  </div><dialog class="dialog" aria-labelledby="dialog-title" id="dialog"></dialog>
  <dialog id="ws-switch" aria-labelledby="ws-switch-heading"></dialog>`;
}

export function openNavigator(data,views,all,{esc,requests=false}){
  const panel=document.getElementById("ws-switch");
  if(!panel||document.querySelector("dialog[open]"))return;
  const dismiss=`<button type="button" data-dismiss aria-label="关闭面板">${icon("close")}</button>`;
  const search=`<div class="ws-prompt">${icon("search")}
    <input aria-label="搜索工作区" type="search" role="combobox" aria-controls="ws-options"
      aria-expanded="true" aria-autocomplete="list" maxlength="100" autocomplete="off"
      placeholder="查找需求、文档、团队、交付…" autofocus>
    ${dismiss}</div>
    <p role="status" class="ws-count"></p>
    <div id="ws-options" role="listbox" aria-label="查找结果"></div>
    <div class="ws-help"><span><kbd>↑</kbd><kbd>↓</kbd> 选择</span><span><kbd>Enter</kbd> 打开</span><span><kbd>Esc</kbd> 关闭</span></div>`;
  const menu=()=>`<header><h2 id="ws-switch-heading">全部功能</h2>${dismiss}</header>
    ${groups.map(([group,ids])=>`<section><h3>${group}</h3><div>${ids.map(id=>`<a href="${esc(document.querySelector('.sidebar a[data-view="'+id+'"]')?.hash || "#"+id)}">${icon(id)}${views[id][0]}</a>`).join("")}</div></section>`).join("")}
    <footer><span>${esc(data.actor.name)} · ${esc(data.maintenance?.name??data.workspace)}</span>
      <button data-action="ui:logout" type="button">${icon("logout")}退出登录</button></footer>`;
  panel.className=all?"ws-menu":"ws-search";
  panel.innerHTML=all?menu():'<h2 class="ws-sr" id="ws-switch-heading">快速查找</h2>'+search;
  panel.onclick=e=>{
    if(e.target.closest("[data-dismiss],a,[data-action]"))panel.close();
    if(e.target===panel){
      const r=panel.getBoundingClientRect();
      if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)panel.close();
    }
  };
  panel.onclose=()=>{if(!panel.open)panel.replaceChildren();};
  if(!all){
    const rows=collectDestinations(data,views).filter(r=>!requests||r.kind==="需求");
    const input=panel.querySelector("input");
    const list=panel.querySelector("[role=listbox]");
    if(requests){
      input.placeholder="输入需求名称、项目或版本…";
      panel.querySelector("h2").textContent="切换需求";
    }
    let index=-1;
    function select(i,scroll=false){
      list.children[index]?.setAttribute("aria-selected","false");
      index=i;
      const active=list.children[i];
      if(!active)return input.removeAttribute("aria-activedescendant");
      active.setAttribute("aria-selected","true");
      input.setAttribute("aria-activedescendant",active.id);
      if(scroll)active.scrollIntoView({block:"nearest"});
    }
    function update(){
      const results=matchDestinations(rows,input.value);
      const shown=results.slice(0,80);
      panel.querySelector(".ws-count").textContent=!shown.length?"没有找到匹配项，请更换关键词。":
        input.value.trim()?`找到 ${results.length} 项${results.length>shown.length?" · 显示前 80 项，输入更多关键词可缩小范围":""}`:requests?"可访问的需求版本":"常用功能与可访问的工作内容";
      list.innerHTML=shown.map(({kind,title,detail,path,glyph},i)=>`<a role="option" tabindex="-1"
        id="ws-choice-${i}" aria-selected="false" href="${esc(path)}">${icon(glyph)}
        <span><strong>${esc(title)}</strong>${detail?`<small>${esc(detail)}</small>`:""}</span>
        <small>${kind}</small>${icon("next")}</a>`).join("");
      list.scrollTop=0;
      select(shown.length?0:-1);
    }
    input.oninput=update;
    input.onkeydown=e=>{
      if(e.isComposing)return;
      if(e.key==="Escape"){e.preventDefault();panel.close();return;}
      if(!list.childElementCount)return;
      if(e.key==="Enter"){e.preventDefault();list.children[index]?.click();}
      if(e.key==="ArrowDown"||e.key==="ArrowUp"){
        e.preventDefault();
        const count=list.childElementCount;
        select((index+count+(e.key==="ArrowDown"?1:-1))%count,true);
      }
    };
    update();
  }
  panel.showModal();
}

export function bindSections(root,compact,onToggle){
  const nav=root.querySelector(".delivery-jumps");
  if(!nav)return;
  const toggle=document.createElement("button");
  toggle.type="button";
  toggle.className="ws-focus";
  const items=[...nav.querySelectorAll("a")];
  const sections=items.map(a=>document.getElementById(a.hash.slice(1)));
  const apply=()=>{
    const label=compact?"展开全部环节":"专注当前环节";
    toggle.setAttribute("aria-label",label);
    toggle.title=label;
    toggle.setAttribute("aria-pressed",String(compact));
    toggle.innerHTML=icon(compact?"list":"focus")+`<span>${compact?"全部":"专注"}</span>`;
    sections.forEach((section,i)=>{
      if(section)section.hidden=compact&&!items[i].hasAttribute("aria-current");
    });
  };
  toggle.onclick=()=>{
    compact=!compact;
    onToggle(compact);
    apply();
    if(compact)nav.scrollIntoView({block:"nearest"});
  };
  nav.prepend(toggle);
  apply();
}
