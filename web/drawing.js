import {shapes,shapeGlyphs,shapeGroups,outline,caption,endpoint} from "./drawing-shapes.js";
import {edgeGeometry} from "./drawing-routes.js";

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
  if (!onlyFields(value,["nodes","edges"]) || !Array.isArray(value.nodes) || !value.nodes.length || value.nodes.length > 40 ||
      !Array.isArray(value.edges) || value.edges.length > 64) throw new Error("请保留 1 至 40 个图形，最多 64 条连线。");
  const ids = new Set(), links = new Set();
  for (const node of value.nodes) {
    if (!onlyFields(node,["id","kind","label","x","y","color"]) || typeof node.id !== "string" || !/^n[0-9]{1,8}$/.test(node.id) || ids.has(node.id) ||
        typeof node.kind !== "string" || !Object.hasOwn(shapes,node.kind) ||
        typeof node.color !== "string" || !Object.hasOwn(colors,node.color) ||
        !Number.isInteger(node.x) || !Number.isInteger(node.y) || node.x < 80 || node.x > 920 ||
        node.y < 45 || node.y > 555) throw new Error("请检查图形类型、编号、颜色和位置。");
    if (!validText(node.label,50) || !node.label.trim()) throw new Error("图形文字需要 1 至 50 字，请使用单行文本。");
    ids.add(node.id);
  }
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
function connector(edge,i,map,back,selected,editing) {
  const a=map.get(edge.from), b=map.get(edge.to);
  const geometry=edgeGeometry(edge,map,back,endpoint);
  const {path,u,v,angle}=geometry;
  const color=selected?"#2355ee":"#768ba8";
  const width=Math.ceil(measure(edge.label)*14)+16;
  const mx=bounded(geometry.mx,width/2,1000-width/2),my=bounded(geometry.my,14,586);
  return `<g data-edge="${i}"><title>${escape(a.label)} → ${escape(b.label)}</title>
    ${editing ? `<path d="${path}" fill="none" stroke="transparent" stroke-width="22"/>` : ""}
    <path d="${path}" fill="none" stroke="${color}" stroke-width="${selected?4:2}"/>
    <path d="M-12 -6 0 0 -12 6Z" fill="${color}" transform="translate(${u} ${v}) rotate(${angle})"/>
    ${edge.label?`<rect x="${mx-width/2}" y="${my-12}" width="${width}" height="24" rx="6" fill="#fff" stroke="#d6e0ec"/>
    <text x="${mx}" y="${my+5}" fill="#415776" font-size="14">${escape(edge.label)}</text>`:""}</g>`;
}

function picture({nodes,edges}, selection) {
  const map = new Map(nodes.map(n=>[n.id,n]));
  const connectors = edges.map((edge,i)=>connector(edge,i,map,
    edges.some(e=>e.from===edge.to && e.to===edge.from),selection===i,selection!==undefined));
  return `<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="600" viewBox="0 0 1000 600" text-anchor="middle" font-family="system-ui, sans-serif" role="img" aria-label="画板，${nodes.length} 个图形，${edges.length} 条连线">
    ${selection===undefined?'<rect width="1000" height="600" fill="#fff"/>':""}
    ${connectors.join("")}
    ${nodes.map(node=>`<g transform="translate(${node.x} ${node.y})" data-node="${node.id}"><title>${escape(node.label)}</title>
      ${outline(node,colors)}${caption(node,colors)}${selection===node.id?'<rect x="-79" y="-44" width="158" height="88" rx="10" stroke="#285bee" fill="none" stroke-width="2" stroke-dasharray="5 4"/>':""}</g>`).join("")}
  </svg>`;
}

export function drawingSVG(drawing) {
  return picture(validateDrawing(drawing));
}

