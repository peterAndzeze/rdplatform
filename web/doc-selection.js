import {focusRich, selectionRich, sliceRich, spliceRich, pasteRichBlocks} from "./rich-text.js";

const eligible = row => row && ["paragraph","heading1","heading2","heading3","ordered","bullet","quote","todo"].includes(row.type);
function boundary(text,offset) {
  offset = Math.max(0,Math.min(offset,text.length));
  return offset && /[\udc00-\udfff]/.test(text[offset]) ? offset-1 : offset;
}

// Only consecutive text blocks may be replaced. Preserve rich ranges on both
// sides without carrying editor HTML, comments or object blocks into the paste.
export function editSelection(blocks,start,end,insert="") {
  if (blocks.length < 2 || !blocks.every(eligible)) throw Error("请选择连续的文本段落");
  const left = sliceRich(blocks[0],0,boundary(blocks[0].text,start));
  const right = sliceRich(blocks.at(-1),boundary(blocks.at(-1).text,end));
  const marks = [...(left.marks || []),...(right.marks || []).map(m => ({
    ...m,start:m.start+left.text.length,end:m.end+left.text.length,
  }))];
  const joined = {...(!left.text && right.text ? right : left),text:left.text+right.text};
  if (marks.length) joined.marks = marks;
  const pos = left.text.length;
  const result = pasteRichBlocks(joined,pos,pos,insert) ||
    {rows:[spliceRich(joined,pos,pos,insert)],caret:pos+insert.length};
  if (result.rows.some(row => Array.from(row.text).length>2000 || row.marks?.length>256))
    throw Error("合并后的段落太长或格式过多，请缩短选区两端的文字");
  return result;
}

