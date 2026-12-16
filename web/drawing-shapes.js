// Names and icons are shared by the shape library, the change-shape menu and the canvas.
export const shapes={
  rect:"矩形",ellipse:"椭圆",diamond:"判断",note:"便签",text:"文字",
  circle:"圆形",triangle:"三角形",hexagon:"六边形",star:"五角星",arrow:"右箭头",
  terminator:"开始/结束",process:"子流程",data:"输入/输出",document:"文档",manual:"人工操作",
  database:"数据库",delay:"延迟",cloud:"云",server:"服务器",actor:"角色",
};

export const shapeGroups={
  "常用":["rect","ellipse","diamond","note","text"],
  "基础图形":["circle","triangle","hexagon","star","arrow"],
  "流程图":["terminator","process","data","document","manual"],
  "系统与协作":["database","delay","cloud","server","actor"],
};

export const shapeGlyphs={
  rect:"M3 5h18v14H3z",ellipse:"M2 12a10 7 0 1 0 20 0 10 7 0 1 0-20 0",
  diamond:"M2 12 12 3 22 12 12 21Z",note:"M4 3h16v12l-6 6H4z M14 21v-6h6 M8 8h8 M8 12h4",
  text:"M4 7V4h16v3 M12 4v16M8 20h8",
  circle:"M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0",triangle:"M12 3 22 20H2Z",
  hexagon:"M2 12 7 4H17L22 12 17 20H7Z",star:"M12 2 15 9 22 10 17 14 18 21 12 18 6 21 7 14 2 10 9 9Z",
  arrow:"M2 9H13V4L22 12 13 20V15H2Z",
  terminator:"M8 6H16a6 6 0 1 1 0 12H8A6 6 0 0 1 8 6Z",
  process:"M2 5H22V19H2Z M6 5V19 M18 5V19",data:"M6 5H22L18 19H2Z",
  document:"M3 4H21V18C15 14 9 23 3 19Z",manual:"M2 5H22L18 19H6Z",
  database:"M4 6a8 3 0 1 0 16 0 8 3 0 1 0-16 0M4 6V18a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0",
  delay:"M4 4H13a8 8 0 1 1 0 16H4Z",
  cloud:"M7 19a5 5 0 0 1-1-10 6 6 0 0 1 12 1 4.5 4.5 0 0 1 0 9Z",
  server:"M3 4H21V10H3Z M3 14H21V20H3Z M6 7H8M6 17H8",
  actor:"M8 7a4 4 0 1 0 8 0 4 4 0 1 0-8 0 M4 21a8 7 0 0 1 16 0",
};

// A contour drives both SVG output and clipping, including concave outlines.
// Two numbers give a vertex. Six give a cubic's two controls and end point.
function contour(first,...segments) {
  let path="M"+first.join(" ");
  const points=[first];
  for (const segment of segments) {
    if (segment.length===2) {
      path+="L"+segment.join(" ");
    } else {
      path+="C"+segment.join(" ");
      const start=points.at(-1);
      // Sample curves once, in local coordinates, to avoid DOM reads during drag.
      for (let i=1;i<24;i++) {
        const t=i/24,u=1-t;
        points.push([0,1].map(j=>u**3*start[j]+3*u*u*t*segment[j]+3*u*t*t*segment[j+2]+t**3*segment[j+4]));
      }
    }
    points.push(segment.slice(-2));
  }
  return {svg:'<path d="'+path+'Z"',points};
}

function rounded(radius) {
  const x=75-radius,y=35-radius,k=radius*.552285;
  return contour([-x,-35],[x,-35],[x+k,-35,75,-y-k,75,-y],[75,y],[75,y+k,x+k,35,x,35],
    [-x,35],[-x-k,35,-75,y+k,-75,y],[-75,-y],[-75,-y-k,-x-k,-35,-x,-35]);
}

const card=rounded(12);
const borders={
  rect:card,
  ellipse:{svg:'<ellipse rx="77" ry="39"',radii:[77,39]},
  diamond:contour([-78,0],[0,-43],[78,0],[0,43]),
  note:contour([-74,-38],[74,-38],[74,22],[58,38],[-74,38]),
  text:contour([-75,-35],[75,-35],[75,35],[-75,35]),
  circle:{svg:'<circle r="42"',radii:[42,42]},
  triangle:contour([0,-43],[77,40],[-77,40]),
  hexagon:contour([-77,0],[-55,-37],[55,-37],[77,0],[55,37],[-55,37]),
  star:contour([0,-43],[20,-16],[73,-13],[36,10],[47,40],[0,23],[-47,40],[-36,10],[-73,-13],[-20,-16]),
  arrow:contour([-76,-22],[26,-22],[26,-42],[77,0],[26,42],[26,22],[-76,22]),
  terminator:rounded(35),
  process:contour([-75,-35],[75,-35],[75,35],[-75,35]),
  data:contour([-54,-35],[76,-35],[54,35],[-76,35]),
  document:contour([-74,-37],[74,-37],[74,28],[24,7,-26,58,-74,32]),
  manual:contour([-76,-35],[76,-35],[55,35],[-55,35]),
  database:contour([-73,-27],[-73,-46,73,-46,73,-27],[73,27],[73,46,-73,46,-73,27]),
  delay:contour([-74,-36],[37,-36],[57,-36,73,-20,73,0],[73,20,57,36,37,36],[-74,36]),
  cloud:contour([-47,34],[-85,34,-87,-11,-51,-13],[-49,-33,-33,-39,-15,-34],
    [5,-51,45,-44,49,-13],[86,-10,84,34,48,34]),
  server:rounded(6),
  actor:card,
};

