// The persisted model is plain text and UTF-16 ranges. HTML is a display projection only.
const tools = {
  bold:["strong","加粗","B","**"], italic:["em","斜体","I","*"], underline:["u","下划线","U","<u>","</u>"],
  strike:["s","删除线","S","~~"], highlight:["mark","高亮","A","<mark>","</mark>"], code:["code","行内代码","‹›","`"],
};
const commands = [
  ["paragraph","正文","¶"],["heading1","一级标题","H1"],["heading2","二级标题","H2"],
  ["heading3","三级标题","H3"],["bullet","无序列表","•"],["ordered","有序列表","1."],
  ["todo","待办事项","☑"],["quote","引用","❝"],["code","代码块","‹›"],["table","表格","⊞","bg"],["image","图片","▧","tp"],
  ["drawing","画板","✎","hb","画图"],["mind","思维导图","⌘","swdt"],["flow","流程图","⇢","lct"],
];
const shortcuts = new Map(Object.entries({"#":"heading1","##":"heading2","###":"heading3","-":"bullet","*":"bullet",
  "1.":"ordered","[]":"todo","[ ]":"todo","- [ ]":"todo",">":"quote","```":"code"}));
const escapeText = value => value.replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;");
const isBoundary = (text,i) => Number.isInteger(i) && i >= 0 && i <= text.length &&
  !(i > 0 && /[\ud800-\udbff]/.test(text[i-1]) && /[\udc00-\udfff]/.test(text[i] || ""));

function normalized(row) {
  if (row.type === "code" || !row.marks?.length) return [];
  const result = [];
  for (const kind of Object.keys(tools)) {
    const ranges = row.marks.filter(m => m.kind === kind && isBoundary(row.text,m.start) &&
      isBoundary(row.text,m.end) && m.end > m.start).sort((a,b) => a.start-b.start);
    for (const {start,end} of ranges) {
      const prev = result.at(-1);
      if (prev?.kind === kind && prev.end >= start) prev.end = Math.max(prev.end,end);
      else result.push({start,end,kind});
    }
  }
  return result.sort((a,b) => a.start-b.start || b.end-a.end);
}

function withMarks(row,text,marks) {
  const result = {...row,text,marks};
  result.marks = normalized(result);
  if (!result.marks.length) delete result.marks;
  return result;
}

export function sliceRich(row,start,end=row.text.length) {
  return withMarks(row,row.text.slice(start,end),(row.marks || []).map(m =>
    ({...m,start:Math.max(0,m.start-start),end:Math.min(end,m.end)-start})));
}

export function spliceRich(row,start,end,text) {
  const shift = text.length - (end-start);
  const marks = (row.marks || []).map(m => {
    if (m.end <= start) return m;
    if (m.start >= end) return {...m,start:m.start+shift,end:m.end+shift};
    return {...m,start:Math.min(m.start,start),end:Math.max(start+text.length,m.end+shift)};
  });
  return withMarks(row,row.text.slice(0,start)+text+row.text.slice(end),marks);
}

function pasteLine(text) {
  const header = /^(#{1,3})[ \t]/.exec(text);
  if (header) return {type:"heading"+header[1].length,text:text.slice(header[0].length)};
  const task = /^(?:[-*+][ \t])?\[([ xX])\](?:[ \t]|$)/.exec(text);
  if (task) return {type:"todo",checked:task[1] !== " ",text:text.slice(task[0].length)};
  const list = /^([-*+]|\d+[.)]|>)[ \t]/.exec(text);
  if (list) return {type:list[1] === ">" ? "quote" : list[1].length > 1 ? "ordered" : "bullet",
    text:text.slice(list[0].length)};
  return {type:"paragraph",text};
}

