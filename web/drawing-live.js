// Mirror the native block merge for edits made while a save is in flight.
// A node is identified by its id. A directed edge has no separate id.
import {validateDrawing} from "./drawing.js";

function same(a,b) {
  if (a===b) return true;
  if (!a || !b || typeof a!=="object" || typeof b!=="object") return false;
  const keys=Object.keys(a);
  return keys.length===Object.keys(b).length && keys.every(k=>Object.hasOwn(b,k) && same(a[k],b[k]));
}

function pick(base,local,saved) {
  if (same(local,base)) return saved;
  if (same(saved,base) || same(local,saved)) return local;
  throw Error("画板的同一位置有不同修改");
}

const nodeKey=n=>n.id;
const edgeKey=e=>e.from+":"+e.to;
const index=(items,key)=>new Map(items.map(item=>[key(item),item]));

function groups(nodes) {
  const map=new Map();
  for (const node of nodes) if (node.group) {
    if (!map.has(node.group)) map.set(node.group,[]);
    map.get(node.group).push(node.id);
  }
  for (const ids of map.values()) ids.sort();
  return map;
}

function collisions(maps,prefix) {
  const [before,mine,theirs]=maps, used=new Set(maps.flatMap(m=>[...m.keys()]));
  const result=new Map();
  let i=1;
  for (const [key,value] of mine) {
    if (before.has(key) || !theirs.has(key) || same(value,theirs.get(key))) continue;
    while (used.has(prefix+i)) i++;
    result.set(key,prefix+(i++));
  }
  return result;
}

function remap(graph,ids,sets) {
  for (const node of graph.nodes) {
    if (ids.has(node.id)) node.id=ids.get(node.id);
    if (sets?.has(node.group)) node.group=sets.get(node.group);
  }
  for (const edge of graph.edges) {
    if (ids.has(edge.from)) edge.from=ids.get(edge.from);
    if (ids.has(edge.to)) edge.to=ids.get(edge.to);
  }
  return graph;
}

function entity(before,mine,theirs,resolve) {
  if (!before || !mine || !theirs) return pick(before,mine,theirs);
  const item={};
  for (const key of new Set([...Object.keys(theirs),...Object.keys(mine),...Object.keys(before)])) {
    const value=resolve && !same(before[key],mine[key]) && !same(before[key],theirs[key]) && !same(mine[key],theirs[key])
      ? resolve(before,key,mine[key],theirs[key]) : pick(before[key],mine[key],theirs[key]);
    if (value!==undefined) item[key]=value;
  }
  return item;
}

function entities(rows,key,resolve) {
  const maps=rows.map(items=>index(items,key));
  const [before,mine,theirs]=maps;
  if (key===edgeKey && [...before.keys()].some(k=>!mine.has(k) && !theirs.has(k))) {
    const added=m=>[...m.keys()].filter(k=>!before.has(k)).sort();
    if (!same(added(mine),added(theirs))) throw Error("同一条连线被删除或改接");
  }
  const common=k=>before.has(k) && mine.has(k) && theirs.has(k);
  const order=pick(...maps.map(m=>[...m.keys()].filter(common)));
  // Visit deleted keys too, so deleting an edited node never silently wins.
  const merged=new Map();
  for (const k of new Set(maps.flatMap(m=>[...m.keys()]))) {
    merged.set(k,entity(before.get(k),mine.get(k),theirs.get(k),resolve));
  }
  const additions=new Map(), seen=new Set();
  for (const mapping of [theirs,mine]) {
    let previous=null;
    for (const k of mapping.keys()) {
      if (common(k)) previous=k;
      else if (!before.has(k) && !seen.has(k)) {
        if (!additions.has(previous)) additions.set(previous,[]);
        additions.get(previous).push(merged.get(k));
        seen.add(k);
      }
    }
  }
  return [...(additions.get(null)||[]),...order.flatMap(k=>[merged.get(k),...(additions.get(k)||[])])];
}

