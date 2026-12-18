import {ancestors,pageRows} from "./doc-pages.js";

const tabs = [
  ["tree","目录","文档目录","M3 6h7l2 2h9v12H3z M3 11h18"],
  ["favorites","收藏","我的收藏","m12 3 3 6 6.6 1-4.8 4.6 1.2 6.5-6-3.1-6 3.1 1.2-6.5L2.4 10 9 9z"],
  ["recent","最近","最近访问","M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 7v5l3 2"],
  ["trash","回收站","回收站","M3 6h18 M9 6V3h6v3 M5 6l1 15h12l1-15 M10 10v7m4-7v7"],
];
const symbol = path => `<svg aria-hidden="true" width="17" height="17" viewBox="0 0 24 24" fill="none"
  stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.6"><path d="${path}"/></svg>`;
const star = symbol(tabs[1][3]);
const empty = {favorites:"点击文档旁的星标加入收藏", recent:"打开过的文档会显示在这里", trash:"回收站为空", search:"没有匹配的文档"};

// document_projects grants creation. For a viewer, the team and document
// projections contain only projects with full repository read access.
function readableProject(data,id) {
  if (!id || !Object.hasOwn(data.projects,id)) return false;
  return data.actor.role==="viewer" ?
    data.product_teams?.some(t=>t.projects.includes(id)) || data.documents.some(d=>d.project===id)
    : data.document_projects?.includes(id);
}

export function projectLibraryRoute(data,hash) {
  const [page,kind,key,mode,...rest]=hash.split("/");
  if (page!=="#documents" || kind!=="project") return null;
  let id;
  try { id=decodeURIComponent(key || ""); } catch { return {blocked:true}; }
  const create=mode==="new";
  if (rest.length || (mode!==undefined && !create) || !readableProject(data,id) ||
      (create && !data.document_projects?.includes(id))) return {blocked:true};
  return {id,create};
}

export function productDocumentLink(data,project,esc) {
  if (!readableProject(data,project)) return "";
  const team=data.product_teams?.find(t=>t.projects.includes(project));
  if (!team) return "";
  const url="#teams/"+encodeURIComponent(team.id)+"/space/"+encodeURIComponent(project);
  return `<a class="doc-product-back" href="${esc(url)}" title="返回业务线 · ${esc(team.name)}">
    ${symbol("M19 12H5m6-6-6 6 6 6")}<span>${esc(team.name)}</span></a>`;
}

export function projectLibraryPage(data,id,{esc,time}) {
  if (!readableProject(data,id)) return "";
  const docs=libraryRows(data.documents,"tree",id);
  const writable=data.document_projects.includes(id);
  const links=new Map();
  for (const l of Object.values(data.document_links || {})) {
    const req=data.requirements?.[l.requirement];
    if (req?.project===id && req.revisions.some(r=>r.number===l.number))
      links.set(l.document+"/"+l.version,l);
  }
  const rows=docs.slice(0,12).map(d=>{
    const link=links.get(d.id+"/"+d.version);
    return `<li><button type="button" class="dp-open" data-open="${esc(d.id)}">
        ${symbol("M6 3h8l4 4v14H6z M13 3v5h5 M9 12h6 M9 16h5")}
        <span><strong>${esc(d.title)}</strong>
          <small>v${esc(d.version)} · ${esc(d.updated_by)} · ${esc(time(d.updated_at))}</small></span>
      </button>
      ${link ? `<a href="#requirements/${esc(encodeURIComponent(link.requirement))}/${esc(link.number)}">${esc(link.requirement)} v${esc(link.number)} ↗</a>` : ""}
    </li>`;
  }).join("");
  return `<div class="docs-project-home">
    <nav aria-label="文档归属">${productDocumentLink(data,id,esc)}<a href="#documents">全部项目文档 ↗</a></nav>
    <header><h2>${esc(data.projects[id].name)}</h2>${writable ?
      '<button type="button" class="btn primary" data-doc="new">＋ 新建文档</button>' : '<small>只读</small>'}</header>
    ${writable ? `<div class="dp-tools">
      <button type="button" data-doc="new-requirement">${symbol("M6 3h12v18H6z M9 8h6 M9 12h6 M9 16h3")}需求文档</button>
      <button type="button" data-doc="new-board">${symbol("M4 4h6v6H4z M14 14h6v6h-6z M10 7h7v7")}画板</button>
      <button type="button" data-doc="pick-template">${symbol("M4 4h6v6H4z M14 4h6v6h-6z M4 14h6v6H4z M14 14h6v6h-6z")}模板</button>
    </div>` : ""}
    <div class="dp-heading"><h3>最近更新 <small>${docs.length>12?"12 / ":""}${docs.length}</small></h3>
      <button type="button" data-doc="project-search">${symbol("M3 5h18v14H3z M9 5v14")}目录与搜索</button></div>
    ${rows ? `<ul>${rows}</ul>` : `<p>${writable ? "从需求文档或画板开始，保存后在这里继续协作。" : "当前项目还没有可读文档。"}</p>`}
  </div>`;
}

