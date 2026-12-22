import test from "node:test";
import assert from "node:assert/strict";

async function audio() {
  const {segmenter}=await import("../web/doc-voice-audio.js");
  const segments=[];
  const input=segmenter(bytes=>segments.push(Buffer.from(bytes)));
  return {input,segments};
}

test("quiet starts and prolonged silence never submit audio, speech breaks do not need a stop click",async()=>{
  const {input,segments}=await audio();
  const silence=new Float32Array(16000);
  for (let i=0;i<60;++i) input.push(silence);
  assert.equal(segments.length,0);
  input.push(new Float32Array(12000).fill(.3));
  input.push(silence.subarray(0,4000));
  input.push(new Float32Array(8000).fill(.2));
  assert.equal(segments.length,0,"a short pause must not split a phrase");
  input.push(silence);
  assert.equal(segments.length,1);
  assert.ok(segments[0].length<3*32000,"do not send the entire silent lead-in");
  input.push(silence);
  input.finish();
  assert.equal(segments.length,1);
});

test("over a minute of unbroken speech is split losslessly in order, including a final partial worklet quantum",async()=>{
  const {input,segments}=await audio();
  const samples=16000*73+91;
  const expected=Buffer.alloc(samples*2);
  const source=new Float32Array(samples);
  for(let i=0;i<samples;++i){
    const n=(i%30000+100)*(i%2 ? -1 : 1);
    source[i]=n/32768;
    expected.writeInt16LE(n,i*2);
  }
  for(let i=0;i<source.length;i+=128) input.push(source.subarray(i,i+128));
  assert.ok(segments.length>=2);
  input.finish();
  assert.ok(segments.every(part=>part.length>=9600 && part.length<=30*32000));
  assert.deepEqual(Buffer.concat(segments),expected);
});

test("a clipped short final word is padded to the backend minimum and never dropped or replayed",async()=>{
  const {input,segments}=await audio();
  input.push(new Float32Array(24*16000).fill(.2));
  input.push(new Float32Array(2000).fill(-.5));
  input.finish();
  input.finish();
  assert.equal(segments.length,2);
  assert.equal(segments[1].length,9600);
  assert.equal(segments[1].readInt16LE(0),-16384);
  assert.equal(segments[1].readInt16LE(3998),-16384);
  assert.equal(segments[1].readInt16LE(4000),0);
});
