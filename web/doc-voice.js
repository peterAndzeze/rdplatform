import {applySuggestion,glossary,organize,previewDraft} from "./doc-voice-outline.js";
import {sliceRich,spliceRich} from "./rich-text.js";
import {qwenSpeech} from "./doc-voice-qwen.js";
import {icon} from "./doc-tools.js";

const count = text => Array.from(text).length;
const boundary = (text,at) => Number.isInteger(at) && at>=0 && at<=text.length &&
  !(at && /[\ud800-\udbff]/.test(text[at-1]) && /[\udc00-\udfff]/.test(text[at] || ""));
const relocated = () => Error("原位置已变更。请在文档中点选新位置，再点「使用新光标」。");

// Hold the selection end, never a live DOM range. Saved block IDs survive remote reorders.
// A new, unnumbered block must still be the very same object when the user confirms.
export function voiceTarget(doc,index,[start,end],cell=null) {
  if (!doc?.can_edit) throw Error("当前文档只读");
  const row=doc.blocks[index];
  const text=index===-1 ? doc.title : cell ? row?.rows?.[cell.r]?.[cell.c] : row?.text;
  if (typeof text!=="string" || (row?.type==="table")!==!!cell ||
      !boundary(text,start) || !boundary(text,end) || end<start) throw relocated();
  return {docId:doc.id || doc.local_id,draft:doc.id || doc.local_id ? null : doc,project:doc.project,key:doc.block_ids?.[index],row,
    type:row?.type,index,at:end,text,selected:start!==end,cell,grid:cell && JSON.stringify(row.rows)};
}

export function locateVoice(doc,target) {
  if (!doc?.can_edit || (target.draft && target.draft!==doc) || doc.project!==target.project || (doc.id || doc.local_id)!==target.docId)
    throw Error("文档或编辑权限已变化，请重新打开文档");
  const {cell,at,text,key}=target;
  const title=target.index===-1;
  const index=title ? -1 : key ? doc.block_ids?.indexOf(key) : doc.blocks.indexOf(target.row);
  const row=doc.blocks[index];
  if (title ? doc.title!==text : !row || row.type!==target.type ||
      (cell ? JSON.stringify(row.rows)!==target.grid : row.text!==text)) throw relocated();
  return {cell,at,text,title,index,row};
}

export function placeVoice(doc,target,input,total) {
  const {cell,at,text,title,index,row}=locateVoice(doc,target);
  const value=input.replace(/\r\n?/g,"\n");
  if (!value.trim() || /[\x00-\x08\x0b-\x1f\x7f\x85\u2028\u2029\ud800-\udfff\ufffe\uffff]/u.test(value))
    throw Error("请检查识别内容，去掉空白或特殊控制字符");
  if ((title || ["drawing","image"].includes(row.type)) && /[\t\n]/.test(value))
    throw Error("标题和图注只支持单行文字");
  const length=count(value);
  if (title && count(text)+length>100) throw Error("插入后标题超过 100 字，请精简");
  if (!title && total+length>40000) throw Error("全文含表格最多 40,000 字");
  const caret=at+value.length;
  if (!title && count(text)+length>2000) {
    if (cell || row.type!=="paragraph") throw Error("插入后单块超过 2,000 字，请在正文段落中插入");
    const merged=spliceRich(row,at,at,value),chars=Array.from(merged.text),rows=[];
    let offset=0,caretRow=0,within=0;
    for(let i=0;i<chars.length;) {
      let j=Math.min(i+2000,chars.length);
      if (j<chars.length) {
        let split=j;
        while(split>i+1200 && !"。！？!?\n".includes(chars[split-1])) split--;
        if(split>i+1200)j=split;
      }
      const next=offset+chars.slice(i,j).join("").length;
      if (caret>offset && caret<=next) {caretRow=rows.length;within=caret-offset;}
      rows.push(sliceRich(merged,offset,next));
      offset=next;
      i=j;
    }
    if (doc.blocks.length+rows.length-1>200) throw Error("插入后超过 200 块，请分篇。");
    return {index,rows,caretRow,caret:within};
  }
  if (cell) {
    const block=structuredClone(row);
    block.rows[cell.r][cell.c]=text.slice(0,at)+value+text.slice(at);
    return {index,caret,block,cell};
  }
  if (title) return {index,caret,title:text.slice(0,at)+value+text.slice(at)};
  return {index,caret,block:spliceRich(row,at,at,value)};
}