function merge(base,local,saved,resolve) {
  if (same(base,local) || same(base,saved) || same(local,saved))
    return {graph:structuredClone(pick(base,local,saved)),ids:new Map(),sets:new Map()};
  const mine=structuredClone(local), graphs=[base,mine,saved];
  const nodes=collisions(graphs.map(g=>index(g.nodes,nodeKey)),"n");
  remap(mine,nodes);
  const names=collisions(graphs.map(g=>groups(g.nodes)),"g");
  remap(mine,new Map(),names);
  const version=pick(base.version,mine.version,saved.version);
  const graph={
    ...(version?{version}:{}),
    nodes:entities(graphs.map(g=>g.nodes),nodeKey,resolve),
    edges:entities(graphs.map(g=>g.edges),edgeKey,resolve),
  };
  return {graph:structuredClone(validateDrawing(graph)),ids:nodes,sets:names};
}

export function mergeDrawing(base,local,saved,resolve) {
  try {
    [base,local,saved].forEach(validateDrawing);
    return merge(base,local,saved,resolve).graph;
  } catch {return null;}
}

// The server can assign a fresh id to a concurrent addition. Match the exact
// sent shape, never a label or a position alone. Do not guess on ambiguity.
function acknowledgedKeys(previous,sent,saved) {
  const ids=new Map(), sets=new Map();
  const old=index(previous.nodes,nodeKey), local=index(sent.nodes,nodeKey), actual=index(saved.nodes,nodeKey);
  const shape=({id,group,...rest})=>rest;
  for (const [key,node] of local) {
    if (old.has(key) || same(actual.get(key),node)) continue;
    if (actual.has(key) && same(shape(actual.get(key)),shape(node)) && actual.get(key).group!==node.group)
      continue;
    const matches=saved.nodes.filter(n=>!old.has(n.id) && !local.has(n.id) && same(shape(n),shape(node)));
    if (matches.length!==1) throw Error("无法确认新增图形的编号");
    ids.set(key,matches[0].id);
  }
  const oldGroups=groups(previous.nodes);
  const expected=groups(remap(structuredClone(sent),ids).nodes), assigned=groups(saved.nodes);
  for (const [key,members] of expected) {
    if (oldGroups.has(key) || same(assigned.get(key),members)) continue;
    const matches=[...assigned].filter(([id,items])=>!oldGroups.has(id) && same(items,members));
    if (matches.length!==1) throw Error("无法确认图形组合");
    sets.set(key,matches[0][0]);
  }
  return {ids,sets};
}

// Walk the local undo/redo stacks backwards, replaying each local operation
// over the new board. Unsafe steps are skipped instead of undoing another
// writer's changes. Remote revisions themselves never become undo steps.
function history(stack,oldGraph,nextGraph) {
  const result=[];
  for (let i=stack.length-1;i>=0;i--) {
    const prior=stack[i];
    const next=mergeDrawing(oldGraph,prior,nextGraph);
    if (next && !same(next,nextGraph)) {
      result.unshift(next);
      nextGraph=next;
    }
    oldGraph=prior;
  }
  return result;
}

export function rebaseDrawing({base,local,saved,ack,undo=[],redo=[]}) {
  try {
    [base,local,saved].forEach(validateDrawing);
    const sent=ack || base;
    validateDrawing(sent);
    const fixed=ack ? acknowledgedKeys(base,sent,saved) : {ids:new Map(),sets:new Map()};
    const adjust=g=>remap(structuredClone(g),fixed.ids,fixed.sets);
    const update=merge(validateDrawing(adjust(sent)),validateDrawing(adjust(local)),saved);
    const map=g=>remap(adjust(g),update.ids,update.sets);
    const current=map(local);
    const rebase=stack=>same(current,update.graph) ? stack.map(map) : history(stack.map(map),current,update.graph);
    return {
      graph:update.graph,undo:rebase(undo),redo:rebase(redo),
      nodeId:key=>update.ids.get(key) || fixed.ids.get(key) || key,
    };
  } catch {return null;}
}

