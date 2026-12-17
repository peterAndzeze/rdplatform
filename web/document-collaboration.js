import {drawingSVG} from "./drawing.js";
import {mergeGrid} from "./doc-live.js";
import {mergeDrawing} from "./drawing-live.js";
import {mentionContent,mentionControls,validSelection} from "./doc-mentions.js";

// Block IDs are scoped to a saved document. Only the server allocates identities.
export function editedIds(ids, index, action, {blocks, target}) {
  const next = ids.slice();
  if (action === "up" || action === "down") [next[index], next[target]] = [ids[target], ids[index]];
  else if (blocks.length > ids.length) next.splice(target, 0, null);
  else if (blocks.length < ids.length) next.splice(index, 1);
  else if (action === "remove") next[0] = null;
  return next;
}

export function restoredIds(version, current) {
  const surviving = new Set(current.block_ids);
  return version.block_ids.map(id => surviving.has(id) ? id : null);
}

function same(a,b) {
  if (a === b) return true;
  return typeof a === "object" && typeof b === "object" && a?.type === b?.type
    && a?.text === b?.text && !!a?.checked === !!b?.checked
    && JSON.stringify(a?.marks) === JSON.stringify(b?.marks)
    && a?.image === b?.image && a?.width === b?.width
    && JSON.stringify(a?.rows) === JSON.stringify(b?.rows)
    && JSON.stringify(a?.drawing) === JSON.stringify(b?.drawing);
}

const properties={label:"文字",color:"颜色",kind:"形状",x:"横坐标",y:"纵坐标",group:"组合",width:"宽度",height:"高度",
  fromPort:"起点",toPort:"终点",route:"线型",arrow:"箭头",style:"样式"};

// For parallel text conflicts keep unilateral edits on both sides. Structural conflicts
// require an explicit choice of layout. Never write the result until the user saves again.
export function reconcileDraft(base, draft, remote, choices = {}) {
  const conflicts = [];
  function decide(key, label, original, local, saved) {
    if (same(local, saved) || same(local, original)) return saved;
    if (same(saved, original)) return local;
    if ([original,local,saved].every(b=>b?.type==="table")) {
      const rows=mergeGrid(original.rows,local.rows,saved.rows,(r,c,b,a,v)=>
        decide(`${key}-${r}-${c}`,`${label} · 第 ${r+1} 行第 ${c+1} 列`,b,a,v));
      if (rows) return {...saved,rows};
    }
    if ([original,local,saved].every(b=>b?.type==="drawing")) {
      const start=conflicts.length;
      const drawing=mergeDrawing(original.drawing,local.drawing,saved.drawing,(item,prop,mine,theirs)=>{
        const id=key+"-prop-"+(conflicts.length-start);
        const node=id=>original.drawing.nodes.find(n=>n.id===id)?.label || id;
        const kind=item.id ? "图形「"+item.label+"」" : "连线「"+node(item.from)+" → "+node(item.to)+"」";
        const value=v=>v===undefined ? "默认值" : String(v);
        conflicts.push({key:id,label:label+" · "+kind+" · "+(properties[prop] || prop),
          local:value(mine),saved:value(theirs),previews:[local.drawing,saved.drawing]});
        return choices[id]==="local" ? mine : theirs;
      });
      if (drawing) return {...saved,drawing,
        text:decide(`${key}-text`,`${label} · 图名`,original.text,local.text,saved.text)};
      // A structural conflict replaces any partial set of property choices.
      conflicts.length=start;
    }
    conflicts.push({key, label, local, saved});
    return choices[key] === "local" ? local : saved;
  }
  const title = decide("title", "文档标题", base.title, draft.title, remote.title);
  const unchanged = doc => doc.block_ids.length === base.block_ids.length &&
    doc.block_ids.every((id,i) => id === base.block_ids[i]);
  let blocks, block_ids;
  if (unchanged(draft) && unchanged(remote)) {
    blocks = draft.blocks.map((block, i) =>
      decide(String(i), `第 ${i+1} 块`, base.blocks[i], block, remote.blocks[i]));
    block_ids = remote.block_ids;
  } else {
    conflicts.push({key:"layout", label:"内容块或顺序已变化，请核对完整正文", local:draft.blocks, saved:remote.blocks});
    const chosen = choices.layout === "local" ? draft : remote;
    blocks = chosen.blocks;
    block_ids = restoredIds(chosen, remote);
  }
  return {conflicts, value:structuredClone({...remote, title, blocks, block_ids})};
}

