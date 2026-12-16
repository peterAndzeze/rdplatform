// Only raster pixels leave the browser. No file names, embedded profiles or remote URLs.
const limit = 1024 * 1024;
const png = "image/png";
const valid = id => typeof id === "string" && /^IMG-[A-F0-9]{32}$/.test(id);

function sourceType(data) {
  if (data.startsWith("\x89PNG\r\n\x1a\n")) return png;
  if (data.startsWith("\xff\xd8\xff")) return "image/jpeg";
  if (data.startsWith("RIFF") && data.slice(8,12) === "WEBP") return "image/webp";
  return null;
}

export async function uploadImage(file,project,api) {
  if (!file?.size || file.size > 20*limit) throw new Error("图片不能为空，原图最多 20 MB");
  const data = String.fromCharCode(...new Uint8Array(await file.slice(0,12).arrayBuffer()));
  if (!sourceType(data) || file.type && sourceType(data) !== file.type)
    throw new Error("请插入本机 PNG、JPEG 或 WebP 图片");
  let bitmap;
  try { bitmap = await createImageBitmap(file); }
  catch { throw new Error("无法读取图片，请检查文件内容"); }
  try {
    const canvas = document.createElement("canvas");
    const scale = Math.min(1,2048 / Math.max(bitmap.width,bitmap.height));
    canvas.width = Math.max(1,Math.round(bitmap.width*scale));
    canvas.height = Math.max(1,Math.round(bitmap.height*scale));
    for (;;) {
      const ctx = canvas.getContext("2d");
      ctx.imageSmoothingQuality = "high";
      ctx.drawImage(bitmap,0,0,canvas.width,canvas.height);
      const encoded = await new Promise(resolve => canvas.toBlob(resolve,png));
      if (!encoded) throw new Error("浏览器未能处理图片");
      if (encoded.size <= limit) {
        const bytes = new Uint8Array(await encoded.arrayBuffer());
        let binary = "";
        for (let i=0;i<bytes.length;i+=16384) binary += String.fromCharCode(...bytes.subarray(i,i+16384));
        const result = await api("upload_document_image",{project,data:btoa(binary)});
        if (!valid(result?.image) || result.type !== "image") throw new Error("未能保存图片");
        return {type:"image",image:result.image,text:"",width:100};
      }
      canvas.width = Math.max(1,Math.floor(canvas.width*.8));
      canvas.height = Math.max(1,Math.floor(canvas.height*.8));
    }
  } finally { bitmap.close(); }
}

export function imageHTML(row,i,editable,esc) {
  if (!valid(row.image)) throw new Error("图片标识无效");
  const sizes = [25,50,75,100].map(n =>
    '<button type="button" aria-pressed="'+(row.width===n)+'" data-image-width="'+n+'">'+n+'%</button>').join("");
  return '<div class="di-image" data-image="'+row.image+'"><div class="di-frame">'+
    '<button type="button" class="di-open" disabled aria-label="放大查看第 '+(i+1)+' 块图片">'+
    '<canvas width="1" height="1" role="img" aria-label="'+esc(row.text||"文档插图")+'"></canvas>'+
    '<span class="di-state" role="status">正在加载图片…</span></button>'+
    (editable ? '<div class="di-sizes" role="group" aria-label="图片宽度">'+sizes+'</div>' : "")+
    '</div><textarea rows="1" class="docs-text" aria-label="第 '+(i+1)+' 块图注" '+
    (editable ? 'placeholder="添加图片说明…"' : "readonly")+'>'+"\n"+esc(row.text)+'</textarea></div>';
}

export function bindImages(root,{getRow,getProject,api,canEdit,onChange,onFocus,notify}) {
  const controller = new AbortController();
  const {signal} = controller;
  const pending = new Map();
  const index = item => Number(item.closest(".docs-block").dataset.index);
  let preview;
  function close() {
    preview?.close();
    preview?.remove();
    preview = null;
  }
  function show(item,caption) {
    close();
    const dialog = preview = document.createElement("dialog");
    dialog.className = "di-preview";
    dialog.setAttribute("aria-label","查看原图");
    const control = document.createElement("button");
    control.type = "button";
    control.textContent = "×";
    control.setAttribute("aria-label","关闭图片");
    control.onclick = close;
    const image = item.querySelector("canvas");
    const canvas = image.cloneNode(false);
    canvas.getContext("2d").drawImage(image,0,0);
    canvas.title = "点击切换原始尺寸";
    canvas.onclick = () => canvas.classList.toggle("di-actual");
    const label = document.createElement("p");
    label.textContent = caption;
    dialog.append(control,canvas,label);
    dialog.oncancel = event => {event.preventDefault();close();};
    dialog.onclick = event => {if (event.target === dialog) close();};
    root.append(dialog);
    dialog.showModal();
  }
  async function load(item,project) {
    const image = item.dataset.image, key = project+"/"+image;
    const current = () => !signal.aborted && root.contains(item) && project===getProject() && image===item.dataset.image;
    const canvas = item.querySelector("canvas");
    const status = item.querySelector(".di-state");
    const button = item.querySelector(".di-open");
    button.disabled = true;
    status.textContent = "正在加载图片…";
    try {
      if (!pending.has(key)) {
        const request = api("get_document_image",{project,image}).finally(()=>pending.delete(key));
        pending.set(key,request);
      }
      const reply = await pending.get(key);
      if (!current()) return;
      if (reply.image !== image) throw new Error("图片版本不匹配");
      const bytes = Uint8Array.from(atob(reply.data),c=>c.charCodeAt(0));
      const bitmap = await createImageBitmap(new Blob([bytes],{type:png}));
      try {
        if (!current()) return;
        canvas.width=bitmap.width;
        canvas.height=bitmap.height;
        canvas.getContext("2d").drawImage(bitmap,0,0);
        button.disabled = false;
        status.hidden = true;
      } finally {bitmap.close();}
    } catch (error) {
      if (!current()) return;
      status.textContent = "图片暂不可用 · 点击重试";
      button.disabled = false;
      if ([401,403,404].includes(error?.status)) notify("图片不存在或无权读取",true);
    }
  }
  root.addEventListener("click",event => {
    const button = event.target.closest(".di-open,[data-image-width]");
    if (!button) return;
    const item = button.closest(".di-image"), i = index(item), row = getRow(i);
    if (!row || row.image !== item.dataset.image) return;
    onFocus(i);
    if (button.classList.contains("di-open")) {
      if (!item.querySelector(".di-state").hidden) void load(item,getProject());
      else show(item,row.text);
      return;
    }
    const width = Number(button.dataset.imageWidth);
    if (!canEdit(i) || width === row.width) return;
    onChange(i,{...row,width});
    item.querySelector(".di-frame").style.width = width+"%";
    for (const option of item.querySelectorAll("[data-image-width]"))
      option.setAttribute("aria-pressed",String(option === button));
  },{signal});
  function refresh() {
    close();
    for (const item of root.querySelectorAll(".di-image")) {
      item.querySelector(".di-frame").style.width = getRow(index(item)).width+"%";
      void load(item,getProject());
    }
  }
  return {refresh,unbind() {controller.abort();close();pending.clear();}};
}
