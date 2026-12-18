const symbols = {
  code: "m7 7-5 5 5 5m10-10 5 5-5 5M14 4l-4 16",
  test: "M12 3 4 6v6c0 4 4 8 8 9 4-1 8-5 8-9V6zM8 12l3 3 5-6",
  home: "M3 3h7v9H3zM14 3h7v5h-7zM3 16h7v5H3zM14 12h7v9h-7z",
  documents: "M5 3h14v18H5zM9 8h6M9 12h6M9 16h4",
  teams: "M12 4h7v5h-7zM3 15h7v5H3zM14 15h7v5h-7zM15.5 9v3h-9v3m9-3h2v3",
  projects: "M3 6a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM3 11h18",
  requirements: "M6 3h9l4 4v14H5V3zM14 3v5h5M8 12h8M8 16h6",
  delivery: "m12 2 9 5v10l-9 5-9-5V7zM3 7l9 5 9-5M12 12v10M8 4.5l9 5",
  metrics: "M3 3v18h18M8 16v-5M13 16V6M18 16V9",
  knowledge: "M12 6C8 3 5 4 2 4v15c4-.5 7 0 10 2 3-2 6-2.5 10-2V4c-3 0-6-1-10 2v15",
  employees: "M16 21v-2a4 4 0 0 0-4-4H7a4 4 0 0 0-4 4v2M13.5 7.5a4 4 0 1 1-8 0 4 4 0 0 1 8 0M17 4a4 4 0 0 1 0 7M18 15c2 0 3 2 3 4v2",
  capability: "m10 3 2.4 6.6L19 12l-6.6 2.4L10 21l-2.4-6.6L1 12l6.6-2.4zM19 2v6M16 5h6",
  settings: "M4 7h8m4 0h4M4 17h3m4 0h9M16 7a2 2 0 1 1-4 0 2 2 0 0 1 4 0M11 17a2 2 0 1 1-4 0 2 2 0 0 1 4 0",
};

export function navIcon(id) {
  return `<svg class="nav-glyph" width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="${symbols[id]}"/></svg>`;
}

export function searchable(id, label, html) {
  return `<div data-search-area><div class="quick-filter">
    <input type="search" autocomplete="off" maxlength="100" id="${id}" data-list-search placeholder="${label}" aria-label="${label}">
    <span role="status" aria-live="polite"></span></div>${html}
    <p class="empty" data-no-match hidden>没有找到匹配项，请更换关键词或清空搜索。</p></div>`;
}

export function filterList(input) {
  const area = input.closest("[data-search-area]");
  const words = input.value.trim().toLocaleLowerCase().split(/\s+/);
  let count = 0;
  for (const item of area.querySelectorAll("[data-list-row]")) {
    const value = (item.dataset.listRow + " " + item.textContent).toLocaleLowerCase();
    item.hidden = !words.every(word => value.includes(word));
    if (!item.hidden) count++;
  }
  area.querySelector("[role=status]").textContent = words[0] ? `${count} 项` : "";
  area.querySelector("[data-no-match]").hidden = count !== 0;
}

export function deliverySections(key, sections, selected, leading) {
  const visible = sections.filter(([, , body]) => body);
  if (leading) visible.sort(([a],[b])=>Number(b===leading)-Number(a===leading));
  const route = `delivery/${encodeURIComponent(key)}/section/`;
  const current = visible.some(([id]) => id === selected) ? selected : visible[0]?.[0];
  const jumps = visible.map(([id,title]) =>
    `<a href="#${route}${id}"${id===current?' aria-current="location"':""}>${title}</a>`).join("");
  return `<nav aria-label="交付详情定位" class="delivery-jumps">${jumps}</nav><div class="stack">
    ${visible.map(([id,title,body]) => `<section class="delivery-block stack" id="${route}${id}" tabindex="-1" aria-label="${title}">${body}</section>`).join("")}
    </div>`;
}
