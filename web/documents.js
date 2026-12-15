// The editor stores plain text and a fixed set of block types. Pasted HTML never becomes page markup.
const types = {
  paragraph:"正文", heading1:"一级标题", heading2:"二级标题", heading3:"三级标题",
  bullet:"项目符号", ordered:"有序列表", todo:"待办", quote:"引用", code:"代码",
};
const kinds = Object.keys(types);
const markers = ["正文", "H1", "H2", "H3", "• 列表", "1. 列表", "☑ 待办", "引用", "代码"];
const templates = {blank:"空白文档", requirement:"从需求版本起草", plan:"技术方案", test:"验收清单"};
const block = (type = "paragraph", text = "") => type === "todo" ? {type, text, checked:false} : {type, text};
const chars = text => Array.from(text).length;
const maxBlocks = 200;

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
      else draft.blocks.push(block("paragraph", text));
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
  const body = blocks.map(({type, text, checked}) => {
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
  if (kinds.includes(action)) {
    if (current.type !== action) blocks[index] = block(action, current.text);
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
      blocks[index] = {...current, text:current.text.slice(0, start)};
      next = block(["todo", "ordered", "bullet"].includes(current.type) ? current.type : "paragraph", current.text.slice(end));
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
  } else if (action === "merge" && index > 0) {
    const prev = blocks[--target];
    start = end = prev.text.length;
    if (chars(prev.text + current.text) > 2000) throw new Error("合并后将超过单块 2,000 字限制");
    blocks.splice(target, 2, {...prev, text:prev.text + current.text});
  }
  return {blocks, target, start, end};
}

export function renderBlocks(blocks, editable, esc) {
  let ordered = 0;
  return blocks.map(({type, text, checked}, i) => {
    ordered = type === "ordered" ? ordered + 1 : 0;
    const prefix = type === "todo" ?
      `<input type="checkbox" class="docs-check" aria-label="第 ${i+1} 项已完成" ${checked ? "checked" : ""} ${editable ? "" : "disabled"}>` :
      type === "bullet" ? '<span class="docs-bullet"></span>' : ordered ? `<span class="docs-number">${ordered}.</span>` : "";
    return `<div class="docs-block" data-kind="${esc(type)}" data-index="${i}">${prefix}
      <textarea rows="1" class="docs-text" aria-label="第 ${i+1} 块 · ${esc(types[type])}" ${editable ? `placeholder="${i === 0 ? "在这里开始书写…" : types[type]}"` : "readonly"}>\n${esc(text)}</textarea></div>`;
  }).join("");
}

export function feishuLink(receipt, esc) {
  if (!receipt?.url) return "";
  let target;
  try { target = new URL(receipt.url); } catch { return ""; }
  if (target.protocol !== "https:" || !target.hostname.endsWith(".feishu.cn") || target.username || target.password) return "";
  return `<a href="${esc(target.href)}" target="_blank" rel="noopener noreferrer">飞书副本 v${esc(receipt.version)} ↗</a>`;
}

let active;
function warnBeforeUnload(event) {
  if (!active?.dirty) return;
  event.preventDefault();
  event.returnValue = true;
}

export function resetDocuments() {
  if (active) {
    active.root.replaceChildren();
    window.removeEventListener("beforeunload", warnBeforeUnload);
    active = null;
  }
}

export function canLeaveDocuments() {
  if (active?.dirty && !window.confirm("文档尚未保存，确定放弃这些更改？")) return false;
  resetDocuments();
  return true;
}

const button = (action, label, theme = "") =>
  `<button type="button" class="btn small ${theme}" data-doc="${action}">${label}</button>`;
const option = (value, label, esc) => `<option value="${esc(value)}">${esc(label)}</option>`;
const toolbar = () => `<div class="docs-toolbar docs-row" role="group" aria-label="编辑当前内容块">
  <div class="docs-tools">${kinds.map((type, i) =>
    `<button class="docs-tool" title="${types[type]} · Ctrl/⌘ + Alt + ${i}" aria-label="${types[type]}" data-edit="${type}">${markers[i]}</button>`
  ).join("")}</div>
  <div class="docs-tools">${[["add","＋","在下方插入段落"],["up","↑","上移 · Alt + ↑"],["down","↓","下移 · Alt + ↓"],["remove","删除","删除此块"]]
    .map(([key, label, title]) => `<button class="docs-tool" title="${title}" aria-label="${title.split(" · ")[0]}" data-edit="${key}">${label}</button>`).join("")}</div>
  ${button("save","保存版本","primary")}</div>`;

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

export function mountDocuments(root, {api, data, esc, time, notify, expire}) {
  const allowed = data.document_projects || [];
  const projectName = id => data.projects[id]?.name || id;
  const identity = JSON.stringify([data.workspace, data.actor.id]);
  const previous = active?.draft;
  const keep = active?.dirty && active.identity === identity && active.route === location.hash
    && allowed.includes(previous.project) && (!previous.id || data.documents.some(d => d.id === previous.id && d.can_edit));
  resetDocuments();
  const state = active = {root, identity, route:location.hash, dirty:false, busy:false};
  const current = () => active === state && root.isConnected && location.hash === state.route;
  const find = selector => root.querySelector(selector);
  const act = name => find(`[data-doc="${name}"]`);
  const canCreate = allowed.length > 0;
  window.addEventListener("beforeunload", warnBeforeUnload);
  root.innerHTML = `<div class="docs">
    <aside class="docs-library" aria-label="文档列表">
      <div class="docs-row between"><h1>文档中心</h1>${canCreate ? button("new", "＋ 新建", "primary") : ""}</div>
      <select aria-label="筛选项目" class="docs-project">
        <option value="">所有项目</option>${Object.keys(data.projects).map(id => option(id, projectName(id), esc)).join("")}
      </select>
      <input class="docs-search" type="search" aria-label="搜索文档" placeholder="搜索标题、需求编号…">
      <div class="docs-list"></div>
    </aside>
    <section class="docs-work" aria-label="文档内容"></section>
    <dialog class="dialog docs-dialog" aria-labelledby="docs-prompt"></dialog>
  </div>`;
  const work = find(".docs-work");
  const dialog = find("dialog");
  const filter = find(".docs-project");
  const search = find(".docs-search");
  let index = 0;
  let doc;
  const destination = () => data.feishu_projects?.[doc.project];

  function library() {
    const query = search.value.trim().toLowerCase();
    const docs = data.documents.filter(d => (!filter.value || d.project === filter.value)
      && [d.title, d.source?.requirement, projectName(d.project)].some(label => label?.toLowerCase().includes(query)));
    find(".docs-list").innerHTML = docs.map(d => `<button class="docs-item" data-open="${esc(d.id)}"
      aria-current="${d.id === doc?.id}"><strong>${esc(d.title)}</strong>
      <span class="docs-muted">${esc(projectName(d.project))} · v${esc(d.version)} · ${esc(time(d.updated_at))}</span></button>`).join("")
      || `<p class="docs-muted">${data.documents.length ? "没有匹配的文档" : "还没有保存的文档"}</p>`;
  }

  function blank(message) {
    doc = state.draft = null;
    state.dirty = false;
    work.innerHTML = `<div class="docs-blank"><h2>${message ? "暂时无法打开文档" : "写下第一份团队文档"}</h2>
      <p>${esc(message || (canCreate ? "从空白页、技术方案、验收清单或已录入的需求版本开始。保存后的每一版都可以回看。" : "当前项目没有可读文档。"))}</p>
      <div>${canCreate ? button("new", "新建文档", "primary") : ""}</div></div>`;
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
    state.route = "#documents/" + path;
    history.replaceState(null, "", state.route);
  }

  function start(project, mode, req, version) {
    if (!allowed.includes(project)) throw new Error("当前项目没有文档编辑权限");
    const draft = draftDocument(project, mode, req, version);
    if (!discard()) return;
    dialog.close();
    setRoute(draft.source ? `${req.id}/${version}` : "new");
    filter.value = draft.project;
    search.value = "";
    show(draft, mode !== "blank");
    if (mode === "requirement") area(0).focus({preventScroll:true});
    else find(".docs-title").focus();
  }

  function status() {
    const count = doc.blocks.reduce((sum, item) => sum + chars(item.text), 0);
    find(".docs-count").textContent = `${count.toLocaleString("zh-CN")} 字 · ${doc.blocks.length} 块`;
    find(".docs-version").textContent = state.busy ? "处理中…" :
      (doc.version ? "v" + doc.version : "草稿") + (!doc.can_edit ? " · 只读" : state.dirty || !doc.id ? " · 未保存" : " · 已保存");
    if (act("save")) act("save").disabled = state.busy || !state.dirty;
    if (act("feishu")) {
      act("feishu").disabled = state.busy || state.dirty || !doc.id || !destination() || doc.feishu?.version === doc.version;
      act("feishu").title = !destination() ? "此项目未开放飞书导出" : state.dirty || !doc.id ? "请先保存版本" :
        doc.feishu?.version === doc.version ? "当前版本已有飞书副本" : "确认后发送本版标题和正文";
    }
    if (act("history")) act("history").disabled = state.busy;
  }

  function show(value, dirty = false) {
    doc = state.draft = value;
    state.dirty = dirty;
    index = 0;
    work.innerHTML = `<div class="docs-top docs-row between">
      <div class="docs-row"><strong>${esc(projectName(doc.project))}</strong>
        <span class="docs-version docs-muted" role="status"></span></div>
      <div class="docs-row">${doc.id ? button("history","历史版本") : ""}
        ${button("copy","复制 Markdown")}${button("download","下载 .md")}
        ${doc.can_edit ? button("feishu","新建飞书文档") : ""}</div></div>
      ${doc.can_edit ? toolbar() : ""}
      <div class="docs-paper">
        <div class="docs-message" role="alert" hidden></div>
        <textarea rows="1" class="docs-title" aria-label="文档标题" placeholder="输入文档标题" ${doc.can_edit ? "" : "readonly"}>\n${esc(doc.title)}</textarea>
        <div class="docs-row docs-meta docs-muted">
          ${doc.updated_by ? esc(doc.updated_by) + " · " + esc(time(doc.updated_at)) : "草稿仅在本页，保存后可在项目中查看"}
          ${doc.source ? `<a href="#requirements/${encodeURIComponent(doc.source.requirement)}/${esc(doc.source.version)}">关联需求 ${esc(doc.source.requirement)} v${esc(doc.source.version)}</a>` : ""}
          ${feishuLink(doc.feishu, esc)}
          <span class="docs-count"></span></div>
        <div class="docs-body"></div>
        ${doc.can_edit ? `<div class="docs-foot docs-row between">
          ${button("append","＋ 添加段落","subtle")}
          <span class="docs-muted">Enter 分段 · Shift + Enter 换行 · Ctrl / ⌘ + S 保存版本</span></div>` : ""}
      </div>`;
    resize(find(".docs-title"));
    drawBlocks();
    library();
    status();
  }

  function drawBlocks() {
    find(".docs-body").innerHTML = renderBlocks(doc.blocks, doc.can_edit, esc);
    if (!CSS.supports("field-sizing", "content")) root.querySelectorAll(".docs-text").forEach(resize);
    mark();
  }

  function mark() {
    root.querySelectorAll("[data-edit]").forEach(tool => {
      const key = tool.dataset.edit;
      if (kinds.includes(key)) tool.setAttribute("aria-pressed", String(key === doc.blocks[index].type));
      tool.disabled = key === "up" && !index || key === "down" && index === doc.blocks.length - 1;
    });
  }

  function area(i) { return find(`[data-index="${i}"] textarea`); }
  function focus(i, start = 0, end = start) {
    const field = area(i);
    field.focus({preventScroll:true});
    field.setSelectionRange(start, end);
    field.scrollIntoView({block:"nearest"});
  }

  function edit(action) {
    if (state.busy || !doc.can_edit) return;
    if (action === "remove" && doc.blocks[index].text && !window.confirm("确定删除此内容块？")) return;
    const field = area(index);
    const change = editBlocks(doc.blocks, index, action, field.selectionStart, field.selectionEnd);
    doc.blocks = change.blocks;
    state.dirty = true;
    index = change.target;
    drawBlocks();
    focus(index, change.start, change.end);
    status();
  }

  function discard() {
    return !state.dirty || window.confirm("文档尚未保存，确定放弃这些更改？");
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
      if (error.status === 409) box.append(" 请先复制或下载草稿，再重新打开文档核对。");
      box.hidden = false;
    }
    notify(error.message, true);
  }

  function lock(busy) {
    state.busy = busy;
    if (!doc) return;
    work.querySelectorAll("textarea").forEach(field => { field.readOnly = busy || !doc.can_edit; });
    work.querySelectorAll(".docs-check").forEach(input => { input.disabled = busy || !doc.can_edit; });
    status();
  }

  async function request(action, payload, success) {
    if (state.busy || !current()) return;
    lock(true);
    try {
      const result = await api(action, payload);
      if (current()) success(result);
    } catch (error) {
      if (!current()) return;
      if (error.status === 401) {
        resetDocuments();
        return expire();
      }
      if (error.status === 403 || !doc) {
        dialog.close();
        blank(error.message);
      } else errorMessage(error);
    } finally {
      if (current()) lock(false);
    }
  }

  function open(id) {
    if (!discard()) return;
    return request("get_document", {document:id}, result => {
      setRoute(encodeURIComponent(result.id));
      show(result);
    });
  }

  function update(result) {
    const {id, project, title, version, updated_at, updated_by, source, feishu, can_edit} = result;
    data.documents = [{id, project, title, version, updated_at, updated_by, source, feishu, can_edit},
      ...data.documents.filter(d => d.id !== id)];
    setRoute(encodeURIComponent(id));
    filter.value = "";
    search.value = "";
    const selection = document.activeElement === area(index)
      ? [index, area(index).selectionStart, area(index).selectionEnd] : null;
    show(result);
    if (selection && area(selection[0])) focus(...selection);
  }

  function save() {
    if (state.busy || !state.dirty || !doc?.can_edit) return;
    const {id, title, project, blocks, version, source} = doc;
    if (!title.trim() || chars(title) > 100 || /[\r\n]/.test(title)) {
      find(".docs-title").focus();
      throw new Error("请输入 1 至 100 字的单行标题");
    }
    if (!blocks.some(item => item.text.trim())) {
      focus(0);
      throw new Error("请先填写正文");
    }
    const tooLong = blocks.findIndex(item => chars(item.text) > 2000);
    if (tooLong !== -1) {
      focus(tooLong);
      throw new Error(`第 ${tooLong + 1} 块超过 2,000 字，请分段后保存`);
    }
    if (blocks.reduce((sum, item) => sum + chars(item.text), 0) > 40000)
      throw new Error("正文超过 40,000 字，请拆分成多篇文档");
    return request("save_document", {document:id, title, project, blocks, expected_version:version, source}, result => {
      update(result);
      notify("已保存 v" + result.version);
    });
  }

  function historyDialog() {
    modal("历史版本", `<label>选择版本<select id="docs-versions">${doc.history.map(h =>
      option(h.version, `v${h.version} · ${h.title} · ${h.updated_by} · ${time(h.updated_at)}`, esc)).join("")}</select></label>
      <pre class="docs-preview" tabindex="0"></pre>
      <p class="docs-muted">${doc.can_edit ? "恢复后将作为草稿打开，保存时会新增版本。" : "当前为只读模式。"}</p>`,
      doc.can_edit ? button("restore","恢复到草稿","primary") : "");
    const menu = find("#docs-versions");
    menu.value = String(doc.version);
    const preview = find(".docs-preview");
    const restore = act("restore");
    function read(version) {
      preview.textContent = documentMarkdown(version);
      if (restore) {
        restore.disabled = version.version === doc.version;
        restore.onclick = () => {
          if (state.busy || !discard()) return;
          dialog.close();
          show({...doc, title:version.title, blocks:structuredClone(version.blocks)}, true);
        };
      }
    }
    menu.onchange = () => {
      if (restore) restore.disabled = true;
      preview.textContent = "正在读取版本…";
      menu.disabled = true;
      request("get_document", {document:doc.id, version:Number(menu.value)}, read)
        .finally(() => { menu.disabled = false; });
    };
    if (state.dirty) menu.onchange();
    else read(doc);
  }

  function exportDialog() {
    if (state.busy || !doc.can_edit || !doc.id || state.dirty || !destination() || doc.feishu?.version === doc.version) return;
    const target = destination();
    const version = doc.version;
    modal("确认新建飞书文档", `<p>将 v${version} 的标题和正文发送至飞书的「${esc(target)}」。请核对以下全部内容与目标位置。</p>
      <pre class="docs-preview" tabindex="0">${esc(documentMarkdown(doc))}</pre>
      <p class="docs-muted">只创建本版的独立副本，后续编辑不会自动同步。</p>`,
      button("send","确认发送并新建","primary"));
    act("send").onclick = () => {
      if (!dialog.open || state.busy || state.dirty || target !== destination() || version !== doc.version) return;
      dialog.close();
      request("export_feishu_document", {document:doc.id, version, confirmed:true, destination:target}, result => {
        update(result);
        notify("已创建飞书文档");
      });
    };
  }

  const commands = {
    new:create, close:() => dialog.close(),
    create:() => {
      const [id, version] = find("#docs-requirement").value.split("/");
      start(find("#docs-project").value, find("#docs-template").value, data.requirements[id], Number(version));
    },
    save, history:historyDialog, feishu:exportDialog,
    append:() => { index = doc.blocks.length - 1; edit("add"); },
    copy:async () => {
      if (!navigator.clipboard) throw new Error("浏览器不支持复制，请下载 Markdown");
      await navigator.clipboard.writeText(documentMarkdown(doc));
      notify("已复制 Markdown");
    },
    download:() => download(doc),
  };

  filter.onchange = search.oninput = library;
  root.addEventListener("focusin", event => {
    if (event.target.matches(".docs-text,.docs-check")) {
      index = Number(event.target.closest(".docs-block").dataset.index);
      mark();
    }
  });
  root.addEventListener("mousedown", event => {
    if (event.target.closest("[data-edit]")) event.preventDefault();
  });
  root.addEventListener("click", async event => {
    const target = event.target.closest("button");
    if (!target || state.busy) return;
    try {
      const {open:id, edit:command, doc:action} = target.dataset;
      if (id) await open(id);
      else if (command) edit(command);
      else if (action) await commands[action]?.();
    } catch (error) { errorMessage(error); }
  });
  root.addEventListener("input", event => {
    const field = event.target;
    if (state.busy || !doc?.can_edit || !field.matches(".docs-text,.docs-check,.docs-title")) return;
    if (field.matches(".docs-title")) doc.title = field.value;
    else {
      const item = doc.blocks[Number(field.closest(".docs-block").dataset.index)];
      if (field.matches(".docs-check")) item.checked = field.checked;
      else item.text = field.value;
    }
    if (field.matches("textarea")) resize(field);
    state.dirty = true;
    status();
  });
  root.addEventListener("keydown", event => {
    if (event.isComposing || event.keyCode === 229 || state.busy || !doc?.can_edit || dialog.open) return;
    const field = event.target;
    const mod = event.metaKey || event.ctrlKey;
    const key = event.key;
    try {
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
      else if (key === "Enter" && !event.shiftKey && (doc.blocks[index].type !== "code" || mod)) action = "split";
      else if (key === "Backspace" && field.selectionEnd === 0 && (index || doc.blocks[index].type !== "paragraph")) action = "merge";
      else if (key === "ArrowUp" && field.selectionEnd === 0 && index && !event.shiftKey) {
        event.preventDefault();
        focus(index - 1, doc.blocks[index-1].text.length);
      } else if (key === "ArrowDown" && field.selectionStart === field.value.length && !event.shiftKey && area(index + 1)) {
        event.preventDefault();
        focus(index + 1);
      }
      if (action) {
        event.preventDefault();
        edit(action);
      }
    } catch (error) { errorMessage(error); }
  });

  library();
  if (keep) return show(previous, true);
  try {
    const [, ref, version] = location.hash.split("/");
    const id = decodeURIComponent(ref || "");
    if (id.startsWith("REQ-")) start(data.requirements[id]?.project, "requirement", data.requirements[id], Number(version));
    else if (id && id !== "new") open(id);
    else if (id === "new" && canCreate) { blank(); create(); }
    else if (data.documents.length) open(data.documents[0].id);
    else blank();
  } catch (error) { blank(error.message); }
}
