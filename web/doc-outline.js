// Only headings open a section. A board is a leaf of the current section.
export function outlineRows(doc) {
  if (!doc) return [];
  const rows = [{index:-1, label:doc.title?.trim() || "未命名文档", depth:0, children:[]}];
  const stack = [rows[0]];
  doc.blocks.forEach(({type,text}, index) => {
    const board = type === "drawing";
    if (!board && !/^heading[123]$/.test(type)) return;
    const level = board ? 4 : Number(type.at(-1));
    while (stack.length > 1 && stack.at(-1).level >= level) stack.pop();
    const parent = stack.at(-1);
    const row = {index, level, depth:stack.length, board, children:[],
      key:doc.block_ids?.[index] || `draft-${index}`,
      label:text?.trim() || (board ? "画板" : "未命名标题")};
    parent.children.push(row);
    rows.push(row);
    if (!board) stack.push(row);
  });
  return rows;
}

const chevron = '<svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="m5 3 4 4-4 4"/></svg>';
const boardIcon = '<svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.3" aria-hidden="true"><rect x="1" y="2" width="6" height="5" rx="1"/><rect x="9" y="9" width="6" height="5" rx="1"/><path d="M4 7v4h5"/></svg>';

export function outlineMarkup(rows, folded, esc) {
  if (!rows.length) return "";
  function branch({index, label, depth, children, key, board}) {
    const open = !folded.has(key);
    const name = esc(label);
    const fold = index !== -1 && children.length ? `<button type="button" data-outline-fold="${index}" aria-expanded="${open}" aria-label="折叠或展开 ${name}">${chevron}</button>` : "";
    return `<li><div class="do-row" data-depth="${depth}">
      ${fold}<button type="button" data-outline-index="${index}" title="${name}">${board ? boardIcon : ""}<span>${name}</span></button>
    </div>${children.length ? `<ul${open ? "" : " hidden"}>${children.map(branch).join("")}</ul>` : ""}</li>`;
  }
  return `<ul>${branch(rows[0])}</ul>`;
}

export function createOutline({root,nav,work,esc,onJump}) {
  const folded = new Set();
  let identity, rows = [], frame = 0, pin, html = "";
  nav.classList.add("do-tree");
  const target = index => work.querySelector(index < 0 ? ".docs-title" : `.docs-block[data-index="${index}"]`);
  const offset = () => {
    const head = work.querySelector(".docs-head");
    return head ? head.offsetHeight + (parseFloat(getComputedStyle(head).top) || 0) + 12 : 12;
  };
  function highlight(index) {
    let button = nav.querySelector(`[data-outline-index="${index}"]`);
    // When a branch is collapsed, highlight the nearest visible parent.
    while (button?.closest("ul[hidden]")) {
      button = button.closest("ul[hidden]").parentElement.querySelector("[data-outline-index]");
    }
    const current = nav.querySelector('[aria-current="location"]');
    if (!button || button === current) return;
    current?.removeAttribute("aria-current");
    button.setAttribute("aria-current","location");
    const box = button.getBoundingClientRect(), view = nav.getBoundingClientRect();
    if (box.top < view.top) nav.scrollTop += box.top - view.top;
    else if (box.bottom > view.bottom) nav.scrollTop += box.bottom - view.bottom;
  }
  function sync() {
    frame = 0;
    if (!rows.length || !nav.getClientRects().length) return;
    // A jump near the end may be clamped by the browser. Retain the explicit
    // selection until the user actually scrolls the document.
    if (pin && Math.abs(window.scrollY - pin.y) < 1) return highlight(pin.index);
    pin = null;
    const end = window.scrollY > 0 && window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 1;
    const line = end ? window.innerHeight : offset() + 1;
    let lo = 0, hi = rows.length;
    while (lo + 1 < hi) {
      const mid = (lo + hi) >> 1;
      if (target(rows[mid].index)?.getBoundingClientRect().top <= line) lo = mid;
      else hi = mid;
    }
    highlight(rows[lo].index);
  }
  function schedule() {
    if (!frame && !nav.hidden) frame = requestAnimationFrame(sync);
  }
  function click(event) {
    const fold = event.target.closest("[data-outline-fold]");
    if (fold) {
      const row = rows.find(r => r.index === Number(fold.dataset.outlineFold));
      const open = folded.has(row.key);
      if (open) folded.delete(row.key); else folded.add(row.key);
      fold.setAttribute("aria-expanded",String(open));
      fold.closest("li").querySelector("ul").hidden = !open;
      html = outlineMarkup(rows, folded, esc);
      schedule();
      return;
    }
    const button = event.target.closest("[data-outline-index]");
    if (!button) return;
    const index = Number(button.dataset.outlineIndex);
    onJump(index);
    const block = target(index);
    if (!block) return;
    window.scrollBy({top:block.getBoundingClientRect().top - offset(),behavior:"instant"});
    pin = {index, y:window.scrollY};
    highlight(index);
  }
  const observer = new ResizeObserver(schedule);
  observer.observe(work);
  observer.observe(nav);
  window.addEventListener("scroll", schedule, {passive:true});
  window.addEventListener("resize", schedule);
  nav.addEventListener("click", click);
  return {
    update(doc) {
      const next = doc?.id || doc;
      if (identity !== next) {
        identity = next;
        folded.clear();
        pin = null;
        nav.scrollTop = 0;
      }
      rows = outlineRows(doc);
      const markup = outlineMarkup(rows, folded, esc);
      if (markup !== html) {
        html = markup;
        nav.innerHTML = html;
        pin = null;
      }
      schedule();
    },
    destroy() {
      observer.disconnect();
      window.removeEventListener("scroll", schedule);
      window.removeEventListener("resize", schedule);
      nav.removeEventListener("click", click);
      cancelAnimationFrame(frame);
      nav.replaceChildren();
      nav.classList.remove("do-tree");
    },
  };
}
