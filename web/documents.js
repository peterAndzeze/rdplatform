import {prepareShell,saveDraft,recoverDraft,dropDraft,draftList,availableDrafts,selectDevice,localProject,draftRoute,routeId,newDraftKey,flushDrafts,matchesGrant} from "./doc-offline.js";
import {watchDocument, streamBadge} from "./doc-stream.js";
import {createLibrary,projectLibraryRoute,projectLibraryPage,productDocumentLink} from "./doc-library.js";
import {bindMentions,mentionPayload} from "./doc-mentions.js";
import {continueWriting,createCarets,liveCursor,shiftSelection} from "./doc-live.js";
import {ancestors} from "./doc-pages.js";
import {createOutline} from "./doc-outline.js";
import {openCatalog} from "./doc-catalog.js";
import {versionDiff} from "./doc-version-diff.js";
import {draftPlan} from "./doc-voice-outline.js";
import {bindVoice,voiceTarget,locateVoice,placeVoice} from "./doc-voice.js";
import {bindSelection} from "./doc-selection.js";
import {tableBlock, tableHTML, bindTables, parseTSV, tableMarkdown} from "./doc-table.js";
import {imageHTML, bindImages} from "./doc-image.js";
import {icon, smallAction, toolStrip, starter, paragraphMenu, insertChoices, showTools} from "./doc-tools.js";
import {drawingSVG, openDrawing} from "./drawing.js";
import {bindRichText, richField, focusRich, selectionRich, sliceRich, formattedText} from "./rich-text.js";
import {changedTarget, commentsPanel, compareForm, editedIds, noteTarget, participants, reconcileDraft, restoredIds, reviewPanel}
  from "./document-collaboration.js";

// The editor stores plain text and a fixed set of block types. Pasted HTML never becomes page markup.
const types = {
  paragraph:"正文", heading1:"一级标题", heading2:"二级标题", heading3:"三级标题",
  bullet:"项目符号", ordered:"有序列表", todo:"待办", quote:"引用", code:"代码",
};
const kinds = Object.keys(types);
const templates = {blank:"空白文档", requirement:"从需求版本起草", plan:"技术方案", test:"验收清单"};
const block = (type = "paragraph", text = "") => type === "todo" ? {type, text, checked:false} : {type, text};
const chars = text => Array.from(text).length;
const maxBlocks = 200;
const embedded = row => ["drawing","table","image"].includes(row?.type);
const lengthOf = row => row.type === "table" ? row.rows.flat().reduce((n,cell)=>n+chars(cell),0) : chars(row.text);
const wordCount = rows => rows.reduce((n,row)=>n+lengthOf(row),0);

