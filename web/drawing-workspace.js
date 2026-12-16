// Geometry in document units. Zoom, selection and guides belong to the current view only.
export const LIMIT=10_000_000;
const clamp=(n,a,b)=>Math.max(a,Math.min(b,n));
const integer=(n,min=-LIMIT,max=LIMIT)=>clamp(Math.round(n),min,max);
export const frame=node=>({
  left:node.x-(node.width??160)/2,right:node.x+(node.width??160)/2,
  top:node.y-(node.height??90)/2,bottom:node.y+(node.height??90)/2,
});
export function bounds(items) {
  const rects=items.map(frame);
  return {left:Math.min(...rects.map(b=>b.left)),right:Math.max(...rects.map(b=>b.right)),
    top:Math.min(...rects.map(b=>b.top)),bottom:Math.max(...rects.map(b=>b.bottom))};
}

export function expanded(graph) {
  if (graph.version===2 || graph.nodes.length>40 || graph.edges.length>64 ||
      graph.nodes.some(n=>n.group || n.width || n.x<80 || n.x>920 || n.y<45 || n.y>555))
    return {...graph,version:2};
  return graph;
}

export function members(nodes,ids) {
  const groups=new Set(nodes.filter(n=>ids.has(n.id) && n.group).map(n=>n.group));
  return nodes.filter(n=>ids.has(n.id) || groups.has(n.group));
}
export function inside(nodes,a,b) {
  const hit=new Set();
  for (const n of nodes) {
    const box=frame(n);
    if (box.left<=Math.max(a.x,b.x) && box.right>=Math.min(a.x,b.x) &&
        box.top<=Math.max(a.y,b.y) && box.bottom>=Math.min(a.y,b.y)) hit.add(n.id);
  }
  return members(nodes,hit);
}
function fresh(prefix,used) {
  let i=1;
  while(used.has(prefix+i)) i++;
  used.add(prefix+i);
  return prefix+i;
}
export function groupNodes(graph,ids,remove=false) {
  const selected=members(graph.nodes,ids);
  if (selected.length<2) return graph;
  const key=fresh("g",new Set(graph.nodes.map(n=>n.group)));
  const nodes=graph.nodes.map(n=>{
    if (!selected.includes(n)) return n;
    const copy={...n};
    if (remove) delete copy.group;
    else copy.group=key;
    return copy;
  });
  return expanded({...graph,nodes});
}

export function subset(graph,ids) {
  const nodes=members(graph.nodes,ids);
  const included=new Set(nodes.map(node=>node.id));
  return {nodes,edges:graph.edges.filter(e=>included.has(e.from) && included.has(e.to))};
}
export function duplicate(graph,piece) {
  if (piece.nodes.length+graph.nodes.length>160 || piece.edges.length+graph.edges.length>256)
    throw new Error("复制后超过 160 个图形或 256 条连线。");
  const used=new Set(graph.nodes.map(n=>n.id)), groups=new Set(graph.nodes.map(n=>n.group));
  const ids=new Map(), mapped=new Map();
  let offset=32;
  while (offset<=32*160 && graph.nodes.some(n=>piece.nodes.some(p=>n.x===p.x+offset && n.y===p.y+offset))) offset+=32;
  const dx=Math.min(offset,LIMIT-Math.max(...piece.nodes.map(n=>n.x)));
  const dy=Math.min(offset,LIMIT-Math.max(...piece.nodes.map(n=>n.y)));
  const copies=piece.nodes.map(n=>{
    const copy={...n,id:fresh("n",used),x:n.x+dx,y:n.y+dy};
    ids.set(n.id,copy.id);
    if (n.group) {
      if (!mapped.has(n.group)) mapped.set(n.group,fresh("g",groups));
      copy.group=mapped.get(n.group);
    }
    return copy;
  });
  const edges=piece.edges.map(e=>({...e,from:ids.get(e.from),to:ids.get(e.to)}));
  return {graph:expanded({...graph,nodes:graph.nodes.concat(copies),edges:graph.edges.concat(edges)}),copies};
}

