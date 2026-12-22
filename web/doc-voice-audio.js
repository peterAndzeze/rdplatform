// Process the microphone continuously on the audio thread. The worklet emits
// complete, non-overlapping 16 kHz mono PCM phrases. It never plays the mic.
const rate=16000;
const frame=rate/50;  // 20 ms of speech
const max=24*rate;    // leave margin below the server's 30 second limit
const floor=64*64;    // RMS threshold in signed 16-bit units

export function segmenter(send) {
  const buffer=new DataView(new ArrayBuffer(max*2));
  const bytes=new Uint8Array(buffer.buffer);
  let used=0, lastVoice=0, power=0, frames=0;
  function flush() {
    if (lastVoice || (frames && power>=floor*frames)) {
      const pcm=buffer.buffer.slice(0,Math.max(4800,used)*2);
      // A short final utterance must not be truncated or include stale samples.
      if (used<4800) new Uint8Array(pcm,used*2).fill(0);
      send(pcm);
    }
    used=lastVoice=power=frames=0;
  }
  function push(samples) {
    for (let i=0;i<samples.length;i++) {
      const n=Math.max(-32768,Math.min(32767,Math.round(samples[i]*32768)));
      buffer.setInt16(used++*2,n,true);
      power+=n*n;
      if (++frames<frame) continue;
      if (power>=floor*frame) lastVoice=used;
      power=frames=0;
      if (!lastVoice && used>rate/5) {
        // Keep the start of the next word, not minutes of background silence.
        bytes.copyWithin(0,frame*2,used*2);
        used-=frame;
      }
      // Prefer a breath at a natural boundary, even a short one on long turns.
      const gap=used>=18*rate ? 10*frame : 40*frame;
      if (used>=max || (lastVoice && used-lastVoice>=gap)) flush();
    }
  }
  return {push,finish:flush};
}

if (typeof registerProcessor==="function") {
  registerProcessor("document-dictation",class extends AudioWorkletProcessor {
    constructor() {
      super();
      this.running=true;
      this.audio=segmenter(pcm=>this.port.postMessage(pcm,[pcm]));
      this.port.onmessage=()=>{
        if (!this.running) return;
        this.running=false;
        this.audio.finish();
        // Messages on one port are ordered. Null acknowledges the last phrase.
        this.port.postMessage(null);
      };
    }
    process(inputs) {
      if (this.running && inputs[0]?.[0]) this.audio.push(inputs[0][0]);
      return this.running;
    }
  });
}
