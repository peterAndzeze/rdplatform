import {LIMIT,frame,bounds,expanded,members,inside,groupNodes,subset,duplicate,translate,resize,freePoint} from "./drawing-workspace.js";
import {orderBoard} from "./order-board.js";
import {shapes,shapeGlyphs,shapeGroups,outline,caption,endpoint} from "./drawing-shapes.js";
import {edgeGeometry} from "./drawing-routes.js";
import {drawingSession} from "./drawing-live.js";

// One portable model drives the editor, the embedded preview and the exported SVG.
// Only validated geometry, fixed paints and XML-escaped text reach the SVG.
const colors = {
  blue:["蓝","#4269d7","#edf3ff","#1c3d95"], teal:["青","#178777","#e4f8f1","#0c594f"],
  orange:["橙","#cf8227","#fff3dc","#854307"], purple:["紫","#8660c1","#f4eeff","#553786"],
  gray:["灰","#78899f","#f1f4f8","#37465a"], red:["红","#d95e60","#ffeded","#993d43"],
};
const routes={auto:"自动",straight:"直线",elbow:"折线",curve:"曲线"};
const glyphs = {
  ...shapeGlyphs,
  live:"M8 13a4 4 0 1 0 0-8 4 4 0 0 0 0 8 M1 20c1-7 13-7 14 0 M15 5a4 4 0 0 1 0 8 M17 15q5 0 6 5",
  select:"M3 8V3h5M16 3h5v5M3 16v5h5M21 16v5h-5M9 9l10 4-5 1-1 5Z",
  group:"M4 4h16v16H4zM7 7h6v6H7zM12 12h5v5h-5",
  ungroup:"M3 3h8v8H3zM13 13h8v8h-8zM16 4h4v4M4 16v4h4",
  library:"M3 3h7v7H3z M14 3h7v7h-7z M3 17a3.5 3.5 0 1 0 7 0 3.5 3.5 0 1 0-7 0 M17.5 13v8M13.5 17h8",
  change:"M3 4h8v8H3z M13 17a4 4 0 1 0 8 0 4 4 0 1 0-8 0 M15 5h4v4M5 15v4h4",
  reverse:"M3 7h17 M15 2l5 5-5 5 M21 17H4 M9 12l-5 5 5 5",
  auto:"M3 16h7V7h11 M17 3l4 4-4 4 M3 13v6 M13 3v2",
  straight:"M3 18 21 6 M14 5l7 1-2 7",
  elbow:"M3 18h8V6h10M17 2l4 4-4 4",
  curve:"M2 18C16 18 8 6 21 6M17 2l4 4-4 4",
  connect:"M3 16h7V7h11 M17 3l4 4-4 4",
  undo:"M9 4 3 10l6 6 M3 10h11q7 0 7 9",redo:"M15 4l6 6-6 6 M21 10H10q-7 0-7 9",
  remove:"M4 6h16 M9 6V3h6v3 M6 6l1 15h10l1-15 M10 10v7 M14 10v7",
  download:"M12 3v12 M7 10l5 5 5-5 M4 14v6h16v-6",close:"M5 5l14 14M5 19 19 5",
  fit:"M9 3H3v6M3 15v6h6M15 21h6v-6M21 9V3h-6 M8 8h8v8H8z",
  zoomIn:"M4 12h16 M12 4v16",zoomOut:"M4 12h16",
  pan:"M7 12V5a1.5 1.5 0 0 1 3 0v6-8a1.5 1.5 0 0 1 3 0v8-6a1.5 1.5 0 0 1 3 0v7-4a1.5 1.5 0 0 1 3 0v7a7 7 0 0 1-12.5 4.4L2 13a1.7 1.7 0 0 1 2.7-2l2.3 3z",
  duplicate:"M8 8h13v13H8zM4 16H3V3h13v2",
  insert:"M3 3h7v6H3zM14 15h7v6h-7zM6 9v9h8M15 6h6M18 3v6",
  drawing:"M3 3h7v6H3zM14 15h7v6h-7zM6 9v9h8M10 6h8v6",
};
const icon = name => `<svg aria-hidden="true" viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"><path d="${glyphs[name]}"/></svg>`;
const escape = value => String(value).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;");
const bounded = (n,a,b) => Math.max(a,Math.min(b,Math.round(n)));
const validText = (value,limit) => typeof value === "string" && Array.from(value).length <= limit &&
  !/[\u0000-\u001f\u007f\u0085\u2028\u2029\ud800-\udfff\ufffe\uffff]/u.test(value);

const onlyFields = (value,fields) => value !== null && typeof value === "object" &&
  !Array.isArray(value) && Object.keys(value).length === fields.length && fields.every(key=>Object.hasOwn(value,key));

export function validateDrawing(value) {
  const wide=value?.version===2;
  if (!onlyFields(value,wide?["version","nodes","edges"]:["nodes","edges"]) || !Array.isArray(value.nodes) ||
      !value.nodes.length || value.nodes.length>(wide?160:40) || !Array.isArray(value.edges) ||
      value.edges.length>(wide?256:64)) throw new Error("请检查画板格式、图形和连线数量。");
  const ids = new Set(), links = new Set(), groups=new Map();
  for (const node of value.nodes) {
    const fields=["id","kind","label","x","y","color"];
    if (wide && Object.hasOwn(node??{},"width")) {
      if (!Number.isInteger(node.width) || !Number.isInteger(node.height) ||
          node.width<48 || node.width>1200 || node.height<32 || node.height>900) throw new Error("请检查图形尺寸。");
      fields.push("width","height");
    }
    if (wide && Object.hasOwn(node??{},"group")) {
      if (typeof node.group!=="string" || !/^g[0-9]{1,8}$/.test(node.group)) throw new Error("请检查组合编号。");
      groups.set(node.group,(groups.get(node.group)||0)+1);
      fields.push("group");
    }
    if (!onlyFields(node,fields) || typeof node.id !== "string" || !/^n[0-9]{1,8}$/.test(node.id) || ids.has(node.id) ||
        typeof node.kind !== "string" || !Object.hasOwn(shapes,node.kind) ||
        typeof node.color !== "string" || !Object.hasOwn(colors,node.color) ||
        !Number.isInteger(node.x) || !Number.isInteger(node.y) ||
        (wide ? Math.abs(node.x)>LIMIT || Math.abs(node.y)>LIMIT :
          node.x<80 || node.x>920 || node.y<45 || node.y>555)) throw new Error("请检查图形类型、编号、颜色和位置。");
    if (!validText(node.label,50) || !node.label.trim()) throw new Error("图形文字需要 1 至 50 字，请使用单行文本。");
    ids.add(node.id);
  }
  if ([...groups.values()].includes(1)) throw new Error("每组至少需要两个图形。");
  for (const edge of value.edges) {
    const options=["route","fromPort","toPort"].filter(key=>Object.hasOwn(edge ?? {},key));
    if (!onlyFields(edge,["from","to","label",...options]) || !ids.has(edge.from) || !ids.has(edge.to) || edge.from === edge.to) throw new Error("请选择两个不同的图形。");
    for (const key of options) {
      const values=key==="route"?routes:directions;
      if (typeof edge[key]!=="string" || edge[key]==="auto" || !Object.hasOwn(values,edge[key]))
        throw new Error("请检查连线路径与连接点。");
    }
    if (!validText(edge.label,20)) throw new Error("连线说明限单行 20 字。");
    const key = edge.from + ":" + edge.to;
    if (links.has(key)) throw new Error("已有相同方向的连线。");
    links.add(key);
  }
  return value;
}

export function drawingTemplate(type) {
  const nodes = [], edges = [];
  const add = (label,x,y,kind="rect",color="blue") => nodes.push({id:"n"+(nodes.length+1),label,x,y,kind,color});
  const link = (a,b,label="") => edges.push({from:"n"+a,to:"n"+b,label});
  if (type === "storeV2") return orderBoard();
  if (type === "store") {
    add("按行取消",110,300,"ellipse"); add("释放库存",350,300,"rect","teal");
    add("最后一件？",590,300,"diamond","orange");
    add("保留券绑定",865,135,"rect","gray"); add("券仍有效？",590,485,"diamond","orange");
    add("返还一次",865,485,"rect","teal"); add("关闭绑定",350,485,"rect","red");
    add("AC-03 以首次受理时间判断券有效期",350,120,"note","purple");
    link(1,2); link(2,3); link(3,4,"否"); link(3,5,"是"); link(5,6,"是"); link(5,7,"否");
  } else if (type === "mind") {
    add("产品需求",500,300); add("业务规则",245,155,"rect","teal"); add("验收场景",245,445,"rect","teal");
    add("技术方案",755,155,"rect","purple"); add("协作分工",755,445,"rect","purple");
    for (let i=2;i<=5;i++) link(1,i);
  } else if (type === "flow") {
    add("提出需求",120,200,"ellipse"); add("梳理方案",360,200); add("评审通过？",610,200,"diamond","orange");
    add("拆分任务",865,200,"rect","teal"); add("补充说明",610,400,"rect","purple");
    link(1,2); link(2,3); link(3,4,"是"); link(3,5,"否"); link(5,2);
  } else if (type !== "blank") throw new Error("请选择画板模板。");
  return {nodes,edges};
}

