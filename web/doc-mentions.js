// Quoted comments use the same UTF-16 offsets as the rich-text editor. Nothing
// from a comment becomes part of the editable DOM, document body or exports.
export function validSelection(doc,block,selection) {
  const row = doc.blocks[doc.block_ids?.indexOf(block)];
  if (!block || !row || ["table","image","drawing"].includes(row.type) || !selection) return false;
  const {start,end,quote} = selection;
  return Number.isInteger(start) && Number.isInteger(end) && start >= 0 && start < end && end <= row.text.length &&
    !/[\udc00-\udfff]/.test(row.text[start]) && !/[\udc00-\udfff]/.test(row.text[end]) &&
    row.text.slice(start,end) === quote && !!quote.trim();
}

function token(name) {
  return new RegExp("@"+name.replace(/[.*+?^${}()|[\]\\]/g,"\\$&")+"(?![\\p{L}\\p{N}_])","gu");
}

function selectedPeople(people,text) {
  return (people || []).filter(({name})=>token(name).test(text));
}

export function mentionPayload(notes) {
  const mentions = selectedPeople(notes.mentions,notes.text).map(person=>person.id);
  return {...(mentions.length ? {mentions} : {}),
    ...(!notes.reply && notes.selection ? {selection:notes.selection} : {})};
}

export function mentionContent(row,esc) {
  const hits = (row.mentions || []).flatMap(({name,id}) =>
    Array.from(row.text.matchAll(token(name)),match=>({start:match.index,end:match.index+match[0].length,id})));
  let cursor=0, html="";
  for (const {start,end,id} of hits.sort((a,b)=>a.start-b.start || b.end-a.end)) {
    if (start < cursor) continue;
    html+=esc(row.text.slice(cursor,start))+`<span class="dm-mention" title="${esc(id)}">${esc(row.text.slice(start,end))}</span>`;
    cursor=end;
  }
  return html+esc(row.text.slice(cursor));
}

function recipients(notes,esc) {
  if (!notes.mentions?.length) return "";
  return '<small>发送后提醒</small>'+notes.mentions.map(({name,id},i)=>
    `<button class="dm-mention" type="button" data-dm="remove" data-index="${i}" title="${esc(id)}" aria-label="取消提醒 ${esc(name)}">${esc(name)} ×</button>`).join("");
}

export function mentionControls(notes,esc) {
  return `<div class="dm-picker" id="dm-choices" role="listbox" aria-label="选择提醒成员" hidden></div>
    <div class="dm-recipients">${recipients(notes,esc)}</div>`;
}

function rangeFor(field,{start,end,quote}) {
  if (!field || field.textContent.slice(start,end)!==quote) return;
  const tree = document.createTreeWalker(field,NodeFilter.SHOW_TEXT);
  const range = document.createRange();
  let offset=0;
  while (tree.nextNode()) {
    const node=tree.currentNode, last=offset+node.length;
    if (offset <= start && start < last) range.setStart(node,start-offset);
    if (end <= last) {
      range.setEnd(node,end-offset);
      return range;
    }
    offset=last;
  }
}

