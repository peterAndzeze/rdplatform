// Route in world coordinates. Editor, read-only preview and SVG share this geometry.
const directions={left:[-1,0],right:[1,0],top:[0,-1],bottom:[0,1]};
const angle=(dx,dy)=>Math.atan2(dy,dx)*180/Math.PI;
const clamp=(n,lo,hi)=>Math.max(lo,Math.min(n,hi));
const distance=([x,y],[u,v])=>Math.abs(x-u)+Math.abs(y-v);
const halfW=node=>(node.width??160)/2,halfH=node=>(node.height??90)/2;

function anchor(node,side,other,endpoint) {
  if (!side) return endpoint(node,other.x,other.y);
  const [dx,dy]=directions[side];
  return endpoint(node,node.x+dx*1200,node.y+dy*900);
}


// Retain the old quadratic geometry for existing diagrams and their reverse links.
function quadratic(a,b,bend,endpoint,boxes) {
  const dx=b.x-a.x,dy=b.y-a.y,length=Math.hypot(dx,dy)||1;
  const cx=(a.x+b.x)/2-bend*dy/length,cy=(a.y+b.y)/2+bend*dx/length;
  const [x,y]=endpoint(a,cx,cy),[u,v]=endpoint(b,cx,cy);
  if (boxes && arcBlocked([x,y],[cx,cy],[u,v],boxes,a,b)) return null;
  return {path:`M${x} ${y}Q${cx} ${cy} ${u} ${v}`,x,y,u,v,
    mx:(x+2*cx+u)/4,my:(y+2*cy+v)/4,angle:angle(u-cx,v-cy)};
}

function curve([x,y],[u,v],start,end) {
  const dx=u-x,dy=v-y,length=Math.hypot(dx,dy)||1;
  const reach=clamp(length*.43,45,160);
  // Bend the arc even for ports on the same horizontal or vertical line.
  const perpendicular=start && end && Math.abs(directions[start][0])!==Math.abs(directions[end][0]);
  const normal=perpendicular?0:Math.min(64,reach*.6)/length;
  const control=(x,y,side,sign)=>{
    const [tx,ty]=directions[side]||[sign*dx/length,sign*dy/length];
    return [x+tx*reach-dy*normal,y+ty*reach+dx*normal];
  };
  const [p,q]=control(x,y,start,1),[r,s]=control(u,v,end,-1);
  return {path:`M${x} ${y}C${p} ${q} ${r} ${s} ${u} ${v}`,x,y,u,v,
    mx:(x+3*p+3*r+u)/8,my:(y+3*q+3*s+v)/8,angle:angle(u-r,v-s)};
}

function simplify(points) {
  const result=[];
  for(const p of points) {
    const a=result.at(-2),b=result.at(-1);
    if (b && !distance(b,p)) continue;
    if (a && ((a[0]===b[0] && b[0]===p[0]) || (a[1]===b[1] && b[1]===p[1])) &&
        distance(a,b)+distance(b,p)===distance(a,p)) result.pop();
    result.push(p);
  }
  return result;
}


const cache=new WeakMap();
function obstacles(map) {
  // A redraw normally passes a fresh Map, but callers may also drag in place.
  const prior=cache.get(map);
  if (prior && map.size===prior.boxes.length && prior.boxes.every(b=>
    map.get(b.node.id)===b.node && b.x===b.node.x && b.y===b.node.y &&
    b.w===halfW(b.node) && b.h===halfH(b.node))) return prior;
  const boxes=Array.from(map.values(),node=>({node,x:node.x,y:node.y,w:halfW(node),h:halfH(node)}));
  const result={boxes};
  cache.set(map,result);
  return result;
}

// Clip a line segment against the open interior of each padded rectangle.
// Endpoints may sit exactly on a routing lane.
function blocked([x,y],[u,v],boxes,skipA,skipB,margin=0) {
  const dx=u-x,dy=v-y;
  const minX=Math.min(x,u),maxX=Math.max(x,u),minY=Math.min(y,v),maxY=Math.max(y,v);
  for (const b of boxes) {
    if (b.node===skipA || b.node===skipB) continue;
    const w=b.w+margin,h=b.h+margin;
    if (maxX<=b.x-w || minX>=b.x+w || maxY<=b.y-h || minY>=b.y+h) continue;
    if (!dx || !dy) return true;
    const tx=(b.x-x)/dx,rx=w/Math.abs(dx),ty=(b.y-y)/dy,ry=h/Math.abs(dy);
    if (Math.max(tx-rx,ty-ry,0)<Math.min(tx+rx,ty+ry,1)) return true;
  }
  return false;
}

