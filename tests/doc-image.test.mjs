import test from "node:test";
import assert from "node:assert/strict";
import {bindImages,imageHTML,uploadImage} from "../web/doc-image.js";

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

const project = "demo";
const first = "LOCAL-"+"1".repeat(32), second = "LOCAL-"+"2".repeat(32);
const pixels = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgZGJmAQAAGQAL51pGpAAAAABJRU5ErkJggg==";
const other = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR4nGNgAAIAAAUAAXpeqz8AAAAASUVORK5CYII=";
const draft = (...ids)=>({project,blocks:ids.map(id=>({...row,image:id}))});
const media = [{project,image:first,data:pixels},{project,image:second,data:other}];
const editor = (getProject=()=>project,history)=>bindImages(Object.assign(new EventTarget(),{querySelectorAll:()=>[]}),
  {getProject,history,api:()=>assert.fail("重连前不能自动上传")});

test("离线图只保留本稿引用的像素，上传结果不覆盖图注、宽度或在途修改",async()=>{
  const images = editor(), live = draft(first,first);
  images.restore(media.map(entry=>({...entry,name:"原图名称",edit_token:"私密"})),project);
  assert.match(imageHTML(live.blocks[0],0,true,esc),/图片待上传/);
  assert.deepEqual(images.snapshot(live),media.slice(0,1));
  assert.deepEqual(images.snapshot(live,null,draft(second)),media);
  const requests = [];
  const send = async (action,payload)=>{ requests.push({action,payload}); return row; };
  const saving = images.resolve(live,send);
  live.blocks[0].text = "提交后继续编辑";
  const sent = await saving;
  assert.deepEqual(requests,[{action:"upload_document_image",payload:{project,data:pixels}}]);
  assert.deepEqual(sent,draft(image,image));
  assert.equal(live.blocks[0].image,first);
  images.apply(live);
  assert.equal(live.blocks[0].text,"提交后继续编辑");
  assert.equal(live.blocks[0].image,image);
  assert.equal(images.needsUpload(live),false);
  assert.deepEqual(images.snapshot(live),[{project,image,data:pixels}]);
  images.unbind();
});

test("第二张失败后重开草稿，仅重试尚未上传的图片",async()=>{
  const images = editor(), payload = draft(first,second);
  images.restore(media,project);
  await assert.rejects(images.resolve(payload,async(_,{data})=>{
    if (data===pixels) return row;
    throw new TypeError("断线");
  }),/断线/);
  const recovered = editor();
  recovered.restore(images.snapshot(payload),project);
  const sent = await recovered.resolve(payload,async(_,{data})=>{
    assert.equal(data,other);
    return {...row,image:"IMG-"+"B".repeat(32)};
  });
  assert.equal(sent.blocks[0].image,image);
  assert.equal(sent.blocks[1].image,"IMG-"+"B".repeat(32));
  assert.deepEqual(payload,draft(first,second));
});

test("并发重试共用一次上传，保存后撤销和重做也使用服务端编号",async()=>{
  const undo=draft(first), live=draft(first);
  const images=editor(undefined,()=>[undo]);
  images.restore(media,project);
  assert.deepEqual(images.snapshot(draft()),[],"撤销历史不写入磁盘");
  let calls=0;
  const send=async()=>{calls++;return row;};
  const both=await Promise.all([images.resolve(live,send),images.resolve(live,send)]);
  assert.deepEqual(both,[draft(image),draft(image)]);
  images.apply(live);
  assert.deepEqual(undo,draft(image));
  assert.equal(calls,1);
  assert.deepEqual(images.snapshot(draft(second)),[],"已清除未引用的图片");
});

test("无权限检查回调、图片损坏、跨项目或旧页面返回时均不写入",async()=>{
  let scope=project, called=0;
  const images=editor(()=>scope), payload=draft(first);
  const send=async()=>{called++;return row;};
  images.restore([{...media[0],project:"foreign"},{...media[0],data:"<svg/>"}],project);
  await assert.rejects(images.resolve(payload,send));
  images.restore(media,project);
  await assert.rejects(images.resolve(payload));
  scope="another";
  await assert.rejects(images.resolve(payload,send));
  assert.deepEqual(images.snapshot(payload),[]);
  assert.equal(called,0);
  scope=project;
  await assert.rejects(images.resolve(draft(first,second),async()=>{
    images.reset();
    return send();
  }));
  assert.equal(called,1);
  assert.deepEqual(images.snapshot(payload),[]);
});
