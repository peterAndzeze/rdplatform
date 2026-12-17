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
  const checkable = !sample && Array.isArray(origin.facts);
  const actual = new Map((run?.tasks ?? []).map(task => [task.repo, task]));
  const proposals = origin.tasks.filter(row => !repo || row.repo === repo);
  const needsReview = origin.requires_review;
  const compact = !!run;
  const info = needsReview ? "稿件或评审已更新，请重新核对后转入。" :
    esc(origin.approved_by) + " 评审通过 · " + esc(time(origin.approved_at));
  const advice = sample ? "重点核对建议的主责仓库，实际任务以门店案例的跨仓依赖为准。" :
    checkable ? "这里保留原始推荐。确认需求后，请在「需求核对与设计」中核实条款与分工。" :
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
      : task && !checkable ? '<span>已拆分</span>' : '<span>建议</span>';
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
    ${checkable && (showAnalysis || origin.check) ? checkSummary(data, requirement, version, origin, key, esc, time) : ""}
    ${showAnalysis ? analysisEvidence(origin, key, esc) : ""}
    ${items ? `<details data-release-evidence="document-${esc(key)}"${checkable || compact && !repo ? "" : " open"}>
      <summary>本机 Qwen 建议 · ${proposals.length} 个仓库 · ${origin.scenarios.length} 个文档场景</summary>
      ${checkable && compact ? "<p>以下是转入时的建议，实际分工以批准的设计为准。</p>" : compact ? "" : `<p>${advice}</p>`}<ul>${items}</ul></details>` : ""}
  </section>`;
}

function canCheck(data, requirement, version, origin) {
  const req = data.requirements[requirement];
  const latest = req?.revisions?.at(-1);
  return Array.isArray(origin?.facts) && !origin.requires_review && !req?.sample &&
    ["editor","owner"].includes(data.actor?.role) && latest?.status==="draft" && latest.number===version &&
    data.projects?.[req.project]?.delivery_repositories_accessible!==false;
}

function factName(row) {
  return row.kind==="scenario" ? "场景 "+row.id : "业务规则";
}

function checkSummary(data, requirement, version, origin, key, esc, time) {
  const {facts, questions, check, check_stale:stale}=origin;
  const edit=canCheck(data,requirement,version,origin);
  const label=stale ? "重新核对" : check ? "修改核对" : "核对规则与仓库";
  const isDraft=data.requirements[requirement].revisions?.find(row=>row.number===version)?.status==="draft";
  const adopted=check?.decisions.filter(row=>row.decision==="adopted").length;
  const hint=origin.requires_review ? "请先更新文档评审。" :
    stale ? "核对人的授权已变化，需重新核对。" :
    check ? `${esc(check.reviewed_by.name)} · ${esc(time(check.reviewed_at))} · 第 ${esc(check.revision)} 次核对` :
      "确认前，请逐条核对仓库分工，处理所有澄清问题。";
  const result=(item,decision,question)=>{
    const ignored=decision.decision==="dismissed";
    const outcome=ignored ? "已排除" : question ? "已答复" : "已采纳";
    return `<li><div><strong>${question ? "澄清问题" : esc(factName(item))}</strong><span class="badge ${ignored?"":"success"}">${outcome}</span></div>
      <p>${esc(item.text)}</p>
      ${!ignored && !question ? `<p class="do-target">${esc(decision.repos.join("、"))}</p>` : ""}
      ${decision.note ? `<p class="do-note">${esc(decision.note)}</p>` : ""}
    </li>`;
  };
  return `<div class="do-check" data-document-check>
    <div class="do-head"><div>
      <b>${check && !stale ? `采纳 ${adopted} 项 · 排除 ${facts.length-adopted} 项 · 处理 ${questions.length} 个问题` :
        `待核对 · ${facts.length} 项规则与场景 · ${questions.length} 个问题`}</b>
      <small>${hint}</small>
    </div>${edit ? `<button type="button" class="btn ${check && !stale ? "small":"primary"}" data-action="ui:review_document_suggestions"
        data-payload="${esc(JSON.stringify({requirement,version}))}">${label}</button>` : ""}</div>
    ${check ? `<details data-release-evidence="decision-${esc(key)}"><summary>${stale?"查看上次核对":"查看核对结果"}</summary>
      <ul>${questions.map((q,i)=>result(q,check.answers[i],true)).join("")}${facts.map((f,i)=>result(f,check.decisions[i],false)).join("")}</ul>
      ${!isDraft ? "<p>设计条目会引用这些核对依据，任务以批准的设计为准。</p>" : ""}</details>` : ""}
  </div>`;
}

function checkRow(row, i, saved, repos, esc) {
  const question=!repos;
  const proposed=question ? [] : repos.filter(repo=>row.proposed_repos.includes(repo));
  const previous=question ? [] : repos.filter(repo=>row.prior?.repos.includes(repo));
  const changed=previous.length && (previous.length!==proposed.length || previous.some(repo=>!proposed.includes(repo)));
  const suggested=changed ? [] : proposed;
  const choice=saved?.decision ?? (question ? "answered" : "");
  const selected=choice==="adopted" ? saved.repos : suggested;
  const label=question ? "问题 "+(i+1) : factName(row);
  const options=question ? [["answered","答复"],["dismissed","排除"]] : [["","待选择"],["adopted","采纳"],["dismissed","排除"]];
  const place=row.attachment ? "文档附件" : "原文第 "+row.start_line+(row.end_line===row.start_line?"":"–"+row.end_line)+" 行";
  return `<section class="do-entry" data-check-${question?"question":"fact"}="${i}">
    <div class="do-line">
      <div><span class="badge ${question?"warning":"info"}">${esc(label)}</span>
        <small>${esc(place)} · 第 ${esc(row.block)} 块</small></div>
      <select name="decision" aria-label="${esc(label)}的处理方式">${options.map(([v,text])=>
        `<option value="${v}"${choice===v?" selected":""}>${text}</option>`).join("")}</select>
    </div>
    <h3>${esc(row.text)}</h3>
    ${question ? row.excerpt ? `<p class="do-excerpt">原文「${esc(row.excerpt)}」</p>` : "" :
      `<fieldset><legend>${suggested.length ? "建议仓库 · "+esc(suggested.join("、")) : "请手动选择仓库"}<small>可多选</small></legend>
        ${previous.length?`<div class="do-prior">
          <span>v${esc(row.prior.version)} 已核对 · ${esc(previous.join("、"))}</span>
          ${changed?`<span>本次建议 · ${esc(proposed.join("、")||"未指定")}，请重新核对</span>
            <button type="button" class="btn small light" data-check-prior="${esc(JSON.stringify(previous))}">选用上版分工</button>`:""}
        </div>`:""}
        <div class="do-repos">${repos.map(repo=>`<label><input type="checkbox" name="repos" value="${esc(repo)}"${selected.includes(repo)?" checked":""}${suggested.includes(repo)?" data-proposed":""}>
          <span>${esc(repo)}</span></label>`).join("")}</div>
      </fieldset>`}
    <textarea name="note" rows="${question?2:1}" maxlength="500" aria-label="${esc(label)}的说明">${esc(saved?.note)}</textarea>
  </section>`;
}

export function documentCheckPanel(data, requirement, version, esc) {
  const origin=data.document_links?.[requirement+"/"+version];
  if (!canCheck(data,requirement,version,origin)) return "";
  const req=data.requirements[requirement];
  const repos=data.projects[req.project].repos.map(r=>r.name);
  const {facts,questions}=origin;
  const prior=origin.check_stale ? null : origin.check;
  const request={requirement,version,document_digest:origin.confirmation,expected_revision:origin.check?.revision ?? 0};
  return `<form data-form="document-check" data-payload="${esc(JSON.stringify(request))}" novalidate>
    <div class="do-scroll">
      <p class="do-title">${esc(req.title)} · v${esc(version)}</p>
      ${questions.length ? `<h3 class="do-section">先澄清 · ${questions.length} 个问题</h3>
        ${questions.map((q,i)=>checkRow(q,i,prior?.answers[i],null,esc)).join("")}` : ""}
      ${facts.length ? `<div class="do-group"><h3>规则与场景 · ${facts.length} 项</h3>
        <button class="btn small light" type="button" data-check-suggested>采用建议仓库</button></div>
        <p class="micro">批量操作只采纳有建议、未改选仓库的待选择项。排除时请说明原因。</p>
        ${facts.map((f,i)=>checkRow(f,i,prior?.decisions[i],repos,esc)).join("")}` : ""}
    </div>
    <footer>
      <p role="alert" data-check-error hidden></p>
      <div class="do-progress"><progress max="${Math.max(facts.length+questions.length,1)}" aria-label="核对进度"></progress>
        <span role="status"></span></div>
      <button class="btn light" type="button" data-check-next>下一缺项</button>
      <button class="btn primary" type="submit">保存核对</button>
    </footer>
  </form>`;
}

export function checkedSuggestion({decision,note,repos},question) {
  note=note.trim();
  if (!(question ? ["answered","dismissed"] : ["adopted","dismissed"]).includes(decision))
    return {error:"请选择处理方式",field:"select"};
  if (decision==="adopted" && !repos.length) return {error:"请至少选择一个仓库",field:"input"};
  if (decision!=="adopted" && !note) return {error:decision==="answered" ? "请填写澄清结论" : "请说明排除原因",field:"textarea"};
  return {decision,note,...(question?{}:{repos:decision==="adopted"?repos:[]})};
}

function inspectRow(row) {
  const question=row.hasAttribute("data-check-question");
  const decision=row.querySelector("select").value;
  const note=row.querySelector("textarea");
  const repos=[...row.querySelectorAll("input:checked")].map(node=>node.value);
  const ignored=decision==="dismissed";
  if (!question) row.querySelector("fieldset").hidden=ignored;
  note.placeholder=ignored ? "请说明排除原因" : question ? "请填写可用于设计的结论" : "核对说明（选填）";
  note.required=ignored || question;
  const result=checkedSuggestion({decision,note:note.value,repos},question);
  row.classList.toggle("is-ready",!result.error);
  row.classList.toggle("can-adopt",!decision && repos.length>0 &&
    [...row.querySelectorAll("input")].every(el=>el.checked===el.hasAttribute("data-proposed")));
  return result;
}

function markMissing(form,row,result) {
  const message=form.querySelector("[data-check-error]");
  message.hidden=false;
  message.textContent=result.error;
  form.querySelector(".is-invalid")?.classList.remove("is-invalid");
  row.classList.add("is-invalid");
  row.querySelector(result.field)?.focus({preventScroll:true});
  row.scrollIntoView({block:"center"});
}

export function documentCheckPayload(form) {
  const result={...JSON.parse(form.dataset.payload),decisions:[],answers:[]};
  for (const row of form.querySelectorAll(".do-entry")) {
    const value=inspectRow(row);
    if (value.error) {
      markMissing(form,row,value);
      return null;
    }
    result[row.hasAttribute("data-check-question")?"answers":"decisions"].push(value);
  }
  return result;
}

export function bindDocumentCheck(panel) {
  const form=panel.querySelector("[data-form=document-check]");
  const rows=[...form.querySelectorAll(".do-entry")];
  const adopt=form.querySelector("[data-check-suggested]");
  const jump=form.querySelector("[data-check-next]");
  const progress=form.querySelector("progress");
  function count() {
    const done=rows.filter(row=>row.classList.contains("is-ready")).length;
    progress.value=done;
    form.querySelector("[role=status]").textContent=`已核对 ${done} / ${rows.length}`;
    jump.hidden=done===rows.length;
    if (adopt) {
      const ready=rows.filter(row=>row.classList.contains("can-adopt")).length;
      adopt.textContent=`采用建议仓库 · ${ready} 项`;
      adopt.disabled=!ready;
    }
  }
  function updated() {
    form.dataset.dirty="true";
    form.querySelector("[data-check-error]").hidden=true;
    form.querySelector(".is-invalid")?.classList.remove("is-invalid");
    count();
  }
  form.addEventListener("input",event=>{
    const row=event.target.closest(".do-entry");
    if (!row) return;
    inspectRow(row);
    updated();
  });
  form.querySelectorAll("[data-check-prior]").forEach(button=>{
    button.addEventListener("click",()=>{
      const row=button.closest(".do-entry");
      const names=JSON.parse(button.dataset.checkPrior);
      row.querySelectorAll('input[name="repos"]').forEach(input=>{ input.checked=names.includes(input.value); });
      row.querySelector("select").value="adopted";
      inspectRow(row);
      updated();
    });
  });
  adopt?.addEventListener("click",()=>{
    for (const row of form.querySelectorAll(".can-adopt")) {
      row.querySelector("select").value="adopted";
      inspectRow(row);
    }
    updated();
  });
  jump.addEventListener("click",()=>{
    const row=rows.find(entry=>!entry.classList.contains("is-ready"));
    if (row) markMissing(form,row,inspectRow(row));
  });
  rows.forEach(inspectRow);
  count();
  panel.oncancel=event=>{
    if (form.inert || form.dataset.dirty && !window.confirm("放弃尚未保存的核对内容？")) event.preventDefault();
  };
  panel.onclose=()=>{
    panel.oncancel=panel.onclose=null;
    if (!panel.open && form.isConnected) form.remove();
  };
}