// Keep both original fragments intact. The server counts Unicode code points,
// whereas marks and DOM selections are indexed in UTF-16 code units.
export function pasteRichBlocks(row,start,end,text) {
  if (!text || row.type === "code") return null;
  text = text.replace(/\r\n?/g,"\n");
  if (!isBoundary(row.text,start)) start++;
  if (!isBoundary(row.text,end)) end++;
  const left = sliceRich(row,0,start), right = sliceRich(row,end);
  const lines = text.split("\n");
  if (lines.length === 1 && Array.from(left.text+text+right.text).length <= 2000) return null;
  const rows = [];
  for (let i=0;i<lines.length;i++) {
    const first = i === 0, last = i === lines.length-1;
    const prefix = first ? left.text : "", suffix = last ? right.text : "";
    const content = prefix || lines.length === 1 ? {...left,text:prefix+lines[i]} : pasteLine(lines[i]);
    if (first && content.type === "paragraph" && !start && !end) {
      content.type = row.type;
      if (row.type === "todo") content.checked = row.checked;
    }
    const marks = [...(first ? left.marks || [] : [])];
    if (last) for (const m of right.marks || []) {
      marks.push({...m,start:m.start+content.text.length,end:m.end+content.text.length});
    }
    const value = withMarks(content,content.text+suffix,marks);
    const chars = Array.from(value.text);
    // The unsaved source itself may already exceed the per-block limit.
    const tail = Math.min(2000,Array.from(suffix).length);
    let offset = 0;
    for (let j=0;j<chars.length-2000;) {
      const next = Math.min(j+2000,chars.length-tail);
      const cut = offset+chars.slice(j,next).join("").length;
      rows.push(sliceRich(value,offset,cut));
      offset = cut;
      j = next;
      value.type = "paragraph";
      delete value.checked;
    }
    rows.push(sliceRich(value,offset));
  }
  return {rows,caret:Math.max(0,rows.at(-1).text.length-right.text.length)};
}

export function toggleRich(row,start,end,kind) {
  if (!Object.hasOwn(tools,kind) || row.type === "code" || start >= end ||
      !isBoundary(row.text,start) || !isBoundary(row.text,end)) return row;
  const marks = normalized(row);
  const covered = marks.find(m => m.kind === kind && m.start <= start && m.end >= end);
  const next = covered
    ? [...marks.filter(m => m !== covered),{kind,start:covered.start,end:start},{kind,start:end,end:covered.end}]
    : [...marks,{kind,start,end}];
  const result = withMarks(row,row.text,next);
  return result.marks?.length > 256 ? row : result;
}

// Split at range boundaries; reopen crossing styles to keep the projection properly nested.
function project(row,esc,markdown=false) {
  const marks = normalized(row);
  if (!marks.length) return esc(row.text);
  const points = [...new Set([0,row.text.length,...marks.flatMap(m => [m.start,m.end])])].sort((a,b) => a-b);
  let output = "", open = [];
  for (let i=0;i<points.length;i++) {
    const pos = points[i];
    const active = marks.filter(m => m.start <= pos && pos < m.end).map(m => m.kind);
    let same = 0;
    while (same < active.length && open[same] === active[same]) same++;
    for (const name of open.slice(same).reverse()) {
      const [tag,,,prefix,suffix] = tools[name];
      output += markdown ? suffix || prefix : "</"+tag+">";
    }
    for (const name of active.slice(same)) {
      const [tag,,,prefix] = tools[name];
      output += markdown ? prefix : "<"+tag+' data-rt="'+name+'">';
    }
    open = active;
    output += esc(row.text.slice(pos,points[i+1]));
  }
  return output;
}

// Chromium otherwise inserts the next character *before* a trailing newline.
// A trailing <br> provides a caret stop without changing textContent or offsets.
function editorHTML(row,esc) {
  return project(row,esc) + (row.text.endsWith("\n") ? "<br>" : "");
}

export function formattedText(row) {
  return project(row,text => text,true);
}

export function richField(row,index,editable,esc,placeholder="") {
  const caption = commands.find(([kind]) => row.type === kind)?.[1] || "正文";
  return '<div class="docs-text" role="textbox" aria-multiline="true" aria-readonly="'+!editable+
    '" aria-label="第 '+(index+1)+' 块 · '+caption+'" contenteditable="'+!!editable+
    '" data-placeholder="'+esc(editable ? placeholder : "")+'">'+editorHTML(row,esc)+'</div>';
}

