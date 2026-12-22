// Local speech stays in memory. The audio worklet runs independently of ASR.
// Each phrase is submitted exactly once unless the server explicitly refuses it as busy.
const url="/api/documents/voice";
const backlog=4;
const offline="本机 Qwen 未就绪，请检查本机语音包。";
const authError="文档或授权已变化，请重新打开文档。";

function encode(env,pcm) {
  const bytes=new Uint8Array(pcm);
  let binary="";
  for(let i=0;i<bytes.length;i+=8192) binary+=String.fromCharCode(...bytes.subarray(i,i+8192));
  return env.btoa(binary);
}

export function qwenSpeech(env,scope,notify,getTerms=()=>[]) {
  let active;
  function emit(s,phase,message) {
    if (active!==s) return;
    s.phase=phase;
    const pending=s.queue.length, seconds=Math.floor((s.elapsed+(s.start ? Date.now()-s.start : 0))/1000);
    if (message===undefined) message=({
      recording:pending ? "正在转写，您可以继续说。" : "停顿时自动断句，语音仅由本机 Qwen 处理。",
      paused:s.reason || "已暂停，麦克风已关闭。",
      transcribing:"麦克风已关闭，正在完成剩余转写。"
    })[phase] || "";
    notify({phase,message,text:s.text,terms:s.terms,can_organize:s.can_organize,suggestions:s.suggestions,
      segments:s.segments,pending,seconds});
  }
  function release(s) {
    clearInterval(s.ticker);
    if (s.start) s.elapsed+=Date.now()-s.start;
    s.start=0;
    s.stream?.getTracks().forEach(track=>{ track.onended=null;track.stop(); });
    s.stream=null;
  }
  function disconnect(s) {
    clearTimeout(s.openTimeout);
    clearTimeout(s.drainTimeout);
    release(s);
    if (s.node) {
      s.node.onprocessorerror=s.node.port.onmessage=null;
      s.node.port.close();
      s.node.disconnect();
      s.node=null;
    }
    if (s.context) {
      s.context.onstatechange=null;
      s.context.close().catch(()=>{});
      s.context=null;
    }
  }
  function cancel() {
    const s=active;
    active=null;
    if (!s) return;
    clearTimeout(s.timeout);
    clearTimeout(s.retry);
    s.controller.abort();
    disconnect(s);
    s.queue.length=0;
  }
  function finish(s,message="") {
    if (s!==active) return;
    cancel();
    notify({phase:s.text ? "review":"idle",message,text:s.text,terms:s.terms,can_organize:s.can_organize,
      suggestions:s.suggestions,segments:s.segments,pending:0,seconds:Math.floor(s.elapsed/1000)});
  }
  function fail(s,message) {
    if (s!==active) return;
    if (message===authError) {
      // Never display a response that arrived after a change of document or grant.
      s.text="";s.segments=0;s.suggestions=[];s.terms=[];s.can_organize=false;
    } else if (s.queue.length) {
      message=`第 ${s.segments+1} 段起未能完成转写。${message}`;
    }
    finish(s,message);
  }
  function check(s) {
    if (s!==active) throw Error(authError);
    if (env.navigator.onLine===false) throw Error("本机连接已断开，请检查末句后继续录入。");
    if (JSON.stringify(scope())!==JSON.stringify(s.scope)) throw Error(authError);
  }
  async function request(s,pcm) {
    check(s);
    const payload={...s.scope,mode:"continuous"};
    if (pcm) {
      payload.pcm=encode(env,pcm);
      if (s.custom.length) payload.custom_terms=s.custom;
    }
    const res=await env.fetch(url,{method:"POST",headers:{"Content-Type":"application/json"},
      credentials:"same-origin",mode:"same-origin",redirect:"error",cache:"no-store",signal:s.controller.signal,
      body:JSON.stringify(payload)});
    check(s);
    if ([401,403,404,409].includes(res.status)) throw Error(authError);
    if (pcm && res.status===429) return null;
    if (!res.ok) throw Error(({
      400:"请检查专有名词或重新录制清晰的语音。",422:"未获得完整转写，请重新录入。"
    })[res.status] || offline);
    const result=await res.json();
    check(s);
    if (Array.isArray(result.terms)) s.terms=result.terms;
    if (typeof result.can_organize==="boolean") s.can_organize=result.can_organize;
    return result;
  }
  function settle(s) {
    if (s.phase==="transcribing" && !s.queue.length)
      return finish(s,s.reason || (s.text ? "" : "没有听到声音，请靠近麦克风重试。"));
    emit(s,s.phase);
  }
  async function transcribe(s,attempt=0) {
    if (s!==active) return;
    s.timeout=setTimeout(()=>fail(s,"转写超时，请稍后重试。"),65000);
    try {
      const result=await request(s,s.queue[0]);
      clearTimeout(s.timeout);
      if (!result) {
        if (attempt>=3) return fail(s,"本机 Qwen 繁忙，请稍后重试。");
        s.retry=setTimeout(()=>transcribe(s,attempt+1),500*(2**attempt));
        return;
      }
      if (typeof result.text!=="string" || !result.text.trim()) return fail(s,"没有识别到文字，请重试。");
      const offset=Array.from(s.text).length;
      if (Array.isArray(result.suggestions)) {
        s.suggestions=s.suggestions.concat(result.suggestions.map(item=>({...item,
          start:offset+item.start,end:offset+item.end})));
      }
      s.text+=result.text;
      s.segments++;
      s.queue.shift();
      settle(s);
      if (s.queue.length) void transcribe(s);
    } catch (e) { fail(s,e.name==="Error" ? e.message : offline); }
  }
  function drain(s,pause,reason="") {
    if (!s || s.phase!=="recording") return;
    s.reason=reason;
    s.pausing=pause;
    release(s);
    emit(s,"stopping","麦克风已关闭，正在接收末句。");
    s.drainTimeout=setTimeout(()=>fail(s,"末句未能收全，请校对。"),4000);
    s.node.port.postMessage("finish");
  }
  function onAudio(s,node,data) {
    if (s!==active || s.node!==node) return;
    if (data===null) {
      disconnect(s);
      s.phase=s.pausing?"paused":"transcribing";
      settle(s);
      return;
    }
    s.queue.push(data);
    if (s.queue.length===1) void transcribe(s);
    if (s.queue.length>=backlog) drain(s,true,"转写积压，已暂停录音。请等待片刻再继续。");
    else emit(s,s.phase);
  }
  async function listen(s) {
    emit(s,"checking","正在确认本机语音服务与编辑权限。");
    s.openTimeout=setTimeout(()=>fail(s,"等待超时，请检查麦克风权限。"),20000);
    try {
      check(s);
      // Start Web Audio in the original user gesture. No microphone access
      // until the same-origin permission and runtime checks have succeeded.
      const context=s.context=new env.AudioContext({sampleRate:16000});
      if (context.sampleRate!==16000 || !context.audioWorklet) throw Error("浏览器不支持连续录音。");
      const [status]=await Promise.all([
        request(s),context.resume(),context.audioWorklet.addModule("/doc-voice-audio.js")
      ]);
      check(s);
      if (!status.available) return fail(s,offline);
      emit(s,"starting","允许使用麦克风即可开始录入。");
      const stream=await env.navigator.mediaDevices.getUserMedia({audio:{channelCount:1}});
      if (active!==s) {stream.getTracks().forEach(track=>track.stop());return;}
      s.stream=stream;
      check(s);
      const node=s.node=new env.AudioWorkletNode(context,"document-dictation",{
        channelCount:1,channelCountMode:"explicit"});
      node.port.onmessage=e=>onAudio(s,node,e.data);
      node.onprocessorerror=()=>fail(s,"录音中断，请核对末句。");
      stream.getTracks().forEach(track=>{
        track.onended=()=>drain(s,false,"麦克风连接中断，请核对末句。");
      });
      context.onstatechange=()=>{
        if (context.state!=="running") drain(s,true,"设备中断录音，已暂停。");
      };
      context.createMediaStreamSource(stream).connect(node);
      node.connect(context.destination);
      clearTimeout(s.openTimeout);
      s.start=Date.now();
      s.ticker=setInterval(()=>{
        try {check(s);emit(s,"recording");} catch {fail(s,authError);}
      },1000);
      emit(s,"recording");
    } catch (e) {
      fail(s,e.name==="NotAllowedError" ? "请允许此网站使用麦克风。" :
        e.name==="Error" ? e.message : "无法录音，请检查本机服务和麦克风。");
    }
  }
  function start() {
    cancel();
    if (!env.isSecureContext || !["127.0.0.1","localhost"].includes(env.location.hostname) ||
        !env.navigator.mediaDevices?.getUserMedia || !env.AudioContext || !env.AudioWorkletNode)
      return notify({phase:"idle",text:"",message:"请使用本机地址和支持连续录音的浏览器。"});
    const s=active={scope:{...scope()},queue:[],controller:new AbortController(),text:"",segments:0,
      custom:[...getTerms()],terms:[],suggestions:[],elapsed:0,reason:""};
    if (s.custom.length>12 || s.custom.some(word=>typeof word!=="string" || !word.trim() || Array.from(word).length>20))
      return fail(s,"请填写不超过 12 个专有名词，每个最多 20 字。");
    return listen(s);
  }
  function pause() {drain(active,true);}
  function resume() {
    if (active?.phase!=="paused") return;
    if (active.queue.length>=backlog) return emit(active,"paused","请等候当前分段转写完成再继续。");
    active.reason="";
    return listen(active);
  }
  function stop() {
    const s=active;
    if (!s) return;
    if (s.phase==="paused") {
      s.reason="";
      s.phase="transcribing";
      settle(s);
    } else drain(s,false);
  }
  return {start,stop,pause,resume,cancel};
}