export function draftDocument(project, template, req, number) {
  const draft = {project, title:"", version:0, source:null, can_edit:true, blocks:[block()]};
  if (template === "requirement") {
    const rev = req?.revisions.find(r => r.number === number);
    if (!rev || project !== req.project) throw new Error("请选择该项目内的需求版本");
    draft.source = {requirement:req.id, version:rev.number};
    draft.title = Array.from(req.title).slice(0, 100).join("");
    // Keep every line and split at Unicode character boundaries.
    const lines = rev.source.split(/\r?\n/);
    if (chars(rev.source) > 40000)
      throw new Error("需求原文超过 40,000 字，无法完整导入。请新建空白文档，选取需要的章节。");
    const chunks = lines.flatMap(line => line.match(/[\s\S]{1,2000}/gu) || [""]);
    draft.blocks = [];
    for (const text of chunks) {
      const last = draft.blocks.at(-1);
      if (chunks.length > maxBlocks && last && chars(last.text + "\n" + text) <= 600)
        last.text += "\n" + text;
      else {
        const title = chunks.length <= maxBlocks && /^(#{1,3}) (\S.*)$/.exec(text);
        draft.blocks.push(title ? block("heading"+title[1].length, title[2]) : block("paragraph", text));
      }
    }
  } else if (template === "plan") {
    draft.blocks = ["背景与目标", "方案与取舍", "跨仓影响", "验证方式"].flatMap(text => [block("heading2", text), block()]);
  } else if (template === "test") {
    draft.blocks = [block("heading2","验收范围"), block(), block("heading2","检查项"),
      block("todo","正常流程"), block("todo","异常与权限边界"), block("heading2","结论与证据"), block()];
  }
  return draft;
}

export function documentMarkdown({title, blocks}) {
  let ordered = 0;
  let previousList = "";
  const body = blocks.map(row => {
    const {type, checked} = row;
    if (type === "table" || type === "image") {
      previousList = "";
      ordered = 0;
      return "\n\n" + (type === "table" ? tableMarkdown(row) : "> 图片 · " + (row.text || "见文档原图"));
    }
    if (type === "drawing") {
      previousList = "";
      ordered = 0;
      const diagram = row.drawing;
      const lines = [row.text || "画板", ...diagram.nodes.map(n => n.id + " · " + n.label),
        ...diagram.edges.map(e => e.from + " → " + e.to + (e.label ? "（" + e.label + "）" : ""))];
      return "\n\n" + lines.map(line => "> " + line.replaceAll("\n","\n> ")).join("\n");
    }
    const text = row.marks?.length ? formattedText(row) : row.text;
    ordered = type === "ordered" ? ordered + 1 : 0;
    const list = ["todo","ordered","bullet"].includes(type);
    const gap = list && previousList === type ? "\n" : "\n\n";
    previousList = list ? type : "";
    if (type === "code") {
      const fence = "`".repeat(Math.max(3, ...(text.match(/`+/g) || []).map(run => run.length + 1)));
      return gap + fence + "\n" + text + "\n" + fence;
    }
    if (type === "quote") return gap + text.replace(/^/gm, "> ");
    const prefix = {heading1:"# ", heading2:"## ", heading3:"### ", bullet:"- ",
      ordered:ordered + ". ", todo:checked ? "- [x] " : "- [ ] "}[type] || "";
    return gap + prefix + text.replaceAll("\n", "  \n" + (list ? " ".repeat(prefix.length) : ""));
  }).join("");
  return "# " + (title || "未命名文档") + body + "\n";
}

export function editBlocks(original, index, action, start, end = start) {
  const blocks = original.slice();
  const current = blocks[index];
  let target = index;
  if (embedded(current) && !["up","down","add","remove"].includes(action)) {
    if (action === "split") action = "add";
    else return {blocks, target, start, end};
  }
  if (kinds.includes(action)) {
    if (current.type !== action) {
      blocks[index] = block(action, current.text);
      if (current.marks && action !== "code") blocks[index].marks = current.marks;
    }
  } else if (action === "up" || action === "down") {
    const to = index + (action === "up" ? -1 : 1);
    if (blocks[to]) {
      [blocks[index], blocks[to]] = [blocks[to], blocks[index]];
      target = to;
    }
  } else if (action === "split" && !current.text && current.type !== "paragraph") {
    blocks[index] = block();
  } else if (action === "add" || action === "split") {
    if (blocks.length >= maxBlocks) throw new Error("最多可编辑 200 个内容块");
    let next = block();
    if (action === "split") {
      blocks[index] = sliceRich(current,0,start);
      next = block(["todo", "ordered", "bullet"].includes(current.type) ? current.type : "paragraph", current.text.slice(end));
      const tail = sliceRich(current, end);
      if (tail.marks) next.marks = tail.marks;
    }
    blocks.splice(++target, 0, next);
    start = end = 0;
  } else if (action === "remove") {
    blocks.splice(index, 1);
    if (!blocks.length) blocks.push(block());
    target = Math.min(index, blocks.length - 1);
    start = end = 0;
  } else if (action === "merge" && current.type !== "paragraph") {
    blocks[index] = block("paragraph", current.text);
    if (current.marks) blocks[index].marks = current.marks;
  } else if (action === "merge" && index > 0) {
    const prev = blocks[--target];
    start = end = prev.text.length;
    if (chars(prev.text + current.text) > 2000) throw new Error("合并后将超过单块 2,000 字限制");
    if (embedded(prev) || prev.type === "code" && current.marks?.length)
      return {blocks,target,start,end};
    const marks = [...prev.marks || [], ...(current.marks || []).map(m => ({...m,start:m.start+start,end:m.end+start}))];
    blocks.splice(target, 2, {...prev, text:prev.text + current.text, ...(marks.length ? {marks} : {})});
  }
  return {blocks, target, start, end};
}

export function renderBlocks(blocks, editable, esc) {
  let ordered = 0;
  return blocks.map((row,i) => {
    const {type,text,checked} = row;
    ordered = type === "ordered" ? ordered + 1 : 0;
    const prefix = type === "todo" ?
      `<input type="checkbox" class="docs-check" aria-label="第 ${i+1} 项已完成" ${checked ? "checked" : ""} ${editable ? "" : "disabled"}>` :
      type === "bullet" ? '<span class="docs-bullet"></span>' : ordered ? `<span class="docs-number">${ordered}.</span>` : "";
    const grip = editable ? `<button class="doc-plus" data-plus="${i}" title="插入内容" aria-label="第 ${i+1} 块插入内容">${icon("add")}</button><button class="doc-grip" data-grip="${i}" draggable="true" tabindex="-1" title="拖动排序，点击打开段落操作" aria-label="移动第 ${i+1} 块">⠿</button>` : "";
    const field = type === "table" ? tableHTML(row,i,editable,esc) :
      type === "image" ? imageHTML(row,i,editable,esc) : type === "drawing" ?
      `<button type="button" data-diagram="${i}" class="doc-graph" aria-label="${editable ? "编辑" : "查看"}画板">
        ${drawingSVG(row.drawing)}<span>${editable ? "编辑画板" : "放大查看"} ↗</span></button>
      <textarea rows="1" class="docs-text" aria-label="画板名称" ${editable ? 'placeholder="添加图注…"' : "readonly"}>\n${esc(text)}</textarea>` :
      richField(row, i, editable, esc, i === 0 ? "开始书写，输入 / 插入内容…" : "输入 / 插入更多内容");
    return `<div class="docs-block" data-kind="${esc(type)}" data-index="${i}">${grip}${prefix}${field}</div>`;
  }).join("");
}

let active;
function warnBeforeUnload(event) {
  const preview=active?.voice?.pending();
  if (!active?.dirty && !active?.noteDirty && !active?.drawing && !preview) return;
  if (!preview && active?.stored && !active.noteDirty && (!active.drawing || active.boardDraft)) return;
  event.preventDefault();
  event.returnValue = true;
}

export function streamingDocument() { return !!active?.streamId; }

export function resetDocuments() {
  if (active) {
    active.stream?.close();
    clearTimeout(active.timer);
    active.unbind?.();
    active.root.replaceChildren();
    window.removeEventListener("beforeunload", warnBeforeUnload);
    active = null;
  }
}

export function canKeepDocumentDraft(editor, data, updated) {
  const draft = editor?.draft;
  if (!draft?.can_edit || !(editor.dirty || editor.noteDirty || editor.drawing) || editor.data !== data ||
      updated.workspace !== data.workspace || updated.actor.id !== data.actor.id ||
      updated.actor.role !== data.actor.role || !updated.projects?.[draft.project] ||
      !updated.document_projects?.includes(draft.project)) return false;
  if (!draft.id) return data.document_create_tokens?.[draft.project]===updated.document_create_tokens?.[draft.project];
  return !!updated.documents?.some(row =>
    row.id === draft.id && row.project === draft.project && row.can_edit);
}

export function refreshDocumentLibrary(data, updated, beforePoll, scopeChanged = false) {
  if (scopeChanged) {
    if (!canKeepDocumentDraft(active, data, updated)) return false;
    active.refreshScope(updated);
    return true;
  }
  // A save or document sync replaces the array. Ignore a workspace response
  // that started before that operation.
  if ((active && data !== active.data) || data.documents !== beforePoll ||
      updated.workspace !== data.workspace || updated.actor.id !== data.actor.id ||
      updated.actor.role !== data.actor.role || !Array.isArray(updated.documents) ||
      (data.document_proof === updated.document_proof && data.document_unread === updated.document_unread &&
        JSON.stringify(beforePoll) === JSON.stringify(updated.documents) &&
        JSON.stringify(data.document_links) === JSON.stringify(updated.document_links))) return false;
  data.document_proof = updated.document_proof;
  data.document_unread = updated.document_unread;
  active?.inbox(updated.document_unread);
  data.documents = updated.documents;
  data.document_links = updated.document_links;
  active?.refreshLibrary();
  return true;
}

export function canLeaveDocuments() {
  if ((active?.dirty || active?.noteDirty || active?.drawing || active?.voice?.pending()) && !window.confirm("还有未保存的内容，确定放弃这些更改？")) return false;
  if (active?.dirty && active.draft) void dropDraft(active.data,active.draft.id || active.draft.local_id);
  resetDocuments();
  return true;
}

const button = (action, label, theme = "") =>
  `<button type="button" class="btn small ${theme}" data-doc="${action}">${label}</button>`;
const option = (value, label, esc) => `<option value="${esc(value)}">${esc(label)}</option>`;
function resize(area) {
  if (CSS.supports("field-sizing", "content")) return;
  area.style.height = "auto";
  area.style.height = `${area.scrollHeight}px`;
}

function download(doc) {
  const anchor = document.createElement("a");
  anchor.href = URL.createObjectURL(new Blob([documentMarkdown(doc)], {type:"text/markdown;charset=utf-8"}));
  anchor.download = (doc.title || "未命名文档").replace(/[\\/:*?"<>|]/g, "_") + ".md";
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(anchor.href), 30000);
}

export function mountDocuments(root, {api, data, esc, time, notify, expire, openRequirement, getWorkspace, refreshWorkspace=()=>{}, offline=null}) {
  const route=projectLibraryRoute(data,location.hash);
  if (route?.blocked) {
    resetDocuments();
    root.innerHTML=`<div class="docs-blank" role="alert"><h2>无法打开项目文档</h2>
      <p>项目不存在或文档权限已变更。请从业务线工作空间重新选择项目。</p>
      <div class="docs-row"><a href="#teams" class="btn primary">产品团队</a><a href="#documents" class="btn">全部项目文档</a></div></div>`;
    return;
  }
  const scope=route?.id;
  const projectPath=scope && "project/"+encodeURIComponent(scope);
  const newPath=scope ? projectPath+"/new" : "new";
  if (scope) {
    const canonical="#documents/"+(route.create ? newPath : projectPath);
    if (canonical!==location.hash) history.replaceState(null,"",canonical);
  }
  const writable=workspace=>(workspace.document_projects || []).filter(p=>!scope || scope===p);
  let allowed = writable(data);
  const projectName = id => data.projects[id]?.name || id;
  const identity = JSON.stringify([data.workspace, data.actor.id]);
  const previous = active?.draft;
  const keep = active?.dirty && active.identity === identity && active.route === location.hash
    && allowed.includes(previous.project) && (!previous.id || data.documents.some(d => d.id === previous.id && d.can_edit));
  resetDocuments();
  const state = active = {root, data, refreshLibrary:library, refreshScope, identity, route:location.hash, dirty:false, busy:false};
  const current = () => active === state && root.isConnected && location.hash === state.route;
  const find = selector => root.querySelector(selector);
  const act = name => find(`[data-doc="${name}"]`);
  const canCreate = allowed.length > 0;
  if (canCreate && !data.offline) prepareShell();
  const ownerOptions = () => allowed.map(id => option(id, projectName(id), esc)).join("");
  const projectOptions = () => scope ? option(scope,projectName(scope),esc) : '<option value="">所有项目</option>' +
    Object.keys(data.projects).map(id => option(id, projectName(id), esc)).join("");
  window.addEventListener("beforeunload", warnBeforeUnload);
  root.innerHTML = `<div class="docs">
    <aside class="docs-library" aria-label="文档列表">
      <div class="docs-row between"><h1>文档中心</h1><button type="button" class="dm-bell" aria-label="提到我的评论"></button>${canCreate ? button("new", "＋ 新建", "primary") : ""}</div>
      <div class="doc-nav-tabs">
        <button type="button" data-doc="pages-tab" aria-pressed="true">文档</button>
        <button type="button" data-doc="outline-tab" aria-pressed="false">大纲</button>
        <button type="button" data-doc="outline-close" aria-label="收起侧栏" title="收起侧栏"><svg width="17" height="17" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M10 4 4 10l6 6m6-12-6 6 6 6"/></svg></button>
      </div>
      <nav class="doc-outline" aria-label="本文大纲" hidden></nav>
      <div class="doc-pages-side">
      ${canCreate ? `<div class="docs-shortcuts">
        <button type="button" data-doc="new-board">${icon("drawing")}画板</button>
        <button type="button" data-doc="pick-template">${icon("template")}模板</button></div>` : ""}
      <select aria-label="筛选项目" class="docs-project" ${scope?"disabled":""}>
        ${projectOptions()}
      </select>
      <input class="docs-search" type="search" aria-label="搜索文档" placeholder="搜索标题、需求编号…">
      <div class="docs-group">文档目录</div><div class="docs-list"></div>
      </div>
      <div class="doc-nav-bottom">
        ${canCreate ? `<button type="button" data-doc="drafts" class="doc-domain">${icon("page")}本机草稿<span class="local-count"></span></button>` : ""}
        <button type="button" data-doc="domain" class="doc-domain">${icon("template")}业务域目录<span>›</span></button>
        ${canCreate ? `<button type="button" data-doc="new-requirement" class="doc-domain">${icon("page")}新建需求文档<span>＋</span></button>` : ""}
      </div>
    </aside>
    <div class="doc-pop" role="group" hidden></div>
    <input type="file" class="docs-file" hidden accept="image/png,image/jpeg,image/webp">
    <section class="docs-work" aria-label="文档内容"></section>
    <aside class="dc-rail" aria-label="文档协作" hidden></aside>
    <div class="doc-graph-host" style="display:contents"></div>
    <dialog class="dialog docs-dialog" aria-labelledby="docs-prompt"></dialog>
    <dialog class="dialog catalog-dialog"></dialog>
  </div>`;
  const work = find(".docs-work");
  const dialog = find(".docs-dialog");
  const directory = find(".catalog-dialog");
  const filter = find(".docs-project");
  const search = find(".docs-search");
  let index = 0;
  let doc, base, remote, panel = "", historical = false, syncing = false, composing = false;
  let peers, conflict = false, automatic = false, lastVoicePosition;
  let notes = {}, board, needSync=false, lastCursor, cursorTimer, writeSequence=0;
  const liveBoard=()=>!!board?.dialog?.liveEnabled?.();
  const blocked=()=>state.drawing && !liveBoard();
  const disconnected=()=>data.offline || state.connection==="offline" || !navigator.onLine;
  const rail = find(".dc-rail");
  const pop = find(".doc-pop");
  const picker = find(".docs-file");
  const narrow = () => window.matchMedia("(max-width:990px)").matches;
  const changes = {past:[],future:[], group:"",time:0};
  const folded=new Set();
  const carets=createCarets(work);
  const shelf=createLibrary({root,api,esc,time,notify,expire,icon,projectName,folded,current,open,lock,
    busy:()=>state.busy || !!state.flight,getData:()=>data,getDoc:()=>doc,refresh:library,
    canTrash:()=>!state.dirty && !state.noteDirty && !state.drawing && !state.flight,
    removed:()=>{setRoute(projectPath || "");blank();}});
  const mentions=bindMentions({root,api,esc,time,notify,current,expire,getDoc:()=>doc,getNotes:()=>notes,
    busy:()=>state.busy,showPanel:choosePanel,open:async(id,thread)=>{
      if(id!==doc?.id || historical) await open(id);
      else if(!doc.comments?.some(c=>c.id===thread)) await sync();
      return doc?.id===id && !historical;
    }});
  state.inbox=mentions.count;
  mentions.count(data.document_unread);
  let followFirstHeading = false;
  const nav=find(".doc-outline");
  const outlineController=createOutline({root,nav,work,esc,onJump:i=>{
    if (narrow()) find(".docs").classList.remove("is-toggled");
    if (i<0) find(".docs-title")?.focus({preventScroll:true});
    else if (doc.blocks[i]?.drawing) find(`[data-diagram="${i}"]`)?.focus({preventScroll:true});
    else if (area(i)) focus(i);
  }});
  function switchNav(on) {
    const outlineMode=on && !!doc;
    act("outline-tab").disabled=!doc;
    act("pages-tab").setAttribute("aria-pressed",String(!outlineMode));
    act("outline-tab").setAttribute("aria-pressed",String(outlineMode));
    find(".doc-pages-side").hidden=outlineMode;
    nav.hidden=!outlineMode;
    if (outlineMode) outlineController.update(doc);
  }

  // Keep editor state (including merge base and unsent comments) in place.
  // Discard old project choices and any requirement titles cached in a dialog.
  function refreshScope(updated) {
    data = state.data = updated;
    shelf.reset();
    mentions.reset();
    mentions.count(updated.document_unread);
    carets.clear();
    directory.close();
    directory.replaceChildren();
    if (dialog.querySelector("#docs-versions")) {
      dialog.close();
      dialog.replaceChildren();
    }
    allowed = writable(updated);
    if (doc) {
      delete doc.catalog_history;
      doc.catalog = updated.documents.find(row=>row.id===doc.id)?.catalog;
      if (!doc.id && (doc.pendingCatalog || doc.parentRef)) {
        delete doc.pendingCatalog;
        delete doc.parentRef;
        delete doc.parentToken;
        delete doc.parent;
        notify("权限已变更，正文已保留。请重新确认文档归属。",true);
      }
      find(".doc-filing").innerHTML = filingMarkup();
      status();
      mentions.paint();
    }
    const selected = filter.value;
    filter.innerHTML = projectOptions();
    if (data.projects[selected]) filter.value = selected;
    const owner = find(".doc-owner");
    if (owner) {
      owner.innerHTML = ownerOptions();
      owner.value = doc.project;
    }
    if (dialog.querySelector("#docs-project")) {
      dialog.close();
      dialog.replaceChildren();
    }
    library();
  }

  function library() {
    const summary = doc && data.documents.find(d=>d.id===doc.id);
    if (summary && !historical && summary.version === doc.version) {
      doc.catalog = summary.catalog;
      doc.parent = summary.parent;
      const label = find(".doc-filing");
      if (label) label.innerHTML = filingMarkup();
    }
    shelf.render();
    if (scope && !doc && state.route==="#documents/"+projectPath) {
      const html=projectLibraryPage(data,scope,{esc,time});
      if (state.home!==html || !find(".docs-project-home")) {
        work.innerHTML=state.home=html;
      }
      return;
    }
    const empty = find("[data-empty-library]");
    if (empty && data.documents.some(d=>!scope || d.project===scope)) {
      empty.querySelector("h2").textContent = "团队文档已更新";
      empty.querySelector("p").textContent = "请选择一篇文档，或搜索标题、正文和需求编号。";
    }
  }

  function filingPath(entry) {
    return entry ? [entry.domain_name,entry.system_name,entry.type_name].map(esc).join(" / ") : "未归类";
  }

  function filingMarkup() {
    if (!doc) return "";
    const path=ancestors(data.documents,doc);
    const previous=path.at(-1);
    const item = doc.catalog;
    const links = Object.values(data.document_links || {}).filter(link =>
      link.document === doc.id && link.version === doc.version && link.catalog);
    const back=productDocumentLink(data,doc.project,esc);
    return `<div>
      ${back ? back+`<a href="#documents/project/${encodeURIComponent(doc.project)}">项目文档</a>` : ""}
      ${previous ? `<button type="button" data-open="${esc(previous.id)}" class="doc-parent" title="返回上级文档">↑ ${esc(previous.title)}</button>` : ""}
      ${item ? `<span>${filingPath(item)}</span>` : ""}
      ${item?.related_names?.length ? `<span>关联 · ${item.related_names.map(esc).join("、")}</span>` : ""}
      ${doc.can_edit && !historical ? button("classify",item ? "调整归类" : "选择业务归属","subtle") : ""}
    </div>${links.map(link=>`<div><a href="#requirements/${encodeURIComponent(link.requirement)}/${esc(link.number)}">
      ${esc(link.requirement)} v${esc(link.number)}</a> 转入时 · ${filingPath(link.catalog)}</div>`).join("")}`;
  }

  function catalog(classify = false, draftMode = false, draftFixed = false) {
    if (state.drawing || (!draftFixed && state.dirty) || state.noteDirty) return notify("请先保存文档或处理未提交的评论。",true);
    const target = classify && doc?.id ? {id:doc.id, version:doc.version} : null;
    const initialData=data;
    return request("get_document_catalog",{},view=>{
      if (initialData !== data) return;
      const draftProject = draftFixed ? doc.project : [filter.value,doc?.project,allowed[0]].find(id=>allowed.includes(id));
      openCatalog(directory,view,{esc,time,notify,expire,open,document:target,
        draftMode,draftFixed:draftFixed || !!scope,draftProject,initialFiling:draftFixed ? doc.catalog : null,
        plain:draftFixed ? null : project=>start(project,"blank"),
        draft:({project,...filing},directoryView)=>{
          if (!current() || initialData!==data || (!draftFixed && !start(project,"blank"))) return;
          const name=(list,id)=>directoryView[list].find(row=>row.id===id)?.name || "";
          doc.pendingCatalog=filing;
          doc.catalog={...filing,domain_name:name("domains",filing.domain),
            system_name:name("systems",filing.system),type_name:name("types",filing.type),
            related_names:filing.related.map(id=>name("systems",id))};
          find(".doc-filing").innerHTML=filingMarkup();
          status();
        },
        current:()=>current() && initialData===data,
        api:async(_, {action,payload})=>({result:await api(action,payload)}),
        changed:view=>{
          // Use just the new filing on matching heads. Never replace an editor
          // buffer (including a draft) with the directory projection.
          const fresh=new Map(view.documents.map(row=>[row.id,row]));
          data.documents=data.documents.map(row=>{
            const updated=fresh.get(row.id);
            return updated?.version===row.version ? {...row,catalog:updated.catalog} : row;
          });
          library();
          void refreshWorkspace();
        },
        assigned:saved=>{
          if (!current() || saved.id!==doc?.id || state.dirty || state.noteDirty) return;
          update(saved,true);
          notify("已更新归类，正文版本保持不变");
        },
      });
    });
  }

  function blank(message) {
    state.voice?.close();
    doc = state.draft = null;
    switchNav(false);
    resetCollaboration();
    state.dirty = false;
    work.innerHTML = `<div class="docs-blank" ${message ? "" : "data-empty-library"}><h2>${message ? "暂时无法打开文档" : "写下第一份团队文档"}</h2>
      <p>${esc(message || (canCreate ? "从空白页、技术方案、验收清单或已录入的需求版本开始。保存后的每一版都可以回看。" : "当前项目没有可读文档。"))}</p>
      <div class="docs-row">${canCreate ? button("new", "新建文档", "primary") + button("new-board","新建画板") : ""}${button("sidebar","文档目录")}</div></div>`;
    library();
  }

  function modal(title, body, actions) {
    dialog.innerHTML = `<div class="inner"><div class="docs-row between">
      <h2 id="docs-prompt">${title}</h2>${button("close","取消")}</div>${body}
      <div class="docs-row">${actions}</div></div>`;
    dialog.showModal();
  }

  function create() {
    modal("新建文档", `<label>所在项目<select id="docs-project">${allowed.map(p => option(p, projectName(p), esc)).join("")}</select></label>
      <label>起草方式<select id="docs-template">${Object.entries(templates).map(([id,name]) => option(id, name, esc)).join("")}</select></label>
      <label hidden>选择需求版本<select id="docs-requirement"></select></label>`, button("create","开始编写","primary"));
    const project = find("#docs-project");
    const mode = find("#docs-template");
    const choices = find("#docs-requirement");
    if (allowed.includes(filter.value)) project.value = filter.value;
    else if (doc && allowed.includes(doc.project)) project.value = doc.project;
    function populate() {
      choices.parentElement.hidden = mode.value !== "requirement";
      choices.innerHTML = Object.values(data.requirements).filter(r => r.project === project.value)
        .flatMap(r => r.revisions.slice().reverse().map(v => option(`${r.id}/${v.number}`, `${r.title} · ${r.id} v${v.number}`, esc))).join("")
        || '<option value="">该项目还没有可选需求</option>';
      act("create").disabled = mode.value === "requirement" && !choices.value;
    }
    project.onchange = mode.onchange = populate;
    populate();
  }

  function setRoute(path) {
    const leavingHome=scope && state.route==="#documents/"+projectPath;
    state.route = "#documents/" + path;
    if (leavingHome && path!==projectPath) history.pushState(null,"",state.route);
    else history.replaceState(null, "", state.route);
  }

  function quickStart(board = false,template = "blank") {
    const project = [filter.value,doc?.project,allowed[0]].find(id => allowed.includes(id));
    if (start(project,"blank") && board) {
      if (template==="storeV2") {
        doc.title="门店订单部分取消 v2 · 完整流程";
        find(".docs-title").value=doc.title;
      }
      diagram(0,false,template);
    }
  }

  function newChild() {
    const parent=doc;
    if (!parent?.id || historical || !parent.can_edit || !start(parent.project,"blank")) return;
    doc.parent=parent.id;
    doc.parentToken=parent.edit_token;
    doc.parentRef={document:parent.id,version:parent.version,filing:parent.catalog?.revision || 0};
    if (!parent.catalog?.restricted) doc.catalog=parent.catalog;
    find(".doc-filing").innerHTML=filingMarkup();
    status();
  }

  function start(project, mode, req, version) {
    if (!allowed.includes(project)) throw new Error("当前项目没有文档编辑权限");
    const draft = draftDocument(project, mode, req, version);
    if (!discard()) return;
    const link = draft.source && data.document_links?.[req.id+"/"+version];
    const inherited = link && ("inherited_catalog" in link ? link.inherited_catalog : link.catalog);
    if (inherited && !inherited.restricted) draft.catalog=inherited;
    dialog.close();
    setRoute(draft.source ? `${req.id}/${version}` : newPath);
    if (narrow()) find(".docs").classList.remove("is-toggled");
    shelf.reset();
    filter.value = draft.project;
    search.value = "";
    show(draft, mode !== "blank");
    if (mode === "requirement") area(0).focus({preventScroll:true});
    else find(".docs-title").focus();
    return true;
  }

  function connection(mode=state.connection) {
    state.connection=mode;
    const offline=disconnected();
    // A connection change can arrive without a new edit. Keep the project
    // status separate from the browser's local storage acknowledgement.
    const version=find(".docs-version");
    if (version && doc) {
      let change="未保存";
      if (offline && doc.id && !state.stale && state.stored!==false)
        change=conflict ? "待合并" : automatic || state.pendingWrite || state.flushBoard ? "待同步" : "待手动保存";
      const label=!doc.can_edit ? "只读" : state.dirty || !doc.id ? change : "已保存";
      const text=state.flight ? "正在同步…" : !doc.id && state.dirty ? "未发布" : state.busy ? "处理中…" :
        (doc.version ? "v"+doc.version : "草稿")+" · "+label;
      if (version.textContent!==text) version.textContent=text;
    }
    streamBadge(find(".doc-stream"),{state:mode,dirty:state.dirty,stored:state.stored,
      conflict:!!remote && conflict,writable:!!doc?.can_edit});
    if (liveBoard()) board.dialog.liveStatus(conflict ? "存在不同修改 · 关闭后对照合并" :
      offline ? (state.stored ? "离线 · 已存本机" : "离线 · 请勿关闭") :
      state.flight || state.dirty ? "正在同步…" : "已同步",conflict);
    if (board?.dialog?.draftStatus) board.dialog.draftStatus(state.stored===false ? "存储失败" :
      state.stored && state.boardDraft ? "已存本机" : "本机草稿",state.stored===false);
    const button=act("save");
    if (button) button.textContent=offline ? "保存到本机" : "保存版本";
    const local=find(".doc-local");
    if (local) {
      local.hidden=!state.dirty && !state.boardDraft;
      local.textContent=state.stored===false ? "本机存储失败" : !state.stored ? "本机保存中" :
        state.pendingWrite || state.publish ? "已存本机 · 待同步" : "已存本机";
      local.classList.toggle("failed",state.stored===false);
    }
    const badge=find(".local-count");
    if (badge) badge.textContent=draftList(data).filter(d=>!scope || d.project===scope).length || "›";
  }

  function cache() {
    if (!current() || !doc?.can_edit || historical || state.stale) return;
    if (!doc.id) {
      if (!state.dirty && !state.boardDraft && !doc.local_id) return;
      if (!doc.local_id) {
        doc.local_id=newDraftKey();
        setRoute("new/"+doc.local_id);
      }
    }
    const seq=++writeSequence, page=doc;
    state.stored=undefined;
    connection();
    return saveDraft(data,{doc,base,dirty:state.dirty,pending:state.pendingWrite,automatic,
      board:state.boardDraft,publish:state.publish,conflict,media:images.snapshot(doc,base,state.pendingWrite)}).then(ok=>{
      if (current() && page===doc && seq===writeSequence) {
        state.stored=ok;
        connection();
      }
      return ok;
    });
  }

  function startStream() {
    if (state.streamId===doc.id || data.offline || historical || !doc.id) return;
    state.streamId=doc.id;
    state.stream=watchDocument(doc.id,{
      status:mode=>{
        if (mode==="online") {
          lastCursor=undefined;
          state.resume=true;
          state.retry=0;
        }
        connection(mode);
        if (mode==="offline") {
          carets.clear();
          if (find(".dc-online")) find(".dc-online").replaceChildren();
        }
      },
      change:()=>void sync(),
      workspace:refreshWorkspace,
      denied:kind=>{
        if (!current()) return;
        expired({status:kind==="session" ? 401 : 403,message:"文档权限或状态已变化，请重新打开。"});
        if (kind!=="session") void refreshWorkspace();
      },
    });
  }

  function status() {
    connection();
    const count = wordCount(doc.blocks);
    const starts = find(".doc-starter");
    if (starts) starts.hidden = doc.blocks.length !== 1 || doc.blocks[0].type !== "paragraph" || !!doc.blocks[0].text;
    const project = find(".doc-owner");
    if (project) project.disabled = state.busy || !!doc.pendingCatalog || !!doc.parentRef || doc.blocks.some(row=>row.type === "image");
    find(".docs-count").textContent = `${count.toLocaleString("zh-CN")} 字 · ${doc.blocks.length} 块`;
    if (state.dirty) carets.clear();
    if (act("save")) act("save").disabled = state.busy || !!state.flight || !state.dirty;
    for (const [name,items] of [["undo",changes.past],["redo",changes.future]])
      if (act(name)) act(name).disabled = state.busy || !items.length;
    if (act("history")) act("history").disabled = state.busy;
    panelState();
  }

  function show(value, dirty = false, archive = false, media = null) {
    const switched = !doc || !value.id || (value.id !== doc.id && !!doc.id);
    lastVoicePosition=null;
    if (switched || archive || !value.can_edit || value.project!==doc.project) state.voice?.close();
    if (!value.id || doc?.id !== value.id || archive !== historical) {
      if (!state.restoring && !(value.id && !doc?.id && doc?.local_id)) images.reset();
      resetCollaboration();
    }
    if (media) images.restore(media,value.project);
    if (!state.noteDirty && notes.block && !value.block_ids?.includes(notes.block)) notes.block = null;
    historical = archive;
    if (historical) {
      value = {...value, can_edit:false};
      panel = "review";
    }
    if (!dirty || !base) base = structuredClone(value);
    remote = null;
    conflict = false;
    doc = state.draft = value;
    state.dirty = dirty;
    state.firstInput=0;
    index = 0;
    pop.hidden = true;
    work.innerHTML = `<div class="docs-head">
      <div class="docs-top docs-row between">
        <div class="docs-row doc-location">
          ${smallAction("sidebar","文档目录")}
          ${!doc.id && !doc.source && allowed.length>1 ? `<select class="doc-owner" aria-label="所属项目">${ownerOptions()}</select>` : `<strong>${esc(projectName(doc.project))}</strong>`}
          <span class="docs-version docs-muted" role="status"></span>
          ${!doc.id && doc.can_edit ? '<button type="button" class="doc-local" data-doc="drafts" title="查看此浏览器中的草稿" hidden></button>' : ""}
          ${doc.id && !historical ? '<button type="button" class="doc-stream" data-doc="connection" disabled></button>' : ""}
        </div>
        <div class="docs-row doc-actions">
          ${doc.id ? historical ? (doc.trashed ? '<span class="docs-muted">回收站 · 需求原文只读</span>' :
            `<a href="#documents/${encodeURIComponent(doc.id)}">返回最新版 ↗</a>`) :
            `<span class="dc-online docs-muted"></span>` : ""}
          ${doc.id ? button("comments","评论") + button("review","AI 分析与评审","light") : ""}
          ${doc.can_edit ? button("save","保存版本","primary") : ""}
          ${smallAction("focus",find(".docs").classList.contains("doc-focus") ? "退出专注" : "专注写作")}
          ${smallAction("more","更多操作")}
        </div>
      </div>
      ${doc.can_edit ? toolStrip(types) : ""}
      <div class="doc-options" hidden>
        ${doc.id && !historical ? button("history","历史版本") : ""}
        ${doc.id && doc.can_edit && !historical ? button("child","＋ 新建子文档") : ""}
        ${doc.can_edit ? button("voice-qwen","本机 Qwen 语音录入") : ""}
        ${doc.can_edit ? button("drafts","本机草稿") : ""}
        ${button("copy","复制 Markdown")}${button("download","下载 .md")}
      </div>
      </div>
      <div class="dc-notice" aria-live="polite" hidden></div>
      <div class="docs-paper">
        <div class="docs-message" role="alert" hidden></div>
        <textarea rows="1" class="docs-title" aria-label="文档标题" placeholder="输入文档标题" ${doc.can_edit ? "" : "readonly"}>\n${esc(doc.title)}</textarea>
        <div class="docs-row docs-meta docs-muted">
          ${doc.updated_by ? `<span class="doc-byline" title="最近编辑"><span aria-hidden="true">${esc(Array.from(doc.updated_by.split("·").at(-1).trim())[0] || "文")}</span>${esc(doc.updated_by)}</span>${esc(time(doc.updated_at))}` : data.offline ? doc.id ? "联网后核对工作区权限" : "点保存到本机，联网后自动创建" : "本机草稿 · 保存后团队可见"}
          ${doc.source ? `<a href="#requirements/${encodeURIComponent(doc.source.requirement)}/${esc(doc.source.version)}">关联需求 ${esc(doc.source.requirement)} v${esc(doc.source.version)}</a>` : ""}
          <span class="docs-count"></span>
          ${doc.id && !historical && doc.can_edit ? `<label title="自动保存到项目，多人在线时加快同步"><input type="checkbox" class="dc-auto" ${automatic ? "checked" : ""}>自动保存</label>` : ""}
          </div>
        <div class="doc-filing">${filingMarkup()}</div>
        <div class="docs-body"></div>
        ${doc.can_edit ? starter() : ""}
        ${doc.can_edit ? `<div class="docs-foot docs-row between">
          ${button("append","＋ 添加段落","subtle")}
          <span class="docs-muted">输入 / 插入内容　·　⌘ / Ctrl + S 保存</span></div>` : ""}
      </div>`;
    state.voice?.refresh();
    for (const p of ancestors(data.documents,doc)) folded.delete(p.id);
    if (switched) {
      const hasSections=doc.blocks.some(row=>row.type.startsWith("heading") || row.drawing);
      followFirstHeading=!hasSections;
      switchNav(hasSections);
      window.scrollTo({top:0,behavior:"instant"});
    }
    act("outline-tab").disabled=false;
    if (find(".doc-owner")) find(".doc-owner").value = doc.project;
    resize(find(".docs-title"));
    drawBlocks();
    library();
    refreshPanel();
    status();
    if (!historical && doc.id) {
      startStream();
      if (!state.restoring) void cache();
    } else if (dirty && !state.restoring) void cache();
  }

  function drawBlocks() {
    find(".docs-body").innerHTML = renderBlocks(doc.blocks, doc.can_edit, esc);
    if (!CSS.supports("field-sizing", "content")) root.querySelectorAll("textarea.docs-text").forEach(resize);
    images.refresh();
    mark();
    outline();
    annotations();
  }

  function mark() {
    root.querySelectorAll("[data-edit]").forEach(tool => {
      const key = tool.dataset.edit;
      if (kinds.includes(key)) tool.setAttribute("aria-pressed", String(key === doc.blocks[index].type));
      tool.disabled = embedded(doc.blocks[index]) && kinds.includes(key) || key === "up" && !index || key === "down" && index === doc.blocks.length - 1;
    });
  }

  function area(i) { return find(`[data-index="${i}"] :is(.docs-text,.dt-cell)`); }
  function focus(i, start = 0, end = start) {
    const field = area(i);
    field.focus({preventScroll:true});
    setSelection(field, start, end);
    field.scrollIntoView({block:"nearest"});
  }

  function getSelection(field) {
    if (!field) return [0,0];
    return field.matches("textarea") ? [field.selectionStart,field.selectionEnd] : selectionRich(field);
  }
  function setSelection(field,start,end) {
    if (field.matches("textarea")) field.setSelectionRange(start,end);
    else focusRich(field,start,end);
  }

  function outline() {
    if (!doc) return;
    if (followFirstHeading && doc.blocks.some(row=>row.type.startsWith("heading") || row.drawing)) {
      followFirstHeading=false;
      if (!narrow()) return switchNav(true);
    }
    outlineController.update(doc);
  }

  function clearChanges() {
    changes.group = "";
    changes.past.length = changes.future.length = 0;
  }
  function snapshot() {
    const titleActive = document.activeElement === find(".docs-title");
    return {blocks:structuredClone(doc.blocks), ids:doc.block_ids?.slice(), title:doc.title,
      index,titleActive,selection:getSelection(titleActive ? find(".docs-title") : area(index))};
  }
  function remember(group = "") {
    const now = Date.now();
    if (!group || group !== changes.group || now - changes.time > 750) {
      changes.past.push(snapshot());
      if (changes.past.length > 50) changes.past.shift();
    }
    changes.group = group;
    changes.time = now;
    changes.future.length = 0;
  }
  function undo(redo) {
    const list = redo ? changes.future : changes.past;
    if (state.busy || !doc.can_edit || !list.length) return;
    changes.group = "";
    (redo ? changes.past : changes.future).push(snapshot());
    const item = list.pop();
    index = item.index;
    doc.blocks = item.blocks;
    if (base?.block_ids) doc.block_ids = (item.ids || item.blocks.map(()=>null)).map(id => base.block_ids.includes(id) ? id : null);
    doc.title = item.title;
    const title = find(".docs-title");
    title.value = doc.title;
    resize(title);
    drawBlocks();
    if (item.titleActive) {
      title.focus();
      setSelection(title,...item.selection);
    } else focus(index,...item.selection);
    state.dirty = true;
    status();
    schedule();
  }

  const boardGraph=value=>value?.blocks[value.block_ids?.indexOf(board?.key)]?.drawing;
  function receiveBoard(saved,sent) {
    const graph=boardGraph(saved);
    if (graph && board.dialog.receive(graph,{ack:boardGraph(sent)})) return true;
    conflict=state.dirty=true;
    pending(saved);
    connection();
    void cache();
    return false;
  }

  function diagram(i, existing, template="blank",resume=null) {
    if (state.busy || state.drawing || !doc || (!existing && !doc.can_edit)) return;
    if (!existing && (doc.blocks.filter(row => row.drawing).length >= 20 || doc.blocks.length >= maxBlocks))
      return errorMessage(new Error("每篇文档最多 20 幅图、200 个内容块"));
    clearTimeout(state.timer);
    index = i;
    mark();
    followSelection();
    state.voice.pause();
    state.drawing = true;
    const original = doc;
    try {
      const key=existing && doc.block_ids?.[i];
      const canShare=key && doc.id && doc.can_edit && automatic && !resume && !state.dirty && !state.flight && !historical;
      const modal=openDrawing(find(".doc-graph-host"), existing ? doc.blocks[i].drawing : null, {
        resume,
        onDraft:canShare || !doc.can_edit ? undefined : graph=>{
          if (!current() || doc!==original || !state.drawing) return;
          state.boardDraft=graph ? {i,existing,graph} : null;
          void cache();
        },
        onLive:!canShare ? undefined : (graph,options)=>{
          if (!current() || doc?.id!==original.id || !doc.can_edit || !liveBoard()) return;
          const index=doc.block_ids.indexOf(key);
          if (index<0) return;
          drain();
          if (options?.conflict) {
            conflict=true;
            pending(base);
            if (options.base && base.block_ids.includes(key)) {
              base=structuredClone(base);
              base.blocks[base.block_ids.indexOf(key)].drawing=options.base;
            }
          } else if (JSON.stringify(doc.blocks[index].drawing)===JSON.stringify(graph)) return;
          doc.blocks[index]={...doc.blocks[index],drawing:graph};
          state.dirty=true;
          status();
          schedule();
        },
        readonly:!doc.can_edit, template,
        onApply(value) {
          if (!current() || doc !== original || !doc.can_edit) return;
          remember();
          if (existing) doc.blocks[i] = {...doc.blocks[i],drawing:value};
          else {
            const replace = !doc.blocks[i].text && doc.blocks[i].type === "paragraph" && !doc.block_ids?.[i];
            index = replace ? i : i + 1;
            doc.blocks.splice(index,Number(replace),{type:"drawing",text:"",drawing:value});
            doc.block_ids?.splice(index,Number(replace),null);
          }
          state.dirty = true;
          drawBlocks();
          focus(index);
          status();
        },
        onClose(){
          state.drawing = false;
          const redraw=liveBoard();
          board=null;
          state.boardDraft=null;
          if (!redraw && !state.dirty) {
            if (doc.id) void cache();
            else if (doc.local_id) {
              void dropDraft(data,doc.local_id);
              delete doc.local_id;
              setRoute("new");
            }
          }
          if (current()) {
            if (redraw) {
              drawBlocks();
              if (state.dirty) state.flushBoard=true;
            }
            schedule();
            drain();
          }
        },
      });
      board={key,dialog:modal};
      connection();
    } catch(error) {
      state.drawing = false;
      errorMessage(error);
    }
  }

  function edit(action, selected) {
    if (state.busy || !doc.can_edit) return;
    if (action === "remove" && (doc.blocks[index].text || embedded(doc.blocks[index])) && !window.confirm("确定删除此内容块？")) return;
    const field = area(index);
    const change = editBlocks(doc.blocks, index, action, ...(selected || getSelection(field)));
    remember();
    if (doc.block_ids) doc.block_ids = editedIds(doc.block_ids,index,action,change);
    doc.blocks = change.blocks;
    state.dirty = true;
    index = change.target;
    drawBlocks();
    focus(index, change.start, change.end);
    status();
    schedule();
  }

  function discard() {
    if (!state.dirty && !state.noteDirty && !state.voice?.pending()) return true;
    if (!window.confirm("还有未保存的内容，确定放弃这些更改？")) return false;
    if (state.dirty && doc) void dropDraft(data,doc.id || doc.local_id);
    return true;
  }

  function errorMessage(error) {
    const box = find(".docs-message");
    if (dialog.open) {
      let note = dialog.querySelector(".docs-message");
      if (!note) {
        note = document.createElement("p");
        note.className = "docs-message";
        note.setAttribute("role", "alert");
        dialog.querySelector(".inner").append(note);
      }
      note.textContent = error.message;
      return;
    }
    if (box) {
      box.textContent = error.message;
      if (error.status === 409 && conflict) box.append(" 已保留草稿，请对照合并。");
      box.hidden = false;
    }
    notify(error.message, true);
  }

  function lock(busy) {
    state.busy = busy;
    if (!doc) return;
    if (!busy && state.deferred) schedule();
    if (!busy && state.resumeBoard) {
      const resume=state.resumeBoard;
      state.resumeBoard=null;
      resume();
    }
    if (!busy) drain();
    work.querySelectorAll("textarea").forEach(field => { field.readOnly = busy || !doc.can_edit; });
    if (busy && document.activeElement === area(index) && document.activeElement.isContentEditable)
      state.restoreCursor = getSelection(document.activeElement);
    if (!busy) state.restoreCursor = null;
    work.querySelectorAll(".docs-text[contenteditable]").forEach(field => {
      field.contentEditable = busy || !doc.can_edit ? "false" : "true";
    });
    work.querySelectorAll(".docs-check").forEach(input => { input.disabled = busy || !doc.can_edit; });
    status();
  }

  function scopePayload(value) {
    return value.id ? {document:value.id,edit_token:value.edit_token} :
      {create_token:data.document_create_tokens?.[value.project]};
  }

  // Persist the exact request before sending. A retry must not include
  // keystrokes that followed the original submission.
  async function prepareWrite(payload,valid) {
    const queued=!doc.id && (state.publish || localProject(doc.local_id));
    const checkpoint=async()=>{
      const persisted=await cache();
      if (!persisted && queued && valid())
        throw new Error("本机保存失败，已暂停创建。请腾出空间后重试或下载备份。");
    };
    state.pendingWrite=structuredClone(payload);
    await checkpoint();
    if (!valid()) return;
    if (images.needsUpload(state.pendingWrite)) {
      if (images.needsRepair(state.pendingWrite)) {
        const published=await authorizedBlocks(doc);
        if (!valid()) return;
        if (!published) throw Object.assign(new Error("图片补传前文档授权已变更"),{status:403});
      }
      const resolved=await images.resolve(state.pendingWrite,(action,args)=>{
        if (!valid() || doc.project!==args.project || state.stale) throw new Error("文档授权已变化");
        return api(action,{...args,...scopePayload(doc)});
      });
      if (!valid()) return;
      state.pendingWrite=resolved;
      images.apply(doc);
      await checkpoint();
    }
    if (valid()) return state.pendingWrite;
  }

  async function request(action, payload, success) {
    if (state.busy || !current()) return;
    if (state.flight) return notify("正在同步正文，请稍候");
    state.action = action;
    lock(true);
    let sent;
    try {
      if (action==="save_document") {
        const session=doc;
        payload=await prepareWrite(payload,()=>current() && session===doc && !state.stale);
        if (!payload) return;
        sent=payload;
      }
      const result = await api(action, payload);
      if (current()) {
        if (action==="save_document") {
          state.pendingWrite=null;
          state.retry=0;
          state.publish=false;
        }
        const alert = work.querySelector(".docs-message");
        if (alert) alert.hidden = true;
        await success(result,payload);
      }
    } catch (error) {
      if (!current()) return;
      if (error.status === 401) {
        resetDocuments();
        return expire();
      }
      if (!doc || (action === "get_document" && [403,404].includes(error.status))) {
        dialog.close();
        blank(error.message);
      } else {
        if (action==="save_document") {
          if (await writeExpired(error,doc,sent)) return;
          if (error.status && error.status<500) {
            state.pendingWrite=null;
            state.publish=false;
          } else {
            state.deferred=true;
            state.retry=Math.min(20000,(state.retry || 700)*2);
          }
          void cache();
        }
        if (error.status === 409 && action === "save_document" && doc.id) {
          conflict = true;
          try {
            const revision = await api("get_document",{document:doc.id});
            if (!current()) return;
            if (revision.version > doc.version) pending(revision);
          } catch (refreshError) {
            if (!current()) return;
            if (expired(refreshError)) return;
          }
        }
        errorMessage(error);
      }
    } finally {
      if (current()) lock(false);
    }
  }

  async function copyBlockLink() {
    const key=doc?.block_ids?.[index];
    if (!doc?.id || state.dirty || !key) throw new Error("请先保存文档，再复制链接");
    if (!navigator.clipboard) throw new Error("浏览器暂不支持复制链接");
    const url=new URL(location.pathname,location.origin);
    url.hash="documents/"+encodeURIComponent(doc.id)+"/block/"+encodeURIComponent(key);
    await navigator.clipboard.writeText(url.href);
    notify("已复制此块链接，仅有文档权限的成员可打开");
  }

  function locateBlock(key) {
    const i=doc.block_ids?.indexOf(key) ?? -1;
    if (i<0) {
      const box=find(".docs-message");
      box.textContent="原内容块已移除或链接有误，已打开文档首页。";
      box.hidden=false;
      return;
    }
    const target=find(`.docs-block[data-index="${i}"]`);
    target.classList.add("doc-linked-block");
    const top=target.getBoundingClientRect().top-find(".docs-head").getBoundingClientRect().bottom;
    window.scrollBy({top:top-18,behavior:"instant"});
  }

  function restore(draft,result) {
    const grant={edit_token:result?.edit_token};
    const value={comments:[],history:[],review:{},...result,...draft.doc,...grant};
    state.restoring=true;
    images.restore(draft.media,draft.doc.project);
    show(value,draft.dirty || !!draft.pending);
    state.publish=!!draft.publish;
    state.boardDraft=draft.board;
    state.stored=true;
    automatic=draft.automatic;
    if (find(".dc-auto")) find(".dc-auto").checked=automatic;
    state.restoring=false;
    base={...draft.base,...grant};
    if (draft.pending) state.pendingWrite={...draft.pending,document:value.id,project:value.project,source:value.source,
      ...scopePayload(value),coedit:!!value.id,document_proof:data.document_proof,
      ...(!value.id && value.pendingCatalog ? {catalog:value.pendingCatalog} : {}),
      ...(!value.id && value.parentRef ? {parent:value.parentRef,parent_token:value.parentToken} : {})};
    conflict=!!draft.conflict;
    if (conflict && result) pending(result);
    if (result) {
      notify("已恢复本机草稿，正在核对服务器版本。");
      if (!automatic && result.version>base.version) pending(result);
    } else if (data.offline) connection("offline");
    else notify("已恢复本机草稿");
    connection();
    if (draft.board) {
      const {i,existing,graph}=draft.board;
      if (state.busy) state.resumeBoard=()=>diagram(i,existing,"blank",graph);
      else diagram(i,existing,"blank",graph);
    } else if (!doc.id && !data.offline && (state.pendingWrite || state.publish)) schedule();
  }

  async function recoverNew(id) {
    const project=localProject(id);
    lock(true);
    try {
      const draft=await recoverDraft(data,id,data.document_create_tokens?.[project]);
      if (!current()) return;
      if (!draft) return blank("本机草稿不可用或授权已变化，请检查原浏览器和账号。");
      if (draft.doc.parentRef) {
        const parent=await api("get_document",{document:draft.doc.parentRef.document});
        if (!await matchesGrant(parent.edit_token,draft.parentGrant)) return blank("上级文档授权已变更，已阻止恢复。");
        draft.doc.parentToken=parent.edit_token;
      }
      if (current()) restore(draft,null);
    } catch (error) {
      if (current() && !expired(error)) blank(error.message);
    } finally { if (current()) lock(false); }
  }

  function open(id, version, blockId) {
    // Notifications and the cross-project domain catalogue may explicitly
    // select another project. Remount it instead of reusing this draft scope.
    if (scope && !data.documents.some(d=>d.id===id && d.project===scope)) {
      location.hash="documents/"+encodeURIComponent(id)+(version ? "/v/"+version : "");
      return;
    }
    if (!discard()) return;
    return request("get_document", {document:id,version,visit:!version}, async result => {
      const restored=!version && result.can_edit && await recoverDraft(data,id,result.edit_token);
      if (!current()) return;
      if (!version) shelf.visited(result);
      if (narrow()) find(".docs").classList.remove("is-toggled");
      setRoute(encodeURIComponent(result.id) + (version ? "/v/"+version : blockId ? "/block/"+blockId : ""));
      resetCollaboration();
      if (restored && (restored.dirty || restored.pending || restored.board)) restore(restored,result);
      else {
        show(result, false, !!version, restored?.media);
      }
      if (blockId) locateBlock(blockId);
    });
  }

  function record(result) {
    const {id, project, title, version, updated_at, updated_by, source, can_edit, catalog, parent, position, favorite, visited_at} = result;
    data.documents = [{id, project, title, version, updated_at, updated_by, source, can_edit, catalog, parent, position, favorite, visited_at},
      ...data.documents.filter(d => d.id !== id)];
    data.document_proof=result.document_proof || null;
  }

  function update(result, background = false, local = null) {
    record(result);
    const {id}=result;
    if (background || result.merged || !doc.id) clearChanges();
    if (!background) {
      shelf.reset();
      setRoute(encodeURIComponent(id));
      filter.value = scope || "";
      search.value = "";
    }
    const field = document.activeElement;
    const editing = !field.matches(".dt-cell") && (field === area(index) || field === find(".docs-title"));
    const cell = editing || !field.matches(".dt-cell") ? null :
      {r:Number(field.dataset.row), c:Number(field.dataset.col), range:getSelection(field),left:field.closest(".dt-scroll").scrollLeft};
    const titleActive = editing && field.matches(".docs-title");
    const resume = state.restoreCursor && document.activeElement === document.body;
    const selection = editing ? getSelection(field) : resume ? state.restoreCursor : null;
    const key = doc.block_ids?.[index];
    const to = key ? result.block_ids.indexOf(key) : index;
    if (state.restoreCursor && editing && document.activeElement === area(index)) {
      selection.splice(0,2,...state.restoreCursor);
    }
    const before=titleActive ? doc.title : doc.blocks[index]?.text;
    if (local) base=structuredClone(result);
    show(local || result,!!local);
    index = Math.max(0,Math.min(to, doc.blocks.length - 1));
    mark();
    if (cell && to >= 0) {
      const field = find(`[data-index="${index}"] .dt-cell[data-row="${cell.r}"][data-col="${cell.c}"]`);
      if (field) {
        field.closest(".dt-scroll").scrollLeft=cell.left;
        field.focus({preventScroll:true});
        setSelection(field,...cell.range);
      }
    }
    if (selection && (titleActive || to >= 0)) {
      const input = titleActive ? find(".docs-title") : area(index);
      input.focus({preventScroll:true});
      const after=titleActive ? doc.title : doc.blocks[index]?.text;
      setSelection(input,...(before!=null && after!=null ? shiftSelection(before,after,selection) : selection));
    }
  }

  function save(autosave = false) {
    if (state.busy || blocked() || !state.dirty || !doc?.can_edit) return;
    if (disconnected()) {
      if (!autosave) {
        if (!doc.id && doc.title.trim() && doc.blocks.some(item=>embedded(item) || item.text.trim())) state.publish=true;
        void cache()?.then(ok=>notify(ok ? (state.publish ? "已存本机，联网核对权限后自动创建。" :
          "已保存本机草稿，可关闭浏览器后继续。") : "无法写入本机，请复制或下载文档。",!ok));
      }
      return;
    }
    if (state.flight) return;
    if (conflict && remote) return compare();
    if (state.stale) throw new Error("编辑授权或文档状态已改变，请先保留草稿并重新打开文档。");
    const {id, title, project, blocks, version, source} = doc;
    if (!title.trim() || chars(title) > 100 || /[\r\n]/.test(title)) {
      find(".docs-title").focus();
      throw new Error("请输入 1 至 100 字的单行标题");
    }
    if (!blocks.some(item => embedded(item) || item.text.trim())) {
      focus(0);
      throw new Error("请先填写正文");
    }
    const tooLong = blocks.findIndex(item => chars(item.text) > 2000);
    if (tooLong !== -1) {
      focus(tooLong);
      throw new Error(`第 ${tooLong + 1} 块超过 2,000 字，请分段后保存`);
    }
    if (wordCount(blocks) > 40000)
      throw new Error("正文超过 40,000 字，请拆分成多篇文档");
    const payload={document:id, title, project, blocks, expected_version:version, source,
      document_proof:data.document_proof,edit_token:doc.edit_token,coedit:!!id,
      ...(!id && doc.pendingCatalog ? {catalog:doc.pendingCatalog} : {}),
      ...(!id && doc.parentRef ? {parent:doc.parentRef,parent_token:doc.parentToken} : {}),
      ...(id && doc.block_ids ? {block_ids:doc.block_ids} : {})};
    if (id && state.pendingWrite) return publishText(state.pendingWrite);
    payload.mutation_id=crypto.randomUUID();
    if (!id) payload.create_token=data.document_create_tokens?.[project];
    if (id && autosave) return publishText(payload);
    return request("save_document", state.pendingWrite || payload, (result,sent) => {
      const localKey=doc.local_id;
      const newer=!id && (doc.title!==sent.title || JSON.stringify(doc.blocks)!==JSON.stringify(sent.blocks));
      // A lost creation response can be followed by more input. Apply the
      // returned IDs and send the tail as an edit to that same document.
      if (newer) {
        const local={...result,title:doc.title,blocks:doc.blocks,block_ids:doc.blocks.map((row,i)=>
          row.type===sent.blocks[i]?.type ? result.block_ids[i] : null)};
        update(result,false,local);
        state.deferred=true;
      } else update(result);
      if (localKey) void cache()?.then(async ok=>{
        if (ok) await dropDraft(data,localKey);
        if (current()) connection();
      });
      if (result.merged || !autosave) notify((result.merged ? "已合并并保存 v" : "已保存 v") + result.version);
    });
  }

  async function historyDialog() {
    // Filing-only changes arrive through the library stream without a new
    // document version. Reload just the log on demand, preserving local edits.
    if (!historical && (doc.catalog_history?.[0]?.revision ?? 0)!==(doc.catalog?.revision ?? 0)) {
      const session=doc;
      try {
        const result=await api("get_document",{document:doc.id,version:doc.version});
        if (!current() || doc!==session || doc.version!==result.version || dialog.open) return;
        doc.catalog_history=result.catalog_history;
      } catch (error) {
        if (current() && session===doc && !expired(error)) notify("归类记录未能刷新，请重试。",true);
        return;
      }
    }
    const options = doc.history.map(h =>
      option(h.version, `v${h.version} · ${h.title} · ${h.updated_by} · ${time(h.updated_at)}`, esc)).join("");
    const canDiff = doc.history.length > 1;
    modal("历史版本", `<div class="doc-comparison">
      <label>选择版本<select id="docs-versions">${options}</select></label>
      ${canDiff ? `<label>对比版本<select id="docs-compare-to">${options}</select></label>
        ${button("show-diff","对比图文","light")}` : ""}</div>
      <div class="doc-diff-result" aria-live="polite" hidden></div>
      ${doc.catalog_history?.length ? `<details class="doc-filing-log"><summary>归类记录 · ${doc.catalog_history.length} 次</summary>
        ${doc.catalog_history.map(item=>`<p>归类 #${esc(item.revision)} · 正文 v${esc(item.version)} · ${filingPath(item)}
          ${item.change==="merge" ? " · 系统合并" : item.change==="rename" ? " · 系统改名" : ""}
          ${item.related_names.length ? " · 关联 " + item.related_names.map(esc).join("、") : ""}
          <small>${esc(item.updated_by)} · ${esc(time(item.updated_at))}</small></p>`).join("")}</details>` : ""}
      <pre class="docs-preview" tabindex="0"></pre>
      <p class="docs-muted">${doc.can_edit ? "恢复后将作为草稿打开，保存时会新增版本。" : "当前为只读模式。"}</p>`,
      doc.can_edit ? button("restore","恢复到草稿","primary") : "");
    const menu = find("#docs-versions");
    menu.value = String(doc.version);
    const preview = find(".docs-preview");
    const restore = act("restore");
    const diff = act("show-diff");
    const other = find("#docs-compare-to");
    const output = find(".doc-diff-result");
    const sameVersion = () => !other || other.value===menu.value;
    let selected;
    function original() {
      output.hidden=true;
      output.replaceChildren();
      preview.hidden=false;
      if (diff) diff.disabled=state.busy || !selected || sameVersion();
    }
    if (diff) {
      other.value = String(doc.history[1].version);
      other.onchange=original;
      diff.onclick=async()=>{
        if (!selected || state.busy || sameVersion()) return;
        const earlier=selected;
        const number=Number(other.value);
        diff.disabled=menu.disabled=other.disabled=true;
        try {
          await request("get_document",{document:doc.id,version:number},later=>{
            if (!dialog.open || !output.isConnected) return;
            const [from,to]=earlier.version<later.version ? [earlier,later] : [later,earlier];
            output.innerHTML=versionDiff(from,to,{esc});
            output.hidden=false;
            preview.hidden=true;
          });
        } finally {
          menu.disabled=other.disabled=false;
          diff.disabled=sameVersion();
        }
      };
    }
    function read(version) {
      selected=version;
      preview.textContent = documentMarkdown(version);
      if (restore) {
        restore.disabled = version.version === doc.version;
        restore.onclick = () => {
          if (state.busy || !discard()) return;
          dialog.close();
          show({...doc, title:version.title, blocks:structuredClone(version.blocks),
            block_ids:restoredIds(version, doc)}, true);
        };
      }
    }
    menu.onchange = () => {
      selected = null;
      if (other && sameVersion()) other.value=String(menu.value===String(doc.version) ? doc.history[1].version : doc.version);
      original();
      if (restore) restore.disabled = true;
      preview.textContent = "正在读取版本…";
      menu.disabled = true;
      request("get_document", {document:doc.id, version:Number(menu.value)}, read)
        .finally(() => { menu.disabled = false; if (diff) diff.disabled=!selected || sameVersion(); });
    };
    if (state.dirty) menu.onchange();
    else read(doc);
  }

  function resetCollaboration() {
    state.stream?.close();
    state.streamId=state.stream=state.pendingWrite=null;
    state.resume=state.flushBoard=state.publish=false;
    state.boardDraft=null;
    state.connection=data.offline ? "offline" : "connecting";
    state.stored=lastCursor=undefined;
    needSync=false;
    clearTimeout(cursorTimer);
    mentions.reset();
    carets.clear();
    state.firstInput=0;
    state.deferred=false;
    state.flight=null;
    state.retry=0;
    state.stale=false;
    state.pause=false;
    clearChanges();
    clearTimeout(state.timer);
    state.noteDirty = conflict = historical = false;
    automatic = true;
    notes = {block:null, text:"", reply:"", unresolved:false};
    peers = base = remote = undefined;
    panel = "";
    rail.hidden = true;
    rail.replaceChildren();
  }

  // Keep the editor writable during co-editing. Acknowledgements belong only
  // to the page which sent them, never to a new page or a replacement session.
  async function publishText(payload) {
    const session=doc;
    const valid=()=>current() && session===doc && data===state.flight?.scope;
    state.flight={session,scope:data};
    status();
    let sent;
    try {
      sent=await prepareWrite(payload,valid);
      if (!sent || !valid()) return;
      const saved=await api("save_document",sent);
      if (!valid()) return;
      state.pendingWrite=null;
      if (saved.replayed) needSync=true;
      lastCursor=undefined;
      if (liveBoard() && !receiveBoard(saved,sent)) return;
      state.retry=0;
      const changed=doc.title!==sent.title || JSON.stringify(doc.blocks)!==JSON.stringify(sent.blocks) ||
        JSON.stringify(doc.block_ids)!==JSON.stringify(sent.block_ids);
      const local=changed ? continueWriting(sent,doc,saved,base) : null;
      if (local && liveBoard() && !board.dialog.liveBusy()) {
        local.blocks[local.block_ids.indexOf(board.key)].drawing=board.dialog.snapshot();
      }
      // A concurrent identical edit or a no-op can return the newer head
      // without allocating another revision or setting the merged flag.
      const remoteContent=saved.title!==sent.title || JSON.stringify(saved.blocks)!==JSON.stringify(sent.blocks) ||
        JSON.stringify(saved.block_ids)!==JSON.stringify(sent.block_ids);
      if (remoteContent && (composing || blocked() || (changed && !local))) {
        // The server has preserved both writers. Keep any later local typing
        // for comparison instead of replacing or resubmitting it.
        conflict=true;
        pending(saved);
        return;
      }
      if (remoteContent) {
        update(saved,true,local);
      } else {
        // No remote changes. Preserve DOM nodes and the native composing range.
        const {blocks,block_ids,title}=doc;
        base=structuredClone(saved);
        Object.assign(doc,saved,{blocks,block_ids,title});
        state.dirty=changed;
        record(saved);
        remote=null;
        find(".dc-notice").hidden=true;
        const byline=find(".doc-byline");
        if (byline) {
          byline.lastChild.textContent=saved.updated_by;
          byline.firstChild.textContent=Array.from(saved.updated_by.split("·").at(-1).trim())[0] || "文";
          byline.nextSibling.textContent=time(saved.updated_at);
        }
        library();
        annotations();
        refreshPanel();
      }
    } catch (error) {
      if (!valid() || await writeExpired(error,session,sent) || !valid()) return;
      if (error.status && error.status<500) state.pendingWrite=null;
      if (error.status===409) {
        conflict=true;
        try {
          const latest=await api("get_document",{document:session.id});
          if (valid() && latest.version>session.version) pending(latest);
        } catch (readError) { if (valid()) expired(readError); }
      }
      if (valid()) {
        errorMessage(error);
        if (error.status && error.status<500) state.pause=true;
        else state.retry=Math.min(15000,(state.retry || 750)*2);
      }
    } finally {
      if (state.flight?.session===session) {
        state.flight=null;
        if (current() && doc) {
          if (!state.dirty || conflict || state.pause) state.flushBoard=false;
          status();
          if (!state.pause && state.dirty && !conflict) schedule();
          else void cache();
          cursorChanged();
          drain();
        }
      }
    }
  }

  for (const modal of [dialog,directory]) modal.addEventListener("close",()=>{
    if (state.deferred && current()) schedule();
    drain();
  });

  function schedule() {
    state.deferred=false;
    clearTimeout(state.timer);
    if (state.dirty) void cache();
    if (!state.dirty || conflict) state.flushBoard=false;
    if (blocked() || (!automatic && !state.pendingWrite && !liveBoard() && !state.flushBoard) ||
        (!doc?.id && !state.pendingWrite && !state.publish) || !state.dirty || composing ||
        conflict || historical || state.flight || state.stale || disconnected()) return;
    state.pause=false;
    state.firstInput ||= performance.now();
    const delay=state.pendingWrite || state.flushBoard || state.publish ? 100 : liveBoard() || peers?.length>1 ? Math.max(0,Math.min(340,900-(performance.now()-state.firstInput))) : 2500;
    state.timer = setTimeout(() => {
      if (!current() || composing || conflict) return;
      if (state.busy || dialog.open) {
        state.deferred=true;
        return;
      }
      state.firstInput=0;
      try { save(true); } catch (error) { errorMessage(error); }
    },state.retry || delay);
  }

  function followSelection() {
    if (state.noteDirty || notes.reply || notes.selection) return;
    notes.block = doc.block_ids?.[index] || null;
    const anchor = find(".dc-anchor");
    if (anchor) anchor.value = notes.block || "";
    panelState();
  }

  function annotations() {
    const counts = new Map();
    for (const c of doc.comments || []) {
      if (c.block_id && !c.resolved) counts.set(c.block_id,(counts.get(c.block_id) || 0)+1);
    }
    work.querySelectorAll(".dc-marker").forEach(item => item.remove());
    for (const [id, total] of counts) {
      const i = doc.block_ids.indexOf(id);
      if (i < 0) continue;
      const tag = document.createElement("button");
      tag.className = "dc-marker";
      tag.dataset.dc = "thread";
      tag.dataset.id = String(i);
      tag.setAttribute("aria-label",`查看第 ${i+1} 块的 ${total} 条未解决评论`);
      tag.textContent = String(total);
      area(i).closest(".docs-block").append(tag);
    }
    mentions.paint();
  }

  function panelState() {
    if (!doc?.id) return;
    const waiting = state.dirty || !!remote;
    if (act("compare")) act("compare").disabled = state.busy;
    if (!panel) return;
    const message = find(".dc-panel-status");
    const missing = !notes.reply && notes.block && !doc.block_ids?.includes(notes.block);
    const closed = notes.reply && !doc.comments.some(row => row.id === notes.reply && !row.resolved);
    const notice = state.busy ? state.action === "analyze_document" ? "本机 Qwen 正在分析，请稍候…" : "正在提交…"
      : waiting ? "请先保存正文，再处理评论与评审。"
      : panel === "comments" && missing ? "原段已删除，请重新选择评论位置。"
      : panel === "comments" && closed ? "此评论已解决，请重新打开后再回复。" : "";
    message.textContent = notice;
    message.hidden = !notice;
    for (const btn of rail.querySelectorAll("[data-dc]")) {
      if (!btn.hasAttribute("data-locked")) btn.dataset.locked = btn.disabled ? "1" : "0";
      const command = btn.dataset.dc;
      if (command === "post") btn.disabled = !!(waiting || state.busy || missing || closed || changedTarget(doc,notes) || !notes.text.trim());
      else btn.disabled = state.busy || btn.dataset.locked === "1" ||
        (waiting && !["close","cancel","comments","locate"].includes(command));
    }
    const field = find(".dc-compose");
    if (field) field.readOnly = state.busy;
  }

  function refreshPanel() {
    if (!doc?.id) return;
    const count = doc.comments?.filter(c => !c.resolved).length || 0;
    act("comments").textContent = "评论" + (count ? " · "+count : "");
    for (const tab of ["comments","review"]) act(tab).setAttribute("aria-pressed", String(panel === tab));
    const online = find(".dc-online");
    if (online) online.innerHTML = peers?.length ? participants(peers,data.actor.id,esc) : "正在连接…";
    rail.hidden = !panel;
    if (!panel) {
      rail.replaceChildren();
      mentions.paint();
      return;
    }
    const previous = find(".dc-compose");
    const selection = previous && previous === document.activeElement ? [previous.selectionStart, previous.selectionEnd] : null;
    const scroll = rail.scrollTop;
    rail.innerHTML = `<div class="dc-heading docs-row between">
        <h2>${panel === "comments" ? "评论" : "AI 分析与评审"}</h2>
        <button type="button" class="docs-tool" data-dc="close" aria-label="收起侧栏">×</button>
      </div>
      <p class="dc-panel-status" role="status" hidden></p>
      ${panel === "comments" ? commentsPanel(doc, notes, {esc,time}) : reviewPanel(doc,{esc,time},historical)}`;
    panelState();
    if (selection && find(".dc-compose")) {
      find(".dc-compose").focus({preventScroll:true});
      find(".dc-compose").setSelectionRange(...selection);
    }
    rail.scrollTop = scroll;
    mentions.paint();
  }

  function choosePanel(name) {
    panel = name;
    refreshPanel();
    rail.scrollTop = 0;
    if (narrow()) (panel ? rail : work).scrollIntoView({block:"start"});
    if (!CSS.supports("field-sizing","content")) work.querySelectorAll("textarea").forEach(resize);
  }

  // A missing staged image or linked resource also makes a save return 404.
  // Recheck the document itself before discarding an encrypted working copy.
  async function authorizedBlocks(session) {
    const {id,project}=session;
    if (id) {
      const latest=await api("get_document",{document:id});
      return latest?.id===id && latest.project===project && latest.can_edit &&
        latest.edit_token && latest.edit_token===session.edit_token ? latest.blocks : null;
    }
    const grant=data.document_create_tokens?.[project];
    if (!grant || !getWorkspace) return null;
    const latest=await getWorkspace().catch(error=>{
      // An unsuccessful probe cannot prove that this project's grant changed.
      error.unverified=true;
      throw error;
    });
    return latest.workspace===data.workspace && latest.actor?.id===data.actor.id && latest.actor.role===data.actor.role &&
      latest.document_projects?.includes(project) && latest.document_create_tokens?.[project]===grant ? [] : null;
  }

  async function writeExpired(error,session,sent) {
    if (error.status!==404 || !session) return expired(error);
    try {
      const published=await authorizedBlocks(session);
      if (!current() || session!==doc) return true;
      if (published) {
        if (sent && images.checkStaged(sent,published))
          error.message="已保留图文草稿。再次保存时将核对并补传缺失的暂存图。";
        return false;
      }
      return expired(error);
    } catch (check) {
      if (!current() || session!==doc || expired(check)) return true;
      // An interrupted permission check must neither unlock nor erase the draft.
      resetDocuments();
      void expire();
      return true;
    }
  }

  function expired(error) {
    if (error.status===401 || (error.unverified && [403,404].includes(error.status))) {
      resetDocuments();
      void expire();
      return true;
    }
    if ([403,404].includes(error.status)) {
      const key=doc?.id || doc?.local_id;
      if (key) void dropDraft(data,key);
      images.reset();
      board=null;
      state.drawing=false;
      find(".doc-graph-host")?.replaceChildren();
      directory.close();
      dialog.close();
      blank(error.message);
      return true;
    }
    return false;
  }

  function pending(value) {
    remote = value;
    const box = find(".dc-notice");
    box.hidden = false;
    box.innerHTML = `<span>${esc(remote.updated_by)} 保存了 v${esc(remote.version)}。${conflict ?
      "请对照合并，草稿仍在本页。" : "保存时将合并互不冲突的修改。"}</span>
      ${button("compare","对照合并")}`;
    panelState();
  }

  // Coalesce notifications during an IME session, a gesture or an outstanding
  // save. A single versioned read catches up after the last blocker clears.
  function drain() {
    if (needSync) queueMicrotask(()=>{if (needSync) void sync();});
  }
  function deferredRead() {
    return directory.open || dialog.open || blocked() || state.busy || state.flight || document.hidden || composing;
  }
  function cursor() {
    return !state.dirty ? liveCursor(doc,document.activeElement,getSelection) : undefined;
  }
  async function sync() {
    if (!current() || !doc?.id || historical || state.stale || data.offline || !navigator.onLine) return;
    if (syncing || deferredRead()) {needSync=true;return;}
    needSync=false;
    const session = doc;
    syncing = true;
    try {
      const version=doc.version;
      const point=cursor();
      const keep=lastCursor===JSON.stringify(point);
      lastCursor=JSON.stringify(point);
      const delta = await api("sync_document",{document:doc.id,version,edit_token:doc.edit_token,
        cursor:keep ? undefined : point,keep_cursor:keep,
        comment_revision:doc.comment_revision ?? 0});
      if (!current()) return;
      if (session !== doc || doc.version!==version || deferredRead()) {needSync=true;return;}
      const joined=!(peers?.length>1) && delta.online.length>1;
      peers = delta.online;
      mentions.count(delta.document_unread);
      if (state.dirty && !state.pause && (joined || state.resume)) schedule();
      state.resume=false;
      carets.paint(doc, state.dirty || !!delta.document ? [] : peers);
      if (find(".dc-online")) find(".dc-online").innerHTML = participants(peers,data.actor.id,esc);
      if (delta.document) {
        if (liveBoard() && !state.dirty && !receiveBoard(delta.document)) return;
        if (state.dirty) {
          if ((!automatic || conflict) && !state.pendingWrite && remote?.version !== delta.version) pending(delta.document);
          return;
        }
        if (!state.noteDirty && notes.block && !delta.document.block_ids.includes(notes.block)) notes.block = null;
        update(delta.document, true);
        lastCursor=undefined;
        cursorChanged();
      } else if (delta.comments || JSON.stringify(doc.review) !== JSON.stringify(delta.review)) {
        if (delta.comments) {
          doc.comments = delta.comments;
          doc.comment_revision = delta.comment_revision;
          annotations();
        }
        doc.review = delta.review;
        refreshPanel();
      }
    } catch (error) {
      if (!current() || session !== doc || state.busy || expired(error)) return;
      carets.clear();
      if (error.status===409) {
        state.voice.close();
        state.stale=true;
        state.stream?.close();
        state.streamId=null;
        void dropDraft(data,doc.id);
        clearTimeout(state.timer);
        errorMessage(error);
        find(".dc-online").textContent="请重新打开文档";
      } else if (state.connection==="online") state.stream?.retry();
    } finally {
      syncing = false;
      if (!deferredRead()) drain();
    }
  }

  function compare() {
    if (!remote || !base) return;
    const incoming = remote;
    const {conflicts} = reconcileDraft(base,doc,incoming);
    modal("对照合并",`<p>已读取 ${esc(incoming.updated_by)} 保存的 v${esc(incoming.version)}。${conflicts.length ?
      "请逐项选择要保留的内容。" : "修改互不冲突，将保留双方内容。"}合并后先生成草稿，检查后请另行保存。</p>
      ${compareForm(conflicts,esc,documentMarkdown)}`,button("apply-merge","合并到草稿","primary"));
    const apply = act("apply-merge");
    const radios = () => [...dialog.querySelectorAll("input:checked")];
    apply.disabled = !!conflicts.length;
    dialog.onchange = () => {apply.disabled = radios().length !== conflicts.length;};
    apply.onclick = () => {
      if (!dialog.open || radios().length !== conflicts.length) return;
      const answers = Object.fromEntries(radios().map(input => [input.name.slice(6), input.value]));
      const result = reconcileDraft(base, doc, incoming, answers);
      if (result.conflicts.some(c=>!Object.hasOwn(answers,c.key))) {
        return errorMessage(new Error("所选属性无法组合成有效画板，请调整选项。"));
      }
      dialog.close();
      automatic = false;
      state.pendingWrite=null;
      clearTimeout(state.timer);
      clearChanges();
      base = structuredClone(incoming);
      show(result.value,true);
      notify("已合并到草稿，请确认后保存。");
    };
  }

  async function collaborate(action, id) {
    if (!doc?.id) return;
    if (action === "close") return choosePanel("");
    if (action === "comments") return choosePanel("comments");
    if (action === "locate") {
      const n = Number(id);
      if (area(n)) {
        if (narrow()) choosePanel("");
        focus(n);
        area(n).scrollIntoView({block:"center"});
      }
      return;
    }
    if (action === "thread") {
      index = Number(id);
      followSelection();
      choosePanel("comments");
      const target = doc.comments.find(row => !row.resolved && row.block_id === doc.block_ids[index]);
      const indexInView = doc.comments.filter(row => !notes.unresolved || !row.resolved).indexOf(target);
      rail.querySelectorAll(".dc-thread")[indexInView]?.scrollIntoView({block:"nearest"});
      return;
    }
    if (action === "target") {
      if (discard()) {
        state.noteDirty = state.dirty = false;
        await openRequirement(doc.review.target);
      }
      return;
    }
    if (historical || !doc.can_edit) return;
    if (action === "reply" || action === "cancel") {
      notes.reply = action === "reply" ? id : "";
      refreshPanel();
      find(".dc-compose").focus();
      return;
    }
    if (state.dirty || remote) return;
    if (action === "confirm-anchor") {
      notes.origin = noteTarget(doc, notes);
      refreshPanel();
      find(".dc-compose").focus();
      return;
    }
    const payload = {document:doc.id, version:doc.version,edit_token:doc.edit_token};
    const note = doc.comments.find(c => c.id === (action === "post" ? notes.reply : id));
    const thread = note && {comment:note.id, revision:note.revision};
    const refresh = updated => {
      doc.comments = updated.comments;
      doc.comment_revision = updated.comment_revision;
      doc.review = updated.review;
      annotations();
      refreshPanel();
    };
    if (action === "post") {
      if (!notes.text.trim() || changedTarget(doc,notes) || notes.reply && (!note || note.resolved) ||
          !notes.reply && notes.block && !doc.block_ids.includes(notes.block)) return;
      const posting = note ? thread : {block_id:notes.block};
      return request(note ? "reply_document_comment" : "add_document_comment",
        {...payload,...posting,...mentionPayload(notes),text:notes.text.trim()}, result => {
          delete notes.selection;
          delete notes.mentions;
          notes.text = notes.reply = "";
          notes.origin = null;
          state.noteDirty = false;
          refresh(result);
          notify(note ? "已回复评论" : "已发表评论");
        });
    }
    if (action === "resolve" || action === "reopen") {
      return request("resolve_document_comment",{...payload,...thread,resolved:action === "resolve"}, result => {
        if (notes.reply === id) notes.reply = "";
        refresh(result);
        notify(action === "resolve" ? "评论已解决" : "已重新打开评论");
      });
    }
    if (action === "analyze") return request("analyze_document",payload,refresh);
    const decision = {...payload, digest:doc.review.digest, comment_revision:doc.comment_revision};
    if (action === "approve") return request("approve_document",decision,refresh);
    if (action === "convert" && discard()) {
      return request("transfer_document",decision, async result => {
        refresh(result);
        state.noteDirty = false;
        await openRequirement(result.review.target);
      });
    }
  }

  root.addEventListener("compositionstart",() => {composing = true; clearTimeout(state.timer);});
  root.addEventListener("compositionend",() => {composing = false; schedule(); drain();});
  root.addEventListener("change",event => {
    const node = event.target;
    if (node.matches(".doc-owner") && doc) {
      if (doc.id || doc.source || doc.pendingCatalog || doc.parentRef || state.busy || !allowed.includes(node.value) || doc.blocks.some(b=>b.image)) {
        node.value = doc.project;
      } else if (node.value !== doc.project) {
        if (state.pendingWrite) {node.value=doc.project; return notify("首次保存尚未确认，暂时不能切换项目。",true);}
        state.voice.close();
        lastVoicePosition=null;
        doc.project = filter.value = node.value;
        find(".doc-filing").innerHTML=filingMarkup();
        images.reset();
        if (state.dirty) void cache();
        // Undo must not restore uploads staged in a different project.
        clearChanges();
        status();
        library();
      }
    }
    if (node.matches(".dc-anchor")) {
      delete notes.selection;
      notes.block = node.value || null;
      refreshPanel();
    }
    if (node.matches(".dc-unresolved")) {
      notes.unresolved = node.checked;
      refreshPanel();
    }
    if (node.matches(".dc-auto")) {
      automatic = node.checked;
      schedule();
    }
  });

  async function changeDraft(route,device) {
    if (state.flight || state.busy || state.drawing || state.noteDirty) return notify("请先完成当前操作。",true);
    if (!await flushDrafts()) return notify("草稿未能保存在本机，请先复制或下载。",true);
    if (!current()) return;
    dialog.close();
    if (!device && route===location.hash && route!=="#documents/new") return;
    selectDevice(device);
    history.replaceState(null,"",route);
    location.reload();
  }

  async function drafts() {
    if (!await flushDrafts()) return notify("本机存储空间不足，请先下载备份。",true);
    if (!current()) return;
    const rows=(await availableDrafts(data)).filter(d=>!scope || d.project===scope);
    if (!current()) return;
    const active=doc?.id || doc?.local_id;
    modal("本机草稿",`<p class="local-tip">同一浏览器可续写，退出账号会清除本机副本。请仅在个人设备上使用。</p>
      <div class="local-list">${rows.map(({id,title,updated,project,device})=>
        `<button type="button" class="local-row" data-resume="${esc(id)}" data-device="${esc(device || "")}">
          ${icon("page")}<span><strong>${esc(title)}</strong><small>${esc(projectName(project))} · ${esc(time(new Date(updated).toISOString()))}</small></span>
          <em>${!device && id===active ? "当前" : id.startsWith("LOCAL-") ? "未创建" : "待同步"}</em>
        </button>`).join("") || '<div class="local-empty">还没有待同步的草稿</div>'}</div>
      <p class="local-tip">未同步的草稿保留 7 天。离线超过 8 小时后，需要先联网核对权限。</p>`,
      '<button class="btn primary small" type="button" data-start-local>＋ 新建文档</button>');
    for (const item of dialog.querySelectorAll("[data-resume]")) item.onclick=()=>{
      if (!item.dataset.device && item.dataset.resume===active) dialog.close();
      else void changeDraft(draftRoute(item.dataset.resume),item.dataset.device);
    };
    dialog.querySelector("[data-start-local]").onclick=()=>void changeDraft("#documents/"+newPath);
  }

  const events = new AbortController();
  function readVoicePosition() {
    const field=document.activeElement;
    if (!work.contains(field) || !field.matches(".docs-title,.docs-text,.dt-cell")) return;
    const i=field.matches(".docs-title") ? -1 : Number(field.closest(".docs-block").dataset.index);
    const cell=field.matches(".dt-cell") ? {r:Number(field.dataset.row),c:Number(field.dataset.col)} : null;
    const range=getSelection(field);
    if (field.isContentEditable && !field.contains(document.getSelection()?.focusNode)) return;
    return voiceTarget(doc,i,range,cell);
  }
  // Retain the caret before a toolbar tap moves focus, including touch and keyboard use.
  function keepPosition() {
    if (doc?.can_edit && !composing) {
      try {
        const position=readVoicePosition();
        if (position) lastVoicePosition=position;
      } catch { lastVoicePosition=null; }
    }
  }
  document.addEventListener("selectionchange",keepPosition,{signal:events.signal});
  root.addEventListener("pointerdown",event=>{
    if (event.target.closest("[data-doc=voice],[data-voice=retarget]")) keepPosition();
  },{capture:true,signal:events.signal});
  function canDictate() {
    return current() && doc?.can_edit && !historical && !state.stale && allowed.includes(doc.project);
  }
  state.voice=bindVoice(root,{
    signal:events.signal,permitted:canDictate,
    scope:()=>canDictate() && !data.offline && navigator.onLine ? {project:doc.project,...scopePayload(doc)} : null,
    capture(retarget) {
      if (!canDictate() || composing || state.busy || state.drawing) throw Error("请先完成当前编辑");
      const position=readVoicePosition() || lastVoicePosition;
      lastVoicePosition=null;
      if (position) return position;
      if (retarget || doc.blocks[index].type==="table") throw Error("请先点选文档中的插入位置");
      const at=doc.blocks[index].text.length;
      return voiceTarget(doc,index,[at,at]);
    },
    apply(target,text,draft) {
      if (state.busy || composing || state.drawing || dialog.open || directory.open) throw Error("请先完成当前编辑");
      if (remote || conflict) throw Error("请先处理文档变更，再选择插入位置");
      if (draft) {
        const anchor=locateVoice(doc,target);
        const plan=draftPlan(doc,anchor.index,draft,wordCount(doc.blocks));
        remember();
        const titleField=find(".docs-title");
        titleField.value=doc.title=plan.title;
        resize(titleField);
        doc.blocks.splice(plan.at,plan.remove,...plan.rows);
        doc.block_ids?.splice(plan.at,plan.remove,...plan.rows.map(()=>null));
        index=plan.at;
        state.dirty=true;
        drawBlocks();
        focus(index);
        status();
        schedule();
        return;
      }
      const change=placeVoice(doc,target,text,wordCount(doc.blocks));
      const {caret,cell}=change;
      const title=change.index===-1;
      if (!title) index=change.index;
      const destination=()=>title ? find(".docs-title") : cell ?
        find(`[data-index="${index}"] .dt-cell[data-row="${cell.r}"][data-col="${cell.c}"]`) : area(index);
      const field=destination();
      field.focus({preventScroll:true});
      setSelection(field,target.at,target.at);
      remember();
      if (title) {
        doc.title=field.value=change.title;
        resize(field);
        outline();
      } else {
        if (change.rows) {
          doc.blocks.splice(index,1,...change.rows);
          doc.block_ids?.splice(index+1,0,...Array(change.rows.length-1).fill(null));
          index+=change.caretRow;
        } else doc.blocks[index]=change.block;
        drawBlocks();
      }
      state.dirty=true;
      const after=destination();
      after.focus({preventScroll:true});
      setSelection(after,caret,caret);
      after.scrollIntoView({block:"nearest",inline:"nearest"});
      status();
      schedule();
    }
  });
  window.addEventListener("offline",()=>{if (doc && !doc.id) connection("offline");},{signal:events.signal});
  window.addEventListener("online",()=>{
    if (!current() || data.offline || !doc || doc.id) return;
    connection("online");
    if (state.publish || state.pendingWrite) schedule();
  },{signal:events.signal});

  const commands = {
    voice:()=>state.voice.open(), "voice-qwen":()=>state.voice.open(),
    drafts,
    connection:()=>{
      if (remote && conflict) compare();
      else if (data.offline) document.querySelector('[data-local="retry"]')?.click();
      else state.stream?.connect();
    },
    new:() => state.dirty && disconnected() ? changeDraft("#documents/"+newPath) : quickStart(), "new-board":() => quickStart(true),
    templates:create, "pick-template":create, close:() => dialog.close(),
    "project-search":()=>{
      if (!find(".docs-library").getClientRects().length) commands.sidebar();
      search.focus();
    },
    sidebar:() => {
      const layout = find(".docs");
      const library = find(".docs-library");
      const open = !library.getClientRects().length;
      if (open && layout.classList.contains("doc-focus")) commands.focus();
      if (open && window.matchMedia("(max-width:1140px)").matches && !rail.hidden) choosePanel("");
      layout.classList.toggle("is-toggled", narrow() ? open : !open);
      if (open) {
        if (narrow()) switchNav(false);
        else outline();
        library.scrollIntoView({block:"nearest"});
      }
    },
    "outline-tab":()=>switchNav(true), "pages-tab":()=>{ followFirstHeading=false; switchNav(false); },
    "outline-close":()=>commands.sidebar(),
    more:() => { const menu = find(".doc-options"); menu.hidden = !menu.hidden; },
    table:() => insert(index,"table"), image:() => insert(index,"image"),
    create:() => {
      const [id, version] = find("#docs-requirement").value.split("/");
      start(find("#docs-project").value, find("#docs-template").value, data.requirements[id], Number(version));
    },
    save, history:historyDialog, compare,
    domain:()=>catalog(), classify:()=>doc.id ? catalog(true) : catalog(false,true,true),
    "new-requirement":()=>catalog(false,true), child:newChild,
    undo:() => undo(false), redo:() => undo(true),
    drawing:() => diagram(index, false),
    focus:() => {
      const focused = find(".docs").classList.toggle("doc-focus");
      const label = focused ? "退出专注" : "专注写作";
      act("focus").innerHTML = icon(focused ? "unfocus" : "focus");
      act("focus").title = label;
      act("focus").setAttribute("aria-label",label);
      work.scrollIntoView({block:"start"});
    },
    comments:() => choosePanel("comments"), review:() => choosePanel("review"),
    append:() => { index = doc.blocks.length - 1; edit("add"); },
    copy:async () => {
      if (!navigator.clipboard) throw new Error("浏览器不支持复制，请下载 Markdown");
      await navigator.clipboard.writeText(documentMarkdown(doc));
      notify("已复制 Markdown");
    },
    download:() => download(doc),
  };

  function selectBlock(i) {
    index = i;
    mark();
    followSelection();
  }

  function insertRow(i,row,force = false) {
    const currentRow = doc.blocks[i];
    const replace = !force && !currentRow.text && currentRow.type === "paragraph" && !doc.block_ids?.[i];
    if (!replace && doc.blocks.length >= maxBlocks) throw new Error("最多可编辑 200 个内容块");
    if (wordCount(doc.blocks) + lengthOf(row) > 40000) throw new Error("全文含表格最多 40,000 字");
    if (row.type === "image" && doc.blocks.filter(b=>b.type==="image").length >= 20)
      throw new Error("每篇文档最多 20 张图片");
    remember();
    index = replace ? i : i+1;
    doc.blocks.splice(index,Number(replace),row);
    doc.block_ids?.splice(index,Number(replace),null);
    state.dirty = true;
    drawBlocks();
    focus(index);
    status();
    schedule();
  }

  function insert(i,kind) {
    if (!doc?.can_edit || state.busy || state.drawing) return;
    selectBlock(i);
    if (kind === "table") insertRow(i,tableBlock());
    else if (kind === "image") { picker.value = ""; picker.click(); }
    else if (kinds.includes(kind)) insertRow(i,block(kind));
    else diagram(i,false,kind==="drawing" ? "blank" : kind);
  }

  const embeddedControls = {
    getRow:i => doc.blocks[i], getProject:()=>doc.project, api, notify,
    canEdit:()=> !!doc?.can_edit && !state.busy && !state.drawing && !dialog.open,
    onFocus:selectBlock,
    onChange(i,row) {
      if (!embeddedControls.canEdit()) return false;
      if (wordCount(doc.blocks) - lengthOf(doc.blocks[i]) + lengthOf(row) > 40000) {
        notify("全文含表格最多 40,000 字",true);
        return false;
      }
      index = i;
      remember();
      doc.blocks[i] = row;
      state.dirty = true;
      status();
      schedule();
      return true;
    }
  };
  const images = bindImages(root,{...embeddedControls,offline:disconnected,onMedia:()=>void cache(),
    api:(action,args)=>api(action,action==="upload_document_image" ? {...args,...scopePayload(doc)} : args),
    history:()=>[...changes.past,...changes.future]});
  const unbindTables = bindTables(root,embeddedControls);
  const unbindSelection = bindSelection(root,{...embeddedControls,
    onReplace(first,last,rows,caret) {
      const removed = last-first+1;
      if (!embeddedControls.canEdit()) return false;
      if (doc.blocks.length - removed + rows.length > maxBlocks ||
          wordCount(doc.blocks) - wordCount(doc.blocks.slice(first,last+1)) + wordCount(rows)>40000) {
        notify("粘贴后超过 200 块或 40,000 字，已保留选区。",true);
        return false;
      }
      remember();
      doc.blocks.splice(first,removed,...rows);
      doc.block_ids?.splice(first+1,removed-1,...Array(rows.length-1).fill(null));
      state.dirty = true;
      index = first+rows.length-1;
      drawBlocks();
      focus(index,caret);
      status();
      schedule();
      return true;
    }
  });

  async function addImage(file,i) {
    if (!file || !embeddedControls.canEdit()) return;
    if (doc.blocks.filter(row=>row.type==="image").length >= 20) return notify("每篇文档最多 20 张图片",true);
    clearTimeout(state.timer);
    const original = doc;
    state.action = "upload_document_image";
    lock(true);
    try {
      const row = await images.add(file);
      if (!current() || doc !== original) return;
      lock(false);
      insertRow(i,row);
    } catch (error) {
      if (current() && doc===original && !await writeExpired(error,original)) errorMessage(error);
    } finally {
      if (current() && doc === original) { lock(false); schedule(); }
    }
  }
  picker.onchange = () => void addImage(picker.files[0],index);
  function receive(event) {
    const field = event.target.closest(".docs-block");
    if (!field || !embeddedControls.canEdit()) return;
    const transfer = event.clipboardData || event.dataTransfer;
    const i = Number(field.dataset.index);
    if (transfer.files.length) {
      event.preventDefault();
      event.stopImmediatePropagation();
      if (transfer.files.length !== 1) return notify("请每次插入一张图片",true);
      return void addImage(transfer.files[0],i);
    }
    if (event.type !== "paste" || !event.target.closest(".docs-text[contenteditable]") || doc.blocks[i].type==="code") return;
    const value = transfer.getData("text/plain");
    if (!value.includes("\t")) return;
    try {
      const table = parseTSV(value);
      if (!table) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      insertRow(i,table);
    } catch(error) {
      event.preventDefault();
      event.stopImmediatePropagation();
      errorMessage(error);
    }
  }
  root.addEventListener("paste",receive,true);
  root.addEventListener("drop",receive,true);
  root.addEventListener("dragover",event=>{
    if (event.dataTransfer.types.includes("Files") && event.target.closest(".docs-block")) event.preventDefault();
  });
  const unbindRich = bindRichText(root,{
    onComment:mentions.select,canComment:()=>!!doc?.id && !historical,
    canEdit:() => !!doc?.can_edit && !state.busy && !state.drawing && !dialog.open,
    getRow:i => doc.blocks[i],
    onInput(i,row) {
      if (!doc?.can_edit || state.busy) return;
      index = i;
      if (JSON.stringify(row)===JSON.stringify(doc.blocks[i])) return;
      remember(JSON.stringify(row.marks) !== JSON.stringify(doc.blocks[i].marks) ? "" : "typing"+i);
      doc.blocks[i] = row;
      state.dirty = true;
      if (row.type.startsWith("heading")) outline();
      status();
      schedule();
    },
    onSplit:(i,a,b) => { index=i; try {edit("split",[a,b]);} catch(e) {errorMessage(e);} },
    onMerge:i => { index=i; try {edit("merge",[0,0]);} catch(e) {errorMessage(e);} },
    onChangeType:(i,kind) => { index=i; edit(kind); },
    onPasteBlocks(i,rows,caret) {
      if (!doc?.can_edit || state.busy) return;
      const total = doc.blocks.length + rows.length - 1;
      if (total > maxBlocks || wordCount(doc.blocks) - chars(doc.blocks[i].text)
          + rows.reduce((n,b)=>n + chars(b.text),0) > 40000)
        return errorMessage(new Error("粘贴后超过 200 块或 40,000 字，请分篇。原稿已保留。"));
      remember();
      doc.blocks.splice(i,1,...rows);
      doc.block_ids?.splice(i+1,0,...Array(rows.length-1).fill(null));
      index = i+rows.length-1;
      state.dirty = true;
      drawBlocks();
      focus(index,caret);
      status();
      schedule();
    },
    onInsert:insert,
  });

  const dismissTools = event => {
    const target = event.target;
    if (!pop.contains(target)) pop.hidden = true;
    const menu = find(".doc-options");
    if (menu && !target.closest?.("[data-doc=more], .doc-options")) menu.hidden = true;
  };
  document.addEventListener("pointerdown",dismissTools,{signal:events.signal});
  document.addEventListener("keydown",event=>{
    if (event.key === "Escape") {
      pop.hidden = true;
      const menu = find(".doc-options");
      if (menu) menu.hidden = true;
    }
  },{signal:events.signal});
  state.unbind = () => {
    events.abort();
    clearTimeout(cursorTimer);
    shelf.reset();
    mentions.destroy();
    carets.destroy();
    outlineController.destroy();
    unbindRich();
    unbindTables();
    unbindSelection();
    images.unbind();
  };
  let dragging;
  root.addEventListener("dragstart",event => {
    if (!doc?.can_edit || state.busy || !event.target.closest(".doc-grip")) return;
    dragging = Number(event.target.closest(".docs-block").dataset.index);
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", "");
    state.drawing = true;
    clearTimeout(state.timer);
  });
  function dragEnd() {
    find(".doc-drop")?.classList.remove("doc-drop");
    if (dragging !== undefined) {
      dragging = undefined;
      drain();
      state.drawing = false;
      schedule();
    }
  }
  root.addEventListener("dragover",event => {
    const target = event.target.closest(".docs-block");
    if (!target || dragging === undefined) return;
    event.preventDefault();
    find(".doc-drop")?.classList.remove("doc-drop");
    target.classList.add("doc-drop");
  },true);
  root.addEventListener("dragend", dragEnd);
  root.addEventListener("drop",event => {
    if (dragging === undefined) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    const target = event.target.closest(".docs-block");
    if (target && doc?.can_edit && !state.busy && Number(target.dataset.index) !== dragging) {
      remember();
      index = Number(target.dataset.index);
      for (const items of [doc.blocks,doc.block_ids]) if (items) items.splice(index,0,...items.splice(dragging,1));
      state.dirty = true;
      drawBlocks();
      focus(index);
      status();
    }
    dragEnd();
  },true);

  filter.onchange = search.oninput = library;
  root.addEventListener("focusin", event => {
    if (event.target.matches(".docs-text,.docs-check")) {
      index = Number(event.target.closest(".docs-block").dataset.index);
      mark();
      followSelection();
    }
  });
  root.addEventListener("mousedown", event => {
    if (event.target.closest("[data-edit],[data-plus],[data-grip],[data-doc=voice],[data-voice=retarget]")) event.preventDefault();
  });
  root.addEventListener("click", async event => {
    const target = event.target.closest("button");
    if (state.busy) return;
    try {
      if (!target) {
        if (doc?.can_edit && !state.drawing && !composing && event.target.matches(".docs-paper,.docs-foot") &&
            event.clientY >= find(".docs-body").getBoundingClientRect().bottom && window.getSelection()?.isCollapsed) {
          const last = doc.blocks.at(-1);
          if (last.type === "paragraph" && !last.text) focus(doc.blocks.length-1);
          else commands.append();
        }
        return;
      }
      const {open:id, edit:command, doc:action} = target.dataset;
      if (target.closest(".doc-options")) find(".doc-options").hidden = true;
      if (target.closest(".doc-pop")) pop.hidden = true;
      if (target.hasAttribute("data-plus")) {
        selectBlock(Number(target.dataset.plus));
        showTools(pop,target,insertChoices(types),"在此插入");
      } else if (target.hasAttribute("data-grip") || target.hasAttribute("data-more-block")) {
        if (target.hasAttribute("data-grip")) selectBlock(Number(target.dataset.grip));
        showTools(pop,target,paragraphMenu(!!doc.id && !state.dirty),"段落操作");
      } else if (target.dataset.insert) insert(index,target.dataset.insert);
      else if (target.dataset.blockOp === "link") await copyBlockLink();
      else if (target.dataset.blockOp === "duplicate") insertRow(index,structuredClone(doc.blocks[index]),true);
      else if (target.dataset.blockOp === "comment") { choosePanel("comments"); find(".dc-compose")?.focus(); }
      else if (target.dataset.blockOp) edit(target.dataset.blockOp);
      else if (target.dataset.diagram !== undefined) diagram(Number(target.dataset.diagram), true);
      else if (target.dataset.jump !== undefined) focus(Number(target.dataset.jump));
      else if (target.dataset.dc) await collaborate(target.dataset.dc, target.dataset.id);
      else if (target.dataset.foldPage) {
        const key=target.dataset.foldPage;
        if (folded.has(key)) folded.delete(key); else folded.add(key);
        library();
      }
      else if (id) await open(id);
      else if (command) edit(command);
      else if (action) await commands[action]?.();
    } catch (error) { errorMessage(error); }
  });
  root.addEventListener("input", event => {
    const field = event.target;
    if (field.matches(".dc-compose")) {
      notes.text = field.value;
      state.noteDirty = !!notes.text.trim();
      if (state.noteDirty) notes.origin ??= noteTarget(doc,notes);
      else {
        const changed = changedTarget(doc,notes);
        notes.origin = null;
        if (changed) refreshPanel();
      }
      panelState();
      return;
    }
    if (state.busy || !doc?.can_edit || !field.matches("textarea.docs-text,.docs-check,.docs-title")) return;
    remember(field.matches(".docs-title") ? "title" : field.matches(".docs-check") ? "" : "caption"+index);
    if (field.matches(".docs-title")) doc.title = field.value;
    else {
      const item = doc.blocks[Number(field.closest(".docs-block").dataset.index)];
      if (field.matches(".docs-check")) item.checked = field.checked;
      else {
        item.text = field.value.replace(/[\r\n]+/g," ");
        if (item.text !== field.value) field.value = item.text;
        outline();
      }
    }
    if (field.matches("textarea")) resize(field);
    if (field.matches(".docs-title")) outline();
    state.dirty = true;
    status();
    schedule();
  });
  root.addEventListener("keydown", event => {
    if (event.target.closest(".dv-panel")) return;
    if (event.defaultPrevented || state.drawing || event.isComposing || event.keyCode === 229 || state.busy || !doc?.can_edit || dialog.open) return;
    const field = event.target;
    const mod = event.metaKey || event.ctrlKey;
    const key = event.key;
    try {
      if (mod && field.matches(".dc-compose") && key === "Enter") {
        event.preventDefault();
        if (!rail.querySelector("[data-dc=post]").disabled) void collaborate("post");
        return;
      }
      if (mod && ["z","y"].includes(key.toLowerCase()) && field.matches(".docs-text,.docs-title")) {
        event.preventDefault();
        undo(event.shiftKey || key.toLowerCase() === "y");
        return;
      }
      if (mod && key.toLowerCase() === "s") {
        event.preventDefault();
        save();
        return;
      }
      if (field.matches(".docs-title") && key === "Enter") {
        event.preventDefault();
        focus(0);
      }
      if (!field.matches(".docs-text")) return;
      let action;
      if (mod && event.altKey && /^Digit[0-8]$/.test(event.code)) action = kinds[Number(event.code.at(-1))];
      else if (event.altKey && key === "ArrowUp") action = "up";
      else if (event.altKey && key === "ArrowDown") action = "down";
      else if (key === "Enter" && !event.shiftKey && field.matches("textarea")) action = "split";
      else if (key === "ArrowUp" && getSelection(field)[1] === 0 && index && !event.shiftKey) {
        event.preventDefault();
        focus(index - 1, doc.blocks[index-1].text.length);
      } else if (key === "ArrowDown" && getSelection(field)[0] === doc.blocks[index].text.length && !event.shiftKey && area(index + 1)) {
        event.preventDefault();
        focus(index + 1);
      }
      if (action) {
        event.preventDefault();
        edit(action);
      }
    } catch (error) { errorMessage(error); }
  });

  function cursorChanged() {
    clearTimeout(cursorTimer);
    if (!doc?.id || state.dirty || historical || data.offline) return;
    cursorTimer=setTimeout(()=>{
      if (current() && doc?.id && !state.dirty && lastCursor!==JSON.stringify(cursor())) void sync();
    },100);
  }
  document.addEventListener("selectionchange",cursorChanged,{signal:events.signal});
  root.addEventListener("focusin",cursorChanged,{signal:events.signal});
  document.addEventListener("visibilitychange",()=>{
    if (!document.hidden && state.streamId) { void sync(); void refreshWorkspace(); }
  },{signal:events.signal});
  if (scope && !route.create) {
    switchNav(false);
    library();
    return;
  }
  library();
  if (offline) return restore(offline,null);
  if (keep) return show(previous, true);
  if (route?.create) return quickStart();
  try {
    const [, ref, version, snapshot] = location.hash.split("/");
    const id = decodeURIComponent(ref || "");
    if (!id && draftList(data).length) {
      const recent=draftList(data)[0];
      setRoute(draftRoute(recent.id).slice("#documents/".length));
      if (recent.id.startsWith("LOCAL-")) void recoverNew(recent.id);
      else open(recent.id);
    }
    else if (id === "board" && canCreate) quickStart(true,version==="storeV2"?"storeV2":"blank");
    else if (id.startsWith("REQ-")) start(data.requirements[id]?.project, "requirement", data.requirements[id], Number(version));
    else if (id && id !== "new") {
      if (version === "v" && !/^[1-9][0-9]*$/.test(snapshot)) throw new Error("历史版本编号无效");
      if (version === "block" && !/^[a-f0-9]{32}$/.test(snapshot || "")) throw new Error("内容块链接无效");
      open(id, version === "v" ? Number(snapshot) : undefined, version === "block" ? snapshot : undefined);
    }
    else if (id==="new" && routeId() && !data.offline) void recoverNew(routeId());
    else if (id === "new" && canCreate) quickStart();
    else if (data.documents.length) open(data.documents[0].id);
    else blank();
  } catch (error) { blank(error.message); }
}
