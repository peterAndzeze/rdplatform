// One portable model drives the editor, the embedded preview and the exported SVG.
// Only validated geometry, fixed paints and XML-escaped text reach the SVG.
const colors = {
  blue:["蓝","#4269d7","#edf3ff","#1c3d95"], teal:["青","#178777","#e4f8f1","#0c594f"],
  orange:["橙","#cf8227","#fff3dc","#854307"], purple:["紫","#8660c1","#f4eeff","#553786"],
  gray:["灰","#78899f","#f1f4f8","#37465a"], red:["红","#d95e60","#ffeded","#993d43"],
};
const shapes = {rect:"矩形",ellipse:"椭圆",diamond:"判断",note:"便签",text:"文字"};
const glyphs = {
  rect:"M3 5h18v14H3z",ellipse:"M2 12a10 7 0 1 0 20 0 10 7 0 1 0-20 0",
  diamond:"M2 12 12 3 22 12 12 21Z",note:"M4 3h16v12l-6 6H4z M14 21v-6h6 M8 8h8 M8 12h4",
  text:"M4 7V4h16v3 M12 4v16M8 20h8",connect:"M3 16h7V7h11 M17 3l4 4-4 4",
  undo:"M9 4 3 10l6 6 M3 10h11q7 0 7 9",redo:"M15 4l6 6-6 6 M21 10H10q-7 0-7 9",
  remove:"M4 6h16 M9 6V3h6v3 M6 6l1 15h10l1-15 M10 10v7 M14 10v7",
  download:"M12 3v12 M7 10l5 5 5-5 M4 14v6h16v-6",close:"M5 5l14 14M5 19 19 5",
  zoom:"M9 3H3v6M3 15v6h6M15 21h6v-6M21 9V3h-6",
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
    if (!onlyFields(edge,["from","to","label"]) || !ids.has(edge.from) || !ids.has(edge.to) || edge.from === edge.to) throw new Error("请选择两个不同的图形。");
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

function outline(node) {
  const [,stroke,fill] = colors[node.color];
  const paint = `fill="${fill}" stroke="${stroke}" stroke-width="2" stroke-linejoin="round"`;
  if (node.kind === "diamond") return `<path d="M-78 0 0 -43 78 0 0 43Z" ${paint}/>`;
  if (node.kind === "ellipse") return `<ellipse rx="77" ry="39" ${paint}/>`;
  if (node.kind === "text") return '<rect x="-75" y="-35" width="150" height="70" fill="transparent"/>';
  if (node.kind === "note") return `<path d="M-74 -38H74V22L58 38H-74Z" ${paint}/><path d="M58 38V22H74" fill="none" stroke="${stroke}" stroke-width="2"/>`;
  return `<rect x="-75" y="-35" width="150" height="70" rx="12" ${paint}/>`;
}

const measure = text => Array.from(text).reduce((width,c)=>width+(/[ -~]/.test(c) ? .65 : 1),0);
function caption(node) {
  const dim = node.kind === "diamond" ? [94,34] : node.kind === "ellipse" ? [114,46] : [130,58];
  let lines, size = node.kind === "text" ? 21 : 17;
  do {
    lines = [""];
    for (const char of node.label) {
      if (measure(lines.at(-1)+char)*size > dim[0]) lines.push("");
      lines[lines.length-1] += char;
    }
    if (size*lines.length*1.16 <= dim[1]) break;
    size--;
  } while (size > 5);
  return `<text font-size="${size}" fill="${colors[node.color][3]}" font-weight="600">${lines.map((line,i)=>
    `<tspan x="0" y="${(i-(lines.length-1)/2)*size*1.16+size*.34}">${escape(line)}</tspan>`).join("")}</text>`;
}

// Clip arrows to the actual shape boundaries. Reciprocal edges use opposite curves.
function endpoint(node,cx,cy) {
  const dx=cx-node.x, dy=cy-node.y;
  const scale = node.kind === "diamond" ? Math.abs(dx/78)+Math.abs(dy/43) :
    node.kind === "ellipse" ? Math.hypot(dx/77,dy/39) :
      Math.max(Math.abs(dx/75),Math.abs(dy/(node.kind==="note"?38:35)));
  return [node.x+dx/Math.max(1,scale),node.y+dy/Math.max(1,scale)];
}

function connector(edge,i,map,back,selected,editing) {
  const a=map.get(edge.from), b=map.get(edge.to);
  const dx=b.x-a.x,dy=b.y-a.y, length=Math.hypot(dx,dy)||1;
  const bend = back ? 68 : 0;
  const cx=(a.x+b.x)/2-bend*dy/length, cy=(a.y+b.y)/2+bend*dx/length;
  const [x,y]=endpoint(a,cx,cy),[u,v]=endpoint(b,cx,cy);
  const path=`M${x} ${y}Q${cx} ${cy} ${u} ${v}`;
  const color=selected?"#2355ee":"#768ba8";
  const angle=Math.atan2(v-cy,u-cx)*180/Math.PI;
  const width=Math.ceil(measure(edge.label)*14)+16;
  const mx=bounded((x+2*cx+u)/4,width/2,1000-width/2),my=bounded((y+2*cy+v)/4,14,586);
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
      ${outline(node)}${caption(node)}${selection===node.id?'<rect x="-79" y="-44" width="158" height="88" rx="10" stroke="#285bee" fill="none" stroke-width="2" stroke-dasharray="5 4"/>':""}</g>`).join("")}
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

function button(name,title,compact=false) {
  return `<button type="button" data-draw="${name}" aria-label="${title}" title="${title}">${icon(name)}${compact?"":title}</button>`;
}

export function openDrawing(root,drawing,{readonly=false,onApply,onClose}={}) {
  let model = drawing ? structuredClone(validateDrawing(drawing)) : drawingTemplate("flow");
  const initial=JSON.stringify(model), undo=[], redo=[];
  let selected=model.nodes[0]?.id ?? null, connecting=false, drag=null, typing=false;
  const dialog=document.createElement("dialog");
  dialog.className="draw-dialog";
  dialog.setAttribute("aria-label","文档画板");
  dialog.innerHTML=`<header><div class="draw-name">${icon("drawing")}<strong>画板</strong>
    <span class="draw-count"></span></div><div class="draw-actions">
    ${button("download","下载 SVG")}${!readonly?'<button type="button" data-draw="apply">应用到文档</button>':""}
    ${button("close","关闭画板",true)}</div></header>
    ${readonly?"":`<div class="draw-tools">
      <select class="draw-template" aria-label="画板模板">
        <option value="" disabled>选择模板</option><option value="flow">流程图</option>
        <option value="mind">思维导图</option><option value="store">门店部分取消</option><option value="blank">空白画板</option>
      </select>
      <span class="draw-shapes">${Object.entries(shapes).map(([kind,title])=>button(kind,title)).join("")}</span>
      ${button("connect","连线")}<div class="draw-actions">${button("undo","撤销",true)}${button("redo","重做",true)}${button("remove","删除",true)}</div>
    </div>`}
    <div class="draw-canvas" tabindex="-1" autofocus></div>
    ${readonly?"":`<div class="draw-properties">
      <label><span>图形文字</span><input aria-label="编辑选中文字" class="draw-label" type="text" autocomplete="off"></label>
      <div class="draw-colors">${Object.entries(colors).map(([key,[name]])=>`<button type="button" data-color="${key}" aria-label="${name}色" title="${name}色"></button>`).join("")}</div>
    </div>`}
    <footer><span role="status"></span>${button("zoom","放大画布")}</footer>`;
  const find=selector=>dialog.querySelector(selector);
  const control=action=>find(`[data-draw="${action}"]`);
  const canvas=find(".draw-canvas"), input=find(".draw-label"), menu=find(".draw-template");
  const chosen=()=>typeof selected==="number"?model.edges[selected]:model.nodes.find(n=>n.id===selected);
  const tell=message=>{find('[role="status"]').textContent=message;};
  function draw() {
    canvas.innerHTML=picture(model,readonly ? undefined : selected);
    if (!model.nodes.length) canvas.insertAdjacentHTML("beforeend",'<p>从工具栏添加第一个图形</p>');
    find(".draw-count").textContent=`${model.nodes.length} 个图形 · ${model.edges.length} 条连线`;
    const empty=!model.nodes.length;
    control("download").disabled=empty;
    if (readonly) return tell("只读 · 可下载独立 SVG");
    control("apply").disabled=empty;
    control("undo").disabled=!undo.length;
    control("redo").disabled=!redo.length;
    const item=chosen();
    control("remove").disabled=!item;
    control("connect").setAttribute("aria-pressed",String(connecting));
    if (document.activeElement!==input) input.value=item?.label || "";
    input.disabled=!item;
    input.placeholder=item?.kind?"填写图形文字":"可选，例如「是」";
    find(".draw-properties label span").textContent=typeof selected==="number"?"连线说明":"图形文字";
    dialog.querySelectorAll("[data-color]").forEach(btn=>{
      btn.disabled=!item?.kind;
      btn.setAttribute("aria-pressed",String(item?.color===btn.dataset.color));
    });
    tell(connecting ? item?.kind?"点击另一个图形，完成有向连线":"请选择连线起点" :
      item?.kind?"拖动或用方向键移动图形 · 双击改字" :
        item?"已选连线，可编辑说明或删除":"点击图形或连线进行编辑");
  }

  function checkpoint(before=model) {
    undo.push(structuredClone(before));
    if (undo.length>60) undo.shift();
    redo.length=0;
  }
  function add(kind) {
    if (model.nodes.length>=40) return tell("最多 40 个图形。");
    let id=1;
    while (model.nodes.some(node=>node.id==="n"+id)) id++;
    let place;
    for (let y=90;y<=540&&!place;y+=100) {
      for (let x=100;x<=900;x+=195) {
        if (model.nodes.every(node=>Math.abs(node.x-x)>155||Math.abs(node.y-y)>85)) {
          place={x,y};
          break;
        }
      }
    }
    checkpoint();
    selected="n"+id; connecting=false;
    model.nodes.push({id:selected,kind,...(place || {x:500,y:300}),label:shapes[kind],color:kind==="note"?"orange":"blue"});
    draw();
    input.focus();
    input.select();
  }
  function choose(id) {
    if (connecting && chosen()?.kind && typeof id==="string") {
      const edge={from:selected,to:id,label:""};
      try {validateDrawing({...model,edges:[...model.edges,edge]});}
      catch(error) {return tell(error.message);}
      checkpoint();
      selected=model.edges.push(edge)-1;
      connecting=false;
    } else {
      selected=id;
      if (typeof selected!=="string") connecting=false;
    }
    draw();
  }
  function finish(apply) {
    if (!apply && !readonly && initial!==JSON.stringify(model) && !window.confirm("放弃这次画板修改？")) return;
    if (apply) onApply?.(structuredClone(validateDrawing(model)));
    dialog.close();
    root.replaceChildren();
    onClose?.();
  }
  function handle(name,color) {
    if (name==="close") return finish(false);
    if (name==="zoom") {
      const zoomed=canvas.classList.toggle("draw-zoomed");
      control(name).lastChild.textContent=zoomed?"适应窗口":"放大画布";
      control(name).setAttribute("aria-label",control(name).lastChild.textContent);
      control(name).title=control(name).lastChild.textContent;
      if (zoomed) {
        const target=chosen()?.kind ? chosen() : model.nodes[0];
        canvas.scrollLeft=(target?.x || 500)*1.35-canvas.clientWidth/2;
        canvas.scrollTop=(target?.y || 300)*1.35-canvas.clientHeight/2;
      }
      return;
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
    if (Object.hasOwn(shapes,name)) return add(name);
    if (name==="connect") {
      if (!chosen()?.kind) selected=null;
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
    draw();
  }
  dialog.addEventListener("cancel",event=>{event.preventDefault();finish(false);});
  dialog.addEventListener("click",event=>{
    event.stopPropagation();
    const btn=event.target.closest("button");
    if (!btn || btn.disabled) return;
    try {handle(btn.dataset.draw,btn.dataset.color);}
    catch(error) {tell(error.message);}
  });
  dialog.addEventListener("keydown",event=>{
    event.stopPropagation();
    if (readonly || drag) return;
    if (event.target===input) {
      if (!event.isComposing && event.key==="Enter") input.blur();
      return;
    }
    if (event.target===menu) return;
    const key=event.key;
    if ((event.metaKey || event.ctrlKey) && key.toLowerCase()==="z") {
      event.preventDefault(); handle(event.shiftKey?"redo":"undo");
    } else if (key==="Delete" || key==="Backspace") {
      event.preventDefault();handle("remove");
    } else if (key==="Escape" && connecting) {
      event.preventDefault();connecting=false;draw();
    } else if (key.startsWith("Arrow") && chosen()?.kind) {
      event.preventDefault();
      const node=chosen(), d=event.shiftKey?10:1;
      checkpoint();
      node.x=bounded(node.x+(key==="ArrowLeft"?-d:key==="ArrowRight"?d:0),80,920);
      node.y=bounded(node.y+(key==="ArrowUp"?-d:key==="ArrowDown"?d:0),45,555);
      draw();
    }
  });
  if (!readonly) {
    menu.value=drawing?"":"flow";
    menu.onchange=()=>{
      if (model.nodes.length && JSON.stringify(model)!==initial && !window.confirm("用模板替换画板当前内容？可撤销。")) {
        menu.value="";
        return;
      }
      checkpoint();
      model=drawingTemplate(menu.value);
      selected=model.nodes[0]?.id ?? null;
      connecting=false;
      draw();
    };
    input.addEventListener("input",event=>{
      event.stopPropagation();
      const item=chosen();
      if (!item) return;
      if (!typing) checkpoint();
      typing=true;
      item.label=Array.from(input.value).slice(0,item.kind?50:20).join("");
      if (input.value!==item.label && !event.isComposing) input.value=item.label;
      draw();
    });
    input.addEventListener("blur",()=>{
      if (typing && chosen()?.kind && !chosen().label.trim()) {
        const original=undo.at(-1)?.nodes.find(n=>n.id===selected);
        chosen().label=original?.label || shapes[chosen().kind];
        input.value=chosen().label;
        draw();
      }
      typing=false;
    });
    const pointer=event=>{
      const svg=canvas.querySelector("svg");
      return new DOMPoint(event.clientX,event.clientY).matrixTransform(svg.getScreenCTM().inverse());
    };
    // The SVG is replaced after selection. Match successive clicks by stable
    // model identity, because native dblclick also requires the same DOM node.
    let previousPress=null;
    canvas.addEventListener("pointerdown",event=>{
      if (!event.isPrimary || event.button!==0) return;
      const target=event.target.closest("[data-node],[data-edge]");
      if (!target) return;
      input.blur();
      canvas.focus({preventScroll:true});
      const id=target.dataset.node ?? Number(target.dataset.edge);
      const edit=!connecting && previousPress?.id===id && selected===id &&
        event.timeStamp-previousPress.time<410 &&
        Math.hypot(event.clientX-previousPress.x,event.clientY-previousPress.y)<8;
      previousPress=connecting || edit ? null : {id,time:event.timeStamp,x:event.clientX,y:event.clientY};
      if (edit) {
        event.preventDefault();
        input.focus();
        input.select();
        return;
      }
      const moving=!connecting && typeof id==="string";
      if (moving) {
        drag={id, pointer:event.pointerId, point:pointer(event),before:structuredClone(model)};
        canvas.setPointerCapture(event.pointerId);
      }
      choose(id);
    });
    canvas.addEventListener("pointermove",event=>{
      if (drag?.pointer!==event.pointerId) return;
      const point=pointer(event);
      const start=drag.before.nodes.find(n=>n.id===drag.id), node=model.nodes.find(n=>n.id===drag.id);
      node.x=bounded(start.x+point.x-drag.point.x,80,920);
      node.y=bounded(start.y+point.y-drag.point.y,45,555);
      draw();
    });
    const stop=event=>{
      if (drag?.pointer!==event.pointerId) return;
      if (JSON.stringify(model)!==JSON.stringify(drag.before)) {
        checkpoint(drag.before);
        previousPress=null;
      }
      drag=null;
      draw();
    };
    canvas.addEventListener("pointerup",stop);
    canvas.addEventListener("pointercancel",stop);
    canvas.addEventListener("lostpointercapture",stop);
  }
  root.replaceChildren(dialog);
  draw();
  dialog.showModal();
  return dialog;
}
