import {drawingSVG,validateDrawing} from "./drawing.js";
import {shapes} from "./drawing-shapes.js";

const kinds = {paragraph:"正文",heading1:"一级标题",heading2:"二级标题",heading3:"三级标题",bullet:"项目符号",
  ordered:"有序列表",quote:"引用",code:"代码",todo:"待办",image:"图片",table:"表格",drawing:"画板"};
const labels = {added:"新增",removed:"删除",edited:"修改",moved:"顺序变化"};
const marks = {bold:"加粗",italic:"斜体",underline:"下划线",strike:"删除线",highlight:"高亮",code:"行内代码"};
const colors = {blue:"蓝",orange:"橙",red:"红",purple:"紫",teal:"青",gray:"灰"};
const routes = {straight:"直线",curve:"曲线",elbow:"折线"};
const ports = {top:"上",bottom:"下",left:"左",right:"右"};
const detailLimit = 12;

function valid(doc) {
  const ids=doc?.block_ids;
  return typeof doc?.id==="string" && doc.id && typeof doc.project==="string" && doc.project &&
    Number.isSafeInteger(doc.version) && doc.version>0 && Array.isArray(doc.blocks) && Array.isArray(ids) &&
    ids.length===doc.blocks.length && ids.length<=200 && ids.every(k=>typeof k==="string" && k) &&
    new Set(ids).size===ids.length;
}

// A directed pair is unique in the saved schema. Reconnecting one end removes
// the old route and adds a new one. Array position is never an edge identity.
function graphDelta(before,after) {
  const changes=[];
  const nodes=g=>new Map(g.nodes.map(n=>[n.id,n]));
  const edges=g=>new Map(g.edges.map(e=>[e.from+":"+e.to,e]));
  const left=nodes(before), right=nodes(after);
  function collect(kind,oldMap,newMap,describe) {
    for (const key of new Set([...oldMap.keys(),...newMap.keys()])) {
      const a=oldMap.get(key), b=newMap.get(key);
      const old=a && describe(a), next=b && describe(b);
      const fields=Object.keys(old||next).filter(k=>old?.[k]!==next?.[k]);
      if (!fields.length) continue;
      const item=b||a, nodes=b ? right : left;
      const title=kind==="图形" ? item.id+" · "+item.label :
        [item.from,item.to].map(id=>id+" · "+nodes.get(id).label).join(" → ");
      const render=side=>side && fields.map(k=>k+" "+side[k]).join(" · ");
      changes.push({key,title:kind+" · "+title,old:render(old),next:render(next)});
    }
  }
  collect("图形",left,right,n=>({
    名称:n.label,形状:shapes[n.kind],位置:n.x+", "+n.y,尺寸:(n.width??160)+" × "+(n.height??90),
    颜色:colors[n.color],组合:n.group||"未组合",
  }));
  collect("连线",edges(before),edges(after),e=>({
    条件:e.label ? "「"+e.label+"」" : "无",路径:routes[e.route]||"自动",起点:ports[e.fromPort]||"自动",终点:ports[e.toPort]||"自动",
  }));
  return changes;
}

function cells(before,after) {
  const differences=[];
  for (let r=0;r<Math.max(before.length,after.length);r++) {
    for (let c=0;c<Math.max(before[r]?.length||0,after[r]?.length||0);c++) {
      const old=before[r]?.[c], next=after[r]?.[c];
      if (old!==next) differences.push({title:String.fromCharCode(65+c)+(r+1),old,next});
    }
  }
  return differences;
}

const markKeys=b=>(b.marks||[]).map(m=>[m.kind,m.start,m.end].join("/")).sort().join("|");
function details(a,b) {
  if (a.type!==b.type) return [];
  if (b.type==="drawing") return graphDelta(a.drawing,b.drawing);
  if (b.type==="table") return cells(a.rows,b.rows);
  return [];
}

export function versionChanges(before,after) {
  if (!valid(before) || !valid(after) || before.id!==after.id || before.project!==after.project ||
      before.workspace!==after.workspace) return null;
  const positions=doc=>new Map(doc.block_ids.map((id,index)=>[id,index]));
  const left=positions(before),right=positions(after);
  // Measure order only among surviving blocks. Inserting a paragraph at the
  // beginning must not count every subsequent block as moved.
  const previous=new Map(before.block_ids.filter(id=>right.has(id)).map((id,i)=>[id,i]));
  const counts={added:0,removed:0,edited:0,moved:0}, changes=[];
  let rank=0;
  for (const id of new Set([...right.keys(),...left.keys()])) {
    const from=left.get(id), to=right.get(id);
    const a=before.blocks[from], b=after.blocks[to];
    const delta=a && b ? details(a,b) : [];
    const edited=!!(a && b && (a.type!==b.type || a.text!==b.text || !!a.checked!==!!b.checked ||
      a.width!==b.width || a.image!==b.image || markKeys(a)!==markKeys(b) || delta.length));
    const moved=previous.has(id) && previous.get(id)!==rank;
    if (previous.has(id)) rank++;
    const change={from,to,added:!a,removed:!b,edited,moved,delta};
    if (a && b && !edited && !moved) continue;
    changes.push(change);
    for (const key of Object.keys(counts)) if (change[key]) counts[key]++;
  }
  return {counts,changes,title:before.title!==after.title};
}

