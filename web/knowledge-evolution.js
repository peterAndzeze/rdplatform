const states = {submitted: "待审", approved: "已批准", rejected: "已驳回", merged: "已合并"};

function sourceText(source) {
  if (!source) return "";
  const requirement = `${source.requirement} v${source.version}`;
  return source.pr ? `${requirement} · ${source.pr.repo} · PR #${source.pr.pull} · 评论 #${source.pr.comment} v${source.review_revision}`
    : `${requirement} · 摩擦复核 ${source.review_revision}`;
}

export function knowledgeReferences(refs, ui) {
  const {esc} = ui;
  return (refs ?? []).map(item => `<article class="rail-item">
    <h3>${esc(item.title)} · v${esc(item.version)}</h3>
    <p class="body-text">${esc(item.rule)}</p><p class="micro">${esc(item.boundary)}</p>
  </article>`).join("");
}

export function knowledgeEvolutionCard(run, ui) {
  const board = run.knowledge_evolution;
  if (!board) return "";
  const {esc, btn, card, empty, time, canEdit, isOwner} = ui;
  const rows = [...board.candidates].reverse().map(item => {
    const payload = {run: run.key, knowledge: item.id};
    const checks = item.evaluations.map(proof => `<article class="rail-item">
      <p class="body-text">${esc(proof.requirement)} v${esc(proof.version)} ·
        ${proof.passed ? "校验通过" : "校验失败"} · ${esc(proof.actor.name)} · ${esc(time(proof.at))}</p>
      <p class="micro">现行版本 ${proof.comparison.baseline ? "命中" : "未命中"} · 候选 ${proof.comparison.candidate ? "命中" : "未命中"} ·
        ${proof.checks} 项检查 · ${esc(proof.elapsed_ms)} ms</p>
      <p class="body-text">${esc(proof.excerpt)}${proof.negative ? ` · 反例 ${esc(proof.negative)}${proof.unexpected_match ? "（误命中）" : ""}` : ""}</p>
      ${proof.expected_rule ? `<p class="body-text">独立预期 ${esc(proof.expected_rule)} · ${esc(proof.basis)}</p>` : ""}
      <small class="mono">需求 SHA-256 ${esc(proof.source_sha256)}</small></article>`).join("");
    const effect = item.effect;
    const impact = effect ? `<details class="details"><summary>后续交付 · 已固定 ${effect.deliveries} · 已验收 ${effect.observed} · 有模型回执 ${effect.with_model_receipt}</summary>
      <p class="body-text">验收通过 ${effect.passed} / ${effect.observed} · 人工确认复发 ${effect.confirmed_recurrences} 次，涉及 ${effect.deliveries_with_recurrence} 个交付</p>
      ${effect.recent.map(entry => `<div class="rail-item"><a href="#delivery/${encodeURIComponent(entry.run)}">${esc(entry.requirement)} v${esc(entry.version)}</a>
        <p class="micro">${entry.verified === null ? "待验收" : entry.verified ? "验收通过" : "验收失败"} · 模型回执 ${entry.model_receipts.length} 条 · 确认复发 ${entry.recurrences} 次</p></div>`).join("")}</details>` : "";
    const actions = (item.usable && canEdit && item.author.id !== ui.actor ? btn("独立校验", "ui:evaluate_delivery_knowledge", payload, "small") : "") +
      (item.usable && isOwner && item.evaluations.at(-1)?.passed && item.evaluations.at(-1)?.expected_rule ? btn("批准生效", "ui:approve_delivery_knowledge", payload, "small") : "") +
      (item.status === "submitted" && isOwner ? btn("驳回候选", "ui:reject_delivery_knowledge", payload, "small") : "") +
      (item.active && isOwner ? btn("回退知识", "ui:rollback_delivery_knowledge", payload, "small") : "");
    return `<details class="details"><summary>${esc(item.title)} · ${esc(states[item.status])}
      ${item.version ? ` · v${esc(item.version)} ${item.reusable_version ? "生效中" : item.active ? "暂停引用" : "已停用"}` : ""}</summary>
      <article class="rail-item"><p class="micro">${esc(board.categories[item.category])} · ${esc(sourceText(item.source))} · ${esc(item.author.name)}</p>
      <p class="body-text">${esc(item.rule)}</p><p class="body-text">匹配短语 ${esc(item.trigger)} · 适用边界 ${esc(item.boundary)}</p>
      <p class="body-text">${esc(item.rationale)} · ${esc(item.reusable)}</p>
      ${item.replace_exact ? `<p class="body-text">逐字替换原文 ${esc(item.replace_exact)}</p>` : ""}
      ${item.alternative ? `<p class="body-text">备选方案 ${esc(item.alternative)}</p>` : ""}
      ${item.merged_into ? `<p class="micro">合入条目 ${esc(item.merged_into)}</p>` : ""}
      ${item.decision?.reason ? `<p class="body-text">${esc(item.decision.reason)}</p>` : ""}
      ${item.active && !item.reusable_version ? '<p class="micro">来源已变化。新交付暂停引用，已固定的交付保留历史。</p>' : ""}
      ${item.status === "submitted" && !item.usable ? '<p class="micro">来源复核或生效版本已变化，请从最新证据重提。</p>' : ""}
      <details class="details"><summary>原始回执与 Git 基线</summary>
        ${item.source.pr ? `<p class="micro">人工分派 ${esc(item.source.pr.reviewed_by.name)} · ${esc(time(item.source.pr.reviewed_at))}</p>
          ${[item.source.pr.group, item.source.pr.head, item.source.pr.body_sha256, item.source.pr.model_request]
            .filter(Boolean).map(value => `<p class="micro mono">${esc(value)}</p>`).join("")}` : ""}
        ${item.source.evidence.map(id => `<p class="micro mono">${esc(id)}</p>`).join("")}
        ${item.source.git.map(repo => `<p class="micro mono">${esc(repo.repo)} · ${esc(repo.base)}</p>`).join("")}</details>
      ${checks ? `<details class="details"><summary>独立校验 ${item.evaluations.length} 次</summary>${checks}</details>` : ""}
      ${item.history.map(event => `<p class="micro">${event.action === "rollback_delivery_knowledge" ? "回退" : "批准"} ·
        ${esc(event.actor.name)} · ${esc(time(event.at))} · ${esc(event.to ?? "暂无生效版本")}</p>`).join("")}
      ${impact}${actions ? `<div class="actions">${actions}</div>` : ""}</article></details>`;
  }).join("");
  const references = knowledgeReferences(board.snapshot, ui);
  const fixed = references ? `<details class="details" open><summary>本轮固定的知识 · ${board.snapshot.length} 条</summary>${references}</details>` : "";
  const limit = board.truncated ? '<p class="micro">本页显示最近 60 个候选。</p>' : "";
  return card("知识晋升与验效", fixed + rows + limit + (fixed || rows ? "" : empty("从已确认的知识摩擦或 PR 知识事件提交候选，可在这里跟进审批和后续引用。")));
}