export function bindMentions({root,api,esc,time,notify,current,getDoc,getNotes,busy,showPanel,open,expire}) {
  const controller = new AbortController();
  const listen = (node,type,fn) => node.addEventListener(type,fn,{signal:controller.signal});
  const find = selector=>root.querySelector(selector);
  const bell = find(".dm-bell");
  const dialog=document.createElement("dialog");
  dialog.className="dialog dm-inbox";
  dialog.setAttribute("aria-label","提到我的评论");
  find(".docs").append(dialog);
  const registry=window.CSS?.highlights;
  const highlightKeys=["doc-comment","doc-comment-active"];
  const ranges=new Map();
  let picker, inboxRequest=0;

  function failed(error) {
    if (!current()) return;
    if (error.status===401 && expire) return expire();
    notify(error.message,true);
  }

  function getRange({block_id,selection}) {
    const doc=getDoc();
    if (!selection || !validSelection(doc,block_id,selection)) return;
    const index=doc.block_ids.indexOf(block_id);
    return rangeFor(find(`.docs-block[data-index="${index}"] .docs-text[contenteditable]`),selection);
  }

  function clearHighlights() {
    ranges.clear();
    for (const key of highlightKeys) registry?.delete(key);
  }

  function paint() {
    if (controller.signal.aborted) return;
    clearHighlights();
    const notes=getNotes(), normal=[], active=[];
    for (const row of getDoc()?.comments || []) {
      const selected=row.id===notes.currentThread;
      // Hide the underline after a resolution, unless someone explicitly
      // follows a link to that already-resolved thread.
      if (row.resolved && (!selected || notes.resolvedRevision!==row.revision)) continue;
      const range=getRange(row);
      if (!range) continue;
      ranges.set(row.id,range);
      (selected ? active : normal).push(range);
    }
    const drafting=!notes.reply && find(".dm-selection") && getRange({block_id:notes.block,selection:notes.selection});
    if (drafting) active.push(drafting);
    if (!registry || !window.Highlight) return;
    if (normal.length) registry.set(highlightKeys[0],new Highlight(...normal));
    if (active.length) registry.set(highlightKeys[1],new Highlight(...active));
  }

  function select(index,start,end) {
    const doc=getDoc(), block=doc.block_ids?.[index];
    if (busy() || !doc?.id || !doc.can_edit) return;
    const selection={start,end,quote:doc.blocks[index].text.slice(start,end)};
    if (!validSelection(doc,block,selection)) return notify(block ? "请选中完整的文字" : "请先保存新增段落",true);
    Object.assign(getNotes(),{block,selection,reply:"",currentThread:""});
    showPanel("comments");
    find(".dc-compose")?.focus();
  }

  function locate(id) {
    const row=getDoc().comments.find(c=>c.id===id);
    if (!row || !getRange(row)) return notify("选中文字已变动，暂时无法定位。",true);
    getNotes().currentThread=id;
    getNotes().resolvedRevision=row.resolved ? row.revision : null;
    if (window.matchMedia("(max-width:990px)").matches) showPanel("");
    root.querySelectorAll(".dc-thread").forEach(item=>item.classList.toggle("dm-current",item.dataset.thread===id));
    paint();
    const range=ranges.get(id);
    if (!range) return;
    if (!registry || !window.Highlight) {
      const selection=document.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
    }
    const rect=range.getBoundingClientRect();
    const header=find(".docs-head")?.getBoundingClientRect().height || 0;
    window.scrollBy({top:rect.top-header-Math.max(20,(window.innerHeight-header-rect.height)/2),behavior:"instant"});
  }

  function thread(id) {
    const row=getDoc().comments.find(c=>c.id===id);
    if (!row) return false;
    const notes=getNotes();
    notes.currentThread=id;
    notes.resolvedRevision=row.resolved ? row.revision : null;
    if (row.resolved) notes.unresolved=false;
    if (window.matchMedia("(max-width:990px)").matches) find(".docs").classList.remove("is-toggled");
    showPanel("comments");
    find(`.dc-thread[data-thread="${CSS.escape(id)}"]`)?.scrollIntoView({block:"center"});
    return true;
  }

  // Fetch only while a picker is open, and discard the response if the draft
  // was replaced, the document changed, or access was refreshed in the interim.
  function hidePicker() {
    if (!picker) return;
    picker.field.removeAttribute("aria-activedescendant");
    picker.field.removeAttribute("aria-controls");
    picker.list.hidden=true;
    picker.list.replaceChildren();
    picker=null;
  }

  function showPeople() {
    const {people,list,query,field}=picker;
    const matches=people.filter(({name,id})=>(name+" "+id).toLowerCase().includes(query));
    picker.matches=matches;
    picker.index=0;
    list.innerHTML=matches.map(({name,id},i)=>
      `<button type="button" class="dm-member" id="dm-option-${i}" role="option" aria-selected="${i===0}" tabindex="-1" data-dm="choose" data-index="${i}">
        <span>${esc(Array.from(name)[0])}</span><strong>${esc(name)}</strong><small>${esc(id)}</small></button>`).join("") ||
      `<p>${people.length ? "未找到匹配成员" : "没有其他成员可查看这篇文档"}</p>`;
    if (matches.length) field.setAttribute("aria-activedescendant","dm-option-0");
    else field.removeAttribute("aria-activedescendant");
    list.scrollTop=0;
    list.scrollIntoView({block:"nearest"});
  }

  async function suggest(field) {
    const end=field.selectionEnd;
    const match=field.value.slice(0,end).match(/@([^@\s]{0,48})$/u);
    if (!match || field.selectionStart!==end || field.readOnly) return hidePicker();
    const query=match[1].toLowerCase(), start=end-match[0].length;
    if (picker?.field===field && picker.start===start) {
      Object.assign(picker,{query,end});
      if (picker.people) showPeople();
      return;
    }
    hidePicker();
    const list=find(".dm-picker");
    const session=picker={field,list,query,start,end};
    list.hidden=false;
    list.innerHTML="<p>正在加载成员…</p>";
    field.setAttribute("aria-controls",list.id);
    try {
      const result=await api("document_mention_members",{document:getDoc().id});
      if (!current() || picker!==session || !root.contains(field)) return;
      picker.people=result.members;
      showPeople();
    } catch (error) {
      if (session!==picker) return;
      hidePicker();
      failed(error);
    }
  }

  function choose(i) {
    const target=picker?.matches?.[i];
    if (!target || busy()) return;
    const {field,start,end}=picker;
    const notes=getNotes(), people=notes.mentions || [];
    const value="@"+target.name+" ";
    if (field.value.length+value.length-end+start>field.maxLength) return notify("评论长度不能超过 1,000 字",true);
    if (!people.some(m=>m.id===target.id)) {
      if (people.length>=20) return notify("每条评论最多提醒 20 人",true);
      notes.mentions=[...people,target];
    }
    hidePicker();
    field.focus();
    field.setRangeText(value,start,end,"end");
    field.dispatchEvent(new Event("input",{bubbles:true}));
  }

  function renderRecipients() {
    find(".dm-recipients").innerHTML=recipients(getNotes(),esc);
  }

  function count(value=0) {
    if (!bell) return;
    const title="提到我的评论"+(value ? "，"+value+" 条未读" : "");
    if (bell.title===title) return;
    bell.title=title;
    bell.setAttribute("aria-label",title);
    bell.innerHTML=`<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 10a7 7 0 0 1 14 0c0 5 2 5 2 7H3c0-2 2-2 2-7M9 20q3 3 6 0"/></svg>`+
      (value ? `<span>${value>99 ? "99+" : esc(value)}</span>` : "");
  }

  function clearInbox() {
    inboxRequest++;
    dialog.close();
    dialog.replaceChildren();
  }

  async function inbox() {
    const request=++inboxRequest;
    dialog.innerHTML=`<header class="docs-row between"><h2>提到我的评论</h2>
      <button type="button" data-dm="close" class="docs-tool" aria-label="关闭提醒">×</button></header>
      <section aria-live="polite"><p>正在加载提醒…</p></section>`;
    dialog.showModal();
    try {
      const {document_unread,notifications}=await api("document_notifications",{});
      if (!current() || !dialog.open || request!==inboxRequest) return;
      count(document_unread);
      dialog.querySelector("section").innerHTML=notifications.map(item=>
        `<button type="button" data-dm="open" data-id="${esc(item.id)}" data-document="${esc(item.document)}" data-thread="${esc(item.thread)}" class="dm-notification${item.read ? "" : " is-unread"}">
          <span><strong>${esc(item.author)}</strong> 在${item.kind==="reply" ? "回复" : "评论"}中提到了你
            <time>${esc(time(item.at))}</time></span>
          <b>${esc(item.title)}</b><span>${esc(item.text)}</span>
          <small>${item.read ? "已读" : "未读"}</small>
        </button>`).join("") || '<p>还没有人在评论中提到你</p>';
    } catch (error) {
      if (request!==inboxRequest) return;
      clearInbox();
      failed(error);
    }
  }

  async function visit(button) {
    const {document:id,thread:key,id:notification}=button.dataset;
    clearInbox();
    try {
      if (!await open(id,key) || !current()) return;
      if (!thread(key)) return notify("评论尚未同步，请稍后重试。",true);
      const result=await api("read_document_notification",{notification});
      if (current()) count(result.document_unread);
    } catch (error) { failed(error); }
  }

  listen(dialog,"cancel",clearInbox);
  listen(root,"mousedown",event=>{
    if (event.target.closest(".dm-member,.dm-at")) event.preventDefault();
  });
  listen(root,"focusout",event=>{
    if (event.target===picker?.field) hidePicker();
  });
  function onCompose(event) {
    const field=event.target;
    if (!field.matches(".dc-compose") || event.isComposing) return;
    const notes=getNotes();
    notes.mentions=selectedPeople(notes.mentions,field.value);
    renderRecipients();
    void suggest(field);
  }
  listen(root,"compositionend",onCompose);
  listen(root,"input",event=>{
    if (event.target.matches(".docs-text[contenteditable]") && ranges.size) queueMicrotask(paint);
    onCompose(event);
  });
  listen(root,"keydown",event=>{
    if (event.target!==picker?.field || event.isComposing || event.keyCode===229) return;
    if (["Escape","ArrowLeft","ArrowRight","Home","End"].includes(event.key)) return hidePicker();
    if (event.metaKey || event.ctrlKey || !picker.matches?.length) return;
    if (["Enter","Tab"].includes(event.key)) {
      event.preventDefault();
      return choose(picker.index);
    }
    if (!["ArrowUp","ArrowDown"].includes(event.key)) return;
    event.preventDefault();
    const {list,field,matches}=picker;
    list.children[picker.index].setAttribute("aria-selected","false");
    picker.index=(picker.index+(event.key==="ArrowDown" ? 1 : -1)+matches.length)%matches.length;
    const active=list.children[picker.index];
    active.setAttribute("aria-selected","true");
    field.setAttribute("aria-activedescendant",active.id);
    active.scrollIntoView({block:"nearest"});
  });

  listen(root,"click",event=>{
    if (busy() || !current()) return;
    const button=event.target.closest("button");
    if (button && button===bell) return void inbox();
    if (!button) {
      if (event.target===picker?.field) return hidePicker();
      if (event.target.closest(".docs-text[contenteditable]") && document.getSelection()?.isCollapsed) {
        for (const [id,range] of ranges) {
          if ([...range.getClientRects()].some(r=>r.left<=event.clientX && event.clientX<=r.right &&
            r.top<=event.clientY && event.clientY<=r.bottom)) return thread(id);
        }
      }
      return;
    }
    const notes=getNotes(), field=find(".dc-compose");
    switch (button.dataset.dm) {
      case "close": return clearInbox();
      case "open": return void visit(button);
      case "locate": return locate(button.dataset.thread);
      case "drop":
        delete notes.selection;
        showPanel("comments");
        return find(".dc-compose")?.focus();
      case "remove":
        notes.mentions.splice(Number(button.dataset.index),1);
        renderRecipients();
        return field.focus();
      case "choose": return choose(Number(button.dataset.index));
      case "mention":
        field.focus();
        if (field.value.length>=field.maxLength) return;
        field.setRangeText("@",field.selectionStart,field.selectionEnd,"end");
        return field.dispatchEvent(new Event("input",{bubbles:true}));
    }
  });

  function reset() {
    clearInbox();
    hidePicker();
    clearHighlights();
  }
  function destroy() {
    controller.abort();
    reset();
    dialog.remove();
  }
  return {paint,select,count,reset,destroy};
}
