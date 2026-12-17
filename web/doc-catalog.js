import {icon} from "./doc-tools.js";

// Only use the directory projection. Workspace project names may have a broader scope.
const lookup = (rows,id) => rows.find(r=>r.id===id);
const ids = doc => doc.catalog ? [doc.catalog.system,...doc.catalog.related] : [];
const selected = (a,b) => a===b ? " selected" : "";
const roles = {draft:"草稿",confirmed:"已确认",superseded:"历史版"};

function options(rows,value,esc) {
  return rows.map(r=>`<option value="${esc(r.id)}"${selected(r.id,value)}>${esc(r.name)}</option>`).join("");
}
function matchesDomain(doc,domain) {
  return !domain || (domain==="unfiled" ? !doc.catalog : doc.catalog?.domain===domain);
}
function describe(view) {
  const names = rows => new Map(rows.map(row=>[row.id,row.name]));
  return {domains:names(view.domains),systems:new Map(view.systems.map(s=>[s.id,s])),
    projects:names(view.projects),types:names(view.types)};
}

export function filterCatalog(view,{domain="",systems=[],kind="",query=""}={}) {
  const terms=query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const map=describe(view);
  const allowed=new Set(systems);
  return view.documents.filter(doc=>{
    const c=doc.catalog;
    if (!matchesDomain(doc,domain) || (kind && c?.type!==kind) ||
        (allowed.size && !ids(doc).some(id=>allowed.has(id) && map.systems.has(id)))) return false;
    if (!terms.length) return true;
    const words=[doc.title,doc.id,map.projects.get(doc.project),doc.source?.requirement,
      map.domains.get(c?.domain),map.types.get(c?.type),
      ...ids(doc).flatMap(id=>{
        const system=map.systems.get(id);
        return system ? [system.name,map.projects.get(system.project),...system.repos] : [];
      }),...doc.links.flatMap(link=>[link.requirement,link.title,link.run])].join(" ").toLowerCase();
    return terms.every(term=>words.includes(term));
  });
}

function requirement(row,esc) {
  return `#requirements/${esc(encodeURIComponent(row.requirement))}/${esc(row.version)}`;
}

function documentLine(doc,info,{esc,time}) {
  const c=doc.catalog;
  const home=c && info.systems.get(c.system)?.name;
  const related=ids(doc).slice(1).map(id=>info.systems.get(id)?.name).filter(Boolean);
  const labels=c ? [info.domains.get(c.domain),home].filter(Boolean) : [];
  const source=doc.source ? `<div><span>起草来源</span><a href="${requirement(doc.source,esc)}">${esc(doc.source.requirement)} v${esc(doc.source.version)}</a></div>` : "";
  const links=doc.links.map(link=>`<div>
    <button type="button" data-catalog-snapshot="${esc(doc.id)}" data-version="${esc(link.document_version)}">原文 v${esc(link.document_version)}</button>
    <span>已转入</span>
    <a href="${requirement(link,esc)}">${esc(link.title)} · ${esc(link.requirement)} v${esc(link.version)}</a>
    <span>${esc(roles[link.status] || "")}</span>
    ${link.run ? `<a href="#delivery/${esc(encodeURIComponent(link.run))}">查看交付 ↗</a>` : ""}
    </div>`).join("");
  return `<article class="cat-doc">
    <div class="cat-doc-top">
      <button type="button" data-catalog-open="${esc(doc.id)}">${icon("page")}<b>${esc(doc.title)}</b></button>
      <span class="cat-tag ${c?"":"unfiled"}">${esc(info.types.get(c?.type) || "未归类")}</span>
    </div>
    <div class="cat-doc-info">
      <span>${esc(info.projects.get(doc.project))} · v${esc(doc.version)}</span>
      ${labels.length ? `<span>${esc(labels.join(" / "))}</span>` : ""}
      ${related.length ? `<span>关联 ${esc(related.join("、"))}</span>` : ""}
      <time>${esc(time(doc.updated_at))}</time>
    </div>
    ${links || source ? `<div class="cat-links">${source}${links}</div>` : ""}
  </article>`;
}

