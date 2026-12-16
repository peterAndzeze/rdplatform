// A native editable grid. Clipboard data stays text, including spreadsheet formulas.
const MAX_ROWS = 100, MAX_COLS = 20, CELL_LIMIT = 2000, TEXT_LIMIT = 40000;
const invalid = /[\x00-\x08\x0b-\x1f\x7f\x85\u2028\u2029\ud800-\udfff\ufffe\uffff]/u;
const escapeText = text => String(text).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;");

function checkSize(height,width) {
  if (!Number.isInteger(height) || !Number.isInteger(width) || height < 1 || width < 1 ||
      height > MAX_ROWS || width > MAX_COLS) throw Error("表格应有 1 至 100 行、1 至 20 列");
}

export function tableBlock(rows=3,cols=3) {
  checkSize(rows,cols);
  return {type:"table",text:"",rows:Array.from({length:rows},()=>Array(cols).fill(""))};
}

function validate(rows) {
  checkSize(rows.length, rows[0]?.length);
  let total = 0;
  for (const row of rows) {
    if (row.length !== rows[0].length) throw Error("表格的每行列数应相同");
    for (const value of row) {
      const length = Array.from(value).length;
      if (length > CELL_LIMIT || invalid.test(value))
        throw Error("单元格超过 2,000 字或包含不支持的控制字符，已保留原表");
      total += length;
    }
  }
  if (total > TEXT_LIMIT) throw Error("表格超过 40,000 字，请拆分后再粘贴");
  return {type:"table",text:"",rows};
}

// Excel quotes cells containing tabs and newlines, doubles quotes inside them,
// and normally appends one final line terminator. Keep trailing empty columns.
function clipboardRows(text) {
  if (text.length > 200000) throw Error("粘贴内容过长，请拆分后重试");
  text = text.replace(/\r\n?/g,"\n").replace(/\n$/,"");
  const rows = [[]];
  let width = 1, cell = "", quoted = false;
  for (let i=0;i<=text.length;i++) {
    const c = text[i];
    if (quoted) {
      if (c === undefined) throw Error("表格中有未闭合的引号，请核对后再粘贴");
      if (c !== '"') cell += c;
      else if (text[i+1] === '"') { cell += '"'; i++; }
      else if (i+1 === text.length || ["\n","\t"].includes(text[i+1])) quoted = false;
      else throw Error("表格中的引号格式不正确，请核对后再粘贴");
    } else if (c === '"' && !cell) {
      quoted = true;
    } else if (c === "\t" || c === "\n" || c === undefined) {
      const row = rows.at(-1);
      row.push(cell);
      cell = "";
      width = Math.max(width,row.length);
      if (c === "\n") rows.push([]);
      checkSize(rows.length,width);
    } else cell += c;
  }
  return validate(rows.map(row=>row.concat(Array(width-row.length).fill(""))));
}

export function parseTSV(text) {
  if (typeof text !== "string" || !text.includes("\t")) return null;
  const block = clipboardRows(text);
  return block.rows[0].length > 1 ? block : null;
}

export function tableMarkdown({rows}) {
  // User text must not turn into an HTML element or a Markdown image/link on export.
  const escape = value => escapeText(value).replace(/[\\|*_\x60[\]~]/g,"\\$&").replaceAll("\n","<br>");
  const line = row => "| " + row.map(escape).join(" | ") + " |";
  return [line(rows[0]),line(rows[0].map(()=>"---")),...rows.slice(1).map(line)].join("\n");
}

const actions = [
  ["add-row","下方插入行","＋ 行"], ["add-col","右侧插入列","＋ 列"],
  ["remove-row","删除当前行","删行"], ["remove-col","删除当前列","删列"],
];

export function tableHTML({rows},i,editable,esc=escapeText) {
  const width = rows[0].length, height = rows.length;
  checkSize(height,width);
  const disabled = {"add-row":height>=MAX_ROWS,"add-col":width>=MAX_COLS,"remove-row":height===1,"remove-col":width===1};
  const buttons = editable ? `<div class="dt-tools" role="group" aria-label="表格操作">
    <span class="dt-size">${height} 行 × ${width} 列</span>
    ${actions.map(([action,title,label]) => `<button type="button" data-table-action="${action}"
      aria-label="${title}" title="${title}"${disabled[action]?" disabled":""}>${label}</button>`).join("")}
  </div>` : "";
  const body = rows.map((row,r) => {
    const tag = r ? "td" : "th";
    return `<tr>${row.map((value,c)=>`<${tag}${r ? "" : ' scope="col"'}>
      <textarea class="dt-cell" data-row="${r}" data-col="${c}" rows="1"
        aria-label="第 ${r+1} 行第 ${c+1} 列"${editable ? r ? "" : ' placeholder="表头"' : " readonly"}>\n${esc(value)}</textarea>
    </${tag}>`).join("")}</tr>`;
  });
  return `<div class="doc-table" data-table-index="${Number(i)}">
    <div class="dt-scroll"><table style="min-width:${width*126}px" aria-label="第 ${Number(i)+1} 块表格">
      <thead>${body[0]}</thead><tbody>${body.slice(1).join("")}</tbody>
    </table></div>${buttons}</div>`;
}