export function libraryRows(docs,view,project) {
  const rows = docs.filter(d=>!project || project===d.project);
  if (view==="favorites") return rows.filter(d=>d.favorite);
  if (view==="recent") return rows.filter(d=>d.visited_at)
    .sort((a,b)=>b.visited_at.localeCompare(a.visited_at)).slice(0,30);
  return rows;
}

export function localMatches(rows,query,projectName) {
  const normalize = value=>value?.normalize("NFKC").toLowerCase();
  const needle = normalize(query);
  return rows.filter(d=>[d.title,d.source?.requirement,projectName(d.project),d.catalog?.domain_name,
    d.catalog?.system_name,d.catalog?.type_name,...d.catalog?.related_names || []]
    .some(value=>normalize(value)?.includes(needle)));
}

// Dragging and the accessible move dialog share exactly the same destinations.
export function moveOptions(rows,id) {
  const source = rows.find(row=>row.id===id);
  const branch = new Set(), targets = new Set();
  if (!source?.can_edit) return {branch,targets};
  const children = new Map();
  for (const row of rows) {
    if (row.project!==source.project) continue;
    if (!children.has(row.parent)) children.set(row.parent,[]);
    children.get(row.parent).push(row.id);
    if (row.can_edit) targets.add(row.id);
  }
  branch.add(id);
  for (const key of branch) {
    targets.delete(key);
    for (const child of children.get(key) || []) branch.add(child);
  }
  return {branch,targets};
}

export function dropPosition(fraction) {
  return fraction<0.26 ? "before" : fraction>0.74 ? "after" : "inside";
}

export function highlight(text,query,esc,preview=false) {
  if (!query) return esc(text);
  const literal = query.normalize("NFKC").replace(/\s+/g," ").replace(/[.*+?^${}()|[\]\\]/g,"\\$&");
  const pattern = new RegExp("("+literal+")","iu");
  if (preview) {
    const at = text.search(pattern);
    if (at>0) {
      const prefix = Array.from(text.slice(0,at));
      if (prefix.length>6) text = "…" + prefix.slice(-6).join("") + text.slice(at);
    }
  }
  return text.split(pattern)
    .map((part,i)=>i%2 ? "<mark>"+esc(part)+"</mark>" : esc(part)).join("");
}