export function compareForm(conflicts, esc, markdown) {
  const text = value => Array.isArray(value)
    ? markdown({title:"正文",blocks:value}).split("\n").slice(2).join("\n")
    : typeof value === "string" ? value : markdown({title:"正文",blocks:[value]}).split("\n").slice(2).join("\n");
  const picture=graph=>graph ? `<div class="dc-picture">${drawingSVG(graph)}</div>` : "";
  return conflicts.map(({key, label, local, saved,previews}) =>
    `<fieldset class="dc-compare"><legend>${esc(label)}</legend>
      ${[["local","我的草稿", local],["saved","已保存内容",saved]].map(([which,name,item]) =>
        `<label><span><input type="radio" name="merge-${key}" value="${which}"> ${name}</span>
          <pre class="docs-preview">${esc(text(item) || "（空）")}</pre>
          ${picture(item?.drawing || (previews && conflicts.length<=4 && previews[which==="local"?0:1]))}</label>`).join("")}
    </fieldset>`).join("");
}

export function participants(people, self, esc) {
  const members = [...new Map(people.map(p => [p.id,p.name])).entries()];
  const names = members.map(([id,name]) => id === self ? name+"（我）" : name);
  return `<span class="dc-peers" title="${esc(names.join("、"))}" aria-label="${esc(names.join("、"))}">
    <i></i>${members.length} 人在线${members.length > 1 ?
      `<span class="dc-names">${esc(members.filter(([id]) => id !== self).map(([,name]) => name).join("、"))}</span>` : ""}
    </span>`;
}

function action(name, label, cls = "btn small", enabled = true, id = "") {
  return `<button type="button" data-dc="${name}" data-id="${id}" class="${cls}" ${enabled ? "" : "disabled"}>${label}</button>`;
}

// Keep an unsent note bound to the revision and destination visible when typing began.
function labelFor(row) {
  return row?.text || ({drawing:"画板",image:"图片",table:"表格"})[row?.type] || "";
}

export function noteTarget(doc, notes) {
  const thread = notes.reply && doc.comments.find(row => row.id === notes.reply);
  const block = thread ? thread.block_id : notes.block;
  const selected = block ? doc.blocks[doc.block_ids.indexOf(block)] : null;
  const selection = thread ? undefined : notes.selection;
  const text = block ? selected ? selection?.quote ?? labelFor(selected) : null : doc.title;
  return {version:doc.version, block, reply:notes.reply, revision:thread?.revision,selection,
    text:thread ? `回复 ${thread.author} · ${thread.text}` : block ? text ?? "原段已删除" : `整篇文档 · ${text}`};
}

export function changedTarget(doc, notes) {
  if (!notes.reply && notes.selection && !validSelection(doc,notes.block,notes.selection)) return true;
  const original = notes.origin;
  if (!original) return false;
  const current = noteTarget(doc, notes);
  return original.version !== current.version || original.block !== current.block ||
    original.reply !== current.reply || original.revision !== current.revision ||
    original.selection !== current.selection;
}