export function selectionRich(field) {
  if (field.tagName === "TEXTAREA") return [field.selectionStart,field.selectionEnd];
  const selection = field.ownerDocument.getSelection();
  if (!selection?.rangeCount) return [0,0];
  const range = selection.getRangeAt(0);
  if (!field.contains(range.commonAncestorContainer)) return [0,0];
  const prefix = range.cloneRange();
  prefix.selectNodeContents(field);
  prefix.setEnd(range.startContainer,range.startOffset);
  const start = prefix.toString().length;
  return [start,start+range.toString().length];
}

export function focusRich(field,start=0,end=start) {
  field.focus({preventScroll:true});
  if (field.tagName === "TEXTAREA") return field.setSelectionRange(start,end);
  const doc = field.ownerDocument;
  function point(pos) {
    const nodes = doc.createTreeWalker(field,NodeFilter.SHOW_TEXT);
    let last;
    while (nodes.nextNode()) {
      last = nodes.currentNode;
      if (pos <= last.length) return [last,Math.max(0,pos)];
      pos -= last.length;
    }
    return last ? [last,last.length] : [field,0];
  }
  const range = doc.createRange();
  range.setStart(...point(start));
  range.setEnd(...point(end));
  const selection = doc.getSelection();
  selection.removeAllRanges();
  selection.addRange(range);
}

// Never deserialize HTML supplied by a user. Native editing keeps only our own mark names.
function readField(field,row) {
  let text = "";
  const marks = [];
  function read(node) {
    if (node.nodeType === Node.TEXT_NODE) {
      text += node.data;
      return;
    }
    if (node !== field && node.previousSibling && ["DIV","P"].includes(node.nodeName)) text += "\n";
    const start = text.length;
    for (const child of node.childNodes) read(child);
    const kind = node.dataset?.rt;
    if (kind && Object.hasOwn(tools,kind)) marks.push({kind,start,end:text.length});
  }
  read(field);
  return withMarks(row,text,marks);
}