export function createLibrary({root,api,esc,time,notify,expire,icon,projectName,folded,current,open,
    lock,busy,getData,getDoc,refresh,canTrash,removed}) {
  const side = root.querySelector(".doc-pages-side");
  const search = side.querySelector(".docs-search"), filter = side.querySelector(".docs-project");
  const group = side.querySelector(".docs-group"), list = side.querySelector(".docs-list");
  const modal = document.createElement("dialog");
  modal.className = "dialog library-dialog";
  modal.setAttribute("aria-labelledby","library-heading");
  root.querySelector(".docs").append(modal);
  let tab = "tree", remote, drag, menuProof, lastView;
  search.placeholder = "搜索标题、正文、需求编号";
  search.maxLength = 100;
  group.setAttribute("role","group");
  group.setAttribute("aria-label","文档视图");
  group.innerHTML = tabs.map(([key,label,name,path])=>`<button type="button" data-library-view="${key}"
      title="${name}" aria-label="${name}">${symbol(path)}${label}</button>`).join("") +
    `<div class="library-root" data-drop-root>${icon("sidebar")}移到项目顶层</div>`;
  group.addEventListener("click",event=>{
    const view = event.target.closest("[data-library-view]")?.dataset.libraryView;
    if (!view) return;
    tab = view;
    search.value = "";
    remote = null;
    render();
  });

  function reset() {
    clearTimeout(remote?.timer);
    remote = null;
    tab = "tree";
    modal.close();
    modal.replaceChildren();
    endDrag();
    list.replaceChildren();
  }

  function visited({id,visited_at,favorite}) {
    const data = getData();
    if (visited_at) data.documents = data.documents.map(d=>d.id===id ? {...d,visited_at,favorite} : d);
  }

  // Only the trash view and a typed search need a separate read. A superseded
  // response, including a response from a previous permission scope, stays hidden.
  function load(view,query) {
    const data = getData(), project = filter.value;
    const key = JSON.stringify([view,query,project,data.document_proof]);
    if (remote?.key===key) return remote;
    clearTimeout(remote?.timer);
    remote = null;
    if (view!=="search" && view!=="trash") return;
    const pending = remote = {key};
    const valid = ()=>current() && data===getData() && pending===remote;
    pending.timer = setTimeout(async()=>{
      if (!valid()) return;
      try {
        const response = query ? await api("search_documents",{query,...(project && {project})})
          : await api("get_document_library",{});
        if (!valid()) return;
        pending.response = response;
      } catch (error) {
        if (!valid()) return;
        if (error.status===401) return expire();
        pending.error = error.message;
      }
      render();
    },query ? 200 : 0);
    return pending;
  }

  function rowHTML({doc:d,depth,children},view,query) {
    const trash = view==="trash", movable = view==="tree" && d.can_edit;
    const id = esc(d.id), title = esc(d.title);
    const fold = children ? `<button type="button" data-fold-page="${id}" aria-label="切换下级文档"
      aria-expanded="${!folded.has(d.id)}">›</button>` : "<i></i>";
    const detail = view==="recent" ? time(d.visited_at) : trash ?
      (d.descendant_count ? "含 "+d.descendant_count+" 篇子文档" : "") : "v"+d.version;
    const meta = [projectName(d.project),detail].filter(Boolean).join(" · ");
    const text = `<strong>${icon("page")}<span>${highlight(d.title,query,esc)}</span></strong>
      ${d.snippet && d.snippet!==d.title ? `<span class="library-snippet">${highlight(d.snippet,query,esc,true)}</span>` : ""}
      <span class="docs-muted" title="${esc(meta)}">${esc(meta)}</span>
      ${trash ? `<span class="docs-muted">${esc(time(d.trashed_at))} · ${esc(d.trashed_by)} 删除</span>` : ""}`;
    const favorite = d.favorite ? "取消收藏" : "收藏";
    const entry = trash ? `<div class="docs-item" title="${title}">${text}</div>` :
      `<button type="button" class="docs-item" data-open="${id}" title="${title}${movable ? " · 拖动调整位置" : ""}"
        ${d.block_id ? `data-match-block="${esc(d.block_id)}"` : ""}
        draggable="${!!movable}" aria-current="${d.id===getDoc()?.id}">${text}</button>
      <button type="button" data-favorite-page="${id}" aria-pressed="${!!d.favorite}"
        aria-label="${favorite} ${title}" title="${favorite}">${star}</button>`;
    const action = trash ? `<button type="button" data-restore-page="${id}" title="恢复文档" aria-label="恢复 ${title}">${icon("undo")}</button>` :
      `<button type="button" data-manage-page="${id}" title="移动或移入回收站" aria-label="管理 ${title}" aria-haspopup="dialog">${icon("more")}</button>`;
    return `<div class="doc-tree-row depth-${Math.min(depth,6)}" data-page-id="${id}">${fold}${entry}${d.can_edit ? action : ""}</div>`;
  }

  function render() {
    const data = getData();
    const query = search.value.trim(), view = query ? "search" : tab;
    const key = JSON.stringify([view,query,filter.value]);
    list.dataset.view = view;
    const scroll = lastView===key ? list.scrollTop : 0;
    lastView = key;
    for (const button of group.querySelectorAll("button"))
      button.setAttribute("aria-pressed",String(button.dataset.libraryView===view));
    if (modal.open && menuProof!==data.document_proof) {
      modal.close();
      notify("目录已更新，请重新选择文档",true);
    }
    const read = load(view,query);
    let rows = data.documents, status = "";
    if (read) {
      // Keep existing title and requirement lookups instant while the server
      // searches the full document. Replace them with the scoped server ranking.
      rows = query && !read.response && !read.error ? localMatches(data.documents,query,projectName) : [];
      if (read.error) status = `${esc(read.error)} <button type="button" data-library-retry>重试</button>`;
      else if (!read.response) status = query ? "正在搜索全文…" : "正在读取回收站…";
      else if (!query) rows = read.response.trash;
      else {
        const {documents,total} = read.response;
        const latest = new Map(data.documents.map(d=>[d.id,d]));
        // A favorite may have changed since this query was run. Keep all other
        // fields (especially permissions and the matching block) from the search.
        rows = documents.map(d=>({...d,favorite:latest.get(d.id)?.favorite ?? d.favorite}));
        status = total>documents.length ? `${esc(total)} 条匹配，显示前 ${documents.length} 条` :
          total ? `全文搜索 · ${esc(total)} 条匹配` : "";
      }
    }
    const visible = libraryRows(rows,view,filter.value);
    const message = empty[view] || (data.documents.length ? "没有匹配的文档" : "还没有保存的文档");
    const content = pageRows(visible,folded,view!=="tree").map(row=>rowHTML(row,view,query)).join("");
    const html = (status ? `<p class="docs-muted" role="status">${status}</p>` : "") +
      (content || (status ? "" : `<p class="docs-muted" role="status">${message}</p>`));
    const focused = list.contains(document.activeElement) && document.activeElement;
    const name = focused && Object.keys(focused.dataset)[0];
    endDrag();
    list.innerHTML = html;
    if (name) ([...list.querySelectorAll("button")].find(b=>b.dataset[name]===focused.dataset[name]) || search)
      .focus({preventScroll:true});
    list.scrollTop = scroll;
  }

  async function change(action,payload,message,removeOpen=false) {
    if (!current()) return;
    if (busy()) return notify("正在同步，请稍后重试");
    const data = getData();
    const valid = ()=>current() && data===getData();
    const accept = result=>{
      data.documents = result.documents;
      data.document_proof = result.proof;
      if (tab==="trash" && !search.value.trim()) {
        remote = {key:JSON.stringify([tab,"",filter.value,result.proof]),response:result};
      }
    };
    lock(true);
    try {
      if (action!=="favorite_document" && !payload.proof) {
        // A concurrent save may invalidate the proof. Never retry a tree operation
        // against an unseen set of descendants or a different ordering.
        const snapshot = rows=>JSON.stringify(rows.map(d=>[d.id,d.parent,d.position,d.version,d.can_edit]).sort());
        const fresh = await api("get_document_library",{});
        if (!valid()) return;
        const stale = snapshot(data.documents)!==snapshot(fresh.documents);
        accept(fresh);
        if (stale) {
          refresh();
          return notify("文档目录已更新，请核对后重试",true);
        }
        payload.proof = fresh.proof;
      }
      const result = await api(action,payload);
      if (!valid()) return;
      accept(result);
      if (action==="move_document" || action==="restore_document") {
        const entry = result.documents.find(d=>d.id===payload.document);
        for (const parent of ancestors(result.documents,entry)) folded.delete(parent.id);
      }
      if (removeOpen) removed();
      else refresh();
      notify(message);
    } catch (error) {
      if (!valid()) return;
      if (error.status===401) return expire();
      if ([403,404,409].includes(error.status)) {
        try {
          const fresh = await api("get_document_library",{});
          if (!valid()) return;
          accept(fresh);
          refresh();
        } catch (retry) {
          if (!valid()) return;
          if (retry.status===401) return expire();
        }
      }
      notify(error.message,true);
    } finally {
      if (current()) lock(false);
    }
  }

  function move(id,target,position,proof) {
    return change("move_document",{document:id,target,position,proof},"文档位置已更新");
  }

  function manage(id) {
    const {documents,document_proof} = getData();
    const doc = documents.find(d=>d.id===id);
    if (!doc?.can_edit) return;
    const {targets,branch} = moveOptions(documents,id);
    const options = pageRows(documents,new Set()).filter(({doc})=>targets.has(doc.id))
      .map(({doc,depth})=>`<option value="${esc(doc.id)}">${"　".repeat(Math.min(depth,6))}${esc(doc.title)}</option>`);
    menuProof = document_proof;
    const subtitle = `<p>${esc(projectName(doc.project))} · ${esc(doc.title)}</p>`;
    const cancel = '<button type="button" class="btn" data-library-cancel>取消</button>';
    modal.innerHTML = `<div class="inner">
      <h2 id="library-heading">移动文档</h2>${subtitle}
      <label>目标文档<select data-move-target autofocus><option value="">项目顶层</option>${options.join("")}</select></label>
      <label>放置位置<select data-move-position disabled><option value="root" hidden>放在顶层末尾</option>
        <option value="inside">作为子文档</option><option value="before">放在它之前</option>
        <option value="after">放在它之后</option></select></label>
      <div class="actions">
        <button type="button" class="btn subtle" data-library-trash>移入回收站</button>${cancel}
        <button type="button" class="btn primary" data-library-move>移动</button>
      </div></div>`;
    const find = selector=>modal.querySelector(selector);
    const target = find("[data-move-target]"), position = find("[data-move-position]");
    target.onchange = ()=>{
      position.disabled = !target.value;
      if (!target.value) position.value = "root";
      else if (position.value==="root") position.value = "inside";
    };
    find("[data-library-cancel]").onclick = ()=>modal.close();
    find("[data-library-move]").onclick = ()=>{
      modal.close();
      move(id,target.value || null,position.value,menuProof);
    };
    find("[data-library-trash]").onclick = ()=>{
      modal.innerHTML = `<div class="inner">
        <h2 id="library-heading">移入回收站？</h2>${subtitle}
        <p>团队成员将无法打开这篇文档${branch.size>1 ? `及其 ${branch.size-1} 篇子文档` : ""}。稍后可在回收站恢复。</p>
        <div class="actions">${cancel}<button type="button" class="btn" data-confirm-trash>确认移入</button></div></div>`;
      const back = find("[data-library-cancel]");
      back.onclick = ()=>modal.close();
      back.focus();
      find("[data-confirm-trash]").onclick = ()=>{
        modal.close();
        const active = getDoc();
        const affected = branch.has(active?.id) || branch.has(active?.parentRef?.document);
        if (affected && !canTrash()) return notify("请先保存当前文档和未发送的评论",true);
        change("trash_document",{document:id,proof:menuProof},"已移入回收站",affected);
      };
    };
    modal.showModal();
  }

  list.addEventListener("click",event=>{
    const button = event.target.closest("button");
    if (!button) return;
    const {favoritePage,managePage,restorePage,matchBlock} = button.dataset;
    if (matchBlock) event.stopPropagation();
    if (busy()) return;
    if (matchBlock) open(button.dataset.open,undefined,matchBlock);
    else if (favoritePage) {
      const favorite = button.getAttribute("aria-pressed")!=="true";
      change("favorite_document",{document:favoritePage,favorite},favorite ? "已加入收藏" : "已取消收藏");
    } else if (managePage) manage(managePage);
    else if (restorePage) change("restore_document",{document:restorePage,proof:remote.response.proof},"已恢复到文档目录");
    else if (button.hasAttribute("data-library-retry")) {
      remote = null;
      render();
    }
  });

  function endDrag() {
    if (!drag) return;
    drag = null;
    group.classList.remove("library-dragging");
    side.querySelector("[data-placement]")?.removeAttribute("data-placement");
  }
  list.addEventListener("dragstart",event=>{
    const source = event.target.closest('[data-open][draggable="true"]');
    if (!source) return;
    if (busy()) return event.preventDefault();
    const {documents,document_proof} = getData();
    const id = source.dataset.open;
    drag = {id,proof:document_proof,targets:moveOptions(documents,id).targets};
    group.classList.add("library-dragging");
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("application/x-document-id",id);
  });
  function destination(event) {
    const node = event.target.closest("[data-page-id],[data-drop-root]");
    if (!node) return;
    if (node.hasAttribute("data-drop-root")) return {node,target:null,position:"root"};
    const target = node.dataset.pageId;
    if (!drag.targets.has(target)) return;
    const box = node.getBoundingClientRect();
    return {node,target,position:dropPosition((event.clientY-box.top)/box.height)};
  }
  function showDestination(event) {
    if (!drag) return;
    side.querySelector("[data-placement]")?.removeAttribute("data-placement");
    const hit = destination(event);
    if (!hit) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    hit.node.dataset.placement = hit.position;
  }
  side.addEventListener("dragenter",showDestination);
  side.addEventListener("dragover",showDestination);
  side.addEventListener("dragleave",event=>{
    if (drag && !side.contains(event.relatedTarget)) side.querySelector("[data-placement]")?.removeAttribute("data-placement");
  });
  side.addEventListener("drop",event=>{
    if (!drag) return;
    event.preventDefault();
    const hit = destination(event), {id,proof} = drag;
    endDrag();
    if (hit) move(id,hit.target,hit.position,proof);
  });
  side.addEventListener("dragend",endDrag);

  return {render,reset,visited};
}