function results(view,state,ui) {
  const rows=filterCatalog(view,state);
  const map=describe(view);
  const filtered=state.query || state.kind || state.systems.length || state.domain;
  const empty=view.documents.length ? "没有符合条件的文档" : "还没有文档，先在文档中心新建并保存。";
  return `<div class="cat-count"><span role="status">共 ${rows.length} 篇文档</span>
    ${filtered ? '<button type="button" data-catalog-reset>清除筛选</button>' : ""}</div>
    <section class="cat-list" aria-label="文档结果">${rows.map(d=>documentLine(d,map,ui)).join("") ||
    `<p class="cat-empty">${empty}</p>`}</section>`;
}

function manage(view,which) {
  return view.can_manage && (which==="domain" || view.domains.length) ?
    `<button type="button" class="btn small" data-catalog-new="${which}">${icon("add")}新建${which==="domain"?"业务域":"系统"}</button>` : "";
}

export function catalogBrowser(view,state,ui) {
  const {esc}=ui;
  const choices=[{id:"",name:"全部文档"},{id:"unfiled",name:"未归类"},...view.domains];
  const systems=view.systems.filter(s=>!state.domain || s.domain===state.domain);
  return `<div class="cat-head">
    <h2 id="doc-catalog-title">${icon("mind")}业务域目录</h2>
    <div>${view.can_edit && ui.draft ? '<button type="button" class="btn small primary" data-catalog-draft>新建需求文档</button>' : ""}${manage(view,"domain")}${manage(view,"system")}
      ${view.can_manage && view.systems.length ? '<button type="button" class="btn small" data-catalog-manage>管理系统</button>' : ""}</div>
    <button type="button" class="btn small" data-catalog-close>关闭</button>
  </div>
  <div class="cat-directory">
    <nav aria-label="按业务域筛选">
    ${choices.map(({id,name})=>`<button type="button" data-catalog-domain="${esc(id)}"
      aria-pressed="${state.domain===id}"><span>${esc(name)}</span>
      <small>${view.documents.filter(d=>matchesDomain(d,id)).length}</small></button>`).join("")}
    </nav>
    <div class="cat-content">
      <div class="cat-tools">
        <label>${icon("search")}<input id="doc-catalog-search" type="search" aria-label="搜索目录"
          placeholder="文档、需求、系统、仓库" value="${esc(state.query)}"></label>
        <select id="doc-catalog-kind" aria-label="筛选文档类型"${state.domain==="unfiled"?" disabled":""}>
          <option value="">全部类型</option>${options(view.types,state.kind,esc)}</select>
      </div>
      ${systems.length ? `<div class="cat-systems" role="group" aria-label="按主系统或关联系统筛选">
        <span>涉及系统 · 可多选</span>
        ${systems.map(s=>`<button type="button" data-catalog-filter-system="${esc(s.id)}" aria-pressed="${state.systems.includes(s.id)}"
          title="${esc([lookup(view.projects,s.project)?.name,...s.repos].join(" · "))}">${esc(s.name)}</button>`).join("")}
        </div>` : state.domain==="unfiled" ? '<p class="cat-hint">打开已保存的文档即可归类。</p>' :
        `<p class="cat-hint">${view.can_manage ? view.domains.length ? "在业务域中新建系统，再为文档选择主系统。" :
          "先新建业务域，再添加系统。同一个业务域可以包含多个项目的系统。" : "当前没有可见的业务系统。"}</p>`}
      <div class="cat-results">${results(view,state,ui)}</div>
    </div>
  </div>`;
}

function form(title,kind,body,submit,disabled=false,back="取消",warning="") {
  return `<form data-catalog-form="${kind}">
    <div class="cat-head"><h2 id="doc-catalog-title">${title}</h2>
      <button type="button" class="btn small" data-catalog-close>关闭</button></div>
    <div class="cat-fields">${body}</div>
    <footer>${warning ? `<strong class="cat-warning">${warning}</strong>` : ""}<button type="button" class="btn small" data-catalog-back>${back}</button>
      <button type="submit" class="btn small primary" ${disabled?"disabled":""}>${submit}</button></footer>
  </form>`;
}

