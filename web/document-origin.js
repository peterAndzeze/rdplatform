function analysisEvidence({rules = [], questions = []}, key, esc) {
  if (!rules.length && !questions.length) return "";
  const attachments = rules.filter(row => row.attachment);
  const body = rules.filter(row => !row.attachment);
  function finding(row, label) {
    const line = row.line ? ` · 第 ${esc(row.line)} 行` : "";
    const end = row.end_line !== row.start_line ? "–" + esc(row.end_line) : "";
    const source = row.attachment ? "文档附件" : `需求原文第 ${esc(row.start_line)}${end} 行`;
    return `<li><div><strong>${label}</strong><span>${source}</span></div>
      <p>${esc(row.text)}</p>${row.excerpt ? `<p>原文「${esc(row.excerpt)}」</p>` : ""}
      <footer>文档第 ${esc(row.block)} 块${line}</footer></li>`;
  }
  return `<details data-release-evidence="analysis-${esc(key)}"><summary>核对 AI 建议 · ${body.length} 条规则 · ${questions.length} 个问题${attachments.length ? " · "+attachments.length+" 条附件依据" : ""}</summary>
    <p>以下是转入时的分析建议，平台不会自动采纳为需求或验收条件。</p>
    ${questions.length || body.length ? `<ul>${questions.map(row => finding(row, "建议澄清")).join("")}${body.map(row => finding(row, "规则摘录")).join("")}</ul>` : ""}
    ${attachments.length ? `<details data-release-evidence="attachments-${esc(key)}"><summary>查看附件依据 · ${attachments.length} 条</summary>
      <ul>${attachments.map(row => finding(row, "附件摘录")).join("")}</ul>
    </details>` : ""}
  </details>`;
}

// Keep suggestions visually distinct from tasks actually created for a delivery.
export function documentOrigin(data, requirement, version, run, {esc, time, showAnalysis = !run}, repo = null, scenario = null) {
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
    ${showAnalysis ? analysisEvidence(origin, key, esc) : ""}
    ${items ? `<details data-release-evidence="document-${esc(key)}"${compact && !repo ? "" : " open"}>
      <summary>本机 Qwen 建议 · ${proposals.length} 个仓库 · ${origin.scenarios.length} 个文档场景</summary>
      ${!compact ? `<p>${advice}</p>` : ""}<ul>${items}</ul></details>` : ""}
  </section>`;
}