const issues={
  "not-allowed":"请在浏览器中允许此网站使用麦克风，再重试。",
  "service-not-allowed":"本机识别服务被禁用，请检查浏览器权限和语音包。",
  "no-speech":"没有听到声音，请靠近麦克风再说一次。",
  "audio-capture":"无法使用麦克风，请检查设备连接和系统权限。",
  "language-not-supported":"缺少可用的本机语音包，请切换语言或重新检查。",
  network:"本机语音服务不可用，请检查语音包后重试。",
};
const unsupported="此浏览器暂不支持本机识别。可切换到支持离线语音包的浏览器，或在下方手动输入。";
const fallback="本机识别未能启动，请检查设备和浏览器设置。";

// Browser-owned, on-device recognition only. No recording, remote API, or fallback
// to the browser's default (potentially network-backed) recognition service.
export function localSpeech(env,notify) {
  let current;
  function cancel() {
    const prev=current;
    current=null;
    if (!prev) return;
    clearTimeout(prev.timer);
    const r=prev.recognizer;
    if (r) {
      r.onresult=r.onerror=r.onend=r.onstart=null;
      try { r.abort(); } catch { /* The browser has already ended this session. */ }
    }
  }
  function emit(s,phase,message="") {
    if (current!==s) return;
    s.phase=phase;
    notify({phase,text:s.text,message});
  }
  function finish(s,message="") {
    if (current!==s) return;
    cancel();
    notify({phase:s.text.trim() ? "review":"idle",text:s.text,
      message:message || (s.partial ? "末句可能不完整，请校对。" : s.text ? "" : issues["no-speech"])});
  }
  function stop() {
    const s=current;
    if (!s?.recognizer || s.phase==="stopping") return;
    emit(s,"stopping");
    clearTimeout(s.timer);
    s.timer=setTimeout(()=>finish(s,"未收到结束信号，请核对末句。"),3500);
    try { s.recognizer.stop(); } catch { finish(s,"录入已中止，请核对末句。"); }
  }
  async function begin(lang,install) {
    cancel();
    const s=current={text:""};
    emit(s,install?"installing":"checking");
    try {
      const api=env.SpeechRecognition || env.webkitSpeechRecognition;
      if (!env.isSecureContext || !api?.available || !("processLocally" in api.prototype))
        return emit(s,"idle",unsupported);
      const opts={langs:[lang],processLocally:true};
      if (install) {
        // Keep install inside the click gesture. It never implies permission to record.
        if (!api.install || !await api.install(opts)) return emit(s,"idle","语音包未安装，请联网后重试。");
        if (current!==s) return;
      }
      const state=await api.available(opts);
      if (current!==s) return;
      if (state==="downloadable" && api.install)
        return emit(s,"install","首次使用需下载本机语音包，安装完成后可离线录入。");
      if (state==="downloading") return emit(s,"idle","语音包正在下载，请稍后重试。");
      if (state!=="available") return emit(s,"idle",unsupported);
      if (install) return emit(s,"ready","语音包已安装，点击开始录入。");
      const r=s.recognizer=new api();
      r.lang=lang;
      r.continuous=true;
      r.interimResults=true;
      r.processLocally=true;
      if (r.processLocally!==true) return finish(s,unsupported);
      r.onstart=()=>{
        if (current!==s || s.phase==="stopping") return;
        clearTimeout(s.timer);
        emit(s,"listening");
      };
      r.onresult=event=>{
        if (current!==s) return;
        // Results contain the whole session. Interim hypotheses may be replaced or removed.
        const results=Array.from(event.results);
        s.text=results.map(row=>row[0].transcript).join("");
        s.partial=results.some(row=>!row.isFinal);
        emit(s,s.phase);
      };
      r.onend=()=>finish(s);
      r.onerror=e=>finish(s,issues[e.error] || "语音录入已中断，请核对内容后重试。");
      emit(s,"starting");
      s.timer=setTimeout(()=>finish(s,"等待麦克风超时，请检查权限后重试。"),20000);
      r.start();
    } catch (e) {
      finish(s,install ? "语音包安装未完成，请检查网络或浏览器权限。" :
        e.name==="NotAllowedError" ? issues["not-allowed"] : fallback);
    }
  }
  return {start:lang=>begin(lang,false),install:lang=>begin(lang,true),stop,cancel};
}