export function bindRichText(root,{getRow,onInput,onSplit,onMerge,onChangeType,onAddDrawing,onPasteBlocks,onInsert,canEdit,
                                  onComment,canComment}) {
  const document = root.ownerDocument;
  const win = document.defaultView;
  const controller = new AbortController();
  const listen = (node,event,handler,capture=false) =>
    node.addEventListener(event,handler,{signal:controller.signal,capture});
  const fieldOf = el => el?.closest?.(".docs-text[contenteditable]");
  const indexOf = field => Number(field.closest(".docs-block").dataset.index);
  const rowOf = field => getRow(indexOf(field));
  const valid = field => field?.isContentEditable && root.contains(field) && canEdit(indexOf(field));
  let composing = false;
  let slash, selected, cursor = 0;
  const bubble = document.createElement("div");
  bubble.className = "rt-popup";
  bubble.hidden = true;
  bubble.setAttribute("role","toolbar");
  document.body.append(bubble);
  const hide = () => {bubble.hidden = true; selected = slash = null;};
  function commit(field,row,range) {
    const i = indexOf(field);
    if (range) {
      field.innerHTML = editorHTML(row,escapeText);
      focusRich(field,...range);
    }
    onInput(i,row);
  }
  function position(field,above) {
    const range = document.getSelection()?.rangeCount && document.getSelection().getRangeAt(0);
    let rect = range && range.getBoundingClientRect();
    if (!rect?.height) rect = field.getBoundingClientRect();
    bubble.hidden = false;
    const width = bubble.offsetWidth, height = bubble.offsetHeight;
    const up = above ? rect.top > height+12 : win.innerHeight-rect.bottom < height+12 && rect.top > height+12;
    const left = rect.left+(above ? (rect.width-width)/2 : 0);
    bubble.style.left = Math.max(8,Math.min(left,win.innerWidth-width-8))+"px";
    bubble.style.top = Math.max(8,Math.min(up ? rect.top-height-7 : rect.bottom+7,win.innerHeight-height-8))+"px";
  }
  function showStyles() {
    const field = fieldOf(document.activeElement);
    if (!valid(field) || composing) return hide();
    const [start,end] = selectionRich(field);
    if (slash && slash.field === field && start === end && slash.end === end) return;
    const code = rowOf(field).type === "code";
    const comment = onComment && canComment?.() && rowOf(field).text.slice(start,end).trim();
    if (start === end || code && !comment) return hide();
    slash = null;
    selected = {field,start,end};
    const marks = normalized(rowOf(field));
    bubble.className = "rt-popup rt-styles";
    bubble.setAttribute("aria-label","选区格式");
    bubble.innerHTML = code ? "" : Object.entries(tools).map(([kind,[tag,label,icon]]) => {
      const active = marks.some(m => m.kind === kind && m.start <= start && m.end >= end);
      return '<button type="button" data-style="'+kind+'" title="'+label+'" aria-label="'+label+
        '" aria-pressed="'+active+'"><'+tag+'>'+icon+'</'+tag+'></button>';
    }).join("");
    if (comment) bubble.insertAdjacentHTML("beforeend",
      '<button type="button" data-comment-selection title="评论选区（Ctrl / ⌘ + Alt + M）">评论</button>');
    position(field,true);
  }
  function style({field,start,end},kind) {
    if (!valid(field) || start === end) return;
    const row = rowOf(field);
    const next = toggleRich(row,start,end,kind);
    if (next === row) return;
    commit(field,next,[start,end]);
    showStyles();
  }
  function suggest(field) {
    const [start,end] = selectionRich(field);
    const row = rowOf(field);
    const match = row.text.slice(0,start).match(/(?:^|\s)(\/[^\s/]{0,10})$/u);
    if (row.type === "code" || !match || start !== end) return hide();
    const query = match[1].slice(1).toLowerCase();
    const items = commands.filter(parts => parts.some(s => s.toLowerCase().includes(query)));
    if (!items.length) return hide();
    selected = null;
    cursor = 0;
    slash = {field,items,start:start-match[1].length,end};
    bubble.className = "rt-popup rt-commands";
    bubble.setAttribute("aria-label","插入内容");
    bubble.innerHTML = items.map(([type,label,icon],i) =>
      '<button type="button" data-command="'+type+'" aria-pressed="'+(i===0)+'"><span>'+icon+'</span>'+label+'</button>').join("");
    bubble.scrollTop = 0;
    position(field,false);
  }
  function change(field,type,start,end) {
    const i = indexOf(field);
    const row = spliceRich(rowOf(field),start,end,"");
    if (type === "code") delete row.marks;
    hide();
    commit(field,row,[start]);
    if (onInsert && ["drawing","mind","flow","table","image"].includes(type)) onInsert(i,type);
    else if (type === "drawing") onAddDrawing(i);
    else onChangeType(i,type);
  }
  function insert(field,text) {
    const [start,end] = selectionRich(field);
    hide();
    commit(field,spliceRich(rowOf(field),start,end,text),[start+text.length]);
  }
  listen(bubble,"mousedown",event => event.preventDefault());
  listen(bubble,"click",event => {
    const button = event.target.closest("button");
    if (!button) return;
    if (selected && button.hasAttribute("data-comment-selection")) {
      const {field,start,end} = selected;
      hide();
      if (valid(field) && canComment()) onComment(indexOf(field),start,end);
    } else if (selected) style(selected,button.dataset.style);
    else if (slash && valid(slash.field)) change(slash.field,button.dataset.command,slash.start,slash.end);
  });
  listen(document,"selectionchange",showStyles);
  listen(document,"pointerdown",event => {if (!bubble.contains(event.target)) hide();},true);
  function reposition() {
    const field = (slash || selected)?.field;
    if (field && valid(field)) position(field,!!selected);
    else hide();
  }
  listen(document,"scroll",reposition,true);
  listen(win,"resize",reposition);

  function bind(name,fn) {
    listen(root,name,event => {
      const field = fieldOf(event.target);
      if (valid(field)) fn(event,field);
    });
  }
  bind("compositionstart",() => {composing = true; hide();});
  bind("compositionend",(event,field) => {
    composing = false;
    commit(field,readField(field,rowOf(field)));
    suggest(field);
  });
  bind("input",(event,field) => {
    if (composing || event.isComposing) return;
    const before = rowOf(field);
    const row = readField(field,before);
    if ((row.marks?.length || 0) > 256) {
      field.innerHTML = editorHTML(before,escapeText);
      return focusRich(field,before.text.length);
    }
    const nativeLines = field.querySelector("div,p");
    commit(field,row,nativeLines ? [row.text.length] : null);
    suggest(field);
  });
  bind("paste",(event,field) => {
    event.preventDefault();
    const text = event.clipboardData?.getData("text/plain")?.replace(/\r\n?/g,"\n");
    if (!text) return;
    const pasted = onPasteBlocks && pasteRichBlocks(rowOf(field),...selectionRich(field),text);
    if (!pasted) return insert(field,text);
    hide();
    onPasteBlocks(indexOf(field),pasted.rows,pasted.caret);
  });
  bind("drop",event => event.preventDefault());
  bind("beforeinput",(event,field) => {
    if (composing || event.isComposing) return;
    const type = event.inputType;
    if (type === "insertParagraph" || type === "insertLineBreak") {
      event.preventDefault();
      if (type === "insertLineBreak" || rowOf(field).type === "code") insert(field,"\n");
      else onSplit(indexOf(field),...selectionRich(field));
    }
    if (type?.startsWith("format")) {
      event.preventDefault();
      const [start,end] = selectionRich(field);
      style({field,start,end},type.slice(6).toLowerCase());
    }
  });
  bind("keydown",(event,field) => {
    if (composing || event.isComposing || event.keyCode === 229 || event.defaultPrevented) return;
    const mod = event.metaKey || event.ctrlKey;
    const key = event.key;
    const [start,end] = selectionRich(field);
    if (key === "Escape") return hide();
    if (mod && event.altKey && event.code === "KeyM" && start !== end && onComment && canComment?.()) {
      event.preventDefault();
      hide();
      return onComment(indexOf(field),start,end);
    }
    if (slash?.field === field && ["ArrowDown","ArrowUp","Enter","Tab"].includes(key)) {
      event.preventDefault();
      if (key === "Enter" || key === "Tab") return change(field,slash.items[cursor][0],slash.start,slash.end);
      cursor = (cursor+(key === "ArrowDown" ? 1 : -1)+slash.items.length)%slash.items.length;
      [...bubble.children].forEach((btn,i) => btn.setAttribute("aria-pressed",String(i===cursor)));
      bubble.children[cursor].scrollIntoView({block:"nearest"});
      return;
    }
    if (mod && !event.altKey) {
      const kind = {b:"bold",i:"italic",u:"underline"}[key.toLowerCase()];
      if (kind) {
        event.preventDefault();
        return style({field,start,end},kind);
      }
    }
    if (key === "Enter") {
      event.preventDefault();
      hide();
      if (event.shiftKey || rowOf(field).type === "code" && !mod) insert(field,"\n");
      else onSplit(indexOf(field),start,end);
    } else if (key === "Backspace" && !end && (indexOf(field) || rowOf(field).type !== "paragraph")) {
      event.preventDefault();
      hide();
      onMerge(indexOf(field));
    } else if (key === " " && start === end && rowOf(field).type !== "code") {
      const type = shortcuts.get(rowOf(field).text.slice(0,start));
      if (type) {
        event.preventDefault();
        change(field,type,0,start);
      }
    }
  });
  return () => {controller.abort(); bubble.remove();};
}