// A grid spanning actual obstacle boundaries has the same size for a small
// diagram and a diagram spanning millions of units. Build it only when a
// direct lane fails, then share its occupancy across connectors in this frame.
function grid(boxes,gap) {
  const axis=(key,half)=>Array.from(new Set(boxes.flatMap(b=>
    [b[key]-b[half]-gap,b[key],b[key]+b[half]+gap]))).sort((a,b)=>a-b);
  const xs=axis("x","w"),ys=axis("y","h"),cols=xs.length;
  const xi=new Map(xs.map((n,i)=>[n,i])),yi=new Map(ys.map((n,i)=>[n,i]));
  const cell=([x,y])=>yi.get(y)*cols+xi.get(x);
  const point=i=>[xs[i%cols],ys[Math.floor(i/cols)]];
  const occupied=new Uint8Array(cols*ys.length);
  for (const {x,y,w,h} of boxes) {
    const start=xi.get(x-w-gap)+1,end=xi.get(x+w+gap);
    for(let row=yi.get(y-h-gap)+1;row<yi.get(y+h+gap);row++)
      occupied.fill(1,row*cols+start,row*cols+end);
  }
  // Parallel boundaries often differ by just a few units. All lanes which
  // open before the next lane closes can use the same track. Jump between
  // tracks rather than expanding the entire Cartesian product of coordinates.
  function tracks(values,key,half) {
    const opens=new Set(boxes.map(b=>b[key]+b[half]+gap));
    const closes=new Set(boxes.map(b=>b[key]-b[half]-gap));
    const lanes=[];
    let latest=0;
    for (let i=0;i<values.length;i++) {
      if (opens.has(values[i])) {
        if (latest!==null && values[i]-values[latest]>32) lanes.push(latest);
        latest=i;
      }
      if (closes.has(values[i])) {
        if (latest!==null) {lanes.push(latest);latest=null;}
        if (values[i]-values[lanes.at(-1)]>32) lanes.push(i);
      }
    }
    if (latest!==null) lanes.push(latest);
    const previous=[],next=[];
    let j=0;
    for(let i=0;i<values.length;i++) {
      if (lanes[j]===i) ++j;
      next[i]=lanes[j]??values.length;
      previous[i]=lanes[j-1]===i?lanes[j-2]??-1:lanes[j-1]??-1;
    }
    return {previous,next};
  }
  return {occupied,cell,point,cols,rows:ys.length,xt:tracks(xs,"x","w"),yt:tracks(ys,"y","h")};
}

// Small binary heap for best-first search. Each turn adds to the travel cost.
function enqueue(heap,item) {
  let i=heap.length;
  while (i>0) {
    const parent=(i-1)>>1;
    if (heap[parent].score<=item.score) break;
    heap[i]=heap[parent];
    i=parent;
  }
  heap[i]=item;
}
function pop(heap) {
  const first=heap[0],last=heap.pop();
  if (!heap.length) return first;
  let i=0;
  while (2*i+1<heap.length) {
    let child=2*i+1;
    if (child+1<heap.length && heap[child+1].score<heap[child].score) child++;
    if (last.score<=heap[child].score) break;
    heap[i]=heap[child];
    i=child;
  }
  heap[i]=last;
  return first;
}

function port(node,side,gap) {
  const [dx,dy]=directions[side];
  return [node.x+dx*(halfW(node)+gap),node.y+dy*(halfH(node)+gap)];
}