const measure = text => Array.from(text).reduce((width,c)=>width+(/[ -~]/.test(c) ? .65 : 1),0);
function connector(edge,i,map,back,selected,editing,extent) {
  const a=map.get(edge.from), b=map.get(edge.to);
  const geometry=edgeGeometry(edge,map,back,endpoint);
  const {path,u,v,angle}=geometry;
  const color=selected?"#2355ee":"#768ba8";
  const width=Math.ceil(measure(edge.label)*14)+16;
  const mx=Math.round(geometry.mx),my=Math.round(geometry.my);
  if (extent) {
    // Include curve control points, detours and label backgrounds in export bounds.
    const coords=path.match(/-?\d+(?:\.\d+)?(?:e[+-]?\d+)?/ig).map(Number);
    for (let k=0;k<coords.length;k+=2) include(extent,coords[k],coords[k+1]);
    if (edge.label) {
      include(extent,mx-width/2,my-12);
      include(extent,mx+width/2,my+12);
    }
  }
  return `<g data-edge="${i}"><title>${escape(a.label)} → ${escape(b.label)}</title>
    ${editing ? `<path d="${path}" fill="none" stroke="transparent" stroke-width="22"/>` : ""}
    <path d="${path}" fill="none" stroke="${color}" stroke-width="${selected?4:2}"/>
    <path d="M-12 -6 0 0 -12 6Z" fill="${color}" transform="translate(${u} ${v}) rotate(${angle})"/>
    ${edge.label?`<rect x="${mx-width/2}" y="${my-12}" width="${width}" height="24" rx="6" fill="#fff" stroke="#d6e0ec"/>
    <text x="${mx}" y="${my+5}" fill="#415776" font-size="14">${escape(edge.label)}</text>`:""}</g>`;
}

function include(box,x,y) {
  box.left=Math.min(box.left,x);
  box.top=Math.min(box.top,y);
  box.right=Math.max(box.right,x);
  box.bottom=Math.max(box.bottom,y);
}