// Choose the closest matching centers or edges in a constant screen-pixel radius.
function align(rect,obstacles,axis,tolerance,handle) {
  if (!tolerance) return null;
  const [a,b]=axis==="x"?["left","right"]:["top","bottom"];
  const anchors=box=>[box[a],(box[a]+box[b])/2,box[b]];
  let best=null;
  for (const other of obstacles) {
    for (const start of handle?[rect[handle]]:anchors(rect)) {
      for (const value of anchors(other)) {
        const distance=Math.abs(value-start);
        if (distance<=tolerance && (!best || distance<best.distance))
          best={axis,value,offset:value-start,other,distance};
      }
    }
  }
  return best;
}
export function translate(graph,ids,dx,dy,tolerance=0) {
  const moving=members(graph.nodes,ids),box=bounds(moving);
  const others=graph.nodes.filter(n=>!moving.includes(n)).map(frame);
  const target={left:box.left+dx,right:box.right+dx,top:box.top+dy,bottom:box.bottom+dy};
  const x=align(target,others,"x",tolerance), y=align(target,others,"y",tolerance);
  const shift=(axis,value)=>integer(value,-LIMIT-Math.min(...moving.map(n=>n[axis])),LIMIT-Math.max(...moving.map(n=>n[axis])));
  const u=shift("x",dx+(x?.offset??0)),v=shift("y",dy+(y?.offset??0));
  const nodes=graph.nodes.map(n=>moving.includes(n)?{...n,x:n.x+u,y:n.y+v}:n);
  return {graph:expanded({...graph,nodes}),guides:[x,y].filter(Boolean)};
}

export function resize(graph,id,handle,dx,dy,ratio=false,tolerance=0) {
  const node=graph.nodes.find(n=>n.id===id),box=frame(node);
  const w=node.width??160,h=node.height??90;
  const sx=handle.includes("e")?1:handle.includes("w")?-1:0;
  const sy=handle.includes("s")?1:handle.includes("n")?-1:0;
  const others=graph.nodes.filter(n=>n!==node).map(frame);
  const target={left:box.left+dx,right:box.right+dx,top:box.top+dy,bottom:box.bottom+dy};
  const x=sx && align(target,others,"x",tolerance,sx>0?"right":"left");
  const y=sy && align(target,others,"y",tolerance,sy>0?"bottom":"top");
  let width=w+sx*(dx+(x?.offset??0)),height=h+sy*(dy+(y?.offset??0));
  if (ratio) {
    const k=Math.abs(width/w-1)>Math.abs(height/h-1)?width/w:height/h;
    const scale=clamp(k,Math.max(48/w,32/h),Math.min(1200/w,900/h));
    width=w*scale; height=h*scale;
  }
  width=integer(width,48,1200); height=integer(height,32,900);
  const changed={...node,width,height,x:integer(node.x+sx*(width-w)/2),y:integer(node.y+sy*(height-h)/2)};
  const result=frame(changed);
  const guides=[x,y].filter(g=>g && Math.abs(g.value-result[g.axis==="x"?(sx>0?"right":"left"):(sy>0?"bottom":"top")])<=1);
  return {graph:{...graph,version:2,nodes:graph.nodes.map(n=>n===node?changed:n)},guides};
}

// Search outwards around the cursor. No fixed page or fixed grid of slots.
export function freePoint(nodes,origin,side) {
  const x=origin.x+({left:-1,right:1}[side]||0)*((origin.width??160)/2+134);
  const y=origin.y+({top:-1,bottom:1}[side]||0)*((origin.height??90)/2+91);
  function point(i,j) {
    const p={x:integer(x+i*178),y:integer(y+j*110)};
    return nodes.every(n=>Math.abs(n.x-p.x)>=(n.width??160)/2+80 || Math.abs(n.y-p.y)>=(n.height??90)/2+45) ? p : null;
  }
  for (let radius=0;radius<=96;radius++) {
    for (let i=-radius;i<=radius;i++) {
      for (const [a,b] of [[i,-radius],[i,radius],[-radius,i],[radius,i]]) {
        const p=point(a,b);
        if (p) return p;
      }
    }
  }
  return {x:integer(x),y:integer(y)};
}