function detour(layout,a,b,start,end,preferred,endpoint,gap) {
  const {boxes}=layout;
  const {cell,point,occupied,cols,rows,xt,yt}=layout[gap]??=grid(boxes,gap);
  function ports(node,forced,other) {
    const choices=new Map();
    for (const side of forced?[forced]:Object.keys(directions)) {
      const p=port(node,side,gap),id=cell(p);
      if (occupied[id]) continue;
      const tip=anchor(node,side,other,endpoint);
      if (!blocked(tip,p,boxes,node)) choices.set(id,{tip,p,side});
    }
    return choices;
  }
  const sources=ports(a,start,b),goals=ports(b,end,a);
  if (!sources.size || !goals.size) return;
  const heap=[],costs=new Map(),target=[b.x,b.y];
  const goalX=[],goalY=[];
  for (const i of goals.keys()) {
    goalX.push(i%cols);
    goalY.push(Math.floor(i/cols));
  }
  function offer(i,p,prev,cost,vertical) {
    if (occupied[i] || costs.get(i)<=cost) return;
    costs.set(i,cost);
    // A slight heuristic bias reduces exploration on large, open diagrams.
    enqueue(heap,{i,p,prev,cost,vertical,score:cost+1.15*distance(p,target)});
  }
  for (const [i,{p,tip,side}] of sources) {
    offer(i,p,null,distance(tip,p)+(side===preferred?0:22),p[0]===tip[0]);
  }
  // Bound interactive work even in the presence of overlapping obstacles.
  for (let visited=0;heap.length && visited<4096;visited++) {
    const item=pop(heap),{i,p,cost}=item;
    if (costs.get(i)<cost) continue;
    if (goals.has(i)) {
      const points=[goals.get(i).tip];
      let step=item;
      while (step.prev) {points.push(step.p);step=step.prev;}
      points.push(step.p,sources.get(step.i).tip);
      const path=simplify(points.reverse());
      return path.length>1 ? path : undefined;
    }
    function visit(offset,stride) {
      const j=i+offset*stride;
      if (item.prev?.i===j || costs.get(j)<=cost) return;
      const step=offset<0?-stride:stride;
      for (let k=i;k!==j;) if (occupied[k+=step]) return;
      const vertical=stride!==1,q=point(j);
      offer(j,q,item,cost+distance(p,q)+(item.vertical===vertical?0:24),vertical);
    }
    function scan(pos,tracks,goals,n,stride) {
      let next=tracks.next[pos],prev=tracks.previous[pos];
      for (const v of goals) {
        if (v>pos && v<next) next=v;
        if (v<pos && v>prev) prev=v;
      }
      if (prev>=0) visit(prev-pos,stride);
      if (next<n) visit(next-pos,stride);
    }
    scan(i%cols,xt,goalX,cols,1);
    scan(Math.floor(i/cols),yt,goalY,rows,cols);
  }
}

// Prefer the center of a long segment. A label can slide along that segment
// so its full rectangle clears nodes even when the line passes very close.
function labelPoint(points,label,boxes) {
  const w=Math.ceil(Array.from(label).reduce((n,c)=>n+(/[ -~]/.test(c)?9.1:14),0))/2+10;
  const segments=points.slice(1).map((to,i)=>({from:points[i],to,len:distance(points[i],to)}))
    .sort((a,b)=>b.len-a.len);
  const midpoint=([x,y],[u,v])=>[(x+u)/2,(y+v)/2];
  for (const {from,to} of segments) {
    const center=midpoint(from,to);
    if (!label) return center;
    const axis=from[0]===to[0]?1:0;
    const lo=Math.min(from[axis],to[axis]),hi=Math.max(from[axis],to[axis]);
    const intervals=[];
    for (const b of boxes) {
      if (axis && Math.abs(center[0]-b.x)<b.w+w) intervals.push([b.y-b.h-14,b.y+b.h+14]);
      if (!axis && Math.abs(center[1]-b.y)<b.h+14) intervals.push([b.x-b.w-w,b.x+b.w+w]);
    }
    intervals.sort((a,b)=>a[0]-b[0]);
    let closest=null,left=lo;
    for (const [start,end] of intervals.concat([[hi,hi]])) {
      if (start>=left && left<=hi) {
        const p=clamp(center[axis],left,Math.min(start,hi));
        if (closest===null || Math.abs(p-center[axis])<Math.abs(closest-center[axis])) closest=p;
      }
      left=Math.max(left,end);
    }
    if (closest!==null) {center[axis]=closest;return center;}
  }
  return midpoint(segments[0].from,segments[0].to);
}