function picture(graph,selection,activeIds=new Set(),live=null) {
  const {nodes,edges}=graph;
  const extent=nodes.length ? bounds(nodes) : null;
  const map = new Map(nodes.map(n=>[n.id,n]));
  const pairs=new Set(edges.map(e=>e.from+":"+e.to));
  const connectors=edges.map((edge,i)=>connector(edge,i,map,pairs.has(edge.to+":"+edge.from),
    selection===i,selection!==undefined,extent));
  const wide=graph.version===2;
  const [left,top,right,bottom]=extent ? [
    wide || extent.left<0?Math.floor(extent.left)-36:0,
    wide || extent.top<0?Math.floor(extent.top)-36:0,
    wide || extent.right>1000?Math.ceil(extent.right)+36:1000,
    wide || extent.bottom>600?Math.ceil(extent.bottom)+36:600,
  ] : [0,0,1000,600];
  const width=right-left,height=bottom-top;
  if (live) Object.assign(live,{left,top,width,height});
  // Keep the live SVG origin stable when a dragged object becomes the leftmost node.
  const box=live?"0 0 1000 600":`${left} ${top} ${width} ${height}`;
  const factor=Math.min(1,8192/Math.max(width,height));
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${live?1000:Math.max(1,Math.round(width*factor))}" height="${live?600:Math.max(1,Math.round(height*factor))}" viewBox="${box}" text-anchor="middle" font-family="system-ui, sans-serif" role="img" aria-label="画板，${nodes.length} 个图形，${edges.length} 条连线">
    ${live?"":`<rect x="${left}" y="${top}" width="${width}" height="${height}" fill="#fff"/>`}
    ${connectors.join("")}
    ${nodes.map(node=>{
      const w=node.width??160,h=node.height??90;
      const highlight=activeIds.has(node.id) ? `<rect x="${-w/2}" y="${-h/2}" width="${w}" height="${h}" stroke="#285bee" fill="none" vector-effect="non-scaling-stroke" stroke-width="1.5" stroke-dasharray="5 4"/>`:"";
      return `<g transform="translate(${node.x} ${node.y})" data-node="${node.id}"><title>${escape(node.label)}</title>
        ${outline(node,colors)}${caption(node,colors)}${highlight}</g>`;
    }).join("")}
  </svg>`;
}

export function drawingSVG(drawing) {
  return picture(validateDrawing(drawing));
}

export function deleteSelection(drawing,selected) {
  const ids=new Set(members(drawing.nodes,new Set([selected])).map(node=>node.id));
  return {...drawing,
    nodes:drawing.nodes.filter(n=>!ids.has(n.id)),
    edges:drawing.edges.filter((e,i)=>i!==selected && !ids.has(e.from) && !ids.has(e.to)),
  };
}

// A change is committed as one history entry only after validating the whole graph.
export function editConnection(graph,index,action,value,port) {
  const edges=graph.edges.slice(), original=edges[index];
  if (!original) throw new Error("请选择连线。");
  const edge={...original};
  edges[index]=edge;
  if (action==="reverse") {
    [edge.from,edge.to]=[edge.to,edge.from];
    delete edge.fromPort;
    delete edge.toPort;
    if (original.toPort) edge.fromPort=original.toPort;
    if (original.fromPort) edge.toPort=original.fromPort;
  } else if (action==="route") {
    if (value==="auto") {
      delete edge.route;
      delete edge.fromPort;
      delete edge.toPort;
    } else edge.route=value;
  } else if (action==="from" || action==="to") {
    edge[action]=value;
    if (port===undefined) delete edge[action+"Port"];
    else edge[action+"Port"]=port;
  } else if (action==="insert") {
    // Branch conditions stay with the original decision point.
    edge.to=value;
    delete edge.toPort;
    const next={from:value,to:original.to,label:""};
    if (original.route) next.route=original.route;
    if (original.toPort) next.toPort=original.toPort;
    edges.splice(index+1,0,next);
  } else throw new Error("未知连线操作。");
  return validateDrawing({...graph,edges});
}

function button(name,title,compact=false) {
  return `<button type="button" data-draw="${name}" aria-label="${title}" title="${title}">${icon(name)}${compact?"":title}</button>`;
}

const directions={left:[-1,0],right:[1,0],top:[0,-1],bottom:[0,1]};
const clamp=(n,min,max)=>Math.max(min,Math.min(n,max));
const makePoint=(x,y)=>({x:bounded(x,-LIMIT,LIMIT),y:bounded(y,-LIMIT,LIMIT)});
export const nextPlacement=freePoint;

// The same set of objects is available for adding, extending and replacing.
function shapePalette() {
  return `<section class="draw-palette" hidden aria-labelledby="draw-palette-title">
    <div class="draw-palette-head"><strong id="draw-palette-title"></strong>
      <button type="button" data-draw="dismiss" aria-label="关闭图形库">${icon("close")}</button></div>
    ${Object.entries(shapeGroups).map(([label,keys])=>`<div class="draw-kind-group">
      <span>${label}</span><div>${keys.map(kind=>
        `<button type="button" data-shape="${kind}" title="${shapes[kind]}">${icon(kind)}${shapes[kind]}</button>`
      ).join("")}</div></div>`).join("")}
  </section>`;
}

function lineTools() {
  return `<div class="draw-routes" role="group" aria-label="连线路径">
    ${Object.entries(routes).map(([key,label])=>
      `<button type="button" data-route="${key}" aria-label="${label}" title="${key==="auto"?"恢复自动走线和连接点":label}">${icon(key)}<span>${label}</span></button>`
    ).join("")}
    ${button("reverse","反转方向",true)}${button("insert","在线上插入图形",true)}
  </div>`;
}

const templates={blank:"空白画板",flow:"流程图",mind:"思维导图",storeV2:"门店部分取消 v2 · 完整流程",store:"门店部分取消 · 简图"};
function layout(readonly,eligible,privateDraft) {
  const tool=name=>button(name,shapes[name]);
  return `<header>
    <div class="draw-name">${icon("drawing")}<strong>画板</strong>
      ${readonly?'<span>只读</span>':`<select class="draw-template" aria-label="画板模板">
        <option value="" disabled>选择模板</option>
        ${Object.entries(templates).map(([key,title])=>`<option value="${key}">${title}</option>`).join("")}
      </select>`}
      <span class="draw-count"></span>
    </div><div class="draw-actions">
      ${eligible?`<button class="draw-sync draw-live" type="button" data-draw="live" aria-pressed="true"
        aria-label="实时协作" title="实时协作已开启，修改会自动同步给协作者">
        ${icon("live")}<span aria-live="polite">已同步</span></button>`:
        privateDraft?`<button class="draw-sync draw-draft" type="button" data-draw="draft" aria-label="画板草稿"
          title="应用到文档之前，修改仅在本机可见"><span aria-live="polite">本地草稿</span></button>`:""}
      ${readonly?"":`<div class="draw-history">${button("undo","撤销",true)}${button("redo","重做",true)}</div>`}
      ${button("download","下载 SVG")}
      ${!readonly?`<button type="button" data-draw="apply" title="${eligible?"返回文档":"应用到文档"} (⌘ / Ctrl + Enter)">${eligible?"完成":"应用到文档"}</button>`:""}
      ${button("close","关闭画板",true)}
    </div></header>
    <div class="draw-stage">
      <div class="draw-canvas" tabindex="0" autofocus aria-label="绘图区">
        <div class="draw-scene"></div>
        ${!readonly?`<div class="draw-guides"></div><div class="draw-rubber" hidden></div>
          <div class="draw-frame" hidden>
            ${Object.entries({nw:"左上",n:"上",ne:"右上",e:"右",se:"右下",s:"下",sw:"左下",w:"左"}).map(([side,name])=>
              `<button type="button" tabindex="-1" data-resize="${side}" title="${name}拉伸 · Shift 等比例" aria-label="${name}调整大小"></button>`).join("")}
          </div>
          <div class="draw-ports" hidden>${Object.keys(directions).map(key=>
          `<button type="button" data-port="${key}" aria-label="向${({left:"左",right:"右",top:"上",bottom:"下"})[key]}扩展" title="点击选择下一步图形，也可拖到空白处或已有图形">+</button>`).join("")}</div>
          <div class="draw-ends" hidden>
            <button type="button" data-end="from" aria-label="调整起点" title="拖动起点，或点击后选择新起点"></button>
            <button type="button" data-end="to" aria-label="调整终点" title="拖动终点，或点击后选择新终点"></button>
          </div>
          <input class="draw-inline" hidden aria-label="就地编辑文字" autocomplete="off">`:""}
      </div>
      ${readonly?"":`<div class="draw-tools" role="toolbar" aria-label="绘图工具">
        ${button("library","图形库")}${["rect","ellipse","diamond","note","text"].map(tool).join("")}${button("connect","连线")}
      </div>
      <div class="draw-start">
        <strong>双击画布添加文字</strong>
        <p>从图形库添加节点，点节点旁的 ＋ 选择下一步</p>
        <div>${["flow","mind","storeV2"].map((key,i)=>`<button type="button" data-template="${key}">${icon(["connect","insert","drawing"][i])}${key==="storeV2"?"门店取消 v2":templates[key]}</button>`).join("")}</div>
      </div>
      <div class="draw-batch" hidden>
        <span></span>${button("group","组合")}${button("ungroup","取消组合")}
        <button type="button" data-draw="duplicateMany" title="复制所选图形和内部连线" aria-label="复制所选">${icon("duplicate")}</button>
        <button type="button" data-draw="removeMany" title="删除所选图形" aria-label="删除所选">${icon("remove")}</button>
      </div>
      <div class="draw-properties" hidden>
        <input aria-label="编辑选中文字" class="draw-label" type="text" autocomplete="off">
        ${button("change","换图形")}
        ${lineTools()}
        <div class="draw-colors">${Object.entries(colors).map(([key,[name]])=>`<button type="button" data-color="${key}" aria-label="${name}色" title="${name}色"></button>`).join("")}</div>
        ${button("duplicate","创建副本",true)}${button("remove","删除",true)}
      </div>
      ${shapePalette()}`}
      <footer>
        <span role="status"></span>
        <div class="draw-view">
          ${readonly?"":button("select","框选",true)}${button("pan","平移画布",true)}
          ${button("zoomOut","缩小",true)}<button type="button" data-draw="zoom" title="切换原始大小或适应窗口"></button>${button("zoomIn","放大",true)}
          ${button("fit","适应窗口",true)}
        </div>
      </footer>
    </div>`;
}

export function openDrawing(root,drawing,{readonly=false,onApply,onClose,onLive,onDraft,resume,template="blank"}={}) {
  let model = drawing ? structuredClone(validateDrawing(drawing)) : drawingTemplate(template);
  const initial=JSON.stringify(model), undo=[], redo=[];
  // A restored private edit stays separate from the document until applied.
  // Keep the original graph as the baseline for the discard confirmation.
  if (resume && !readonly) model=structuredClone(validateDrawing(resume));
  const dialog=document.createElement("dialog");
  dialog.className="draw-dialog";
  dialog.setAttribute("aria-label","文档画板");
  const eligible=!readonly && !resume && !!drawing && typeof onLive==="function";
  const privateDraft=!readonly && !eligible && typeof onDraft==="function";
  let live=null, composing=false;
  dialog.innerHTML=layout(readonly,eligible,privateDraft);
  dialog.liveEnabled=()=>!!live;
  dialog.liveBusy=()=>!!live?.busy();
  dialog.snapshot=()=>{
    if (live) return live.snapshot();
    if (privateDraft) return JSON.parse(lastDraft);
    return structuredClone(drag?.before || model);
  };
  const find=selector=>dialog.querySelector(selector);
  const control=action=>find(`[data-draw="${action}"]`);
  const canvas=find(".draw-canvas"), scene=find(".draw-scene"), input=find(".draw-label");
  const inline=find(".draw-inline"), menu=find(".draw-template"), ports=find(".draw-ports");
  const palette=find(".draw-palette"), ends=find(".draw-ends");
  let chooser=null, redirect=null;
  const tell=(message,alert=false,detail=false)=>{
    const status=find('[role="status"]');
    status.textContent=message;
    status.classList.toggle("draw-warning",alert);
    status.classList.toggle("draw-detail",detail && !alert);
  };
  const nodeById=id=>model.nodes.find(n=>n.id===id);
  const chosen=()=>typeof selected==="number"?model.edges[selected]:nodeById(selected);
  let selected=null, connecting=false, drag=null, typing=false, clipboard=null, hand=false, space=false;
  const unsettled=()=>!!drag || composing || model.nodes.some(n=>!n.label.trim());
  let lastDraft=resume ? JSON.stringify(model) : initial;
  function changed() {
    if (live) return live.changed();
    if (!privateDraft || unsettled() || !dialog.open) return;
    const snapshot=JSON.stringify(model);
    if (snapshot===lastDraft) return;
    const graph=model.nodes.length && (!drawing || snapshot!==initial) ? structuredClone(validateDrawing(model)) : null;
    lastDraft=snapshot;
    onDraft(graph);
  }
  let scale=1, tx=0, ty=0, fitted=true;
  const zoomLimits=[.02,5];
  const extent={},handles=find(".draw-frame"),rubber=find(".draw-rubber"),guides=find(".draw-guides");
  const batch=find(".draw-batch");
  let picks=new Set();
  const selection=()=>typeof selected==="string" ? (picks.has(selected)?picks:new Set([selected])) : new Set();
  const multi=()=>selection().size>1;
  function pick(nodes) {
    picks=new Set(nodes.map(n=>n.id));
    selected=nodes[0]?.id??null;
    redirect=null;
    connecting=false;
  }
  function selectionBox() {
    const ids=selection();
    return bounds(model.nodes.filter(n=>ids.has(n.id)));
  }
  function placeBox(element,box) {
    const {x,y}=screen({x:box.left,y:box.top});
    Object.assign(element.style,{left:x+"px",top:y+"px",width:(box.right-box.left)*scale+"px",height:(box.bottom-box.top)*scale+"px"});
  }
  function decorations(lines=[]) {
    if (!lines.length) {guides.replaceChildren();return;}
    const box=selectionBox();
    guides.innerHTML=lines.map(({axis,value,other})=>{
      const x=axis==="x";
      const start=Math.min(x?box.top:box.left,x?other.top:other.left);
      const end=Math.max(x?box.bottom:box.right,x?other.bottom:other.right);
      const pos=screen(x?{x:value,y:start}:{x:start,y:value});
      return `<i data-guide="${axis}" style="left:${pos.x}px;top:${pos.y}px;${x?"height":"width"}:${(end-start)*scale}px"></i>`;
    }).join("");
  }
  const focus=()=>canvas.focus({preventScroll:true});
  const client=event=>{
    const rect=canvas.getBoundingClientRect();
    return {x:event.clientX-rect.left,y:event.clientY-rect.top};
  };
  const local=({x,y})=>({x:(x-tx)/scale,y:(y-ty)/scale});
  const screen=({x,y})=>({x:tx+x*scale,y:ty+y*scale});
  const center=()=>({x:canvas.clientWidth/2,y:canvas.clientHeight/2});
  function selectedPoint() {
    const item=chosen();
    if (item?.kind) return screen(item);
    const path=scene.querySelector(`[data-edge="${selected}"] path[stroke=transparent]`);
    return path?screen(path.getPointAtLength(path.getTotalLength()/2)):center();
  }
  function position() {
    if (readonly) return;
    const item=chosen();
    const hideTools=connecting || !!drag || hand || space || !!chooser;
    handles.hidden=!item?.kind || !inline.hidden || hand || space || connecting || !!chooser || drag?.type==="port";
    if (!handles.hidden) {
      const box=selectionBox();
      handles.classList.toggle("draw-many",multi());
      placeBox(handles,box);
      handles.dataset.size=multi()?selection().size+" 个图形":(item.width??160)+" × "+(item.height??90);
      handles.classList.toggle("draw-sizing",drag?.type==="resize");
    }
    ports.hidden=!item?.kind || multi() || hideTools;
    ends.hidden=!item || !!item.kind || hideTools || !inline.hidden;
    if (!ends.hidden) {
      const path=scene.querySelector(`[data-edge="${selected}"] path[stroke=transparent]`);
      for (const el of ends.children) {
        const end=el.dataset.end;
        const p=screen(path.getPointAtLength(end==="from" ? 0 : path.getTotalLength()));
        el.hidden=p.x<0 || p.y<0 || p.x>canvas.clientWidth || p.y>canvas.clientHeight;
        el.style.left=p.x+"px";
        el.style.top=p.y+"px";
        el.setAttribute("aria-pressed",String(redirect===end));
      }
    }
    if (!item) return;
    const {x,y}=selectedPoint();
    // Move the floating inspector away from the geometry being edited.
    find(".draw-properties").classList.toggle("draw-bottom",y < 88 + 45 * scale);
    const inputWidth=Math.min(canvas.clientWidth-20,clamp((item.width??160)*scale,160,460));
    if (!ports.hidden) {
      for (const el of ports.children) {
        const [dx,dy]=directions[el.dataset.port];
        const halfWidth=Math.max((item.width??160)*scale/2,inline.hidden?0:inputWidth/2+2);
        el.style.left=clamp(x+dx*(halfWidth+20),14,canvas.clientWidth-14)+"px";
        el.style.top=clamp(y+dy*(Math.max((item.height??90)*scale/2,inline.hidden?0:24)+20),14,canvas.clientHeight-14)+"px";
        el.hidden=x<0 || y<0 || x>canvas.clientWidth || y>canvas.clientHeight;
      }
    }
    if (!inline.hidden) {
      const w=inputWidth;
      inline.style.width=w+"px";
      inline.style.left=clamp(x,w/2+8,canvas.clientWidth-w/2-8)+"px";
      inline.style.top=clamp(y,24,canvas.clientHeight-24)+"px";
    }
  }
  function view() {
    // Pan freely in both directions. Only the storage precision bounds the view.
    tx=clamp(tx,-LIMIT*scale,canvas.clientWidth+LIMIT*scale);
    ty=clamp(ty,-LIMIT*scale,canvas.clientHeight+LIMIT*scale);
    scene.style.transform=`translate(${tx}px,${ty}px) scale(${scale})`;
    const step=20*scale*2**Math.ceil(Math.log2(12/(20*scale)));
    canvas.style.backgroundSize=`${step}px ${step}px`;
    canvas.style.backgroundPosition=`${tx%step}px ${ty%step}px`;
    control("zoom").textContent=scale<.01?"<1%":Math.round(scale*100)+"%";
    control("zoomIn").disabled=scale>=zoomLimits[1];
    control("zoomOut").disabled=scale<=zoomLimits[0];
    position();
  }
  function fit() {
    // Resizing the viewport changes only the transform. Keep the rendered SVG and its nodes.
    const {x,y}=center();
    const padding=model.version===2?Math.min(67,y/5):8;
    scale=Math.min(zoomLimits[1],(x-8)*2/extent.width,Math.max(1,y-padding)*2/extent.height);
    tx=x-(extent.left+extent.width/2)*scale;
    ty=y-(extent.top+extent.height/2)*scale;
    fitted=true;
    view();
  }
  function zoom(next,point=center()) {
    const target=local(point);
    fitted=false;
    scale=clamp(next,...zoomLimits);
    tx=point.x-target.x*scale;
    ty=point.y-target.y*scale;
    view();
  }
  function paint() {
    scene.innerHTML=picture(model,readonly ? undefined : selected,selection(),extent);
    position();
  }
  function draw() {
    paint();
    find(".draw-count").textContent=`${model.nodes.length} 个图形 · ${model.edges.length} 条连线`;
    control("download").disabled=!model.nodes.length;
    canvas.classList.toggle("draw-moving",hand||space);
    control("pan").setAttribute("aria-pressed",String(hand));
    if (readonly) return tell("只读 · 拖动平移，滚轮缩放");
    const item=chosen();
    find(".draw-start").hidden=!!model.nodes.length;
    control("select").setAttribute("aria-pressed",String(!hand && !connecting));
    canvas.classList.toggle("draw-selecting",!hand && !space && !connecting);
    find(".draw-properties").hidden=!item || multi();
    batch.hidden=!multi();
    if (multi()) {
      const ids=selection(), group=item.group;
      const grouped=group && model.nodes.every(n=>!ids.has(n.id) || n.group===group);
      batch.querySelector("span").textContent=ids.size+" 个图形";
      control("group").hidden=!!grouped;
      control("ungroup").hidden=!grouped;
      batch.classList.toggle("draw-bottom",screen({x:0,y:selectionBox().top}).y<90);
    }
    control("apply").disabled=!model.nodes.length;
    control("undo").disabled=!undo.length;
    control("redo").disabled=!redo.length;
    control("duplicate").hidden=!item?.kind;
    control("change").hidden=!item?.kind;
    find(".draw-routes").hidden=!item || !!item.kind;
    for (const btn of dialog.querySelectorAll("[data-route]")) {
      btn.setAttribute("aria-pressed",String(btn.dataset.route===(item?.route || "auto")));
    }
    control("connect").setAttribute("aria-pressed",String(connecting));
    if (document.activeElement!==input) input.value=item?.label || "";
    input.placeholder=item?.kind?"填写图形文字":"添加连线说明";
    find(".draw-colors").hidden=!item?.kind;
    dialog.querySelectorAll("[data-color]").forEach(btn=>{
      btn.setAttribute("aria-pressed",String(item?.color===btn.dataset.color));
    });
    tell(redirect ? `选择新的${redirect==="from"?"起点":"终点"} · Esc 取消` :
      connecting ? item?.kind?"选择终点，或点空白处添加下一步":"请选择连线起点" :
      multi()?"拖动一起移动 · Ctrl / ⌘ + G 组合 · Shift 点选增减" :
      item?.kind?"点 ＋ 选下一步 · 拖边角缩放 · Alt 暂停吸附" :
        item?"拖动两端改接 · 双击连线写说明":"拖动框选 · 空格拖动平移 · 滚轮缩放 · 双击写字");
    changed();
  }

  function checkpoint(before=model) {
    undo.push(structuredClone(before));
    if (undo.length>60) undo.shift();
    redo.length=0;
  }
  function ensureVisible() {
    const {x,y}=selectedPoint();
    const w=Math.min(canvas.clientWidth/2,95*scale+30);
    const h=Math.min(canvas.clientHeight/2,55*scale+30);
    const dx=clamp(x,w,canvas.clientWidth-w)-x;
    const dy=clamp(y,h,canvas.clientHeight-h)-y;
    if (dx||dy) {
      tx+=dx; ty+=dy; fitted=false;
      view();
    }
  }
  function edit() {
    const item=chosen();
    if (readonly || !item) return;
    connecting=hand=false;
    inline.value=item.label;
    inline.placeholder=item.kind?"填写图形文字":"添加连线说明";
    inline.hidden=false;
    ensureVisible();
    draw();
    inline.focus({preventScroll:true});
    inline.select();
  }
  function closePalette(restoreFocus=true) {
    if (!chooser) return;
    palette.hidden=true;
    chooser=null;
    scene.querySelector(".draw-proposal")?.remove();
    position();
    if (restoreFocus) focus();
  }
  function openPalette(mode,options={}) {
    if (readonly) return;
    if (mode!=="change" && model.nodes.length>=160) {draw();return tell("最多 160 个图形。",true);}
    if ((mode==="next" || mode==="insert") && model.edges.length>=256) {draw();return tell("最多 256 条连线。",true);}
    previousPress=redirect=null;
    hand=connecting=false;
    chooser={mode,...options};
    draw();
    const title={library:"图形库",next:"选择下一步图形",change:"更换图形",insert:"在线上插入图形"}[mode];
    find("#draw-palette-title").textContent=title;
    for (const button of palette.querySelectorAll("[data-shape]")) {
      button.setAttribute("aria-pressed",String(mode==="change" && button.dataset.shape===chosen()?.kind));
    }
    palette.hidden=false;
    palette.scrollTop=0;
    if (mode==="next") {
      chooser.place=nextPlacement(model.nodes,options.point || chosen(),options.point ? null : options.side);
      showProposal();
    }
    placePalette();
    if (options.keyboard) palette.querySelector("[data-shape]").focus({preventScroll:true});
    else focus();
  }
  function placePalette() {
    const stage=find(".draw-stage"),bar=find(".draw-tools");
    palette.style.maxHeight="";
    const w=palette.offsetWidth,h=palette.offsetHeight;
    const p=selectedPoint();
    const x=p.x+canvas.offsetLeft, y=p.y+canvas.offsetTop;
    const margin=chosen()?.kind?Math.max(48,(chosen().width??160)/2*scale+28):32;
    const right=x+margin+w+8<=stage.clientWidth;
    const left=x-margin-w-8>=0;
    const preferRight=chooser.place ? screen(chooser.place).x<p.x : true;
    let px=right && (preferRight || !left) ? x+margin : x-margin-w;
    let py=y-h/2;
    if (chooser.mode==="library") {
      px=bar.offsetLeft+bar.offsetWidth+10;
      py=(stage.clientHeight-h)/2;
    } else if (!right && !left) {
      px=(stage.clientWidth-w)/2;
      const previewY=chooser.place?screen(chooser.place).y+canvas.offsetTop:y;
      const above=Math.min(y,previewY)-45*scale-19;
      const below=stage.clientHeight-Math.max(y,previewY)-45*scale-19;
      const height=clamp(Math.max(above,below),Math.min(190,stage.clientHeight-16),h);
      palette.style.maxHeight=height+"px";
      py=above>below ? 8 : stage.clientHeight-height-8;
    }
    palette.style.left=clamp(px,8,stage.clientWidth-w-8)+"px";
    palette.style.top=clamp(py,8,stage.clientHeight-h-8)+"px";
  }
  // Render the proposed next step outside the saved graph. Cancel leaves history untouched.
  function showProposal(kind) {
    if (!chooser?.place) return;
    const a=chosen(), b={kind:kind || "rect",...chooser.place,color:"blue"};
    const [x,y]=endpoint(a,b.x,b.y),[u,v]=endpoint(b,a.x,a.y);
    scene.querySelector(".draw-proposal")?.remove();
    scene.querySelector("svg").insertAdjacentHTML("beforeend",`<g class="draw-proposal" opacity=".78" pointer-events="none">
      <path stroke="#4167d0" stroke-dasharray="5 4" stroke-width="2" d="M${x} ${y} L${u} ${v}"/>
      <g transform="translate(${b.x} ${b.y})" stroke-dasharray="5 4">${outline(b,colors)}
        ${caption({...b,label:kind?shapes[kind]:"下一步"},colors)}
      </g></g>`);
  }
  if (palette) {
    for (const event of ["pointerover","focusin"]) palette.addEventListener(event,e=>{
      const key=e.target.closest("[data-shape]")?.dataset.shape;
      if (key) showProposal(key);
    });
  }
  function pickShape(kind) {
    const request=chooser;
    if (!request || !Object.hasOwn(shapes,kind)) return;
    closePalette();
    if (request.mode==="change") {
      if (chosen().kind===kind) return;
      checkpoint();
      chosen().kind=kind;
      return draw();
    }
    if (request.mode==="insert") return add(kind,{split:selected,near:local(selectedPoint())});
    if (request.mode==="next") return add(kind,{near:chosen(),side:request.side,point:request.point,extend:true});
    add(kind);
  }
  function adjust(action,value,port) {
    redirect=null;
    try {
      const next=editConnection(model,selected,action,value,port);
      if (JSON.stringify(next)!==JSON.stringify(model)) {
        checkpoint();
        model=next;
      }
      draw();
    } catch(error) {draw();tell(error.message,true);}
    focus();
  }
  function add(kind,{near,side,point,extend=false,split}={}) {
    if (model.nodes.length>=160) return tell("最多 160 个图形。",true);
    if ((extend || split!==undefined) && model.edges.length>=256) return tell("最多 256 条连线。",true);
    let id=1;
    while (nodeById("n"+id)) id++;
    const place=point && !extend ? makePoint(point.x,point.y) :
      nextPlacement(model.nodes,point || near || local(center()),point ? null : side);
    const next=live ? live.fresh("n"+id) : "n"+id;
    const node={id:next,kind,...place,label:shapes[kind],color:kind==="note"?"orange":"blue"};
    const graph=expanded({...model,nodes:[...model.nodes,node],...(model.edges.length>=64?{version:2}:{})});
    if (extend) graph.edges=[...model.edges,{from:near.id,to:next,label:""}];
    const result=split===undefined ? validateDrawing(graph) : editConnection(graph,split,"insert",next);
    checkpoint();
    pick([node]);
    model=result;
    hand=connecting=false;
    // On a phone, fitting the whole blank page makes the first caption unreadably small.
    if (fitted && model.nodes.length===1 && scale<.75) zoom(.9,screen(node));
    draw();
    ensureVisible();
    edit();
  }
  function link(from,to,fromPort,toPort) {
    const edge={from,to,label:""};
    if (fromPort) edge.fromPort=fromPort;
    if (toPort) edge.toPort=toPort;
    const graph=expanded({...model,edges:[...model.edges,edge]});
    try {validateDrawing(graph);}
    catch(error) {draw(); return tell(error.message,true);}
    checkpoint();
    model=graph;
    picks.clear();
    selected=graph.edges.length-1;
    connecting=false;
    draw();
  }
  function choose(id) {
    if (redirect && typeof id==="string") return adjust(redirect,id);
    redirect=null;
    if (connecting && chosen()?.kind && typeof id==="string") return link(selected,id);
    selected=id;
    picks.clear();
    if (typeof id!=="string") connecting=false;
    else if (!connecting) picks=new Set(members(model.nodes,new Set([id])).map(n=>n.id));
    draw();
  }
  function useTemplate(name) {
    if (model.nodes.length && (drawing || JSON.stringify(model)!==initial) &&
        !window.confirm("用模板替换画板当前内容？可撤销。")) {
      menu.value="";
      return;
    }
    checkpoint();
    model=drawingTemplate(name);
    live?.identifyCopies({graph:model,copies:model.nodes});
    pick([]);
    menu.value=name;
    hand=connecting=false;
    draw();
    fit();
    focus();
  }
  function finish(apply) {
    if (composing || drag) return;
    if (dialog.liveEnabled()) {
      live.changed();
      if (live.conflicted() && !window.confirm("画板有未同步的修改，返回文档对照处理？")) return;
    } else if (!apply && !readonly && initial!==JSON.stringify(model) && !window.confirm("放弃这次画板修改？")) return;
    if (apply && !dialog.liveEnabled()) onApply?.(structuredClone(validateDrawing(model)));
    observer.disconnect();
    dialog.close();
    root.replaceChildren();
    onClose?.({applied:apply});
  }
  function pasteNodes(piece) {
    try {
      const result=duplicate(model,piece);
      live?.identifyCopies(result);
      validateDrawing(result.graph);
      checkpoint();
      model=result.graph;
      pick(result.copies);
      hand=false;
      draw();
      ensureVisible();
      focus();
    } catch(error) {tell(error.message,true);}
  }
  function handle(name,color,keyboard=false) {
    redirect=null;
    if (name==="close") return finish(false);
    if (name==="fit") return fit();
    if (name==="zoom") return fitted?zoom(scale<.8?1:1.5):fit();
    if (name==="zoomIn") return zoom(scale*1.25);
    if (name==="zoomOut") return zoom(scale/1.25);
    if (name==="pan" || name==="select") {
      hand=name==="pan" && !hand; connecting=false;
      focus();
      return draw();
    }
    if (name==="download") {
      const file=new Blob([drawingSVG(model)],{type:"image/svg+xml;charset=utf-8"});
      const link=document.createElement("a");
      link.download="文档画板.svg";
      link.href=URL.createObjectURL(file);
      link.click();
      setTimeout(()=>URL.revokeObjectURL(link.href),15000);
      return;
    }
    if (readonly) return;
    if (name==="live" || name==="draft") return tell(control(name).title,control(name).classList.contains("draw-live-conflict"),true);
    if (name==="apply") return finish(true);
    if (name==="library" || name==="change" || name==="insert") return openPalette(name,{keyboard});
    if (name==="reverse") return adjust("reverse");
    if (Object.hasOwn(shapes,name)) return add(name);
    if (name==="duplicateMany" || name==="duplicate") return pasteNodes(subset(model,selection()));
    if (name==="group" || name==="ungroup") {
      if (!multi()) return;
      const updated=groupNodes(model,selection(),name==="ungroup");
      if (live && name==="group" && updated!==model) {
        const selectedNodes=updated.nodes.filter(n=>selection().has(n.id));
        const group=live.fresh(selectedNodes[0].group);
        for (const node of selectedNodes) node.group=group;
      }
      if (JSON.stringify(updated)!==JSON.stringify(model)) {
        checkpoint();
        model=updated;
      }
      focus();
      return draw();
    }
    if (name==="connect") {
      if (!chosen()?.kind || multi()) pick([]);
      hand=false;
      connecting=!connecting;
    } else if (name==="undo" || name==="redo") {
      const [from,to]=name==="undo"?[undo,redo]:[redo,undo];
      if (!from.length) return;
      if (dialog.liveEnabled() && !from.at(-1).nodes.length) return tell("实时协作时画板至少保留一个图形。",true);
      to.push(model);
      model=from.pop();
      pick([]);
      connecting=false;
      menu.value="";
    } else if ((name==="remove" || name==="removeMany") && chosen()) {
      const ids=selection();
      if (dialog.liveEnabled() && ids.size===model.nodes.length) return tell("实时协作时画板至少保留一个图形。",true);
      checkpoint();
      if (ids.size) {
        model={...model,nodes:model.nodes.filter(n=>!ids.has(n.id)),
          edges:model.edges.filter(e=>!ids.has(e.from) && !ids.has(e.to))};
      } else model=deleteSelection(model,selected);
      pick([]);
      connecting=false;
    } else if (color && Object.hasOwn(colors,color) && chosen()?.kind && chosen().color!==color) {
      checkpoint();
      chosen().color=color;
    }
    focus();
    draw();
  }

  dialog.addEventListener("cancel",event=>{
    event.preventDefault();
    if (chooser) closePalette();
    else if (redirect) {redirect=null;draw();}
    else if (!drag) finish(false);
  });
  dialog.addEventListener("click",event=>{
    event.stopPropagation();
    const btn=event.target.closest("button");
    if (!btn || btn.disabled || drag || composing) return;
    if (btn.dataset.port || btn.dataset.end) {
      // Mouse and touch already went through pointerup. A keyboard click has no pointer.
      if (!event.detail && !readonly) {
        if (btn.dataset.port && chosen()?.kind) openPalette("next",{side:btn.dataset.port,keyboard:true});
        if (btn.dataset.end && typeof selected==="number") toggleEnd(btn.dataset.end);
      }
      return;
    }
    try {
      if (btn.dataset.shape) return pickShape(btn.dataset.shape);
      const toggle=chooser && btn.dataset.draw===chooser.mode;
      if (chooser) closePalette();
      if (toggle || btn.dataset.draw==="dismiss") return;
      if (btn.dataset.route) return adjust("route",btn.dataset.route);
      if (btn.dataset.template) useTemplate(btn.dataset.template);
      else handle(btn.dataset.draw,btn.dataset.color,!event.detail);
    } catch(error) {tell(error.message,true);}
  });
  dialog.addEventListener("keydown",event=>{
    event.stopPropagation();
    if (event.key==="Escape" && drag) {
      event.preventDefault();
      abortDrag();
      const {pointer}=drag;
      drag=null;
      if (canvas.hasPointerCapture(pointer)) canvas.releasePointerCapture(pointer);
      canvas.classList.remove("draw-panning");
      draw();
      return;
    }
    if (drag || composing || event.isComposing || event.keyCode===229) return;
    const key=event.key;
    const mod=event.metaKey || event.ctrlKey;
    if (chooser) {
      if (key==="Escape") {event.preventDefault();closePalette();return;}
      if (key==="Tab") return;
      if (event.target.closest("button") && ["Enter"," "].includes(key)) return;
      event.preventDefault();
      const buttons=Array.from(palette.querySelectorAll("[data-shape]"));
      const i=buttons.indexOf(event.target);
      const offset={ArrowLeft:-1,ArrowRight:1,ArrowUp:-5,ArrowDown:5}[key];
      if (offset) buttons[i<0?0:(i+offset+buttons.length)%buttons.length].focus();
      else if (key==="Enter") buttons[0].click();
      return;
    }
    if (event.target===input || event.target===inline) {
      if (key==="Enter" || key==="Escape") {
        event.preventDefault();
        if (key==="Escape" && typing && undo.length) {
          model=undo.pop();
          typing=false;
        }
        focus();
        if (mod && key==="Enter") handle("apply");
      }
      return;
    }
    if (event.target===menu) return;
    if (mod && ["+","=","-","0"].includes(key)) {
      event.preventDefault(); handle(key==="0"?"fit":key==="-"?"zoomOut":"zoomIn");
    } else if (key===" " && event.target===canvas) {
      event.preventDefault();
      if (!space) {space=true; draw();}
    } else if (key==="Escape" && (hand || connecting || redirect)) {
      event.preventDefault(); redirect=null; connecting=hand=false; draw();
    } else if (!readonly) {
      if (key==="Escape" && chosen()) {
        event.preventDefault(); choose(null);
      } else if (mod && key.toLowerCase()==="a") {
        event.preventDefault(); pick(model.nodes); draw();
      } else if (mod && key.toLowerCase()==="g") {
        event.preventDefault(); handle(event.shiftKey?"ungroup":"group");
      } else if (mod && key.toLowerCase()==="z") {
        event.preventDefault(); handle(event.shiftKey?"redo":"undo");
      } else if (mod && key.toLowerCase()==="d" && chosen()?.kind) {
        event.preventDefault(); handle("duplicate");
      } else if (mod && key.toLowerCase()==="c" && chosen()?.kind) {
        event.preventDefault(); clipboard=structuredClone(subset(model,selection()));
      } else if (mod && key.toLowerCase()==="v" && clipboard) {
        event.preventDefault(); pasteNodes(clipboard);
      } else if (mod && key==="Enter" && !control("apply").disabled) {
        event.preventDefault(); handle("apply");
      } else if (key==="Enter" && chosen() && !multi() && event.target===canvas) {
        event.preventDefault();edit();
      } else if (key==="Delete" || key==="Backspace") {
        event.preventDefault();handle("remove");
      } else if (key.startsWith("Arrow") && chosen()?.kind) {
        event.preventDefault();
        const d=event.shiftKey?10:1;
        checkpoint();
        model=translate(model,selection(),key==="ArrowLeft"?-d:key==="ArrowRight"?d:0,
          key==="ArrowUp"?-d:key==="ArrowDown"?d:0).graph;
        ensureVisible();
        draw();
      } else if (key.length===1 && !mod && !event.altKey && chosen() && !multi() && event.target===canvas) {
        edit();
      }
    }
  });
  dialog.addEventListener("keyup",event=>{
    if (space && event.key===" ") {space=false; draw();}
  });
  if (!readonly) {
    menu.value=drawing || resume?"":template;
    menu.addEventListener("focus",()=>closePalette(false));
    menu.onchange=()=>{closePalette();useTemplate(menu.value);};
    input.addEventListener("focus",()=>closePalette(false));
    for (const field of [inline,input]) {
      const commitLabel=()=>{
        const item=chosen();
        if (!item) return;
        const text=field.value.replace(/[\u0000-\u001f\u007f\u0085\u2028\u2029\ud800-\udfff\ufffe\uffff]/gu,"");
        const label=Array.from(text).slice(0,item.kind?50:20).join("");
        if (field.value!==label) field.value=label;
        if (item.label===label) return;
        if (!typing) checkpoint();
        typing=true;
        item.label=label;
        draw();
      };
      field.addEventListener("input",event=>{
        event.stopPropagation();
        if (!event.isComposing && !composing) commitLabel();
      });
      // The board queues incoming revisions while composing. Don't suspend
      // the document stream or cancel the previous completed edit's save.
      field.addEventListener("compositionstart",event=>{
        event.stopPropagation();
        composing=true;
      });
      field.addEventListener("compositionend",event=>{
        event.stopPropagation();
        composing=false;
        // Chrome may not send a final non-composing input.
        commitLabel();
        changed();
      });
      field.addEventListener("blur",()=>{
        if (field===inline) inline.hidden=true;
        if (typing && chosen()?.kind && !chosen().label.trim()) {
          const original=undo.at(-1)?.nodes.find(n=>n.id===selected);
          chosen().label=original?.label || shapes[chosen().kind];
        }
        typing=false;
        draw();
      });
    }
  }

  function toggleEnd(end) {
    redirect=redirect===end?null:end;
    connecting=hand=false;
    previousPress=null;
    focus();
    draw();
  }
  // Prefer the actual shape under the pointer. Offer a small magnetic area around its ports.
  function dropTarget(point) {
    const cursor=screen(point), rect=canvas.getBoundingClientRect();
    const target=document.elementFromPoint(rect.left+cursor.x,rect.top+cursor.y)?.closest("[data-node]");
    const hit=target && scene.contains(target)?target.dataset.node:null;
    let result=hit?{id:hit}:null, best=Math.min(20,scale*34);
    for (const node of model.nodes) {
      if (hit && hit!==node.id) continue;
      for (const [key,[dx,dy]] of Object.entries(directions)) {
        const [x,y]=endpoint(node,node.x+dx*200,node.y+dy*200);
        const distance=Math.hypot(x-point.x,y-point.y)*scale;
        if (distance<best) {
          best=distance;
          result={id:node.id,port:key,x,y};
        }
      }
    }
    return result;
  }
  function previewLink(point) {
    position();
    const hit=dropTarget(point);
    scene.querySelector(".draw-preview")?.remove();
    scene.querySelector(".draw-over")?.classList.remove("draw-over");
    const origin=drag.origin;
    const [dx,dy]=directions[drag.side] || [0,0];
    const [x,y]=endpoint(origin,dx||dy?origin.x+dx*200:point.x,dx||dy?origin.y+dy*200:point.y);
    let [u,v]=[point.x,point.y];
    if (hit && hit.id!==origin.id) {
      scene.querySelector(`[data-node="${hit.id}"]`).classList.add("draw-over");
      [u,v]=hit.port?[hit.x,hit.y]:endpoint(nodeById(hit.id),x,y);
    }
    const radius=clamp(6/scale,3,12);
    const markers=hit && hit.id!==origin.id ? Object.entries(directions).map(([side,[dx,dy]])=>{
      if (side===hit.port) return "";
      const node=nodeById(hit.id);
      const [cx,cy]=endpoint(node,node.x+dx*200,node.y+dy*200);
      return `<circle cx="${cx}" cy="${cy}" r="${radius*.75}" fill="white"/>`;
    }).join("") : "";
    scene.querySelector("svg").insertAdjacentHTML("beforeend",
      `<g class="draw-preview" pointer-events="none" stroke="#255fe9" stroke-width="2.5">
        <path d="M${x} ${y} L${u} ${v}" stroke-dasharray="5 4"/>
        ${markers}<circle cx="${u}" cy="${v}" r="${radius}" fill="${hit?"#255fe9":"white"}"/>
      </g>`);
    tell(hit?"松开连接到「"+nodeById(hit.id).label+"」":drag.end?"拖到新图形或连接点，松开空白处取消":"松开选择下一步图形");
  }
  function abortDrag() {
    if (drag?.before) model=drag.before;
    if (drag?.type==="marquee") pick(drag.initial);
    if (!readonly) {rubber.hidden=true; decorations();}
  }
  let previousPress=null, pinch=null;
  const fingers=new Map();
  function fingerPair() {
    const [a,b]=fingers.values();
    return {x:(a.x+b.x)/2, y:(a.y+b.y)/2, distance:Math.max(1,Math.hypot(a.x-b.x,a.y-b.y))};
  }
  // Capture both pointers on the stable viewport. The SVG nodes themselves
  // are replaced when the selection changes while the first finger is down.
  canvas.addEventListener("pointerdown",event=>{
    if (event.pointerType!=="touch" || event.target===inline) return;
    canvas.setPointerCapture(event.pointerId);
    fingers.set(event.pointerId,client(event));
    if (fingers.size!==2) return;
    abortDrag();
    previousPress=drag=null;
    const pair=fingerPair();
    pinch={ratio:scale/pair.distance,anchor:local(pair)};
    canvas.classList.remove("draw-panning");
    draw();
  },true);
  canvas.addEventListener("pointermove",event=>{
    if (!fingers.has(event.pointerId)) return;
    fingers.set(event.pointerId,client(event));
    if (!pinch || fingers.size!==2) return;
    const pair=fingerPair();
    fitted=false;
    scale=clamp(pair.distance*pinch.ratio,...zoomLimits);
    tx=pair.x-scale*pinch.anchor.x;
    ty=pair.y-scale*pinch.anchor.y;
    view();
  });
  const endPinch=event=>{if (fingers.delete(event.pointerId)) pinch=null;};
  for (const type of ["pointerup","pointercancel","lostpointercapture"]) canvas.addEventListener(type,endPinch);
  canvas.addEventListener("pointerdown",event=>{
    if (!event.isPrimary || drag || pinch || event.target===inline || ![0,1].includes(event.button)) return;
    event.preventDefault();
    if (chooser) {closePalette();return;}
    const target=event.target.closest("[data-node],[data-edge]");
    const {port:side,end}=event.target.dataset;
    const pan=hand || space || event.button===1 || readonly;
    const id=target ? target.dataset.node ?? Number(target.dataset.edge) : null;
    const cursor=client(event), point=local(cursor);
    focus();
    const handle=event.target.dataset.resize;
    if (handle && !pan && chosen()?.kind && !multi()) {
      previousPress=null;
      drag={type:"resize",handle,id:selected,pointer:event.pointerId,cursor,point,before:model};
      canvas.setPointerCapture(event.pointerId);
      return;
    }
    if (side && !pan && chosen()?.kind) {
      previousPress=null;
      drag={type:"port",side,origin:chosen(),pointer:event.pointerId,cursor};
      canvas.setPointerCapture(event.pointerId);
      return;
    }
    if (end && !pan && typeof selected==="number") {
      previousPress=null;
      const other=end==="from"?"to":"from";
      drag={type:"port",end,origin:nodeById(chosen()[other]),side:chosen()[other+"Port"],pointer:event.pointerId,cursor};
      canvas.setPointerCapture(event.pointerId);
      return;
    }
    const extend=event.shiftKey || event.ctrlKey || event.metaKey;
    if (!pan && !connecting && !redirect && typeof id==="string" && extend) {
      const ids=selection(), toggle=ids.has(id);
      const next=new Set(ids);
      for (const n of members(model.nodes,new Set([id]))) {
        if (toggle) next.delete(n.id);
        else next.add(n.id);
      }
      previousPress=null;
      pick(model.nodes.filter(n=>next.has(n.id)));
      draw();
      return;
    }
    const twice=!pan && !connecting && !redirect && !extend && previousPress?.id===id && selected===id &&
      event.timeStamp-previousPress.time<410 &&
      Math.hypot(cursor.x-previousPress.x,cursor.y-previousPress.y)<8;
    previousPress=pan || connecting || twice ? null : {id,time:event.timeStamp,...cursor};
    if (twice) return target ? edit() : add("text",{point});
    if (!pan && !target && connecting && chosen()?.kind) return openPalette("next",{point});
    if (pan || !target) {
      drag=pan ? {type:"pan",pointer:event.pointerId,cursor,tx,ty} :
        {type:"marquee",pointer:event.pointerId,cursor,point,extend,initial:model.nodes.filter(n=>selection().has(n.id))};
      canvas.setPointerCapture(event.pointerId);
    } else {
      if (!connecting && !redirect && typeof id==="string") {
        const included=selection().has(id);
        drag={type:"move",id,pointer:event.pointerId,point,cursor,before:model};
        canvas.setPointerCapture(event.pointerId);
        if (included && multi()) {
          selected=id;
          draw();
          return;
        }
      }
      choose(id);
    }
  });
  // Auto-pan at the viewport edge while keeping the pointer attached to the
  // original world coordinate. All frames of a drag share one undo snapshot.
  let panFrame=0;
  function edgePan() {
    panFrame=0;
    if (!drag?.current || !drag.moved || drag.type==="pan" || !dialog.isConnected || document.hidden) return;
    const {x,y}=drag.current;
    const speed=(value,size)=>value<32?Math.min(18,(32-value)*.45):
      value>size-32?-Math.min(18,(value-size+32)*.45):0;
    const vx=speed(x,canvas.clientWidth),vy=speed(y,canvas.clientHeight);
    if (!vx && !vy) return;
    fitted=false;
    tx+=vx; ty+=vy;
    view();
    moveDrag(drag.current,drag.modifiers);
    panFrame=requestAnimationFrame(edgePan);
  }
  canvas.addEventListener("pointermove",event=>{
    if (drag?.pointer!==event.pointerId) return;
    drag.current=client(event);
    drag.modifiers={altKey:event.altKey,shiftKey:event.shiftKey};
    moveDrag(drag.current,drag.modifiers);
    if (!panFrame && drag?.moved && drag.type!=="pan") panFrame=requestAnimationFrame(edgePan);
  });
  function moveDrag(cursor,event) {
    const point=local(cursor);
    const dx=cursor.x-drag.cursor.x, dy=cursor.y-drag.cursor.y;
    if (!drag.moved && Math.hypot(dx,dy)<3) return;
    drag.moved=true;
    previousPress=null;
    if (drag.type==="pan") {
      tx=drag.tx+dx; ty=drag.ty+dy;
      fitted=false;
      canvas.classList.add("draw-panning");
      view();
    } else if (drag.type==="port") {
      previewLink(point);
    } else if (drag.type==="marquee") {
      const a=drag.point;
      rubber.hidden=false;
      placeBox(rubber,{left:Math.min(a.x,point.x),top:Math.min(a.y,point.y),
        right:Math.max(a.x,point.x),bottom:Math.max(a.y,point.y)});
      const hits=inside(model.nodes,a,point);
      pick(drag.extend ? [...drag.initial,...hits] : hits);
      draw();
    } else {
      const tolerance=event.altKey?0:Math.min(30,5/scale);
      const result=drag.type==="resize" ?
        resize(drag.before,drag.id,drag.handle,point.x-drag.point.x,point.y-drag.point.y,event.shiftKey,tolerance) :
        translate(drag.before,selection(),point.x-drag.point.x,point.y-drag.point.y,tolerance);
      model=result.graph;
      paint();
      decorations(result.guides);
    }
  }
  const stop=event=>{
    if (drag?.pointer!==event.pointerId) return;
    if (panFrame) {cancelAnimationFrame(panFrame);panFrame=0;}
    const last=drag;
    drag=null;
    const cancelled=event.type!=="pointerup";
    if (last.type==="pan") {
      canvas.classList.remove("draw-panning");
    } else if (last.type==="marquee") {
      rubber.hidden=true;
      if (cancelled) pick(last.initial);
      else if (!last.moved && !last.extend) return choose(null);
    } else if (last.type==="port") {
      if (!cancelled) {
        if (!last.moved) {
          if (last.end) return toggleEnd(last.end);
          return openPalette("next",{side:last.side});
        }
        const pos=client(event), point=local(pos);
        if (pos.x>=0 && pos.y>=0 && pos.x<=canvas.clientWidth && pos.y<=canvas.clientHeight) {
          const hit=dropTarget(point);
          if (last.end && hit) return adjust(last.end,hit.id,hit.port);
          if (!last.end && hit) return link(last.origin.id,hit.id,last.side,hit.port);
          if (!last.end) return openPalette("next",{point,side:last.side});
        }
        redirect=null;
      }
    } else {
      decorations();
      if (cancelled) model=last.before;
      else if (last.moved && JSON.stringify(last.before)!==JSON.stringify(model)) checkpoint(last.before);
    }
    draw();
  };
  canvas.addEventListener("pointerup",stop);
  canvas.addEventListener("pointercancel",stop);
  canvas.addEventListener("lostpointercapture",stop);
  canvas.addEventListener("wheel",event=>{
    if (event.target===inline || drag) return;
    if (chooser) closePalette();
    event.preventDefault();
    const delta=event.deltaY*(event.deltaMode===1?16:1);
    zoom(scale*Math.exp(clamp(-delta*.0016,-.5,.5)),client(event));
  },{passive:false});
  const observer=new ResizeObserver(()=>{
    if (!dialog.isConnected) return observer.disconnect();
    if (fitted) fit(); else view();
    if (chooser) placePalette();
  });
  function syncStatus(message,failed=false) {
    const button=control(eligible?"live":"draft");
    const hint=eligible?"实时协作已开启。需要手动应用时，请先回到文档关闭自动保存。":
      "点击「应用到文档」后，画板才会加入文档。";
    const failure=eligible ? message : "本机保存失败。请保留此页，并下载 SVG 备份。";
    button.title=failed ? failure : message+" · "+hint;
    button.classList.toggle("draw-live-conflict",failed);
    button.classList.toggle("draw-live-wait",/等待|离线|正在同步|保存中|连接|重试|待同步|未同步/.test(message));
    button.querySelector("span").textContent=failed && eligible ? "同步冲突" : message;
    if (failed) tell(button.title,true);
  }
  if (eligible) {
    // Install before the first paint so a fast edit or an incoming revision
    // cannot slip between opening the board and joining the document.
    live=drawingSession({initial:drawing,read:()=>model,busy:unsettled,
      undo,redo,onLive,install:installRevision,notify:syncStatus});
    dialog.receive=live.receive;
    dialog.liveStatus=live.status;
    menu.querySelector('option[value="blank"]').disabled=true;
    syncStatus("已同步");
  } else if (privateDraft) {
    dialog.draftStatus=syncStatus;
    // A direct link can create a complete template without an input event.
    // Wait until the caller has attached the dialog to its document state.
    if (!drawing && !resume && model.nodes.length) queueMicrotask(()=>{
      if (dialog.open && lastDraft===initial) onDraft(JSON.parse(lastDraft));
    });
  }
  root.replaceChildren(dialog);
  dialog.showModal();
  draw();
  fit();
  observer.observe(canvas);
  return dialog;

  function installRevision({graph,nodeId}) {
    const edge=typeof selected==="number" && chosen();
    closePalette(false);
    model=graph;
    if (edge) {
      selected=model.edges.findIndex(e=>e.from===nodeId(edge.from) && e.to===nodeId(edge.to));
    } else if (selected) {
      selected=nodeId(selected);
      const ids=new Set([...picks].map(nodeId));
      picks=new Set(members(model.nodes,ids).map(n=>n.id));
    }
    if (!chosen()) {
      pick([]);
      typing=false;
      inline.hidden=true;
      if ([inline,input].includes(document.activeElement)) focus();
    } else {
      const label=chosen().label;
      for (const field of [input,inline]) {
        if (document.activeElement===field && field.value!==label) {
          const {selectionStart,selectionEnd}=field;
          field.value=label;
          field.setSelectionRange(selectionStart,selectionEnd);
        }
      }
    }
    previousPress=null;
    draw();
    if (fitted) fit();
  }
}