export function changeForm(view,edit,esc) {
  const from=lookup(view.systems,edit.system);
  const merge=edit.kind==="merge";
  const targets=view.systems.filter(s=>s.id!==from.id && s.project===from.project && s.domain===from.domain);
  const systems=view.systems.map(s=>({...s,name:s.name+" · "+lookup(view.domains,s.domain).name}));
  return form("管理系统","change",`
    <label>选择系统<select name="system">${options(systems,from.id,esc)}</select></label>
    <div class="cat-context">${esc(lookup(view.projects,from.project).name)} · ${esc(from.repos.join("、"))}</div>
    <label>操作<select name="kind">
      <option value="rename"${selected(edit.kind,"rename")}>修改名称</option>
      <option value="merge"${selected(edit.kind,"merge")}>合并到已有系统</option>
    </select></label>
    ${merge ? `<label>合并到<select name="target" required>${options(targets,edit.target,esc)
      || '<option value="">没有可合并的系统</option>'}</select></label>
      <p class="cat-hint">仅可合并同一业务域、同一项目的系统。原系统的文档归属和仓库会并入所选系统。</p>`
      : `<label>新名称<input name="name" value="${esc(edit.name || "")}" required placeholder="输入 1 至 48 个字" autocomplete="off"></label>
      <p class="cat-hint">新名称用于当前目录和搜索。旧版归类和需求转入记录保留原名。</p>`}`,
    "预览影响",merge && !targets.length);
}

export function changeImpact(view,impact,esc) {
  const {documents,repos,system,name}=impact;
  const from=lookup(view.systems,system);
  const verb=impact.kind==="merge" ? "合并" : "改名";
  const description=([main,...others])=>esc(main)+(others.length ? " · 关联 "+esc(others.join("、")) : "");
  const trash=documents.filter(d=>d.trashed).length;
  const links=documents.reduce((n,d)=>n+d.links,0);
  return form(verb+"预览","confirm",`
    <section class="cat-change-title">
      <small>${esc(lookup(view.domains,from.domain).name)} / ${esc(lookup(view.projects,from.project).name)}</small>
      <div>${esc(from.name)} <span aria-hidden="true">→</span> <strong>${esc(name)}</strong></div>
      <small>${repos.length} 个仓库 · ${esc(repos.join("、"))}</small>
    </section>
    <div class="cat-impact-count"><strong>${documents.length} 篇文档${trash ? "（含回收站 "+trash+" 篇）" : ""}</strong>
      <span>已关联 ${links} 个需求版本</span></div>
    ${documents.length ? `<ol class="cat-impact" tabindex="0" aria-label="归类变化明细">${documents.map(d=>`<li>
        <div><b>${esc(d.title)}</b>${d.trashed ? '<span class="cat-tag unfiled">回收站</span>' : ""}
          <small>正文 v${esc(d.version)} · 归类 #${esc(d.revision)}</small></div>
        <p>原归属 · ${description(d.before)}</p><p>新归属 · ${description(d.after)}</p></li>`).join("")}</ol>` : ""}
    <p class="cat-hint">${documents.length ? "每篇文档将新增一条归类记录。" : ""}正文、评审和历史需求快照保持不变。</p>`,
    "确认"+verb,false,"返回修改",impact.kind==="merge" ? "原系统将退出目录，合并后无法直接拆回。" : "");
}

function creation(view,kind,domain,project,esc) {
  if (kind==="domain") return form("新建业务域",kind,`
    <label>业务域名称<input required name="name" autocomplete="off" placeholder="例如，订单履约"></label>
    <p class="cat-hint">把一起完成业务的系统放在同一业务域下。目录不会改变项目和仓库权限。</p>`,"创建业务域");
  const repos=lookup(view.projects,project)?.repos || [];
  return form("新建系统",kind,`
    <label>所属业务域<select required name="domain">${options(view.domains,domain,esc)}</select></label>
    <label>系统名称<input required name="name" autocomplete="off" placeholder="例如，门店收银"></label>
    <label>所属项目<select required name="project">${options(view.projects,project,esc)}</select></label>
    <fieldset><legend>包含仓库 · 至少 1 个，最多 60 个</legend>
      <div class="cat-picker">${repos.map(r=>`<label><input type="checkbox" name="repos" value="${esc(r)}"><span>${esc(r)}</span></label>`).join("")
      || '<p class="cat-hint">此项目没有可选仓库。</p>'}</div></fieldset>`,"创建系统",!repos.length);
}