const details={
  note:"M58 38V22H74",process:"M-61 -35V35M61 -35V35",
  database:"M-73 -27C-73 -8 73 -8 73 -27",
  server:"M-75 -17H75 M-65 -26H-62 M-55 -26H-52 M44 -26H64",
  actor:"M-56 -9a8 8 0 1 0 16 0 8 8 0 1 0-16 0 M-63 16a15 12 0 0 1 30 0",
};

export function outline(node,colors) {
  const body=drawOutline(node,colors);
  return node.width ? `<g transform="scale(${node.width/160} ${node.height/90})">${body}</g>` : body;
}
function drawOutline(node,colors) {
  const [,stroke,fill]=colors[node.color];
  const base=borders[node.kind].svg;
  if (node.kind==="text") return base+' fill="transparent"/>';
  const border=base+' fill="'+fill+'" stroke="'+stroke+'" stroke-width="2" stroke-linejoin="round"/>';
  const d=details[node.kind];
  return border+(d?'<path d="'+d+'" fill="none" stroke="'+stroke+'" stroke-width="2" stroke-linecap="round"/>':"");
}

// Box width, height and optional offset keep labels away from icons and folded corners.
const boxes={
  diamond:[94,34], ellipse:[114,46], note:[124,56,-3,-1], circle:[56,50],
  triangle:[66,33,0,18], hexagon:[109,53], star:[56,30,0,2], arrow:[92,36,-23,0],
  terminator:[115,48], process:[112,56], data:[108,50], document:[130,52,0,-6],
  manual:[108,54], database:[126,42,0,11], delay:[114,48,-7,0], cloud:[114,40,0,8],
  server:[130,42,0,9], actor:[89,50,19,0],
};
const escape=value=>value.replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;");
const advance=char=>/[MW@#%]/.test(char) ? 1 : /[ -~]/.test(char) ? .65 : 1;
export function caption(node,colors) {
  const [w,h,a=0,b=0]=boxes[node.kind] || [130,58];
  const sx=(node.width??160)/160,sy=(node.height??90)/90;
  const width=w*sx,height=h*sy,x=a*sx,y=b*sy;
  let size=node.kind==="text" ? 21 : 17;
  let lines;
  for (;size>0;size--) {
    lines=[""];
    let used=0;
    for (const char of node.label) {
      const pixels=advance(char)*size;
      if (used+pixels>width) { lines.push(""); used=0; }
      lines[lines.length-1]+=char;
      used+=pixels;
    }
    if (size*lines.length*1.16<=height) break;
  }
  return `<text font-size="${Math.max(size,1)}" fill="${colors[node.color][3]}" font-weight="600">${lines.map((line,i)=>
    `<tspan x="${x}" y="${y+(i-(lines.length-1)/2)*size*1.16+size*.34}">${escape(line)}</tspan>`).join("")}</text>`;
}

export function endpoint(node,cx,cy) {
  const sx=(node.width??160)/160,sy=(node.height??90)/90;
  const dx=(cx-node.x)/sx,dy=(cy-node.y)/sy;
  if (!dx && !dy) return [node.x,node.y];
  const {radii,points}=borders[node.kind];
  let scale=Infinity;
  if (radii) {
    scale=1/Math.hypot(dx/radii[0],dy/radii[1]);
  } else {
    // Intersect the ray from the center with each segment of the closed contour.
    let [ax,ay]=points.at(-1);
    for (const [bx,by] of points) {
      const ex=bx-ax,ey=by-ay,det=dx*ey-dy*ex;
      if (det) {
        const t=(ax*ey-ay*ex)/det,u=(ax*dy-ay*dx)/det;
        if (t>=0 && u>=-1e-9 && u<=1+1e-9) scale=Math.min(scale,t);
      }
      ax=bx; ay=by;
    }
  }
  return [node.x+dx*scale*sx,node.y+dy*scale*sy];
}