export function commentsPanel(doc, notes, {esc,time}) {
  const list = doc.comments || [];
  const editable = doc.can_edit;
  const selected = notes.reply && list.find(c => c.id === notes.reply);
  const messages = list.filter(c => !notes.unresolved || !c.resolved);
  const changed = changedTarget(doc, notes);
  const warning = !selected && notes.selection && !validSelection(doc,notes.block,notes.selection) ?
    '<div class="dc-panel-status" role="status">选中文字已变动，请重新选择文字或移除引用。</div>' :
    changed ? `<div class="dc-panel-status" role="status">
    <strong>文档版本或评论位置已更新</strong>
    <p class="dc-text">起草时 · v${esc(notes.origin.version)}　${esc(notes.origin.text)}</p>
    <p class="dc-text">当前 · v${esc(doc.version)}　${esc(noteTarget(doc,notes).text)}</p>
    ${action("confirm-anchor",`确认 v${esc(doc.version)} 的评论位置`,"btn small",
      selected ? !selected.resolved : !notes.block || doc.block_ids.includes(notes.block))}
    </div>` : "";
  const stamp = row => `<span class="dc-by"><b>${esc(row.author)}</b><time title="${esc(row.at)}">${esc(time(row.at))}</time></span>`;
  const content = row => `<p class="dc-text">${mentionContent(row,esc)}</p>`;
  const anchor = row => {
    if (!row.block_id) return `<span class="docs-muted">整篇文档 · v${esc(row.version)}</span>`;
    const index = doc.block_ids.indexOf(row.block_id);
    const status = {changed:" · 已改动",deleted:" · 已移除",relocated:" · 已重新定位",orphan:" · 原文已变动，无法定位"}[row.anchor] || "";
    const label = `v${esc(row.version)}${status}　${esc(row.quote || "空段落")}`;
    if (row.selection && validSelection(doc,row.block_id,row.selection))
      return `<button type="button" class="dc-quote dm-quote" data-dm="locate" data-thread="${esc(row.id)}" title="定位引用文字">${label}</button>`;
    return index < 0 || row.anchor === "orphan" || row.selection ? `<div class="dc-quote">${label}</div>` :
      action("locate", label, "dc-quote", true, index);
  };
  return `<div class="dc-filter docs-row between"><strong>${list.filter(c => !c.resolved).length} 条未解决</strong>
      <label><input type="checkbox" class="dc-unresolved" ${notes.unresolved ? "checked" : ""}> 仅看未解决</label></div>
    ${editable ? `<div class="dc-compose-box">
      ${selected ? `<div class="docs-row between"><strong>回复 ${esc(selected.author)}</strong>${action("cancel","取消回复","dc-link")}</div>` :
      notes.selection ? `<div class="dm-selection"><span class="dc-quote">${esc(notes.selection.quote)}</span>
        <button type="button" class="dc-link" data-dm="drop" aria-label="移除引用" title="移除引用">×</button></div>` :
      `<select aria-label="评论位置" class="dc-anchor">
        ${notes.block && !doc.block_ids.includes(notes.block) ? '<option selected disabled>原段已删除，请选择评论位置</option>' : ""}
        <option value="">整篇文档</option>
        ${doc.block_ids.map((id,i) => id ? `<option value="${esc(id)}" ${notes.block === id ? "selected" : ""}>
        第 ${i+1} 块 · ${esc(Array.from(labelFor(doc.blocks[i])).slice(0,24).join("") || "空段落")}</option>` : "").join("")}</select>`}
      ${warning}<textarea rows="2" class="dc-compose" aria-label="评论内容" maxlength="1000" placeholder="${selected ? "写下回复" : "写下意见"}，输入 @ 提醒成员…">${esc(notes.text)}</textarea>
      ${mentionControls(notes,esc)}
      <div class="docs-row between"><div class="docs-row"><button type="button" class="dm-at" data-dm="mention" aria-label="提醒成员" title="提醒成员">@</button><span class="docs-muted">Ctrl / ⌘ + Enter</span></div>
        ${action("post",selected ? "发送回复" : "发表评论","btn small primary",!changed && !!notes.text.trim())}</div>
      </div>` : ""}
    <div class="dc-threads">${messages.map(row =>
      `<article data-thread="${esc(row.id)}" class="dc-thread${row.resolved ? " dc-resolved" : ""}${notes.currentThread === row.id ? " dm-current" : ""}">
        ${stamp(row)}${anchor(row)}${content(row)}
        ${row.replies.map(reply => `<div class="dc-reply">${stamp(reply)}${content(reply)}</div>`).join("")}
        <div class="docs-row between"><span class="${row.resolved ? "dc-success" : "docs-muted"}">${row.resolved ? "✓ 已解决" : ""}</span>
        ${editable ? `<div class="docs-row">${row.resolved
          ? action("reopen", "重新打开", "dc-link", true,esc(row.id))
          : action("reply","回复","dc-link",true,esc(row.id)) + action("resolve","解决","dc-link",true,esc(row.id))}</div>` : ""}
        </div>
      </article>`).join("") || `<p class="dc-empty">${notes.unresolved ? "没有待处理的意见" :
        editable ? "选中正文中的文字，点击「评论」即可引用原文。" : "暂无评论"}</p>`}</div>`;
}