export function deleteSelection(drawing,selected) {
  return {
    nodes:drawing.nodes.filter(n=>n.id!==selected),
    edges:drawing.edges.filter((e,i)=>i!==selected && e.from!==selected && e.to!==selected),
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
const makePoint=(x,y)=>({x:bounded(x,80,920),y:bounded(y,45,555)});

// Prefer the requested side, then the nearest free slot in reading order.
export function nextPlacement(nodes,target,side) {
  const direction=directions[side] || [0,0];
  const x=target.x+direction[0]*214, y=target.y+direction[1]*136;
  const options=[makePoint(x,y)];
  for(let j=52;j<=555;j+=99) {
    for(let i=80;i<=920;i+=168) options.push({x:i,y:j});
  }
  const clear=p=>nodes.every(n=>Math.abs(n.x-p.x)>=160 || Math.abs(n.y-p.y)>=90);
  const available=options.filter(clear);
  if (available.length) return available.sort((a,b)=>Math.hypot(a.x-x,a.y-y)-Math.hypot(b.x-x,b.y-y))[0];
  // Users can still reach the 40-node limit with a crowded canvas.
  const space=p=>Math.min(...nodes.map(n=>Math.hypot((n.x-p.x)/160,(n.y-p.y)/90)));
  return options.sort((a,b)=>space(b)-space(a))[0];
}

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

const templates={blank:"空白画板",flow:"流程图",mind:"思维导图",store:"门店部分取消"};
function layout(readonly) {
  const tool=name=>button(name,shapes[name]);
  return `<header>
    <div class="draw-name">${icon("drawing")}<strong>画板</strong>
      ${readonly?'<span>只读</span>':`<select class="draw-template" aria-label="画板模板">
        <option value="" disabled>选择模板</option>
        ${Object.entries(templates).map(([key,title])=>`<option value="${key}">${title}</option>`).join("")}
      </select>`}
      <span class="draw-count"></span>
    </div><div class="draw-actions">
      ${readonly?"":`<div class="draw-history">${button("undo","撤销",true)}${button("redo","重做",true)}</div>`}
      ${button("download","下载 SVG")}
      ${!readonly?'<button type="button" data-draw="apply" title="应用到文档 (⌘ / Ctrl + Enter)">应用到文档</button>':""}
      ${button("close","关闭画板",true)}
    </div></header>
    <div class="draw-stage">
      <div class="draw-canvas" tabindex="0" autofocus aria-label="绘图区">
        <div class="draw-scene"></div>
        ${!readonly?`<div class="draw-ports" hidden>${Object.keys(directions).map(key=>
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
        <div>${["flow","mind","store"].map((key,i)=>`<button type="button" data-template="${key}">${icon(["connect","insert","drawing"][i])}${templates[key]}</button>`).join("")}</div>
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
          ${button("pan","平移画布",true)}
          ${button("zoomOut","缩小",true)}<button type="button" data-draw="zoom" title="切换原始大小或适应窗口"></button>${button("zoomIn","放大",true)}
          ${button("fit","适应窗口",true)}
        </div>
      </footer>
    </div>`;
}

export function openDrawing(root,drawing,{readonly=false,onApply,onClose,template="blank"}={}) {
  let model = drawing ? structuredClone(validateDrawing(drawing)) : drawingTemplate(template);
  const initial=JSON.stringify(model), undo=[], redo=[];
  const dialog=document.createElement("dialog");
  dialog.className="draw-dialog";
  dialog.setAttribute("aria-label","文档画板");
  dialog.innerHTML=layout(readonly);
  const find=selector=>dialog.querySelector(selector);
  const control=action=>find(`[data-draw="${action}"]`);
  const canvas=find(".draw-canvas"), scene=find(".draw-scene"), input=find(".draw-label");
  const inline=find(".draw-inline"), menu=find(".draw-template"), ports=find(".draw-ports");
  const palette=find(".draw-palette"), ends=find(".draw-ends");
  let chooser=null, redirect=null;
  const tell=(message,alert=false)=>{
    const status=find('[role="status"]');
    status.textContent=message;
    status.classList.toggle("draw-warning",alert);
  };
  const nodeById=id=>model.nodes.find(n=>n.id===id);
  const chosen=()=>typeof selected==="number"?model.edges[selected]:nodeById(selected);
  let selected=null, connecting=false, drag=null, typing=false, clipboard=null, hand=false, space=false;
  let scale=1, tx=0, ty=0, fitted=true;
  const zoomLimits=[.18,4];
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
    ports.hidden=!item?.kind || hideTools;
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
    const inputWidth=Math.min(canvas.clientWidth-20,clamp(156*scale,160,300));
    if (!ports.hidden) {
      for (const el of ports.children) {
        const [dx,dy]=directions[el.dataset.port];
        const halfWidth=inline.hidden?79*scale:Math.max(79*scale,inputWidth/2+2);
        el.style.left=clamp(x+dx*(halfWidth+14),14,canvas.clientWidth-14)+"px";
        el.style.top=clamp(y+dy*(Math.max(44*scale,inline.hidden?0:24)+14),14,canvas.clientHeight-14)+"px";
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
    tx=clamp(tx,38-1000*scale,canvas.clientWidth-38);
    ty=clamp(ty,38-600*scale,canvas.clientHeight-38);
    scene.style.transform=`translate(${tx}px,${ty}px) scale(${scale})`;
    canvas.style.backgroundPosition=`${tx}px ${ty}px`;
    control("zoom").textContent=Math.round(scale*100)+"%";
    control("zoomIn").disabled=scale>=zoomLimits[1];
    control("zoomOut").disabled=scale<=zoomLimits[0];
    position();
  }
  function fit() {
    const {x,y}=center();
    scale=clamp(Math.min((x-8)/500,(y-8)/300),...zoomLimits);
    tx=x-500*scale;
    ty=y-300*scale;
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
    scene.innerHTML=picture(model,readonly ? undefined : selected);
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
    find(".draw-properties").hidden=!item;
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
      item?.kind?"点 ＋ 选下一步 · 拖到图形连线 · 双击改字" :
        item?"拖动两端改接 · 双击连线写说明":"双击写字 · 拖动平移 · 滚轮缩放");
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
    if (mode!=="change" && model.nodes.length>=40) {draw();return tell("最多 40 个图形。",true);}
    if ((mode==="next" || mode==="insert") && model.edges.length>=64) {draw();return tell("最多 64 条连线。",true);}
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
    const margin=chosen()?.kind?Math.max(48,80*scale+28):32;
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
  function add(kind,{near,copy,side,point,extend=false,split,rename=true}={}) {
    if (model.nodes.length>=40) return tell("最多 40 个图形。",true);
    if ((extend || split!==undefined) && model.edges.length>=64) return tell("最多 64 条连线。",true);
    let id=1;
    while (nodeById("n"+id)) id++;
    const place=point && !extend ? makePoint(point.x,point.y) :
      nextPlacement(model.nodes,point || near || local(center()),point ? null : side);
    const next="n"+id;
    const node={id:next,kind,...place,label:copy?.label || shapes[kind],color:copy?.color || (kind==="note"?"orange":"blue")};
    const graph={...model,nodes:[...model.nodes,node]};
    if (extend) graph.edges=[...model.edges,{from:near.id,to:next,label:""}];
    const result=split===undefined ? validateDrawing(graph) : editConnection(graph,split,"insert",next);
    checkpoint();
    selected=next;
    model=result;
    hand=connecting=false;
    // On a phone, fitting the whole blank page makes the first caption unreadably small.
    if (fitted && model.nodes.length===1 && scale<.75) zoom(.9,screen(node));
    draw();
    ensureVisible();
    if (rename) edit();
    else focus();
  }
  function link(from,to,fromPort,toPort) {
    const edge={from,to,label:""};
    if (fromPort) edge.fromPort=fromPort;
    if (toPort) edge.toPort=toPort;
    try {validateDrawing({...model,edges:[...model.edges,edge]});}
    catch(error) {draw(); return tell(error.message,true);}
    checkpoint();
    selected=model.edges.push(edge)-1;
    connecting=false;
    draw();
  }
  function choose(id) {
    if (redirect && typeof id==="string") return adjust(redirect,id);
    redirect=null;
    if (connecting && chosen()?.kind && typeof id==="string") return link(selected,id);
    selected=id;
    if (typeof id!=="string") connecting=false;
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
    selected=null;
    menu.value=name;
    hand=connecting=false;
    fit();
    draw();
    focus();
  }
  function finish(apply) {
    if (!apply && !readonly && initial!==JSON.stringify(model) && !window.confirm("放弃这次画板修改？")) return;
    if (apply) onApply?.(structuredClone(validateDrawing(model)));
    observer.disconnect();
    dialog.close();
    root.replaceChildren();
    onClose?.();
  }
  function handle(name,color,keyboard=false) {
    redirect=null;
    if (name==="close") return finish(false);
    if (name==="fit") return fit();
    if (name==="zoom") return fitted?zoom(scale<.8?1:1.5):fit();
    if (name==="zoomIn") return zoom(scale*1.25);
    if (name==="zoomOut") return zoom(scale/1.25);
    if (name==="pan") {
      hand=!hand; connecting=false;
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
    if (name==="apply") return finish(true);
    if (name==="library" || name==="change" || name==="insert") return openPalette(name,{keyboard});
    if (name==="reverse") return adjust("reverse");
    if (Object.hasOwn(shapes,name)) return add(name);
    if (name==="duplicate" && chosen()?.kind) return add(chosen().kind,{near:chosen(),copy:chosen(),rename:false});
    if (name==="connect") {
      if (!chosen()?.kind) selected=null;
      hand=false;
      connecting=!connecting;
    } else if (name==="undo" || name==="redo") {
      const [from,to]=name==="undo"?[undo,redo]:[redo,undo];
      if (!from.length) return;
      to.push(model);
      model=from.pop();
      selected=null;
      connecting=false;
      menu.value="";
    } else if (name==="remove" && chosen()) {
      checkpoint();
      model=deleteSelection(model,selected);
      selected=null;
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
    if (!btn || btn.disabled || drag) return;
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
      if (drag.type==="move") model=drag.before;
      const {pointer}=drag;
      drag=null;
      if (canvas.hasPointerCapture(pointer)) canvas.releasePointerCapture(pointer);
      canvas.classList.remove("draw-panning");
      draw();
      return;
    }
    if (drag || event.isComposing || event.keyCode===229) return;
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
        if (key==="Escape" && typing) {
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
      if (mod && key.toLowerCase()==="z") {
        event.preventDefault(); handle(event.shiftKey?"redo":"undo");
      } else if (mod && key.toLowerCase()==="d" && chosen()?.kind) {
        event.preventDefault(); handle("duplicate");
      } else if (mod && key.toLowerCase()==="c" && chosen()?.kind) {
        event.preventDefault(); clipboard={...chosen()};
      } else if (mod && key.toLowerCase()==="v" && clipboard) {
        event.preventDefault(); add(clipboard.kind,{near:chosen()?.kind?chosen():clipboard,copy:clipboard,rename:false});
      } else if (mod && key==="Enter" && !control("apply").disabled) {
        event.preventDefault(); handle("apply");
      } else if (key==="Enter" && chosen() && event.target===canvas) {
        event.preventDefault();edit();
      } else if (key==="Delete" || key==="Backspace") {
        event.preventDefault();handle("remove");
      } else if (key.startsWith("Arrow") && chosen()?.kind) {
        event.preventDefault();
        const node=chosen(), d=event.shiftKey?10:1;
        checkpoint();
        node.x=bounded(node.x+(key==="ArrowLeft"?-d:key==="ArrowRight"?d:0),80,920);
        node.y=bounded(node.y+(key==="ArrowUp"?-d:key==="ArrowDown"?d:0),45,555);
        ensureVisible();
        draw();
      } else if (key.length===1 && !mod && !event.altKey && chosen() && event.target===canvas) {
        edit();
      }
    }
  });
  dialog.addEventListener("keyup",event=>{
    if (space && event.key===" ") {space=false; draw();}
  });
  if (!readonly) {
    menu.value=drawing?"":template;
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
        if (!event.isComposing) commitLabel();
      });
      // Chrome can send the last input with isComposing=true and no input after compositionend.
      field.addEventListener("compositionend",commitLabel);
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
    if (drag?.type==="move") model=drag.before;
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
    const twice=!pan && !connecting && !redirect && previousPress?.id===id && selected===id &&
      event.timeStamp-previousPress.time<410 &&
      Math.hypot(cursor.x-previousPress.x,cursor.y-previousPress.y)<8;
    previousPress=pan || connecting || twice ? null : {id,time:event.timeStamp,...cursor};
    if (twice) return target ? edit() : add("text",{point});
    if (!pan && !target && connecting && chosen()?.kind) return openPalette("next",{point});
    if (pan || !target) {
      drag={type:"pan",pointer:event.pointerId,cursor,tx,ty,clear:!pan};
      canvas.setPointerCapture(event.pointerId);
    } else {
      if (!connecting && !redirect && typeof id==="string") {
        drag={type:"move",id,pointer:event.pointerId,point,cursor,before:structuredClone(model)};
        canvas.setPointerCapture(event.pointerId);
      }
      choose(id);
    }
  });
  canvas.addEventListener("pointermove",event=>{
    if (drag?.pointer!==event.pointerId) return;
    const cursor=client(event), point=local(cursor);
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
    } else {
      const start=drag.before.nodes.find(n=>n.id===drag.id), node=nodeById(drag.id);
      node.x=bounded(start.x+point.x-drag.point.x,80,920);
      node.y=bounded(start.y+point.y-drag.point.y,45,555);
      paint();
    }
  });
  const stop=event=>{
    if (drag?.pointer!==event.pointerId) return;
    const last=drag;
    drag=null;
    const cancelled=event.type!=="pointerup";
    if (last.type==="pan") {
      canvas.classList.remove("draw-panning");
      if (!cancelled && last.clear && !last.moved) return choose(null);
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
      if (cancelled) model=last.before;
      else if (last.moved) checkpoint(last.before);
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
  root.replaceChildren(dialog);
  dialog.showModal();
  fit();
  draw();
  observer.observe(canvas);
  return dialog;
}
