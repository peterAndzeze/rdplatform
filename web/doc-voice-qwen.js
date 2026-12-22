// Explicit, optional local Qwen mode. Keep the recording in memory only.
// Transmit raw mono PCM rather than a container with user-controlled metadata.
const url="/api/documents/voice";
const limit=30;
const offline="本机 Qwen 未就绪。请检查本机语音包或改用浏览器听写。";

async function samples(env,blob) {
  const rate=16000;
  const context=new env.OfflineAudioContext(1,1,rate);
  const audio=await context.decodeAudioData(await blob.arrayBuffer());
  if (audio.sampleRate!==rate || audio.length<4800 || audio.length>rate*limit)
    throw Error("请录入 0.3 至 30 秒的语音，或分段录入。");
  const pcm=new DataView(new ArrayBuffer(audio.length*2));
  const data=audio.getChannelData(0);
  let peak=0;
  for (let i=0;i<data.length;i++) {
    const value=Math.max(-32768,Math.min(32767,Math.round(data[i]*32768)));
    peak=Math.max(peak,Math.abs(value));
    pcm.setInt16(i*2,value,true);
  }
  if (peak<48) throw Error("没有听到声音，请靠近麦克风重试。");
  const bytes=new Uint8Array(pcm.buffer);
  let binary="";
  for(let i=0;i<bytes.length;i+=8192) binary+=String.fromCharCode(...bytes.subarray(i,i+8192));
  return env.btoa(binary);
}

export function qwenSpeech(env,scope,notify) {
  let active;
  function emit(phase,message="",text="") { notify({phase,text,message}); }
  function release(s) {
    s.stream?.getTracks().forEach(track=>track.stop());
    s.stream=null;
    clearTimeout(s.timer);
    clearInterval(s.ticker);
  }
  function cancel() {
    const s=active;
    active=null;
    if (!s) return;
    s.controller.abort();
    if (s.recorder) {
      s.recorder.onstop=s.recorder.ondataavailable=s.recorder.onerror=null;
      if (s.recorder.state!=="inactive") {
        try { s.recorder.stop(); } catch { /* Already disconnected. */ }
      }
    }
    release(s);
    s.parts.length=0;
  }
  function fail(s,message) {
    if (active!==s) return;
    cancel();
    emit("idle",message);
  }
  async function request(s,pcm) {
    const now=scope();
    if (!now || JSON.stringify(s.scope)!==JSON.stringify(now)) throw Error("文档或授权已变化，请重新录入。");
    const res=await env.fetch(url,{method:"POST",headers:{"Content-Type":"application/json"},
      credentials:"same-origin",mode:"same-origin",redirect:"error",cache:"no-store",signal:s.controller.signal,
      body:JSON.stringify({...s.scope,pcm})});
    if (!res.ok) throw Error(({
      400:"请重新录制一段清晰的语音。",401:"当前会话已失效。",403:"没有文档编辑权限。",
      404:"无法访问该文档。",409:"文档授权已变化，请重新打开。",422:"未得到完整转写，请分段录入。",
      429:"本机正在处理其他语音，请稍后重试。"
    })[res.status] || offline);
    return res.json();
  }
  async function decode(s) {
    if (active!==s) return;
    release(s);
    emit("transcribing","麦克风已关闭，仅在这台电脑上转写。");
    s.timer=setTimeout(()=>fail(s,"转写超时，请缩短录音后重试。"),65000);
    try {
      const audio=new Blob(s.parts,{type:s.recorder.mimeType});
      s.parts.length=0;
      const pcm=await samples(env,audio);
      if (active!==s) return;
      const result=await request(s,pcm);
      if (active!==s) return;
      if (typeof result.text!=="string" || !result.text.trim()) return fail(s,"没有识别到文字，请重试。");
      cancel();
      emit("review","",result.text);
    } catch (e) { fail(s,e.name==="Error" ? e.message : offline); }
  }
  function stop() {
    const s=active;
    if (!s?.recorder || s.recorder.state!=="recording") return;
    try {
      s.recorder.stop();
      release(s);
      s.timer=setTimeout(()=>fail(s,"录音未正常结束，请重试。"),5000);
      emit("stopping");
    } catch { fail(s,"录音已中断，请重试。"); }
  }
  async function start() {
    cancel();
    if (!env.isSecureContext || !["127.0.0.1","localhost"].includes(env.location.hostname) ||
        !env.navigator.mediaDevices?.getUserMedia || !env.MediaRecorder || !env.OfflineAudioContext)
      return emit("idle","请使用本机地址和支持麦克风的浏览器。");
    const s=active={scope:{...scope()},parts:[],controller:new AbortController()};
    emit("checking","正在确认本机语音服务与编辑权限。");
    s.timer=setTimeout(()=>fail(s,"等待超时，请检查麦克风权限。"),20000);
    try {
      const status=await request(s);
      if (active!==s) return;
      if (!status.available) return fail(s,offline);
      emit("starting","允许使用麦克风即可开始录入。");
      const stream=await env.navigator.mediaDevices.getUserMedia({audio:{channelCount:1}});
      if (active!==s) {stream.getTracks().forEach(track=>track.stop());return;}
      s.stream=stream;
      const recorder=s.recorder=new env.MediaRecorder(stream);
      recorder.ondataavailable=e=>{if (active===s && e.data.size) s.parts.push(e.data);};
      recorder.onerror=()=>fail(s,"录音失败，请检查设备。");
      recorder.onstop=()=>void decode(s);
      recorder.start();
      clearTimeout(s.timer);
      // Leave room for encoder padding. Never trim the end of a sentence.
      s.timer=setTimeout(stop,(limit-1)*1000);
      let seconds=0;
      const tick=()=>emit("recording",`已录 ${seconds++} 秒 · 29 秒自动停止，本机 Qwen 转写`);
      tick();
      s.ticker=setInterval(tick,1000);
    } catch (e) {
      fail(s,e.name==="NotAllowedError" ? "请允许此网站使用麦克风。" :
        e.name==="Error" ? e.message : "无法录音，请检查本机服务和麦克风。");
    }
  }
  return {start,stop,cancel};
}
