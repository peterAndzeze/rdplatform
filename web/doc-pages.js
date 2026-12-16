// A single flat search result per document, or the visible parent tree when browsing.
export function pageRows(rows,folded,flat=false) {
  if (flat) return rows.map(doc=>({doc,depth:0,children:false}));
  const visible=new Map(rows.map(d=>[d.id,d.project])), groups=new Map(), seen=new Set(), result=[];
  for (const doc of rows) {
    const parent=doc.parent && visible.get(doc.parent)===doc.project ? doc.parent : null;
    if (!groups.has(parent)) groups.set(parent,[]);
    groups.get(parent).push(doc);
  }
  // Workspace rows are newest first. Positions only compare within a project and parent.
  for (const siblings of groups.values()) {
    if (siblings.every(d=>Number.isInteger(d.position))) {
      siblings.sort((a,b)=>a.project.localeCompare(b.project) || a.position-b.position);
    }
  }
  function walk(id,depth) {
    for (const doc of groups.get(id) || []) {
      if (seen.has(doc.id)) continue;
      seen.add(doc.id);
      result.push({doc,depth,children:groups.has(doc.id)});
      if (!folded.has(doc.id)) walk(doc.id,depth+1);
    }
  }
  walk(null,0);
  return result;
}

export function ancestors(rows,doc) {
  const byId=new Map(rows.map(d=>[d.id,d])), chain=[], seen=new Set([doc?.id]);
  let item=doc;
  while (item?.parent && !seen.has(item.parent)) {
    item=byId.get(item.parent);
    if (!item || item.project!==doc.project) break;
    seen.add(item.id);
    chain.unshift(item);
  }
  return chain;
}