function elbow(a,b,edge,layout,back,endpoint) {
  const {boxes}=layout;
  const dx=b.x-a.x,dy=b.y-a.y,w=halfW(a)+halfW(b),h=halfH(a)+halfH(b);
  const horizontal=Math.abs(dx)*h>=Math.abs(dy)*w;
  const sign=(horizontal?dx:dy)<0?-1:1;
  let start=edge.fromPort,end=edge.toPort;
  if (back && !start && !end && Math.abs(dx)<w+44 && Math.abs(dy)<h+42)
    start=end=horizontal ? (sign>0?"bottom":"top") : (sign>0?"left":"right");
  start ||= horizontal ? dx>=0?"right":"left" : dy>=0?"bottom":"top";
  end ||= horizontal ? dx>=0?"left":"right" : dy>=0?"top":"bottom";
  const first=anchor(a,start,b,endpoint),last=anchor(b,end,a,endpoint);
  const [x,y]=port(a,start,16),[u,v]=port(b,end,16);
  const candidates=[];
  function viaX(t) {candidates.push(start==="top" || start==="bottom" ?
    [[x,y],[t,y],[t,v],[u,v]] : [[t,y],[t,v]]);}
  function viaY(t) {candidates.push(start==="left" || start==="right" ?
    [[x,y],[x,t],[u,t],[u,v]] : [[x,t],[u,t]]);}
  // Use opposite lanes for reciprocal branches when neither endpoint is pinned.
  if (back && horizontal && x!==u) viaY(sign>0?Math.max(a.y+halfH(a),b.y+halfH(b))+16:Math.min(a.y-halfH(a),b.y-halfH(b))-16);
  if (back && !horizontal && y!==v) viaX(sign>0?Math.min(a.x-halfW(a),b.x-halfW(b))-16:Math.max(a.x+halfW(a),b.x+halfW(b))+16);
  if (first[0]===last[0] || first[1]===last[1]) candidates.push([]);
  if (directions[start][0]*directions[end][0]===-1) viaX((x+u)/2);
  if (directions[start][1]*directions[end][1]===-1) viaY((y+v)/2);
  candidates.push([[first[0],last[1]]],[[last[0],first[1]]]);
  if (start===end) {
    if (start==="left" || start==="right") viaX(start==="left"?Math.min(x,u):Math.max(x,u));
    else viaY(start==="top"?Math.min(y,v):Math.max(y,v));
  }
  // Keep the short two-turn fast path. It avoids building a routing grid on
  // most diagrams and preserves explicit sides for backward-facing ports.
  const outward=(p,q,side)=>(q[0]-p[0])*directions[side][0]+(q[1]-p[1])*directions[side][1]>0;
  function clear(points) {
    if (points.length<2 || !outward(first,points[1],start) || !outward(last,points.at(-2),end)) return false;
    for(let i=1;i<points.length;i++) {
      const p=points[i-1],q=points[i];
      if (p[0]!==q[0] && p[1]!==q[1]) return false;
      if (blocked(p,q,boxes,i===1?a:null,i===points.length-1?b:null,2)) return false;
    }
    return true;
  }
  let points;
  for (const turns of candidates) {
    const path=simplify([first,...turns,last]);
    if (clear(path)) {points=path;break;}
  }
  // Tight passages can require less than the normal 12-unit margin.
  for(const gap of [12,2,0]) {
    if (points) break;
    points=detour(layout,a,b,edge.fromPort,edge.toPort,start,endpoint,gap);
  }
  // A locked port may be physically covered by another shape. Stay finite
  // and preserve the selected endpoint even when no route can escape.
  points ||= simplify([first,[x,y],[x,v],[u,v],last]);
  const [px,py]=points.at(-2)||first;
  const [mx,my]=labelPoint(points,edge.label,boxes);
  return {path:"M"+points.map(p=>p.join(" ")).join("L"),x:points[0][0],y:points[0][1],
    u:points.at(-1)[0],v:points.at(-1)[1],angle:angle(points.at(-1)[0]-px,points.at(-1)[1]-py),mx,my};
}

// The reverse arc may meet a blocker even if the direct chord is clear.
function arcBlocked([x,y],[cx,cy],[u,v],boxes,a,b) {
  let prev=[x,y];
  for (let i=1;i<=8;i++) {
    const t=i/8,s=1-t;
    const next=[s*s*x+2*s*t*cx+t*t*u,s*s*y+2*s*t*cy+t*t*v];
    if (blocked(prev,next,boxes,a,b,5)) return true;
    prev=next;
  }
  return false;
}

export function edgeGeometry(edge,map,back,endpoint) {
  const a=map.get(edge.from),b=map.get(edge.to);
  const {route,fromPort,toPort}=edge;
  if (route==="elbow") return elbow(a,b,edge,obstacles(map),back,endpoint);
  if (!fromPort && !toPort && route==="curve") return quadratic(a,b,96,endpoint);
  const [x,y]=anchor(a,fromPort,b,endpoint),[u,v]=anchor(b,toPort,a,endpoint);
  if (!route) {
    const layout=obstacles(map);
    const facesAway=(side,dx,dy)=>side && directions[side][0]*dx+directions[side][1]*dy<=0;
    if (facesAway(fromPort,u-x,v-y) || facesAway(toPort,x-u,y-v) ||
        blocked([x,y],[u,v],layout.boxes,a,b,8))
      return elbow(a,b,edge,layout,back,endpoint);
    if (!fromPort && !toPort) return quadratic(a,b,back?68:0,endpoint,back?layout.boxes:null) ||
      elbow(a,b,edge,layout,back,endpoint);
  }
  if (route==="curve" || (!route && back)) return curve([x,y],[u,v],fromPort,toPort);
  return {path:`M${x} ${y}L${u} ${v}`,x,y,u,v,angle:angle(u-x,v-y),mx:(x+u)/2,my:(y+v)/2};
}
