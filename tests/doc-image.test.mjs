import test from "node:test";
import assert from "node:assert/strict";
import {imageHTML,uploadImage} from "../web/doc-image.js";

const image = "IMG-" + "A".repeat(32);
const caption = '</textarea><img src=x onerror="alert()">';
const row = {type:"image",width:50,image,text:caption};
const esc = value => value.replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");

test("图片通过本机画布显示，标题只作为纯文本，编辑者可选择宽度",()=>{
  const html = imageHTML(row,3,true,esc);
  assert.match(html,/<canvas/);
  assert.doesNotMatch(html,/<img|<svg|src=("|')https?/);
  assert.match(html,/&lt;img/);
  assert.match(html,/aria-pressed="true" data-image-width="50"/);
  assert.match(html,/第 4 块图注/);
  assert.throws(()=>imageHTML({...row,image:"url"},0,true,esc));
});

test("只读版本可放大，禁止改宽和改图注",()=>{
  const html = imageHTML(row,0,false,esc);
  assert.match(html,/class="di-open"/);
  assert.match(html,/<textarea[^>]+readonly/);
  assert.doesNotMatch(html,/data-image-width/);
});

test("空内容、伪装 SVG 和超大原文件不触发传输",async()=>{
  let calls = 0;
  for (const file of [new Blob([]),new Blob(["<svg/>"],{type:"image/png"}),
    new Blob(["\xff\xd8\xff..."],{type:"image/jpeg"}),
    new Blob([Uint8Array.of(0x89,80,78,71,13,10,26,10)],{type:"image/svg+xml"}),
    {size:20*1024*1024+1}]) {
    await assert.rejects(uploadImage(file,"demo",async()=>{ calls++; }),/图片|PNG/);
  }
  assert.equal(calls,0);
});
