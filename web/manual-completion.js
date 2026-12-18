import {holdsCompletion} from "./business-gate.js";

// Human confirmation is deliberately separate from repository checks and local release rehearsals.
export function completionLabel(run) {
  if (holdsCompletion(run)) return "";
  if (run?.completion?.current) return '<span class="badge success">已上线 · 人工确认</span>';
  if (run?.completion?.confirmation) return '<span class="badge info">待确认上线</span>';
  return "";
}

function commits(items, esc) {
  return `<ul class="mc-commits">${items.map(({repo, commit}) =>
    `<li><b>${esc(repo)}</b><code>${esc(commit)}</code></li>`).join("")}</ul>`;
}

function receipt(record, {esc, time}) {
  const {at, actor, note, pipeline, group} = record;
  const link = /^https:\/\/[^/]/i.test(pipeline ?? "") ?
    `<a href="${esc(pipeline)}" target="_blank" rel="noopener noreferrer">查看外部流水线 ↗</a>` : "";
  return `<div class="mc-receipt"><p>${esc(actor.name)} · <time datetime="${esc(at)}" title="${esc(at)}">${esc(time(at))}</time>${link}</p>
      ${note ? `<p class="body-text">${esc(note)}</p>` : ""}
      <details><summary>核对上线提交 · ${group.commits.length} 仓</summary>${commits(group.commits, esc)}</details>
    </div>`;
}

export function completionCard(run, ui) {
  if (!run?.completion) return "";
  const {esc, btn} = ui;
  const held=holdsCompletion(run);
  const {history} = run.completion;
  const current=held?null:run.completion.current;
  const confirmation=held?null:run.completion.confirmation;
  const reason=held?"业务验收尚未放行，请核对当前提交组的业务回执。":run.completion.reason;
  const action = confirmation ? btn("完成", "ui:complete_delivery", {run:run.key}, "primary") : "";
  const title = current ? "已上线" : run.status === "superseded" ? "上线记录" : "上线确认";
  const explanation = current ? "人工确认" : confirmation ?
    "代码由外部 CI/CD 发布。核对上线结果后点击「完成」。" : "";
  return `<section class="mc-card${current ? " mc-done" : ""}" aria-label="上线确认">
    <div class="mc-head"><div><h3>${title} · v${esc(run.version)}</h3>
      ${explanation ? `<p>${explanation}</p>` : ""}${reason ? `<p>${esc(reason)}</p>` : ""}</div>${action}</div>
    ${current ? receipt(current, ui) : ""}
    ${history?.length ? `<details class="mc-history" data-release-evidence="${esc(run.key)}-history">
      <summary>历史上线记录 · ${history.length}</summary>${history.map(row => receipt(row, ui)).join("")}</details>` : ""}
  </section>`;
}

export function completionDialog(run, title, dialog, esc) {
  const form = run?.completion?.confirmation;
  if (!form || holdsCompletion(run)) return;
  return dialog("确认上线", "complete_delivery",
    `<div class="mc-target"><b>${esc(title)} · v${esc(form.version)}</b>
      <p class="micro">${esc(run.requirement)} · ${run.tasks.length} 个仓库</p>
      ${commits(run.tasks.map(task => ({repo:task.repo,commit:task.change.commit})), esc)}
    </div>
    <p>请确认外部 CI/CD 已上线以上提交。平台只记录确认人和时间，不会触发部署或修改测试结果。</p>
    <label>流水线链接（可选）<input name="pipeline" type="url" maxlength="1000" pattern="https://.+" placeholder="https://… 请勿包含令牌或凭证"></label>
    <label>备注（可选）<textarea class="compact" name="note" maxlength="500" placeholder="例如上线批次或变更单号"></textarea></label>
    <p data-completion-error role="alert" hidden></p>`,
    {...form}, "确认已上线");
}

export function rehearsalPanel(content, key, esc, open = false) {
  if (!content) return "";
  return `<details class="mc-rehearsal" data-release-evidence="${esc(key)}-rehearsal"${open ? " open" : ""}>
    <summary>本地部署演练与记录 <span>可选</span></summary>
    <div class="stack">${content}</div></details>`;
}

export function rehearsalOptions(staging, paused) {
  return `<details class="mc-rehearsal"><summary>本地测试环境演练 <span>可选</span></summary>
    <label class="checkbox"><input type="checkbox" name="deploy_to_test"${paused ? " disabled" : ""}>
      联调通过后自动部署到测试环境</label>
    ${paused ? '<p class="micro">模板改进待复核，联调通过后可手动申请测试部署。</p>' : ""}${staging}
  </details>`;
}
