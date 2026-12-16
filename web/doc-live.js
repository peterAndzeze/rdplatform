import {mergeDrawing,rebaseDrawing} from "./drawing-live.js";

// All offsets on the wire match DOM and rich-text UTF-16 selections.
function change(before, after) {
  let start=0, end=before.length, stop=after.length;
  while (start<end && start<stop && before[start]===after[start]) start++;
  while (start<end && start<stop && before[end-1]===after[stop-1]) {end--;stop--;}
  if (start && /[\uDC00-\uDFFF]/.test(before[start] || "")) start--;
  if (end<before.length && /[\uDC00-\uDFFF]/.test(before[end])) {end++;stop++;}
  return {start,end,insert:after.slice(start,stop)};
}

export function shiftSelection(before,after,range) {
  if (before===after) return range;
  const {start,end,insert}=change(before,after);
  return range.map(pos=>pos<start ? pos : pos>=end ? pos+after.length-before.length :
    start+Math.min(pos-start,insert.length));
}

const equal=(a,b)=>JSON.stringify(a)===JSON.stringify(b);

// Table positions have no independent IDs. If a complete row/column was
// moved, a positional merge could attach a value to the wrong business key.
export function mergeGrid(before,mine,other,resolve) {
  const transpose=grid=>grid[0].map((_,c)=>grid.map(row=>row[c]));
  const sameSet=(a,b)=>equal(a.map(row=>JSON.stringify(row)).sort(),b.map(row=>JSON.stringify(row)).sort());
  for (const grid of [mine,other]) {
    if (grid.length!==before.length || grid[0].length!==before[0].length) return null;
    if (!equal(grid,before) && (sameSet(before,grid) || sameSet(transpose(before),transpose(grid)))) return null;
  }
  const result=structuredClone(other);
  for (let r=0;r<before.length;r++) for (let c=0;c<before[r].length;c++) {
    const cell=before[r][c], a=mine[r][c], b=other[r][c];
    if (a===b || a===cell) continue;
    if (b===cell) result[r][c]=a;
    else if (resolve) result[r][c]=resolve(r,c,cell,a,b);
    else return null;
  }
  return result;
}

// While a write is on the wire a writer can continue typing. Rebase just that
// tail of unsent input on the acknowledged revision. Never replay a prior insert.
export function continueWriting(sent,local,saved,base) {
  if (sent.block_ids.includes(null) && equal(sent.block_ids,local.block_ids) &&
      sent.block_ids.length===saved.block_ids.length && sent.block_ids.every((id,i)=>
        id ? id===saved.block_ids[i] : equal(sent.blocks[i],saved.blocks[i]))) {
    // IDs allocated for new blocks are part of the ack. Do not insert them twice.
    sent={...sent,block_ids:saved.block_ids};
    local={...local,block_ids:saved.block_ids};
  }
  if (equal(sent.blocks,saved.blocks) && equal(sent.block_ids,saved.block_ids) && sent.title===saved.title)
    return {...saved,blocks:local.blocks,block_ids:local.block_ids,title:local.title};
  if (!equal(sent.block_ids,local.block_ids) || !equal(sent.block_ids,saved.block_ids)) return null;
  if (sent.title!==saved.title && local.title!==sent.title && local.title!==saved.title) return null;
  const blocks=[];
  for (let i=0;i<sent.blocks.length;i++) {
    const first=sent.blocks[i], mine=local.blocks[i], other=saved.blocks[i];
    if (equal(first,mine) || equal(mine,other)) blocks.push(other);
    else if (equal(first,other)) blocks.push(mine);
    else if ([first,mine,other].every(b=>b.type==="table")) {
      const rows=mergeGrid(first.rows,mine.rows,other.rows);
      if (!rows) return null;
      blocks.push({...other,rows});
    } else if ([first,mine,other].every(b=>b.type==="drawing")) {
      const prior=base?.blocks[base.block_ids.indexOf(saved.block_ids[i])]?.drawing;
      const drawing=prior ? rebaseDrawing({base:prior,ack:first.drawing,local:mine.drawing,saved:other.drawing})?.graph :
        mergeDrawing(first.drawing,mine.drawing,other.drawing);
      if (!drawing || (mine.text!==first.text && other.text!==first.text && mine.text!==other.text)) return null;
      blocks.push({...other,drawing,text:mine.text===first.text ? other.text : mine.text});
    } else {
      if (![first,mine,other].every(b=>b.type===first.type && Object.keys(b).every(k=>k==="type" || k==="text"))) return null;
      const a=change(first.text,mine.text), b=change(first.text,other.text);
      if (a.end>b.start && b.end>a.start) return null;
      const shift=b.end<=a.start ? other.text.length-first.text.length : 0;
      const text=other.text.slice(0,a.start+shift)+a.insert+other.text.slice(a.end+shift);
      blocks.push({...other,text});
    }
  }
  return {...saved,blocks,title:local.title===sent.title ? saved.title : local.title};
}

