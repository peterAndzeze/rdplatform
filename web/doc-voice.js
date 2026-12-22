import {spliceRich} from "./rich-text.js";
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

export function placeVoice(doc,target,input,total) {
  if (!doc?.can_edit || (target.draft && target.draft!==doc) || doc.project!==target.project || (doc.id || doc.local_id)!==target.docId)
    throw Error("文档或编辑权限已变化，请重新打开文档");
  const {cell,at,text,key}=target;
  const title=target.index===-1;
  const index=title ? -1 : key ? doc.block_ids?.indexOf(key) : doc.blocks.indexOf(target.row);
  const row=doc.blocks[index];
  if (title ? doc.title!==text : !row || row.type!==target.type ||
      (cell ? JSON.stringify(row.rows)!==target.grid : row.text!==text)) throw relocated();
  const value=input.replace(/\r\n?/g,"\n");
  if (!value.trim() || /[\x00-\x08\x0b-\x1f\x7f\x85\u2028\u2029\ud800-\udfff\ufffe\uffff]/u.test(value))
    throw Error("请检查识别内容，去掉空白或特殊控制字符");
  if ((title || ["drawing","image"].includes(row.type)) && /[\t\n]/.test(value))
    throw Error("标题和图注只支持单行文字");
  const length=count(value);
  if (title && count(text)+length>100) throw Error("插入后标题超过 100 字，请精简");
  if (!title && count(text)+length>2000) throw Error("插入后单块超过 2,000 字，请分段录入");
  if (!title && total+length>40000) throw Error("全文含表格最多 40,000 字");
  const caret=at+value.length;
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

// This panel lives outside .docs-work. Background saves can redraw the editor
// without putting an interim transcript into a shared block or losing the preview.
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
        <option value="zh-CN">普通话</option><option value="en-US">英语</option>
        <option value="zh-TW">中文繁体</option><option value="qwen">本机 Qwen</option>
      </select>
      <button type="button" data-voice="fold" aria-label="收起语音面板" aria-expanded="true"><svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><path d="m4 7 5 5 5-5" stroke="currentColor" stroke-width="1.7" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg></button>
    </div>
    <div class="dv-location">
      <span></span>
      <button type="button" data-voice="retarget" title="先点文档中的插入位置，再使用新光标">使用新光标</button>
    </div>
    <textarea aria-label="校对语音文字" rows="3" placeholder="请说话，结束后可校对文字" autocomplete="off" spellcheck="false"></textarea>
    <div class="dv-hint" aria-live="polite"></div>
    <button type="button" data-voice="local" hidden>改用本机 Qwen</button>
    <div class="dv-foot">
      <button type="button" data-voice="cancel">取消</button>
      <button type="button" data-voice="start">开始录入</button>
      <button type="button" data-voice="stop">停止录入</button>
      <button type="button" data-voice="insert">插入</button>
    </div>`;
  root.querySelector(".docs").append(panel);
  const field=panel.querySelector("textarea");
  const language=panel.querySelector("select");
  const hint=panel.querySelector(".dv-hint");
  const button=key=>panel.querySelector(`[data-voice="${key}"]`);
  const tool=()=>root.querySelector("[data-doc=voice]");
  const labels={recording:"正在录音",transcribing:"正在转写",idle:"语音录入",checking:"检查本机语音包",install:"安装语音包",installing:"正在安装",
    ready:"可以录入",starting:"正在打开麦克风",listening:"正在听写",stopping:"正在收尾",review:"校对文字"};
  let target,prior="",phase="idle";
  function fold(value) {
    panel.classList.toggle("dv-folded",value);
    button("fold").setAttribute("aria-expanded",String(!value));
    button("fold").setAttribute("aria-label",value ? "展开语音面板" : "收起语音面板");
  }
  function controls() {
    const active=["recording","transcribing","checking","installing","starting","listening","stopping"].includes(phase);
    field.readOnly=active;
    language.disabled=active;
    const qwen=language.value==="qwen";
    button("local").hidden=qwen || !scope() || !(phase==="idle" || phase==="install");
    field.placeholder=qwen ? "停止录音后在这里校对文字" : "请说话，结束后可校对文字";
    button("stop").hidden=!["listening","recording","stopping"].includes(phase);
    button("stop").disabled=phase==="stopping";
    button("start").hidden=active;
    button("start").textContent=phase==="install" ? "安装语音包" : field.value ? "继续录入" : "开始录入";
    button("insert").disabled=active || !field.value.trim();
    button("insert").hidden=active || (!field.value && phase==="install");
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
    panel.querySelector(".dv-location span").textContent=name+(selected ? " · 选区后" : " · 光标处");
  }
  function update(event) {
    if (!target || !permitted()) return close();
    const opening=["recording","listening"].includes(event.phase) && phase!==event.phase;
    phase=event.phase;
    if (["review","idle","install","ready"].includes(phase)) fold(false);
    field.value=prior+event.text;
    field.scrollTop=field.scrollHeight;
    controls();
    message(event.message || (phase==="review" ? "确认插入后，文字才会写入文档。" : "仅本机识别，音频不上传。"));
    if (opening) button("stop").focus({preventScroll:true});
  }
  const speech=localSpeech(window,update);
  const qwen=qwenSpeech(window,scope,update);
  let engine=speech;
  function begin(install=false) {
    if (!target || !permitted()) return close();
    prior=field.value;
    if (language.value==="qwen" && !scope()) return update({phase:"idle",text:"",message:"请恢复本机平台连接，或选择浏览器离线听写。"});
    if (install) void engine.install(language.value);
    else void engine.start(language.value);
  }
  function close() {
    engine.cancel();
    target=null;
    prior=field.value="";
    panel.hidden=true;
    fold(false);
    tool()?.setAttribute("aria-expanded","false");
  }
  function open(preferLocal=false) {
    if (target) {
      fold(false);
      (field.readOnly ? button("cancel") : field).focus();
      return;
    }
    if (!permitted()) return;
    render(capture());
    panel.hidden=false;
    fit();
    tool()?.setAttribute("aria-expanded","true");
    // Opening the panel never requests the microphone. Let the author see
    // where recognition runs and opt in before any audio is captured.
    language.value=preferLocal || scope() ? "qwen" : "zh-CN";
    language.onchange();
    button("start").focus({preventScroll:true});
  }
  function insert() {
    if (!target || field.readOnly || !field.value.trim()) return;
    if (!permitted()) return close();
    try {
      apply(target,field.value);
      close();
    } catch (error) { message(error.message,true); }
  }
  panel.addEventListener("click",event=>{
    const action=event.target.closest("button")?.dataset.voice;
    if (action==="local") {
      language.value="qwen";
      language.onchange();
    } else if (action==="fold") fold(!panel.classList.contains("dv-folded"));
    else if (action==="cancel") {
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
    controls();
    message(engine===qwen ? "普通话 · 录音仅交给这台电脑上的 Qwen 转写，单次 29 秒。" : "浏览器离线听写 · 开始录入时检查本机语音包。");
  };
  field.oninput=controls;
  panel.addEventListener("keydown",event=>{
    if (event.isComposing) return;
    if (event.key==="Enter" && (event.metaKey || event.ctrlKey)) {
      event.preventDefault();
      insert();
    }
  });
  document.addEventListener("keydown",event=>{
    if (!target || event.key!=="Escape" || event.isComposing || event.defaultPrevented) return;
    if (phase==="listening" || phase==="recording") engine.stop();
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
    if (phase==="listening" || phase==="recording") engine.stop();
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
  return {open,close,pause,pending:()=>!!target && (!!field.value || ["recording","transcribing","listening","stopping"].includes(phase)),
    refresh:()=>tool()?.setAttribute("aria-expanded",String(!!target))};
}