export function knowledgeEvolutionDialog(name, payload, run, ui) {
  const {esc, dialog} = ui;
  const board = run?.knowledge_evolution;
  if (!board) return;
  const item = board.candidates.find(row => row.id === payload.knowledge);
  if (name === "propose_delivery_knowledge") {
    const options = Object.entries(board.categories).map(([key, label]) => `<option value="${esc(key)}">${esc(label)}</option>`).join("");
    const pr = board.pr_sources?.[payload.candidate]?.pr;
    return dialog("提交知识候选", name, `
      ${payload.source_kind === "pr_review" && pr ? `<p class="body-text">来源 · ${esc(pr.repo)} · PR #${esc(pr.pull)} · 评论 #${esc(pr.comment)}</p>` : ""}
      <label>知识目录<select name="category" required>${options}</select></label>
      <label>主题标题<input name="title" maxlength="70" required></label>
      <label>匹配短语<input name="trigger" maxlength="100" required></label>
      <label>规则正文<input name="rule" maxlength="600" required></label>
      <label>逐字替换原文（选填）<input name="replace_exact" maxlength="240"></label>
      <label>适用边界<input name="boundary" maxlength="240" required></label>
      <label>依据或决策理由<input name="rationale" maxlength="400" required></label>
      <label>可复用的场景<input name="reusable" maxlength="240" required></label>
      <label>备选方案（决策类必填）<input name="alternative" maxlength="300"></label>`, payload, "提交候选");
  }
  if (!item) return;
  if (name === "evaluate_delivery_knowledge") {
    const options = board.targets.map(req =>
      `<option value="${esc(req.id)}:${esc(req.version)}">${esc(req.title)} · ${esc(req.id)} v${esc(req.version)}</option>`).join("");
    return dialog("独立校验知识", name, `
      <p class="body-text">对同一份已确认需求比较现行版本和候选。选取能验证适用规则的原文。</p>
      <label>独立需求版本<select name="fixture" required><option value="">${options ? "请选择" : "暂无另一条已确认需求"}</option>${options}</select></label>
      <label>需求原文摘录<input name="excerpt" maxlength="240" required></label>
      <label>完整预期规则<input name="expected_rule" maxlength="600" required></label>
      <label>独立判定依据<input name="basis" maxlength="400" required></label>
      <label>不应匹配的反例<input name="negative" maxlength="240" required></label>`, payload, "运行校验");
  }
  if (name === "approve_delivery_knowledge") {
    return dialog("批准知识版本", name, `<p class="body-text">「${esc(item.title)}」将用于同项目、同仓库范围的新交付。</p>`, payload, "批准生效");
  }
  if (name === "reject_delivery_knowledge") {
    return dialog("驳回知识候选", name, '<label>驳回依据<input name="reason" maxlength="400" required></label>', payload, "驳回候选");
  }
  if (name === "rollback_delivery_knowledge") {
    return dialog("回退知识版本", name, `<p class="body-text">「${esc(item.title)}」v${esc(item.version)} 将停止用于新交付。
    已经固定该版本的交付仍可核对原文与回执。</p>`, payload, "确认回退");
  }
}

export function knowledgeEvolutionIndex(data, project, ui) {
  const {esc, card} = ui;
  const rows = Object.values(data.runs).flatMap(run => {
    if (data.requirements[run.requirement]?.project !== project) return [];
    return (run.knowledge_evolution?.candidates ?? []).map(item => ({item, run}));
  });
  if (!rows.length) return "";
  rows.sort((left, right) => right.item.at.localeCompare(left.item.at));
  return card("项目知识晋升", rows.slice(0, 10).map(({item, run}) => `<div class="rail-item">
    <a href="#delivery/${encodeURIComponent(run.key)}">${esc(item.title)}</a>
    <p class="micro">${esc(states[item.status])} ${item.active ? ` · v${esc(item.version)} ${item.reusable_version ? "生效中" : "暂停引用"}` : ""} · ${esc(run.requirement)} v${esc(run.version)}</p>
    </div>`).join("") + (rows.length > 10 ? '<p class="micro">显示本项目最近 10 个知识候选。</p>' : ""));
}