export function reviewPanel(doc, {esc,time}, historical = false) {
  const review = doc.review || {};
  const {analysis,approved_by:by,approved_at:at,target,reason} = review;
  const unresolved = (doc.comments || []).filter(row => !row.resolved).length;
  const canAct = doc.can_edit && !historical;
  const status = target && (by || target.status === "confirmed") ? (target.status === "confirmed" ? "需求已确认" : "需求待确认") :
    by ? "评审已通过" : analysis ? "待独立评审" : "待分析";
  const drawings = new Map();
  const rules = (analysis?.rules || []).filter(rule => {
    const graph = doc.blocks?.[rule.block-1];
    if (!graph?.drawing) return true;
    if (!drawings.has(rule.block)) {
      const {nodes,edges} = graph.drawing;
      drawings.set(rule.block, {block:rule.block,text:(graph.text || "画板")+" · "+nodes.length+" 个图形，"+edges.length+" 条连线"});
    }
    return false;
  });
  const details = [
    ["rules","业务规则"],["drawings","图示依据"],["scenarios","验收场景"],["questions","待澄清 · AI 建议"],["tasks","跨仓分工 · AI 建议"],
  ].map(([key,label]) => {
    const rows = key === "rules" ? rules : key === "drawings" ? [...drawings.values()] : analysis?.[key] || [];
    return rows.length ? `<section class="dc-findings"><h3>${label}<span>${rows.length}</span></h3>${rows.map(row => {
      const tags = row.id ? row.repo : row.scenarios?.join(" · ");
      const line = row.line ? ` · 第 ${esc(row.line)} 行` : "";
      const anchor = `<span>${esc(row.id || row.repo || "")} <small>第 ${esc(row.block)} 块${line} ↗</small></span>`;
      const quote = row.excerpt ? `<em class="docs-muted">原文「${esc(row.excerpt)}」</em>` : "";
      const links = tags ? `<small class="dc-links">${esc(tags)}</small>` : "";
      return action("locate",anchor + esc(row.text) + quote + links,"dc-finding",true,esc(row.block - 1));
    }).join("")}</section>` : "";
  }).join("");
  return `<div class="dc-stage">
      <div class="docs-row between"><strong>${status}</strong><span class="docs-muted">文档 v${esc(doc.version)}</span></div>
      ${analysis ? `<span class="docs-muted">本机 Qwen · ${esc(analysis.model_name)}</span>
        <p class="docs-muted">AI 建议仅供核对，转入需求时不会自动采纳。</p>` :
        `<p>使用本机 Qwen 梳理规则、验收场景和跨仓分工。分析结果由团队核对。</p>`}
      ${by ? `<span class="dc-success">✓ ${esc(by)} · ${esc(time(at))}</span>` : ""}
      ${!historical && unresolved ? action("comments",`尚有 ${unresolved} 条意见未解决 →`,"dc-link") : ""}
      ${!historical && reason && !by && !(unresolved && analysis) ? `<p class="docs-muted">${esc(reason)}</p>` : ""}
      ${canAct && by && (!target || review.can_transfer) ? '<p class="docs-muted">正文将转入本项目的需求草稿，需另行确认。评论留在文档中。</p>' : ""}
      <div class="docs-row">${target ? action("target",`查看需求 v${esc(target.version)} →`) : ""}
        ${canAct ? [
          !analysis || review.can_analyze && !by ? action("analyze", analysis ? "重新分析" : "开始分析",analysis ? "btn small" : "btn small primary",review.can_analyze === true) : "",
          analysis && !by ? action("approve","通过评审","btn small primary",review.can_approve === true) : "",
          by && (!target || review.can_transfer) ? action("convert", target ? "更新评审记录" : "转入需求","btn small primary",review.can_transfer === true) : "",
        ].join("") : ""}</div>
    </div>${details}`;
}