// Mark the smallest single changed span without cutting a surrogate pair.
// Work is linear in the text length, including pasted 2,000-character paragraphs.
function highlight(text,other,esc) {
  if (other===undefined || text===other) return esc(text);
  const a=Array.from(text), b=Array.from(other);
  let start=0, end=0, n=Math.min(a.length,b.length);
  while (start<n && a[start]===b[start]) start++;
  while (start+end<n && a[a.length-1-end]===b[b.length-1-end]) end++;
  const stop=a.length-end;
  return esc(a.slice(0,start).join(""))+
    (start<stop ? `<mark>${esc(a.slice(start,stop).join(""))}</mark>` : "")+
    esc(a.slice(stop).join(""));
}

function renderDetails(delta,esc) {
  if (!delta.length) return "";
  const rows=delta.slice(0,detailLimit).map(({title,old,next})=>{
    const action=old===undefined?"新增":next===undefined?"删除":"修改";
    const value=x=>x===undefined?"—":esc(x||"空白");
    return `<li><b>${action} ${esc(title)}</b><div class="dv-pair"><div>${value(old)}</div><div>${value(next)}</div></div></li>`;
  });
  const more=delta.length>detailLimit ? ` · 仅列前 ${detailLimit} 处，完整内容请查看对应版本` : "";
  return `<details class="dv-details" open><summary>${delta.length} 处变化${more}</summary><ul>${rows.join("")}</ul></details>`;
}

export function versionDiff(before,after,{esc}) {
  const diff=versionChanges(before,after);
  if (!diff) return '<p class="docs-muted" data-version-diff>无法对比，请选择同一文档中已保存的两个版本。</p>';
  const {counts,changes,title}=diff;
  const badges=Object.keys(labels).filter(k=>counts[k]).map(k=>
    `<span class="dv-${k}">${labels[k]} ${counts[k]}</span>`).join("");
  const heading=`<div class="dv-head"><b>v${before.version} → v${after.version}</b>${badges}
    ${title?"<span>标题修改</span>":""}</div>`;
  let budget=280;
  function renderBlock(row,other,delta) {
    if (!row) return '<span class="dv-none">—</span>';
    if (row.type==="drawing") {
      const graph=validateDrawing(row.drawing);
      const size=graph.nodes.length+graph.edges.length;
      let picture='<small>请在对应版本放大查看画板</small>';
      if (size<=budget && graph.nodes.length<=50 && graph.edges.length<=80) {
        budget-=size;
        const changed=new Set(delta.map(d=>d.key));
        // The SVG renderer numbers edges in drawing order. Resolve that index
        // back to the directed pair before highlighting either snapshot.
        picture=drawingSVG(graph).replace(/ data-(node|edge)="(n?\d+)"/g,(attr,type,id)=>{
          const edge=type==="edge" && graph.edges[id];
          const key=edge ? edge.from+":"+edge.to : id;
          return attr+(changed.has(key)?" data-dv-change":"");
        });
      }
      return `<b>${esc(row.text||"画板")}</b><small>${graph.nodes.length} 个图形 · ${graph.edges.length} 条连线</small>${picture}`;
    }
    if (row.type==="table") {
      const preview=other?.type==="table" ? "" : row.rows.slice(0,3).map(r=>esc(r.slice(0,5).join(" | "))).join("\n");
      const limited=preview && (row.rows.length>3 || row.rows[0].length>5);
      return `<b>${row.rows.length} 行 × ${row.rows[0].length} 列</b>${preview?"\n"+preview:""}${limited?"<small>仅预览左上角单元格</small>":""}`;
    }
    if (row.type==="image") return `<b>宽度 ${esc(row.width)}%</b> · ${esc(row.text||"无图注")}`;
    const checked=row.type==="todo" ? `<b>${row.checked?"已完成":"待完成"}</b> · ` : "";
    const formatting=(row.marks||[]).slice(0,6).map(m=>{
      const start=Array.from(row.text.slice(0,m.start)).length+1;
      const fragment=Array.from(row.text.slice(m.start,m.end));
      return esc(`${marks[m.kind]} · 第 ${start} 字起 · ${fragment.slice(0,24).join("")}${fragment.length>24?"…":""}`);
    }).join(" / ");
    return checked+(highlight(row.text,other?.text,esc)||"空段落")+
      (formatting ? `<small>${formatting}${row.marks.length>6?" … 共 "+row.marks.length+" 处格式":""}</small>` : "");
  }
  function pair(left,right) {
    return `<div class="dv-pair"><div><small>v${before.version}</small>${left}</div><div><small>v${after.version}</small>${right}</div></div>`;
  }
  const titleCard=title ? `<article><b>文档标题</b>${pair(highlight(before.title,after.title,esc),
    highlight(after.title,before.title,esc))}</article>` : "";
  const cards=changes.map(change=>{
    const {from,to,delta}=change, a=before.blocks[from], b=after.blocks[to];
    const place=(block,i)=>block ? `第 ${i+1} 块 · ${esc(kinds[block.type])}` : "";
    const start=place(a,from),end=place(b,to);
    const position=!start || start===end ? end : !end ? start : start+" → "+end;
    const status=Object.keys(labels).filter(k=>change[k]).map(k=>`<span class="dv-${k}">${labels[k]}</span>`).join("");
    const replaced=a?.image && b?.image && a.image!==b.image ? "<span>图片已替换</span>" : "";
    return `<article><div class="dv-head"><b>${position}</b>${status}${replaced}</div>
      ${pair(renderBlock(a,b,delta),renderBlock(b,a,delta))}${renderDetails(delta,esc)}</article>`;
  });
  return `<section class="dv-diff" data-version-diff aria-label="文档版本差异">${heading}
    ${titleCard}${cards.join("")}${!title && !changes.length ? '<p class="docs-muted">标题和内容没有变化。</p>' : ""}</section>`;
}