// Changing the system can move a fresh draft. An existing document or a draft
// made from a requirement stays in the project that supplied its content.
export function draftSelection(view,{project="",domain="",system="",related=[],type=""}={},fixed=false) {
  const selected=lookup(view.systems,system);
  const current=lookup(view.projects,project);
  const preferred=view.systems.find(s=>s.project===project);
  const domainID=lookup(view.domains,domain)?.id || selected?.domain || preferred?.domain || view.domains[0]?.id || "";
  const choices=view.systems.filter(s=>s.domain===domainID && (!fixed || s.project===project));
  const primary=lookup(choices,system) || choices.find(s=>s.project===project) || (!current && choices[0]);
  return {domain:domainID,system:primary?.id || "",project:primary?.project || current?.id || (!fixed && view.projects[0]?.id) || "",
    type:lookup(view.types,type)?.id || lookup(view.types,"requirement")?.id || view.types[0]?.id || "",
    related:related.filter(id=>id!==primary?.id && lookup(view.systems,id)?.domain===domainID)};
}

function filingFields(view,fields,esc,draft,fixed) {
  const choices=view.systems.filter(s=>s.domain===fields.domain && (!fixed || s.project===fields.project));
  const related=view.systems.filter(s=>s.domain===fields.domain && s.id!==fields.system);
  const managers=view.can_manage ? `<div class="cat-manage">${manage(view,"domain")}${manage(view,"system")}</div>` : "";
  const projects=fixed ? view.projects.filter(p=>p.id===fields.project) : view.projects;
  const project=draft ? `<label>所属项目<select name="project" required ${fixed?"disabled":""}>${options(projects,fields.project,esc)}</select></label>` : "";
  return `<div class="cat-pair">
    <label>业务域<select required name="domain">${options(view.domains,fields.domain,esc) || '<option value="">暂无业务域</option>'}</select></label>
    <label>文档类型<select required name="type">${options(view.types,fields.type,esc)}</select></label></div>
    ${project}
    <label>主系统<select required name="system">
      ${fields.system ? "" : '<option value="">'+(choices.length?"选择系统并带入所属项目":"当前项目暂无可选系统")+'</option>'}
      ${options(choices,fields.system,esc)}</select></label>
    ${!choices.length ? '<p class="cat-hint">主系统须属于文档所在项目。可切换业务域，或由空间负责人登记系统。</p>' : ""}
    ${related.length && fields.system ? `<fieldset><legend>关联系统 · 可选，最多 12 个</legend>
      <div class="cat-picker">${related.map(s=>`<label>
        <input type="checkbox" name="related" value="${esc(s.id)}"${fields.related.includes(s.id)?" checked":""}>
        <span>${esc(s.name)}<small>${esc(lookup(view.projects,s.project)?.name)}</small></span></label>`).join("")}</div>
    </fieldset>` : ""}${managers}`;
}

export function classification(view,doc,fields,esc) {
  const title=`<div class="cat-document"><strong>${esc(doc.title)}</strong>
    <small>${esc(lookup(view.projects,doc.project)?.name)} · 正文 v${esc(doc.version)}${doc.catalog ?
      " · 归类 v"+esc(doc.catalog.revision) : ""}</small></div>`;
  if (!doc.can_edit || doc.catalog?.restricted)
    return form("文档归类","classify",title + '<p>当前权限不足，无法修改这篇文档的归类。</p>',"保存归类",true);
  const choice=draftSelection(view,{...fields,project:doc.project},true);
  const body=title + filingFields(view,choice,esc,false,true)
    + '<p class="cat-hint">归类独立记录版本。正文、画板、已有评审和已转入的需求快照保持不变。</p>';
  return form("文档归类","classify",body,"保存归类",!choice.system);
}