export function liveCursor(doc,field,selection) {
  if (!field?.matches(".docs-text[contenteditable=true],.dt-cell:not([readonly])")) return;
  const i=Number(field.closest(".docs-block").dataset.index);
  const id=doc.block_ids?.[i];
  if (!id || !/^[0-9a-f]{32}$/.test(id)) return;
  if (doc.blocks[i]?.type==="table") {
    const cell=Number(field.dataset.row)*20+Number(field.dataset.col);
    return {block_id:id,start:cell,end:cell};
  }
  const [start,end]=selection(field);
  if (end<=4000) return {block_id:id,start,end};
}

function nearestPoint(field,offset) {
  const walk=document.createTreeWalker(field,NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) {
    const text=walk.currentNode;
    if (offset<=text.length) return [text,offset];
    offset-=text.length;
  }
  return null;
}

export function createCarets(work) {
  let painters=[], frame=0;
  function redraw(){
    frame=0;
    for (const {tag,block,field,cursor} of painters) {
      const cell=field.matches(".dt-cell");
      const pos=!cell && nearestPoint(field,cursor.end);
      const box=block.getBoundingClientRect();
      let rect=field.getBoundingClientRect();
      if (pos) {
        const range=new Range();
        range.setStart(...pos);
        range.collapse(true);
        if (range.getBoundingClientRect().height) rect=range.getBoundingClientRect();
      }
      tag.style.left=Math.max(0,Math.min(box.width-2,rect.left-box.left))+"px";
      tag.style.top=(rect.top-box.top)+"px";
      tag.style.height=(cell ? rect.height : Math.max(15,Math.min(34,rect.height)))+"px";
      if (cell) {
        const viewport=field.closest(".dt-scroll").getBoundingClientRect();
        tag.hidden=rect.left<viewport.left-1 || rect.right>viewport.right+1;
        tag.style.width=rect.width+"px";
      }
      tag.classList.toggle("lc-end",box.right-rect.left<108);
    }
  }
  const observer=new ResizeObserver(()=>{if (!frame) frame=requestAnimationFrame(redraw);});
  observer.observe(work);
  work.addEventListener("scroll",redraw,true);
  function clear(){
    for (const {tag} of painters) tag.remove();
    painters=[];
  }
  return {
    paint(doc,peers){
      clear();
      for (const {name,id,cursor} of peers || []) {
        if (!cursor) continue;
        const i=doc.block_ids?.indexOf(cursor.block_id);
        const block=work.querySelector('.docs-block[data-index="'+i+'"]');
        const cell=doc.blocks[i]?.type==="table";
        const field=block?.querySelector(cell ?
          `.dt-cell[data-row="${Math.floor(cursor.end/20)}"][data-col="${cursor.end%20}"]` : ".docs-text[contenteditable]");
        if (!field || (!cell && cursor.end>field.textContent.length)) continue;
        const tag=document.createElement("span");
        tag.className="lc-caret lc-color-"+(Array.from(id).reduce((s,c)=>s+c.codePointAt(0),0)%4);
        tag.setAttribute("aria-hidden","true");
        tag.dataset.writer=name;
        if (cell) tag.classList.add("lc-cell");
        block.append(tag);
        painters.push({tag,block,field,cursor});
      }
      if (painters.length) redraw();
    },
    clear,
    destroy(){clear();work.removeEventListener("scroll",redraw,true);observer.disconnect();cancelAnimationFrame(frame);},
  };
}
