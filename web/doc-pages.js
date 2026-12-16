// A single flat search result per document, or the visible parent tree when browsing.
export function pageRows(rows,folded,flat=false) {
  if (flat) return rows.map(doc=>({doc,depth:0,children:false}));
  const visible=new Set(rows.map(d=>d.id)), groups=new Map(), seen=new Set(), result=[];
  for (const doc of rows) {
    const parent=visible.has(doc.parent) ? doc.parent : null;
    if (!groups.has(parent)) groups.set(parent,[]);
    groups.get(parent).push(doc);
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