// Transport and offline persistence belong to the document. The editor owns
// its viewport, gesture, focused label and local history across revisions.
export function drawingSession({initial,read,busy,install,undo,redo,onLive,notify}) {
  let base=structuredClone(initial), mirrored=base;
  let active=false, conflict=false, updating=false;
  const queue=[];
  const allocated=new Set();
  function reserve(graph) {
    for (const node of graph.nodes) {
      allocated.add(node.id);
      if (node.group) allocated.add(node.group);
    }
  }
  reserve(initial);

  function status(message,failed=false) {
    conflict=failed;
    notify(message,failed);
  }

  function apply({saved,ack}) {
    const local=read();
    if (same(saved,ack || base) || same(saved,local)) {
      base=saved;
      status(same(saved,local) ? "已同步" : "等待同步");
      return true;
    }
    const next=rebaseDrawing({base,local,saved,ack,undo,redo});
    if (!next) {
      status("画板有冲突，已保留本地修改。请返回文档对照处理。",true);
      return false;
    }
    base=saved;
    reserve(next.graph);
    if (!same(next.graph,local)) {
      updating=true;
      try {
        undo.splice(0,undo.length,...next.undo);
        redo.splice(0,redo.length,...next.redo);
        install(next);
      } finally {updating=false;}
    }
    status(same(saved,next.graph) ? "已同步" : "等待同步");
    return true;
  }

  function receive(graph,{ack}={}) {
    try {validateDrawing(graph);} catch {return false;}
    reserve(graph);
    const update={saved:structuredClone(graph),ack:ack && structuredClone(ack)};
    if (!active) {
      queue.splice(0,queue.length,update);
      return true;
    }
    if (busy() || queue.length) {
      queue.push(update);
      return true;
    }
    if (!apply(update)) return false;
    // During a synchronous receive the document takes the merged snapshot.
    mirrored=structuredClone(read());
    return true;
  }

  function changed(force=false) {
    if (!active || updating || busy()) return;
    const graph=read();
    if (!graph.nodes.length || graph.nodes.some(n=>!n.label.trim())) return;
    while (queue.length) {
      const update=queue.shift();
      if (!apply(update)) {
        queue.length=0;
        // A gesture can finish after the document has accepted a revision.
        // Preserve the completed local snapshot for its comparison dialog.
        if (!force) {
          mirrored=structuredClone(validateDrawing(read()));
          onLive(structuredClone(mirrored),{conflict:true});
        }
        return false;
      }
      mirrored=base;
    }
    if (!force && same(mirrored,read())) return;
    mirrored=structuredClone(validateDrawing(read()));
    if (!conflict) status(same(mirrored,base) ? "已同步" : "等待同步");
    // The parent persists locally immediately and coalesces network writes.
    onLive(structuredClone(mirrored));
    return true;
  }

  // Never reuse an id from a deleted shape. While coediting, identical
  // untitled additions on two clients must also have distinct identities.
  function fresh(candidate) {
    let id=candidate;
    if (active || allocated.has(id)) {
      do {id=candidate[0]+(10000000+crypto.getRandomValues(new Uint32Array(1))[0]%90000000);}
      while (allocated.has(id));
    }
    allocated.add(id);
    return id;
  }

  return {
    receive,changed,status,fresh,
    identifyCopies({graph,copies}) {
      const ids=new Map(copies.map(n=>[n.id,fresh(n.id)]));
      const sets=new Map([...groups(copies).keys()].map(key=>[key,fresh(key)]));
      remap(graph,ids,sets);
    },
    active:()=>active,conflicted:()=>conflict,busy:()=>active && (busy() || queue.length>0),
    start(){
      if (active || busy()) return;
      active=true;
      if (changed(true)===false) active=false;
    },
  };
}
