// Tools are local to the editor. All labels and icon paths below are fixed strings.
const paths = {
  voice:"M9 5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0z M5 10v1a7 7 0 0 0 14 0v-1 M12 18v4 M9 22h6",
  add:"M12 5v14M5 12h14",
  table:"M3 5h18v14H3z M3 10h18M3 15h18M9 5v14M15 5v14",
  image:"M3 4h18v16H3z M3 16l5-5 5 5 3-3 5 5 M16 9a1.5 1.5 0 1 1 .01 0",
  drawing:"M3 3h7v7H3z M14 14h7v7h-7z M10 6.5h7.5V14 M14 6.5l-2 0",
  mind:"M4 10h6v4H4z M15 3h6v4h-6z M15 17h6v4h-6z M10 12h2V5h3 M12 12v7h3",
  flow:"M3 10h6v5H3z M9 12.5h6 M15 12l3-4 4 4-4 4z M18 8V3h-6",
  page:"M5 3h10l4 4v14H5z M14 3v5h5M8 12h8M8 16h5",
  focus:"M9 4H4v5 M15 4h5v5 M4 15v5h5 M20 15v5h-5",
  unfocus:"M4 9h5V4 M20 9h-5V4 M9 20v-5H4 M15 20v-5h5",
  history:"M3 5v5h5 M3.6 10A9 9 0 1 1 5 18 M12 7v5l3 2",
  undo:"M9 5l-6 6 6 6 M3 11h11q7 0 7 7",
  redo:"M15 5l6 6-6 6 M21 11H10q-7 0-7 7",
  bullet:"M9 6h12M9 12h12M9 18h12 M3 6h1M3 12h1M3 18h1",
  ordered:"M9 6h12M9 12h12M9 18h12M3 5l1-1v5M3 14q3-2 2 1l-2 3h3",
  todo:"M5 4h14q1 0 1 1v14q0 1-1 1H5q-1 0-1-1V5q0-1 1-1M8 12l3 3 5-6",
  quote:"M5 6v12 M10 7h10M10 12h7M10 17h10",
  code:"M7 7l-5 5 5 5 M17 7l5 5-5 5 M14 4l-4 16",
  more:"M5 12h.6 M12 12h.6 M19 12h.6",
  template:"M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  sidebar:"M3 4h18v16H3zM9 4v16", search:"M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0 M15 15l6 6",
};
export const icon = key => `<svg aria-hidden="true" focusable="false" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="${key==="more" ? 3.4 : 1.7}"><path d="${paths[key]}"/></svg>`;

const tools = {table:"表格",image:"图片",drawing:"画板",flow:"流程图",mind:"思维导图"};
export function smallAction(key,name) {
  return `<button type="button" class="docs-tool" data-doc="${key}" title="${name}" aria-label="${name}">${icon(key)}</button>`;
}
export function toolStrip(types) {
  return `<div class="docs-toolbar" role="group" aria-label="编辑当前内容块">
    <button type="button" data-doc="voice" class="docs-tool" title="语音录入" aria-label="语音录入" aria-controls="voice-input" aria-expanded="false">${icon("voice")}<span>语音</span></button><i></i>
    ${smallAction("undo","撤销")}${smallAction("redo","重做")}<i></i>
    ${Object.entries(types).map(([key,title],n) =>
      `<button type="button" class="docs-tool" aria-label="${title}" data-edit="${key}" title="${title} · Ctrl/⌘ + Alt + ${n}">${paths[key] ? icon(key) : n ? "H"+n : title}</button>`).join("")}
    <i></i>${["table","image","drawing"].map(key => `<button type="button" class="docs-tool doc-insert" data-doc="${key}" aria-label="${tools[key]}" title="插入${tools[key]}">${icon(key)}<span>${tools[key]}</span></button>`).join("")}
    <i></i><button class="docs-tool" data-more-block aria-label="当前段落操作" title="当前段落操作">${icon("more")}</button>
  </div>`;
}
export function insertChoices(types) {
  return `<div class="doc-choice-group">${Object.entries(tools).map(([kind,label]) =>
    `<button data-insert="${kind}">${icon(kind)}${label}</button>`).join("")}</div>
    <div class="doc-choice-group">${Object.entries(types).map(([kind,label],i) =>
      `<button data-insert="${kind}">${paths[kind] ? icon(kind) : `<b>${i ? "H"+i : "¶"}</b>`}${label}</button>`).join("")}</div>`;
}

export const starter = () => `<div class="doc-starter" aria-label="快捷插入">
  ${Object.entries(tools).map(([kind,label])=>`<button data-insert="${kind}">${icon(kind)}${label}</button>`).join("")}
  <button data-doc="templates">${icon("template")}使用模板</button></div>`;

export function paragraphMenu(canComment) {
  return `<div class="doc-choice-group">${[
    ["add","下方新建段落"],["duplicate","复制此块"],["up","上移"],["down","下移"],
    ...(canComment ? [["link","复制此块链接"],["comment","评论此块"]] : []),["remove","删除此块"],
  ].map(([key,title])=>`<button type="button" data-block-op="${key}">${title}</button>`).join("")}</div>`;
}

export function showTools(host, anchor, html, label) {
  host.setAttribute("aria-label",label);
  host.innerHTML = html;
  host.hidden = false;
  const r = anchor.getBoundingClientRect();
  const top = r.bottom+6+host.offsetHeight > innerHeight-8 ? Math.max(8,r.top-host.offsetHeight-6) : r.bottom+6;
  host.style.top = top+"px";
  host.style.left = Math.max(8,Math.min(r.left,innerWidth-8-host.offsetWidth))+"px";
}
