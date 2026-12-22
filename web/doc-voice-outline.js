// Keep the transcript separate from the proposed document until explicit insertion.
export const glossary = input=>[...new Set(input.split(/[,，、;；\n]/u).map(t=>t.trim()).filter(Boolean))];

export function applySuggestion(text,{original,suggested,start,end}) {
  const chars=Array.from(text);
  if (!Number.isInteger(start) || !Number.isInteger(end) || start<0 || end>chars.length ||
      end<=start || chars.slice(start,end).join("")!==original || !suggested)
    throw Error("口述文字已变化，请直接校对。");
  return chars.slice(0,start).join("")+suggested+chars.slice(end).join("");
}

const headings=["背景与目标","业务规则","验收标准","待确认"];

export function validateDraft(result) {
  const valid=(v,n)=>typeof v==="string" && v.trim() && Array.from(v).length<=n && !/[\x00-\x08\x0a-\x1f]/.test(v);
  if(result?.model!=="local-qwen" || !valid(result.title,40) ||
      !Array.isArray(result.sections) || !result.sections.length ||
      !result.sections.every(s=>headings.includes(s?.heading)
        && Array.isArray(s.items) && s.items.length && s.items.every(t=>valid(t,2000))))
    throw Error("本机 Qwen 未返回可用草稿，原文已保留。");
  return result;
}

export function draftPlan(doc,index,result,total) {
  const draft=validateDraft(result);
  const rows=[];
  const existing=!!doc.title.trim();
  const includeTitle=existing && doc.title.trim()!==draft.title;
  if (includeTitle) rows.push({type:"heading1",text:draft.title});
  for(const {heading,items} of draft.sections) {
    rows.push({type:includeTitle ? "heading2" : "heading1",text:heading});
    for(const text of items) rows.push({type:heading==="背景与目标" ? "paragraph" : "bullet",text});
  }
  const first=Math.max(index,0);
  const empty=doc.blocks[first]?.type==="paragraph" && !doc.blocks[first].text && !doc.block_ids?.[first];
  const at=empty ? first : index+1;
  const remove=empty ? 1 : 0;
  if(doc.blocks.length+rows.length-remove>200 ||
      total+rows.reduce((n,b)=>n+Array.from(b.text).length,0)>40000)
    throw Error("插入后超过 200 块或 40,000 字，请分篇。口述原稿已保留。");
  return {at,remove,title:existing ? doc.title : draft.title,rows};
}

export async function organize(scope,text,signal) {
  const res=await fetch("/api/documents/voice",{method:"POST",headers:{"Content-Type":"application/json"},
    credentials:"same-origin",mode:"same-origin",redirect:"error",cache:"no-store",signal,
    body:JSON.stringify({...scope,mode:"outline",text})});
  if (!res.ok) {
    if([401,403,404,409].includes(res.status))throw Error("文档授权已变化，请重新打开。");
    throw Error(({400:"请核对口述文字。一次最多整理 12,000 字、160 句，每句不超过 2,000 字。",
      502:"整理结果不完整，请重试或分段整理。",503:"本机 Qwen 暂不可用，未切换其他模型。"
    })[res.status] || "整理失败，原文已保留。");
  }
  return validateDraft(await res.json());
}

export function previewDraft(box,draft) {
  box.replaceChildren();
  const add=(tag,value)=>{
    const el=document.createElement(tag);
    el.textContent=value;
    box.append(el);
  };
  const title=document.createElement("input");
  title.className="dv-title";
  title.setAttribute("aria-label","草稿标题");
  title.maxLength=40;
  title.value=draft.title;
  title.autocomplete="off";
  title.oninput=()=>{draft.title=title.value.trim();};
  box.append(title);
  for(const group of draft.sections) {
    add("h4",group.heading);
    group.items.forEach((item,i)=>{
      const row=document.createElement("div"),text=document.createElement("p");
      const control=document.createElement("label"),choice=document.createElement("select");
      text.textContent=item;
      control.className="dv-move";
      control.title="调整归类";
      control.innerHTML='<svg viewBox="0 0 20 20" aria-hidden="true"><path d="m3 6 4-4 4 4M7 2v12m2 0 4 4 4-4m-4 4V6" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" fill="none"/></svg>';
      choice.setAttribute("aria-label","调整归类 · "+item.slice(0,40));
      for(const name of headings)choice.add(new Option(name,name,false,name===group.heading));
      choice.onchange=()=>{
        const destination=choice.value;
        if(destination===group.heading || !headings.includes(destination))return;
        const groups=new Map(draft.sections.map(s=>[s.heading,s.items]));
        group.items.splice(i,1);
        if(!groups.has(destination))groups.set(destination,[]);
        groups.get(destination).push(item);
        draft.sections=headings.filter(h=>groups.get(h)?.length).map(heading=>({heading,items:groups.get(heading)}));
        previewDraft(box,draft);
        const moved=Array.from(box.querySelectorAll("select")).filter(s=>s.value===destination).at(-1);
        moved.focus({preventScroll:true});
        moved.closest("div").scrollIntoView({block:"nearest"});
      };
      control.append(choice);
      row.append(text,control);
      box.append(row);
    });
  }
  box.scrollTop=0;
}