// The panel lives outside .docs-work: a background save may redraw the editor.
// Keep unconfirmed audio, text and outline entirely outside the document draft.
export function bindVoice(root,{capture,apply,permitted,scope,signal}) {
  const panel=document.createElement("section");
  panel.className="dv-panel";
  panel.hidden=true;
  panel.id="voice-input";
  panel.setAttribute("aria-label","语音录入");
  panel.innerHTML=`
    <div class="dv-top">
      <span class="dv-mic">${icon("voice")}</span>
      <strong role="status"></strong>
      <select aria-label="录入方式与语言">
        <option value="qwen">本机 Qwen</option>
        <optgroup label="浏览器离线听写">
          <option value="zh-CN">普通话</option><option value="en-US">英语</option><option value="zh-TW">中文繁体</option>
        </optgroup>
      </select>
      <button type="button" data-voice="fold" aria-label="收起语音面板" aria-expanded="true"><svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><path d="m4 7 5 5 5-5" stroke="currentColor" stroke-width="1.7" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg></button>
    </div>
    <div class="dv-progress" hidden><time></time><span></span></div>
    <div class="dv-location">
      <span></span>
      <button type="button" data-voice="retarget" title="先点文档中的插入位置，再使用新光标">使用新光标</button>
    </div>
    <details class="dv-terms">
      <summary>业务术语 <span></span></summary>
      <div class="dv-chips"></div>
      <label>补充本次专有名词<input class="dv-custom" placeholder="用顿号分隔，最多 12 个" maxlength="263" autocomplete="off" spellcheck="false"></label>
    </details>
    <textarea aria-label="校对语音文字" rows="4" autocomplete="off" spellcheck="false"></textarea>
    <div class="dv-suggestions" hidden></div>
    <article tabindex="0" aria-label="需求草稿预览" class="dv-preview" hidden></article>
    <div class="dv-hint" aria-live="polite"></div>
    <button type="button" data-voice="local" hidden>改用本机 Qwen</button>
    <button type="button" data-voice="organize" hidden>AI 整理成需求文档</button>
    <div class="dv-foot">
      <button type="button" data-voice="cancel">取消</button>
      <button type="button" data-voice="start">开始录入</button>
      <button type="button" data-voice="pause" hidden>暂停</button>
      <button type="button" data-voice="resume" hidden>继续听写</button>
      <button type="button" data-voice="stop">停止录入</button>
      <button type="button" data-voice="raw" hidden>返回原稿</button>
      <button type="button" data-voice="insert">插入</button>
    </div>`;
  root.querySelector(".docs").append(panel);
  const find=selector=>panel.querySelector(selector);
  const field=find("textarea"),language=find("select"),hint=find(".dv-hint"),custom=find(".dv-custom");
  const terms=find("details"),progress=find(".dv-progress"),preview=find(".dv-preview");
  const suggestions=find(".dv-suggestions");
  const button=key=>find(`[data-voice="${key}"]`);
  const tool=()=>root.querySelector("[data-doc=voice]");
  const labels={recording:"连续听写",transcribing:"正在转写",idle:"语音录入",checking:"检查语音服务",
    install:"安装语音包",installing:"正在安装",ready:"可以录入",starting:"准备麦克风",listening:"正在听写",
    paused:"已暂停",stopping:"正在收尾",review:"校对文字",organizing:"整理需求中",outline:"需求草稿"};
  const busy=()=>["recording","paused","transcribing","checking","installing","starting","listening","stopping","organizing"].includes(phase);
  let target,prior="",phase="idle",draft,request,corrections=[],canOrganize;
  function fold(value) {
    panel.classList.toggle("dv-folded",value);
    button("fold").setAttribute("aria-expanded",String(!value));
    button("fold").setAttribute("aria-label",value ? "展开语音面板" : "收起语音面板");
  }
  function controls() {
    const active=busy(),qwen=language.value==="qwen",hasText=!!field.value.trim();
    field.readOnly=active;
    field.hidden=!!draft;
    preview.hidden=!draft;
    language.disabled=active || !!draft;
    terms.hidden=!qwen || !!draft || phase==="organizing";
    custom.disabled=active;
    button("local").hidden=qwen || !scope() || !(phase==="idle" || phase==="install");
    field.placeholder=qwen ? "开口说出需求，停顿时自动断句…" : "请说话，结束后可校对文字";
    button("pause").hidden=phase!=="recording";
    button("resume").hidden=phase!=="paused";
    button("stop").hidden=!["listening","recording","paused","stopping"].includes(phase);
    button("stop").disabled=phase==="stopping";
    button("start").hidden=active || !!draft;
    button("start").textContent=phase==="install" ? "安装语音包" : hasText ? "继续录入" : "开始录入";
    button("insert").hidden=active || !hasText;
    button("insert").textContent=draft ? "插入草稿" : "插入";
    button("raw").hidden=!draft;
    button("organize").hidden=!qwen || active || !!draft || !hasText;
    button("cancel").textContent=phase==="organizing" ? "停止整理" : "取消";
    suggestions.hidden=active || !!draft || !corrections.length;
    panel.dataset.phase=phase;
    panel.querySelector("strong").textContent=labels[phase];
  }
  function message(text,error=false) {
    hint.textContent=text;
    hint.classList.toggle("dv-alert",error);
  }
  function render(place) {
    target=place;
    const {cell,index,selected}=target;
    const name=index===-1 ? "标题" : cell ? `表格 · 第 ${cell.r+1} 行 ${cell.c+1} 列` : `第 ${index+1} 块`;
    find(".dv-location span").textContent=name+(selected ? " · 选区后" : " · 光标处");
  }
  function listTerms(values) {
    const list=find(".dv-chips");
    const title=values==null ? "自动匹配当前项目" : values.length ? `已匹配 ${values.length} 个` : "暂无匹配";
    if(list.dataset.values===JSON.stringify(values ?? null)) return;
    list.dataset.values=JSON.stringify(values ?? null);
    find("summary span").textContent=title;
    list.replaceChildren();
    for(const word of values || []) {
      const chip=document.createElement("span");
      chip.textContent=word;
      list.append(chip);
    }
  }
  function showSuggestions(next) {
    corrections=next;
    suggestions.replaceChildren();
    for(const cue of next) {
      const item=document.createElement("button");
      item.type="button";
      item.dataset.voice="use-term";
      item.textContent=cue.original+" → "+cue.suggested;
      item.onclick=()=>{
        try {
          field.value=applySuggestion(field.value,cue);
          showSuggestions(corrections.filter(c=>c!==cue));
          controls();
          message("已采用此处的术语，其他位置保持原样。");
        } catch(e) {message(e.message,true);}
      };
      suggestions.append(item);
    }
  }
  function update(event) {
    if (!target || !permitted()) return close();
    const opening=["recording","listening"].includes(event.phase) && phase!==event.phase;
    phase=event.phase;
    if (["review","idle","install","ready"].includes(phase)) fold(false);
    if (field.value!==prior+event.text) {
      field.value=prior+event.text;
      field.scrollTop=field.scrollHeight;
    }
    if (event.terms) listTerms(event.terms);
    if (typeof event.can_organize==="boolean") canOrganize=event.can_organize;
    if (typeof event.seconds==="number") {
      progress.hidden=phase==="idle" || phase==="checking" || phase==="starting";
      const pad=n=>String(n).padStart(2,"0");
      find("time").textContent=pad(Math.floor(event.seconds/60))+":"+pad(event.seconds%60);
      find(".dv-progress span").textContent=`已转写 ${event.segments} 段`+(event.pending ? ` · 等待 ${event.pending} 段` : "");
    }
    if (event.suggestions && phase==="review") {
      const offset=count(prior);
      showSuggestions(event.suggestions.map(c=>({...c,start:c.start+offset,end:c.end+offset})));
    }
    controls();
    message(event.message || (phase==="review" ? (corrections.length ? "发现相近术语，点选建议仅替换对应位置。" :
      "请核对金额、时限和否定词，再插入或整理。") : "仅本机识别，音频不外发。"));
    if (opening) button("stop").focus({preventScroll:true});
  }
  const speech=localSpeech(window,update);
  const qwen=qwenSpeech(window,scope,update,()=>glossary(custom.value));
  let engine=qwen;
  function begin(install=false) {
    if (!target || !permitted()) return close();
    prior=field.value;
    if (engine===qwen && !scope()) return message("本机连接不可用，已保留文字。请恢复连接后重试。",true);
    terms.open=false;
    showSuggestions([]);
    if (install) void engine.install(language.value);
    else void engine.start(language.value);
  }
  function abortRequest() {
    request?.abort();
    request=null;
  }
  function toRaw(note,error=false) {
    abortRequest();
    draft=null;
    preview.replaceChildren();
    phase="review";
    controls();
    message(note,error);
  }
  async function makeDraft() {
    if (busy() || draft || !target || !field.value.trim() || !permitted()) return;
    const grant=scope();
    if (!grant || canOrganize===false) return message("本机 Qwen 整理不可用，请检查连接和模型授权。",true);
    const task=request=new AbortController();
    const text=field.value;
    terms.open=false;
    phase="organizing";
    controls();
    message("本机 Qwen 正在按原句归类。");
    const timer=setTimeout(()=>{if (request===task)toRaw("整理超时，请分段重试。",true);},120000);
    try {
      const result=await organize(grant,text,task.signal);
      if (task!==request) return;
      if (!permitted() || JSON.stringify(scope())!==JSON.stringify(grant)) return close();
      draft=result;
      previewDraft(preview,draft);
      phase="outline";
      fold(false);
      controls();
      message("点句旁箭头调整归类。插入后保留已有标题和原文。");
    } catch(e) {
      if (task===request) toRaw(e.name==="Error" ? e.message : "本机整理不可用，原文已保留。",true);
    } finally {
      clearTimeout(timer);
      if (request===task) request=null;
    }
  }
  function close() {
    engine.cancel();
    abortRequest();
    target=draft=null;
    prior=field.value=custom.value="";
    canOrganize=undefined;
    listTerms(null);
    showSuggestions([]);
    preview.replaceChildren();
    terms.open=false;
    progress.hidden=panel.hidden=true;
    fold(false);
    tool()?.setAttribute("aria-expanded","false");
  }
  function open() {
    if (target) {
      fold(false);
      (field.readOnly || draft ? button("cancel") : field).focus();
      return;
    }
    if (!permitted()) return;
    render(capture());
    panel.hidden=false;
    fit();
    tool()?.setAttribute("aria-expanded","true");
    language.value="qwen";
    language.onchange();
    button("start").focus({preventScroll:true});
  }
  function insert() {
    if (!target || field.readOnly || !field.value.trim()) return;
    if (!permitted()) return close();
    try {
      if (draft && !draft.title) return message("请填写草稿标题。",true);
      apply(target,field.value,draft);
      close();
    } catch (error) { message(error.message,true); }
  }
  panel.addEventListener("click",event=>{
    const action=event.target.closest("button")?.dataset.voice;
    if (action==="local") {
      language.value="qwen";
      language.onchange();
    } else if (action==="fold") fold(!panel.classList.contains("dv-folded"));
    else if (action==="organize") void makeDraft();
    else if (action==="raw") toRaw("可继续校对并重新整理。");
    else if (action==="pause") engine.pause();
    else if (action==="resume") engine.resume();
    else if (action==="cancel") {
      if (phase==="organizing") return toRaw("已停止整理，口述原稿已保留。");
      close();
      tool()?.focus({preventScroll:true});
    } else if (action==="start") begin(phase==="install");
    else if (action==="stop") engine.stop();
    else if (action==="insert") insert();
    else if (action==="retarget") {
      try {
        render(capture(true));
        message("已定位到新光标，原文会保留。");
      } catch (error) { message(error.message,true); }
    }
  });
  language.onchange=()=>{
    engine.cancel();
    engine=language.value==="qwen" ? qwen : speech;
    phase="idle";
    progress.hidden=true;
    listTerms(null);
    controls();
    message(engine===qwen ? (scope() ? "普通话连续听写 · 自动断句，音频仅在本机处理。" : "已离线。请恢复本机连接，或手动选择浏览器离线听写。") : "浏览器离线听写 · 开始录入时检查本机语音包。");
  };
  field.oninput=()=>{ showSuggestions([]);controls(); };
  panel.addEventListener("keydown",event=>{
    if (event.isComposing) return;
    if (event.key==="Enter" && (event.metaKey || event.ctrlKey)) {
      event.stopPropagation();
      event.preventDefault();
      insert();
    }
  });
  document.addEventListener("keydown",event=>{
    if (!target || event.key!=="Escape" || event.isComposing || event.defaultPrevented) return;
    if (phase==="listening" || phase==="recording" || phase==="paused") engine.stop();
    else if (draft || request) toRaw("已返回口述原稿。");
    else if (!field.value || window.confirm("放弃还未插入的语音文字？")) close();
  },{signal});
  function fit() {
    const view=window.visualViewport;
    if (!view || !target) return;
    const keyboard=Math.max(0,window.innerHeight-view.height-view.offsetTop);
    panel.style.setProperty("--dv-bottom",keyboard+"px");
    panel.style.setProperty("--dv-height",view.height+"px");
  }
  window.visualViewport?.addEventListener("resize",fit,{signal});
  window.visualViewport?.addEventListener("scroll",fit,{signal});
  function pause() {
    if (phase==="recording") engine.pause();
    else if (phase==="listening") engine.stop();
    else if (target && ["checking","installing","starting"].includes(phase)) {
      engine.cancel();
      phase="idle";
      controls();
      message("已暂停，请重新开始录入。");
    }
  }
  document.addEventListener("visibilitychange",()=>{if (document.hidden) pause();},{signal});
  window.addEventListener("pagehide",close,{signal});
  signal.addEventListener("abort",close,{once:true});
  return {open,close,pause,pending:()=>!!target && (!!field.value || busy()),
    refresh:()=>tool()?.setAttribute("aria-expanded",String(!!target))};
}
