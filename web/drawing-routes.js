// The same coordinates are used by the editor, read-only preview and SVG export.
const directions={left:[-1,0],right:[1,0],top:[0,-1],bottom:[0,1]};
const angle=(dx,dy)=>Math.atan2(dy,dx)*180/Math.PI;
const clamp=(n,lo,hi)=>Math.max(lo,Math.min(n,hi));
const distance=([x,y],[u,v])=>Math.abs(x-u)+Math.abs(y-v);

function anchor(node,side,other,endpoint) {
  if (!side) return endpoint(node,other.x,other.y);
  const [dx,dy]=directions[side];
  return endpoint(node,node.x+dx*200,node.y+dy*200);
}

// Retain the old quadratic geometry for existing diagrams and their reverse links.
function quadratic(a,b,bend,endpoint) {
  const dx=b.x-a.x,dy=b.y-a.y,length=Math.hypot(dx,dy)||1;
  const cx=(a.x+b.x)/2-bend*dy/length,cy=(a.y+b.y)/2+bend*dx/length;
  const [x,y]=endpoint(a,cx,cy),[u,v]=endpoint(b,cx,cy);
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
        distance(a,p)>0) result.pop();
    result.push(p);
  }
  return result;
}

// A port first extends outside the node's 160 × 90 bounding box. Test a
// direct corridor, then the two possible turns and clear lanes around nodes.
// Keep the search bounded even while dragging a node on a dense diagram.
function elbow(a,b,start,end,map,back,endpoint) {
  const dx=b.x-a.x,dy=b.y-a.y;
  const horizontal=Math.abs(dx)*90>=Math.abs(dy)*160;
  const sign=(horizontal?dx:dy)<0?-1:1;
  if (back && !start && !end && Math.abs(dx)<204 && Math.abs(dy)<132)
    start=end=horizontal ? (sign>0?"bottom":"top") : (sign>0?"left":"right");
  start ||= horizontal ? dx>=0?"right":"left" : dy>=0?"bottom":"top";
  end ||= horizontal ? dx>=0?"left":"right" : dy>=0?"top":"bottom";
  const first=anchor(a,start,b,endpoint),last=anchor(b,end,a,endpoint);
  const stub=(node,side)=>{
    const [sx,sy]=directions[side];
    // Do not double back between adjacent nodes closer than two stubs.
    const toward=node===a?1:-1;
    const w=dx*sx*toward>=160?Math.min(96,Math.abs(dx)/2):96;
    const h=dy*sy*toward>=90?Math.min(60,Math.abs(dy)/2):60;
    return [clamp(node.x+sx*w,1,999),clamp(node.y+sy*h,1,599)];
  };
  const left=stub(a,start),right=stub(b,end);
  const [x,y]=left,[u,v]=right;
  const nodes=Array.from(map.values());
  let best,score=Infinity;
  function consider(...turns) {
    const points=[left,...turns,right];
    let cost=turns.length*14;
    for(let i=1;i<points.length;i++) {
      const from=points[i-1],to=points[i];
      const len=distance(from,to);
      if (!len) continue;
      cost+=len;
      if (cost>=score) return;
      const minX=Math.min(from[0],to[0]),maxX=Math.max(from[0],to[0]);
      const minY=Math.min(from[1],to[1]),maxY=Math.max(from[1],to[1]);
      for (const node of nodes) {
        if(maxX>node.x-82 && minX<node.x+82 && maxY>node.y-47 && minY<node.y+47)
          cost+=node===a || node===b ? 100000 : 10000;
      }
    }
    if (cost<score) {best=points;score=cost;}
  }
  const viaX=t=>consider([t,y],[t,v]);
  const viaY=t=>consider([x,t],[u,t]);
  // Two opposing connections should not share the same line.
  if (back && horizontal && x!==u) viaY(clamp(sign>0?Math.max(y,v)+60:Math.min(y,v)-60,1,599));
  else if (back && !horizontal && y!==v) viaX(clamp(sign>0?Math.min(x,u)-96:Math.max(x,u)+96,1,999));
  if (score>=10000) {
    if (x===u || y===v) consider();
    else {
      // Facing ports get a balanced Z, perpendicular ones a single turn.
      if (directions[start][0]*directions[end][0]===-1) viaX((x+u)/2);
      if (directions[start][1]*directions[end][1]===-1) viaY((y+v)/2);
      if (score>=10000) {
        consider([x,v]);
        consider([u,y]);
        viaX((x+u)/2);
        viaY((y+v)/2);
      }
    }
    if (score>=10000) {
      for(const node of nodes) {
        viaX(Math.max(1,node.x-96));
        viaX(Math.min(999,node.x+96));
        viaY(Math.max(1,node.y-60));
        viaY(Math.min(599,node.y+60));
      }
    }
  }
  const points=simplify([first,...best,last]);
  const [px,py]=points.at(-2)||first;
  // Place the label on a long segment rather than straddling a bend.
  let length=0,mx=first[0],my=first[1];
  for(let i=1;i<points.length;i++) {
    const [x,y]=points[i-1],[u,v]=points[i];
    const len=distance(points[i-1],points[i]);
    if(len>length){length=len;mx=(x+u)/2;my=(y+v)/2;}
  }
  return {path:"M"+points.map(p=>p.join(" ")).join("L"),x:first[0],y:first[1],u:last[0],v:last[1],
    angle:angle(last[0]-px,last[1]-py),mx,my};
}

export function edgeGeometry(edge,map,back,endpoint) {
  const a=map.get(edge.from),b=map.get(edge.to);
  const {route,fromPort,toPort}=edge;
  if (route==="elbow") return elbow(a,b,fromPort,toPort,map,back,endpoint);
  if (!fromPort && !toPort && route!=="straight")
    return quadratic(a,b,route==="curve"?96:back?68:0,endpoint);
  const [x,y]=anchor(a,fromPort,b,endpoint),[u,v]=anchor(b,toPort,a,endpoint);
  // Keep manually picked ports stable if a node is moved behind its peer.
  if (!route) {
    const facesAway=(side,dx,dy)=>side && directions[side][0]*dx+directions[side][1]*dy<=0;
    if (facesAway(fromPort,u-x,v-y) || facesAway(toPort,x-u,y-v))
      return elbow(a,b,fromPort,toPort,map,back,endpoint);
  }
  if (route==="curve" || (!route && back)) return curve([x,y],[u,v],fromPort,toPort);
  return {path:`M${x} ${y}L${u} ${v}`,x,y,u,v,angle:angle(u-x,v-y),mx:(x+u)/2,my:(y+v)/2};
}