function changeShape(rows,r,c,action) {
  const values = rows.map(row=>row.slice());
  if (action === "add-row") values.splice(++r,0,Array(rows[0].length).fill(""));
  if (action === "remove-row") values.splice(r,1);
  if (action === "add-col") {
    c++;
    for (const row of values) row.splice(c,0,"");
  }
  if (action === "remove-col") for (const row of values) row.splice(c,1);
  const block = validate(values);
  return {block,r:Math.min(r,values.length-1),c:Math.min(c,values[0].length-1)};
}

export function pasteGrid({rows},r,c,pasted) {
  const width = Math.max(rows[0].length,c+pasted[0].length);
  const height = Math.max(rows.length,r+pasted.length);
  const next = tableBlock(height,width);
  for (let i=0;i<rows.length;i++) next.rows[i].splice(0,rows[i].length,...rows[i]);
  for (let i=0;i<pasted.length;i++) next.rows[r+i].splice(c,pasted[i].length,...pasted[i]);
  return validate(next.rows);
}

export function bindTables(root,{getRow,canEdit,onChange,onFocus,notify}) {
  const controller = new AbortController();
  const listen = (name, handler) => root.addEventListener(name, event => {
    const table = event.target.closest(".doc-table");
    if (!table) return;
    const i = Number(table.dataset.tableIndex), row = getRow(i);
    if (row?.type !== "table") return;
    const field = event.target.closest(".dt-cell");
    const edit = canEdit(i) && (!field || !field.readOnly);
    const r = Number(field?.dataset.row ?? table.dataset.row ?? 0);
    const c = Number(field?.dataset.col ?? table.dataset.col ?? 0);
    try {
      handler({event,table,i,row,field,edit,r,c});
    } catch (error) {
      if (field && ["input","compositionend"].includes(event.type)) field.value = row.rows[r][c];
      notify(error.message,true);
    }
  },{signal:controller.signal});

  function focus(table,r,c) {
    const cell = table.querySelector(`[data-row="${r}"][data-col="${c}"]`);
    cell.focus();
    cell.select();
    cell.scrollIntoView({block:"nearest",inline:"nearest"});
  }

  function replace(table,i,{block,r,c}) {
    if (onChange(i,block) === false) return;
    const scroll = table.querySelector(".dt-scroll").scrollLeft;
    const wrapper = root.ownerDocument.createElement("div");
    wrapper.innerHTML = tableHTML(block,i,true);
    const next = wrapper.firstElementChild;
    table.replaceWith(next);
    next.querySelector(".dt-scroll").scrollLeft = scroll;
    focus(next,r,c);
  }

  listen("focusin",({table,field,i,r,c})=>{
    if (field) {
      table.dataset.row = r;
      table.dataset.col = c;
    }
    onFocus(i);
  });

  function writeCell({field,edit,i,row,r,c,event}) {
    if (!field || !edit || event.isComposing || field.value === row.rows[r][c]) return;
    const rows = row.rows.slice();
    rows[r] = rows[r].slice();
    rows[r][c] = field.value;
    if (onChange(i,validate(rows)) === false) field.value = row.rows[r][c];
  }
  listen("input",writeCell);
  listen("compositionend",writeCell);

  listen("click",({table,edit,i,row,r,c,event})=>{
    const button = event.target.closest("[data-table-action]");
    if (!edit || !button || button.disabled) return;
    const action = button.dataset.tableAction;
    const nonempty = action === "remove-row" && row.rows[r].some(Boolean)
      || action === "remove-col" && row.rows.some(cells=>cells[c]);
    if (nonempty && !window.confirm(action === "remove-row" ? "删除此行及其内容？" : "删除此列及其内容？")) return;
    replace(table,i,changeShape(row.rows,r,c,action));
  });

  listen("keydown",({table,field,edit,i,row,r,c,event})=>{
    if (!field || !edit || event.isComposing || event.keyCode === 229 || event.ctrlKey || event.metaKey || event.altKey) return;
    const tab = event.key === "Tab";
    if (!tab && (event.key !== "Enter" || event.shiftKey)) return;
    const width = row.rows[0].length;
    const target = r*width+c+(tab ? event.shiftKey ? -1 : 1 : width);
    if (target < 0 || target >= width*MAX_ROWS) return;
    event.preventDefault();
    const col = target%width, at = Math.floor(target/width);
    if (at < row.rows.length) focus(table,at,col);
    else replace(table,i,{...changeShape(row.rows,r,c,"add-row"),c:col});
  });

  listen("paste",({table,field,edit,i,row,r,c,event})=>{
    if (!field || !edit) return;
    const text = event.clipboardData?.getData("text/plain");
    if (!text || !/[\n\r\t]/.test(text)) return;
    event.preventDefault();
    const pasted = clipboardRows(text).rows;
    replace(table,i,{block:pasteGrid(row,r,c,pasted),r,c});
  });
  return ()=>controller.abort();
}