export function bindSelection(root,{getRow,canEdit,onReplace,notify}) {
  const doc = root.ownerDocument, win = doc.defaultView;
  const highlights = win.CSS?.highlights, name = "doc-selection";
  if (!highlights || !win.Highlight) return ()=>{};
  const controller = new AbortController();
  const listen = (type,handler) => doc.addEventListener(type,handler,{capture:true,signal:controller.signal});
  const fieldAt = i => root.querySelector(`.docs-block[data-index="${i}"] .docs-text[contenteditable]`);
  const available = i => fieldAt(i) && eligible(getRow(i));
  const index = field => Number(field.closest(".docs-block").dataset.index);
  const match = node => {
    const field = node.closest?.(".docs-text[contenteditable]");
    return field && root.contains(field) && eligible(getRow(index(field))) ? field : null;
  };
  let drag, current, emptySelection;
  function clear() {
    emptySelection = null;
    if (current) highlights.delete(name);
    current = null;
  }
  function active() {
    if (current && (!root.contains(current.field) || doc.activeElement !== current.field)) clear();
    return current;
  }
  function point(field,n) {
    const tree = doc.createTreeWalker(field,win.NodeFilter.SHOW_TEXT);
    while (tree.nextNode()) {
      const part = tree.currentNode;
      if (n <= part.length) return [part,n];
      n -= part.length;
    }
    return [field,field.childNodes.length];
  }
  function offsetAt(field,x,y) {
    const rect = field.getBoundingClientRect();
    if (y < rect.top) return 0;
    if (y > rect.bottom) return field.textContent.length;
    const px = Math.max(rect.left+1,Math.min(rect.right-1,x));
    const caret = doc.caretPositionFromPoint?.(px,y);
    const range = doc.createRange();
    if (caret) range.setStart(caret.offsetNode,caret.offset);
    else {
      const fallback = doc.caretRangeFromPoint?.(px,y);
      if (!fallback) return 0;
      range.setStart(fallback.startContainer,fallback.startOffset);
    }
    if (!field.contains(range.startContainer)) return px < rect.left+rect.width/2 ? 0 : field.textContent.length;
    range.collapse(true);
    range.setStart(field,0);
    return range.toString().length;
  }
  function select(anchor,head) {
    const first = Math.min(anchor.i,head.i), last = Math.max(anchor.i,head.i);
    const field = fieldAt(anchor.i);
    if (first === last) {
      clear();
      focusRich(field,Math.min(anchor.pos,head.pos),Math.max(anchor.pos,head.pos));
      return;
    }
    const ranges = [], parts = [];
    const [start,end] = first === anchor.i ? [anchor.pos,head.pos] : [head.pos,anchor.pos];
    for (let i=first; i<=last; i++) {
      const node = fieldAt(i);
      if (!node || !eligible(getRow(i))) return;
      const from = i===first ? start : 0, to = i===last ? end : node.textContent.length;
      const range = doc.createRange();
      range.setStart(...point(node,from));
      range.setEnd(...point(node,to));
      ranges.push(range);
      parts.push(node.textContent.slice(from,to));
    }
    focusRich(field,anchor.pos);
    current = {anchor,head,first,last,start,end,field,text:parts.join("\n")};
    highlights.set(name,new win.Highlight(...ranges));
  }
  function replace(text) {
    const {first,last,start,end} = current;
    if (!canEdit(first) || !onReplace) return;
    const blocks = Array.from({length:last-first+1},(_,k)=>getRow(first+k));
    try {
      const {rows,caret} = editSelection(blocks,start,end,text);
      if (onReplace(first,last,rows,caret)!==false) clear();
    } catch(error) { notify(error.message,true); }
  }

  listen("mousedown",event=>{
    clear();
    drag = null;
    const field = match(event.target);
    if (field && event.button === 0 && !event.shiftKey && field.isContentEditable) {
      drag = {i:index(field),pos:offsetAt(field,event.clientX,event.clientY),field};
    }
  });
  listen("mouseup",()=>{drag=null;});
  listen("mousemove",event=>{
    if (!drag) return;
    if (!(event.buttons & 1) || !root.contains(drag.field)) {drag=null;return;}
    const {clientX:x,clientY:y} = event;
    let i = drag.i, rect = drag.field.getBoundingClientRect();
    const step = y<rect.top ? -1 : 1;
    while (step<0 ? y<rect.top : y>rect.bottom) {
      if (!available(i+step)) break;
      const next = fieldAt(i+step).getBoundingClientRect();
      if (step<0 ? y>next.bottom : y<next.top) break;
      rect = next;
      i += step;
    }
    if (i===drag.i && !current) return;
    event.preventDefault();
    select(drag,{i,pos:offsetAt(fieldAt(i),x,y)});
  });

  listen("keydown",event=>{
    const field = match(event.target);
    if (!field || !field.isContentEditable || event.isComposing || event.keyCode===229) return;
    const i = index(field), mod = event.ctrlKey || event.metaKey;
    const [start,end] = selectionRich(field);
    const key = event.key;
    const range = active();
    if (mod && !event.shiftKey && !event.altKey && key.toLowerCase()==="a") {
      event.preventDefault();
      event.stopImmediatePropagation();
      // A blank row looks fully selected before the first shortcut. Require
      // another select-all before expanding to neighboring paragraphs.
      if (!range && (start!==0 || end!==field.textContent.length || (!end && emptySelection!==field))) {
        emptySelection = field.textContent.length ? null : field;
        focusRich(field,0,field.textContent.length);
        return;
      }
      let first=i,last=i;
      while (available(first-1)) first--;
      while (available(last+1)) last++;
      select({i:first,pos:0},{i:last,pos:getRow(last).text.length});
      return;
    }
    if (!["Control","Meta"].includes(key)) emptySelection = null;
    if (!mod && !event.altKey && event.shiftKey && ["ArrowUp","ArrowDown"].includes(key)) {
      const down = key==="ArrowDown";
      const anchor = range?.anchor ?? {i,pos:down?start:end};
      const head = range?.head ?? {i,pos:down?end:start};
      const next = head.i+(down?1:-1);
      if (!available(next) && !range) return;
      if (!range) {
        const lines = doc.createRange();
        lines.selectNodeContents(field);
        if (down) lines.setStart(...point(field,end));
        else lines.setEnd(...point(field,start));
        if (lines.getBoundingClientRect().height > parseFloat(win.getComputedStyle(field).lineHeight)*1.4) return;
      }
      event.preventDefault();
      event.stopImmediatePropagation();
      const target = available(next) ? {i:next,pos:boundary(getRow(next).text,head.pos)} :
        {i:head.i,pos:down?getRow(head.i).text.length:0};
      select(anchor,target);
      fieldAt(target.i).scrollIntoView({block:"nearest"});
      return;
    }
    if (!range || ["Control","Shift","Meta","Alt"].includes(key)) return;
    if (mod && ["x","c","v"].includes(key.toLowerCase())) return;
    if (!mod && ["Delete","Backspace","Enter"].includes(key)) {
      event.preventDefault();
      event.stopImmediatePropagation();
      replace(key==="Enter"?"\n":"");
      return;
    }
    if (!mod && !event.altKey && key.length===1) return;
    clear();
  });

  for (const action of ["copy","cut","paste"]) listen(action,event=>{
    const range = active();
    if (!range || !event.clipboardData) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (action==="paste") {
      const text = event.clipboardData.getData("text/plain");
      if (text) replace(text);
      return;
    }
    event.clipboardData.setData("text/plain",range.text);
    if (action==="cut") replace("");
  });
  listen("beforeinput",event=>{
    if (!active()) return;
    if (event.inputType==="insertText" && event.data && event.cancelable) {
      event.preventDefault();
      event.stopImmediatePropagation();
      replace(event.data);
    } else clear();
  });
  listen("focusin",event=>{if (event.target!==current?.field) clear();});
  listen("compositionstart",clear);
  return ()=>{controller.abort();clear();};
}