export function draftForm(view,fields,{esc,draftFixed=false,plain}) {
  const content=filingFields(view,fields,esc,true,draftFixed);
  const fallback=!fields.system && plain ? '<button type="button" class="btn small" data-catalog-plain>先写普通草稿</button>' : "";
  const notice=fields.system ? '<p class="cat-hint">首次保存时，正文、画板和归类一起保存。关联系统不会改变文档权限。</p>' : "";
  return form("新建需求文档","draft",content+notice+fallback,"开始编写",!fields.system);
}

const sessions=new WeakMap();

export function openCatalog(dialog,view,ui) {
  const {esc,api,notify,current,expire,document:target}=ui;
  const state={domain:"",kind:"",systems:[],query:""};
  const initial=target && lookup(view.documents,target.id);
  if (target && (!initial || initial.version!==target.version))
    return notify("文档已更新，请先打开最新版再归类。",true);

  sessions.get(dialog)?.abort();
  const events=new AbortController();
  sessions.set(dialog,events);
  const on=(event,callback)=>dialog.addEventListener(event,callback,{signal:events.signal});
  const find=selector=>dialog.querySelector(selector);
  const startMode=initial ? "classify" : ui.draftMode ? "draft" : "browse";
  if (startMode==="draft" && (!view.can_edit || !ui.draft || (ui.draftFixed && !lookup(view.projects,ui.draftProject))))
    return notify("当前项目没有文档编辑权限。",true);
  let edit,impact;
  let mode=startMode;
  let parent=startMode;
  let busy=false;
  const active=()=>current() && dialog.open && !events.signal.aborted;
  const fixed=!!initial || !!ui.draftFixed;
  let fields=draftSelection(view,{...(initial?.catalog || ui.initialFiling),project:initial?.project || ui.draftProject},fixed);

  function paint(next=mode) {
    mode=next;
    dialog.dataset.catalogMode=mode;
    const domain=parent==="browse" ? state.domain : fields.domain;
    const chosen=view.domains.some(d=>d.id===domain) ? domain : view.domains[0]?.id;
    const project=parent==="browse" ? view.projects[0]?.id : fields.project;
    const html=mode==="browse" ? catalogBrowser(view,state,ui)
      : mode==="draft" ? draftForm(view,fields,ui)
      : mode==="classify" ? classification(view,lookup(view.documents,target.id),fields,esc)
      : mode==="change" ? changeForm(view,edit,esc)
      : mode==="confirm" ? changeImpact(view,impact,esc)
      : creation(view,mode,chosen,project,esc);
    dialog.innerHTML=html;
    dialog.scrollTop=0;
    if (dialog.open) (find(mode==="confirm" ? "[data-catalog-back]" : "input[name=name],#doc-catalog-search,select") || find("[data-catalog-close]"))
      ?.focus({preventScroll:true});
  }
  function fault(message) {
    const footer=find("footer");
    if (!footer) return notify(message,true);
    let feedback=find(".cat-error");
    if (!feedback) {
      feedback=window.document.createElement("p");
      feedback.className="cat-error";
      feedback.setAttribute("role","alert");
      footer.before(feedback);
    }
    feedback.textContent=message;
  }
  function resetFilters(domain="") {
    Object.assign(state,{domain,query:"",kind:"",systems:[]});
  }
  function updateList() {
    find(".cat-results").innerHTML=results(view,state,ui);
  }
  function leave() {
    if (!busy) dialog.close();
  }

  on("close",()=>{
    if (dialog.open) return;
    events.abort();
    sessions.delete(dialog);
    dialog.replaceChildren();
    delete dialog.dataset.catalogMode;
  });
  on("cancel",event=>{ if (busy) event.preventDefault(); });
  // Keep typing, IME and shortcuts inside this modal, even over an editable page.
  for (const name of ["keydown","compositionstart","compositionend"]) on(name,event=>event.stopPropagation());
  on("click",event=>{
    if (!active() || busy) return;
    const button=event.target.closest("button");
    if (event.target.closest("a")) leave();
    if (!button) return;
    const d=button.dataset;
    if ("catalogClose" in d) leave();
    else if ("catalogBack" in d) {
      if (mode==="confirm") paint("change");
      else if (mode==="domain" || mode==="system") paint(parent);
      else if (mode===startMode) leave();
      else paint(startMode);
    } else if ("catalogDraft" in d && view.can_edit && ui.draft) {
      const [system,...related]=state.systems;
      fields=draftSelection(view,{domain:state.domain,system,related,project:ui.draftProject},fixed);
      paint("draft");
    } else if ("catalogPlain" in d && mode==="draft") {
      leave();
      ui.plain?.(fields.project);
    } else if (d.catalogOpen || d.catalogSnapshot) {
      leave();
      ui.open(d.catalogOpen || d.catalogSnapshot,d.catalogSnapshot ? Number(d.version) : undefined);
    } else if ("catalogDomain" in d || "catalogReset" in d) {
      if ("catalogReset" in d) resetFilters();
      else {
        state.domain=d.catalogDomain;
        state.systems=[];
        if (state.domain==="unfiled") state.kind="";
      }
      paint();
      const chosen=find('[data-catalog-domain][aria-pressed="true"]');
      chosen.focus({preventScroll:true});
      chosen.scrollIntoView({block:"nearest",inline:"nearest"});
    } else if (d.catalogFilterSystem) {
      const id=d.catalogFilterSystem;
      state.systems=state.systems.includes(id) ? state.systems.filter(key=>key!==id) : [...state.systems,id];
      button.setAttribute("aria-pressed",state.systems.includes(id));
      updateList();
    } else if ("catalogManage" in d && view.can_manage && view.systems.length) {
      const system=state.systems[0] || view.systems.find(s=>s.domain===state.domain)?.id || view.systems[0].id;
      edit={system,kind:"rename"};
      paint("change");
    } else if (d.catalogNew && view.can_manage) {
      parent=mode;
      paint(d.catalogNew);
    }
  });
  on("input",event=>{
    if (event.target.id==="doc-catalog-search") {
      state.query=event.target.value;
      updateList();
    }
  });
  on("change",event=>{
    const {id,name,value}=event.target;
    if (id==="doc-catalog-kind") {
      state.kind=value;
      updateList();
    } else if (mode==="change" && (name==="system" || name==="kind")) {
      edit=name==="system" ? {system:value,kind:edit.kind} : {...edit,kind:value};
      paint();
      find(`select[name="${name}"]`).focus({preventScroll:true});
    } else if (mode==="system" && name==="project") {
      const repos=lookup(view.projects,value)?.repos || [];
      find(".cat-picker").innerHTML=repos.map(repo=>`<label>
        <input type="checkbox" name="repos" value="${esc(repo)}"><span>${esc(repo)}</span></label>`).join("")
        || '<p class="cat-hint">此项目没有可选仓库。</p>';
      find("button[type=submit]").disabled=!repos.length;
    } else if (mode==="classify" || mode==="draft") {
      if (name==="type") fields.type=value;
      if (name==="related") fields.related=new FormData(find("form")).getAll("related");
      if (name==="domain" || name==="system" || (name==="project" && !fixed)) {
        fields=draftSelection(view,{...fields,system:"",[name]:value},fixed);
        paint();
        find(`select[name="${name}"]`).focus({preventScroll:true});
      }
    }
  });
  on("submit",async event=>{
    event.preventDefault();
    if (busy || !active()) return;
    const f=event.target;
    const data=new FormData(f);
    const name=data.get("name")?.trim();
    let payload,action;
    if (mode==="change" || mode==="confirm") {
      if (!view.can_manage) return;
      if (mode==="change") {
        const system=data.get("system");
        if (data.get("kind")==="rename") {
          if (!name || Array.from(name).length>48) return fault("名称需填写 1 到 48 个字。");
          const candidate=name.normalize("NFKC").trim();
          const from=lookup(view.systems,system);
          if (candidate===from.name) return fault("请填写不同的新名称。");
          if (view.systems.some(s=>s.domain===from.domain && s.id!==system && s.name.toLowerCase()===candidate.toLowerCase()))
            return fault("这个业务域已有同名系统。请换个名称，或选择合并。");
          edit={system,kind:"rename",name};
        } else edit={system,kind:"merge",target:data.get("target")};
      }
      payload=edit.kind==="rename" ? {system:edit.system,name:edit.name} : {system:edit.system,target:edit.target};
      action="preview_document_system_change";
      if (mode==="confirm") {
        action="apply_document_system_change";
        payload.preview=impact.preview;
      }
    } else if (mode==="draft" || mode==="classify") {
      const related=data.getAll("related");
      if (related.length>12) return fault("最多可关联 12 个系统。");
      const filing={domain:data.get("domain"),system:data.get("system"),type:data.get("type"),related};
      if (mode==="draft") {
        const main=lookup(view.systems,filing.system);
        if (!view.can_edit || !main || main.domain!==filing.domain || main.project!==fields.project ||
            (fixed && main.project!==ui.draftProject)) return fault("请重新选择主系统。");
        leave();
        return ui.draft({...filing,project:main.project,proof:view.proof},view);
      }
      if (!initial?.can_edit || initial.catalog?.restricted) return;
      action="classify_document";
      payload={document:initial.id,expected_version:initial.version,...filing};
    } else {
      if (!view.can_manage) return;
      if (!name || Array.from(name).length>48) return fault("名称需填写 1 到 48 个字。");
      if (mode==="domain") {
        action="create_document_domain";
        payload={name};
      } else {
        const repos=data.getAll("repos");
        if (!repos.length || repos.length>60) return fault("请选择同一项目内的 1 至 60 个仓库。");
        action="create_document_system";
        payload={name,domain:data.get("domain"),project:data.get("project"),repos};
      }
    }
    busy=true;
    f.inert=true;
    f.setAttribute("aria-busy","true");
    const submit=f.querySelector("button[type=submit]");
    const label=submit.textContent;
    submit.textContent=mode==="change" ? "正在核对…" : "正在保存…";
    try {
      const {result}=await api("/api/actions",{action,payload:{...payload,proof:view.proof}});
      if (!active()) return;
      if (mode==="change") {
        impact=result;
        return paint("confirm");
      }
      if (mode==="confirm") {
        view=result;
        const system=edit.target || edit.system;
        resetFilters(lookup(view.systems,system).domain);
        state.systems=[system];
        paint("browse");
        ui.changed?.(view);
        notify(`已${edit.target ? "合并" : "改名"}，更新 ${impact.documents.length} 篇文档的归类`);
        return;
      }
      if (mode==="classify") {
        dialog.close();
        return ui.assigned(result);
      }
      const created=mode==="domain";
      const record=(created ? result.domains : result.systems)
        .find(row=>!lookup(created ? view.domains : view.systems,row.id) && row.name===name.normalize("NFKC").trim());
      view=result;
      const domain=(created ? record?.id : payload.domain) || "";
      if (parent!=="browse") {
        if (initial && lookup(view.documents,initial.id)?.version!==initial.version) {
          dialog.close();
          return notify("文档已更新，请先打开最新版再归类。",true);
        }
        fields=draftSelection(view,{...fields,domain,system:created ? "" : record?.id},fixed);
        paint(parent);
      } else {
        resetFilters(domain);
        paint("browse");
      }
      notify(created ? "已创建业务域" : "已创建系统");
    } catch (error) {
      if (!active()) return;
      if (error.status===401) {
        dialog.close();
        return expire();
      }
      if ([403,404,409].includes(error.status)) {
        dialog.close();
        return notify(error.message+" 请重新打开目录。",true);
      }
      fault(error.message);
    } finally {
      busy=false;
      f.inert=false;
      f.removeAttribute("aria-busy");
      submit.textContent=label;
    }
  });
  dialog.setAttribute("aria-labelledby","doc-catalog-title");
  paint();
  dialog.showModal();
  if (mode!=="browse") find("input,select")?.focus({preventScroll:true});
}
