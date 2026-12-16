// Keep suggestions visually distinct from tasks actually created for a delivery.
export function documentOrigin(data, requirement, version, run, {esc, time}, repo = null, scenario = null) {
  const key = requirement + "/" + version;
  const origin = data.document_links?.[key];
  if (!origin) return "";
  const path = "#documents/" + encodeURIComponent(origin.document);
  const sample = data.requirements[requirement].sample;
  const catalog = origin.catalog;
  const filed = catalog ? [catalog.domain_name,catalog.system_name,catalog.type_name].map(esc).join(" / ") : "";
  const actual = new Map((run?.tasks ?? []).map(task => [task.repo, task]));
  const proposals = origin.tasks.filter(row => !repo || row.repo === repo);
  const needsReview = origin.requires_review;
  const compact = !!run;
  const info = needsReview ? "稿件或评审已更新，请重新核对后转入。" :
    esc(origin.approved_by) + " 评审通过 · " + esc(time(origin.approved_at));
  const advice = sample ? "重点核对建议的主责仓库，实际任务以门店案例的跨仓依赖为准。" :
    "在「需求核对与设计」中逐条采纳或调整仓库建议，完成设计审批后再启动交付。";
  const target = needsReview ? path : path + "/v/" + origin.version;
  const items = proposals.map(row => {
    const task = actual.get(row.repo);
    const title = esc(row.repo);
    const cases = (row.scenarios ?? []).map(id => sample && /^AC-0[1-6]$/.test(id)
      ? '<a href="#requirements/' + encodeURIComponent(requirement) + '/' + version + '/scenarios/' + id + '">' + esc(id) + '</a>'
      : '<span>' + esc(id) + '</span>').join("");
    const context = /^AC-0[1-6]$/.test(scenario) ? scenario : row.scenarios?.find(id => /^AC-0[1-6]$/.test(id));
    const action = sample && task
      ? '<a href="#task/' + encodeURIComponent(run.key) + '/' + encodeURIComponent(task.id) + (context ? "/" + context : "") + '">' + esc(task.id) + ' ↗</a>'
      : task ? '<span>已拆分</span>' : '<span>建议</span>';
    return `<li><div><strong>${title}</strong>${action}</div>
      <p>${esc(row.text)}</p><footer><span>原文第 ${esc(row.block)} 块</span>${cases}</footer></li>`;
  }).join("");
  return `<section class="doc-origin" aria-label="文档评审来源">
    <div class="do-head">
      <div><b>${needsReview ? "需重新评审" : "来自评审文档"} · v${esc(origin.version)}</b>
        <span>${info}</span></div>
      <a class="btn small" href="${target}">${needsReview ? "回到最新文档" : "查看评审原文"} ↗</a>
    </div>
    ${filed ? `<p class="origin-filing" data-origin-catalog>转入时归类 · ${filed}
      ${catalog.related_names?.length ? ` · 关联 ${catalog.related_names.map(esc).join("、")}` : ""}
      <small>归类记录 #${esc(catalog.revision)}</small></p>` : ""}
    ${items ? `<details data-release-evidence="document-${esc(key)}"${compact && !repo ? "" : " open"}>
      <summary>本机 Qwen 建议 · ${proposals.length} 个仓库 · ${origin.scenarios.length} 个文档场景</summary>
      ${!compact ? `<p>${advice}</p>` : ""}<ul>${items}</ul></details>` : ""}
  </section>`;
}
