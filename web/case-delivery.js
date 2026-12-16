import {approvedTestRelease, repositoryWritePermission, runPermission, testApprovalCard, testApprovalRequest} from "./access.js";

const taskNames = {
  'T-01': '订单受理与取消事件',
  'T-02': '库存释放与去重',
  'T-03': '营销券有效期与返还',
};

function routes(run, focusedCase) {
  const key = encodeURIComponent(run.key);
  const requirement = `requirements/${encodeURIComponent(run.requirement)}/${run.version}`;
  const selection = (id) => id ? `/${encodeURIComponent(id)}` : '';
  return {
    delivery: (id = focusedCase) => `delivery/${key}${selection(id)}`,
    task: (task, id = focusedCase) => `task/${key}/${encodeURIComponent(task)}${selection(id)}`,
    release: (id = focusedCase) => `release/${key}${selection(id)}`,
    scenario: (id) => `${requirement}/scenarios/${encodeURIComponent(id)}`,
    versions: `${requirement}/versions`,
  };
}

function taskName(task, catalog) {
  return catalog?.tasks?.find((item) => item.id === task.id)?.title ?? taskNames[task.id] ?? task.repo;
}

function testStatus(test, ui) {
  return ui.badge(test ? (test.passed ? 'verified' : 'failed') : '待验证');
}

function fields(values, ui) {
  return `<dl class="case-fields">${values.map(([name, value]) =>
    `<div><dt>${ui.esc(name)}</dt><dd>${value}</dd></div>`).join('')}</dl>`;
}

function code(value, ui, absent = '待验证') {
  return value ? `<code class="mono">${ui.esc(value)}</code>` : ui.esc(absent);
}

function testValues(test, ui, open = false) {
  return `<details class="details"${open ? ' open' : ''}><summary>查看对照</summary>
    ${ui.pre(JSON.stringify({预期: test.expected, 实际: test.observed}, null, 2))}</details>`;
}

function caseList(data, run, focusedCase, ui, tests, {taskId, release = false} = {}) {
  const catalog = data.case_catalog;
  const path = routes(run, focusedCase);
  const planned = run.version >= 2 ? catalog?.scenarios ?? [] : [];
  const available = planned.length ? planned : tests;
  const scenarios = taskId ? available.filter((item) => item.tasks?.includes(taskId) || item.id === 'AC-03' && taskId === 'T-03') : available;
  if (!scenarios.length) return ui.empty('此版本暂无已登记的场景验收记录。');
  const rows = scenarios.map((scenario) => {
    const id = scenario.id;
    const test = tests.find((entry) => entry.id === id);
    const isFocused = id === focusedCase;
    const ruleIds = Array.isArray(scenario.rule) ? scenario.rule : [scenario.rule];
    const ruleNames = ruleIds.filter(Boolean).map((id) => {
      const rule = catalog?.rules?.find((item) => item.id === id);
      return rule ? `${rule.id} ${rule.title}` : id;
    });
    return [
      `<div class="case-test-title${isFocused ? ' case-test-focused' : ''}"><strong>${ui.esc(id)} · ${ui.esc(scenario.title)}</strong>
        ${ruleNames.length ? `<small>${ui.esc(ruleNames.join('、'))}</small>` : ''}</div>`,
      test ? testValues(test, ui, isFocused) : scenario.expected ?
        `<details class="details"><summary>查看预期</summary>${ui.pre(JSON.stringify(scenario.expected, null, 2))}</details>` :
        '<span class="micro">待执行</span>',
      testStatus(test, ui),
      `<div class="actions">${ui.link(`${id} 需求规则`, path.scenario(id), 'small')}
        ${release || taskId ? ui.link(`${id} 联调验收`, path.delivery(id), 'small') : ''}</div>`,
    ];
  });
  return ui.table(['场景', '预期与实际', '结果', '追溯'], rows);
}

function focusCard(data, run, focusedCase, ui, release = false) {
  const catalog = data.case_catalog;
  const scenario = catalog?.scenarios?.find((item) => item.id === focusedCase);
  if (!scenario || run.version < 2) return '';
  const path = routes(run, focusedCase);
  const ruleIds = Array.isArray(scenario.rule) ? scenario.rule : [scenario.rule];
  const rules = catalog.rules?.filter((rule) => ruleIds.includes(rule.id)) ?? [];
  const tests = release ? releaseTests(run.release) : run.tests ?? [];
  const current = tests.find((entry) => entry.id === focusedCase);
  const releaseVisible = canReadRelease(data, run, ui);
  return ui.card(`${scenario.id} · ${scenario.title}`,
    `<div class="case-focus"><div>${rules.map((rule) =>
      `<p class="body-text"><strong>${ui.esc(rule.id)} ${ui.esc(rule.title)}</strong> ${ui.esc(rule.text)}</p>`).join('')}
      ${scenario.condition ? `<p class="micro">${ui.esc(scenario.condition)}</p>` : ''}</div>
      <div class="actions">${ui.link('查看需求规则', path.scenario(scenario.id), 'small')}
      ${release ? ui.link('查看联调验收', path.delivery(), 'small') : releaseVisible ? ui.link('查看本场景发布', path.release(), 'small') : ''}</div></div>`, testStatus(current, ui));
}

function dependencyMap(data, run, focusedCase, ui) {
  const path = routes(run, focusedCase);
  const catalog = run.version >= 2 ? data.case_catalog : null;
  const definitions = new Map((catalog?.tasks ?? []).map((task) => [task.id, task]));
  const scenario = catalog?.scenarios?.find((item) => item.id === focusedCase);
  const integration = [...definitions.values()].find((item) => !item.repo);
  const nodes = integration ? [...run.tasks, {...integration, status: integrationState(run)}] : run.tasks;
  return `<ol class="case-map" aria-label="跨仓依赖图">${nodes.map((task) => {
    const definition = definitions.get(task.id);
    const needs = definition?.needs ?? [];
    return `<li class="case-map-node${scenario?.tasks?.includes(task.id) ? ' case-map-related' : ''}">
      <div class="actions"><span class="mono">${ui.esc(task.id)}</span>${ui.badge(task.status)}</div>
      <h3><a href="#${path.task(task.id)}">${ui.esc(taskName(task, catalog))}</a></h3>
      <p class="mono">${ui.esc(task.repo ?? '三仓提交组合')}</p>
      ${needs.length ? `<p class="case-map-edge">${needs.map((id) => `<a href="#${path.task(id)}">${ui.esc(id)}</a>`).join(' · ')}
        <span aria-hidden="true">→</span><span class="case-visually-hidden">先于</span><strong>${ui.esc(task.id)}</strong></p>` : ''}
      ${definition?.reason ? `<p class="micro">${ui.esc(definition.reason)}</p>` : ''}</li>`;
  }).join('')}</ol>`;
}

function changeEvidence(task, ui, open = false, testedCommit) {
  const {change} = task;
  if (!change) return ui.empty('待生成 Git 变更。');
  return `<details class="details case-git"${open ? ' open' : ''}><summary>${ui.esc(task.repo)} · Git 差异</summary>
    <div class="case-evidence">
      ${fields([
        ['评审记录', `<strong>${ui.esc(change.review)}</strong> ${ui.badge('本地 Git 评审')}`],
        ['仓库', code(task.repo, ui)],
        ['分支', code(change.branch, ui)],
        ['基线提交', code(change.base ?? change.baseline, ui)],
        ['变更提交', code(change.commit, ui)],
        ['联调提交', code(testedCommit, ui)],
        ['变更来源', ui.esc(task.reused ? '沿用上一需求版本的 Git 提交' : '此任务产生的本地 Git 提交')],
      ], ui)}
      ${change.diff ? ui.pre(change.diff) : ui.empty('待加载 Git 差异。')}
    </div></details>`;
}

function taskTable(data, run, focusedCase, ui) {
  const path = routes(run, focusedCase);
  return ui.table(['任务', '仓库', '评审与提交', '联调提交', '状态'], run.tasks.map((task) => [
    `<a href="#${path.task(task.id)}"><strong>${ui.esc(task.id)} · ${ui.esc(taskName(task, run.version >= 2 ? data.case_catalog : null))}</strong></a>`,
    code(task.repo, ui),
    task.change ? `<a href="#${path.task(task.id)}"><strong>${ui.esc(task.change.review)}</strong></a>
      <small>${ui.esc(task.change.commit.slice(0, 12))} · ${task.reused ? '复用提交' : '本地 Git 评审'}</small>` : '待生成',
    code(run.test_commits?.[task.repo]?.slice(0, 12), ui),
    ui.badge(task.status),
  ]));
}

function modelActions(data, run, ui) {
  if (!ui.canEdit() || run.version !== 2 || !['ready', 'paused'].includes(run.status)) return '';
  if (run.status === 'ready') return ui.btn('运行模型 A', 'run_model', {run: run.key}, 'primary',
    !data.actor || repositoryWritePermission(data, data.requirements[run.requirement]?.project, ['promotion-service']));
  return `${ui.btn('切换模型 B', 'handoff', {run: run.key, model: 'B', used_window: 95}, 'primary')}
    ${ui.btn('模型 A 续跑', 'handoff', {run: run.key, model: 'A', used_window: 95})}`;
}

function entryGate(release, ui) {
  if (typeof release?.flag_open !== 'boolean') return ui.badge('待验证');
  return ui.badge(release.flag_open ? '已开启' : '关闭');
}

function releaseTests(release) {
  return release?.history?.at(-1)?.verification ?? release?.recovery_tests ?? [];
}

export function caseDelivery(data, run, ui, focusedCase) {
  const path = routes(run, focusedCase);
  const req = data.requirements[run.requirement];
  const state = ui.next(run, req);
  const history = Object.values(data.runs).filter((item) => item.requirement === run.requirement && item.kind !== 'tracked')
    .sort((a, b) => b.version - a.version);
  const tests = run.tests ?? [];
  const readTest = canReadRelease(data, run, ui);
  const versions = history.map((item) => ui.link(`需求 v${item.version}`, routes(item, focusedCase).delivery(),
    item.key === run.key ? 'chosen small' : 'small')).join('');
  const receipts = (run.receipts ?? []).map((item) => ({...item, title: item.id, detail: item.message}));
  const modelTask = run.tasks.find((task) => task.id === 'T-03');
  const action = run.status === 'released' ? caseReleaseControls(data, run, ui) : state.button ?? '';
  return ui.heading('交付中心', `${req.title} · ${run.id} · 需求 v${run.version}`,
    ui.link('需求与版本', path.versions) + (run.status === 'superseded' ? '' : action)) +
    `<div class="stack case-delivery-page">
      ${ui.card(`${run.id} · 需求 v${run.version}`, `<div class="segmented">${versions}</div>${ui.flow(run)}`, ui.badge(run.status),
        run.status === 'superseded' ? '历史交付版本' : state.detail)}
      ${ui.documentOrigin?.(run, null, focusedCase) ?? ""}
      ${focusCard(data, run, focusedCase, ui)}
      ${ui.card('跨仓依赖图', dependencyMap(data, run, focusedCase, ui), '', '按仓库追踪任务与依赖原因')}
      ${ui.card('跨仓库任务与 Git 证据', taskTable(data, run, focusedCase, ui) + run.tasks.filter((task) => task.change)
        .map((task) => changeEvidence(task, ui, false, run.test_commits?.[task.repo])).join(''))}
      ${readTest ? ui.card('联调验收', caseList(data, run, focusedCase, ui, tests),
        tests.length ? ui.badge(`${tests.filter((item) => item.passed).length}/${tests.length} 通过`) : ui.badge('待验证')) : ''}
      <div class="grid-two">
        ${ui.card('运行与接棒', ui.modelStatus(run), modelTask ? ui.link('查看任务运行', path.task(modelTask.id), 'small') : '', '离线案例演练')}
        ${readTest ? ui.card('发布验证', releaseOverview(run, ui),
          ui.link('查看发布详情', path.release(), 'small'), '本地制品与门店入口') : ''}
      </div>
      ${testApprovalCard(data, run, ui)}
      ${ui.card('当前版本回执', receipts.length ? ui.timeline(receipts) : ui.empty('此交付版本暂无外部流水线回执。'))}
    </div>`;
}

function modelLog(run, ui) {
  const entries = run.model_history ?? [];
  if (!entries.length) return ui.empty('模型运行后在此记录时间、状态和结果。');
  const states = {quota: '额度用尽', resumed: '已续跑', failed: '执行失败'};
  return ui.table(['模型', '时间', '结果', '日志'], entries.map((entry) => [
    `<strong>模型 ${ui.esc(entry.model)}</strong>`,
    ui.esc(entry.at ? ui.time(entry.at) : '待记录'),
    ui.badge(states[entry.state] ?? entry.state),
    `<p class="body-text">${ui.esc(entry.detail)}</p>
      ${entry.review ? `<p class="micro">${ui.esc(entry.review)} · ${code(entry.commit, ui)}</p>` : ''}
      ${entry.context ? contextEvidence(entry.context, ui) : ''}`,
  ]));
}

function contextEvidence(context, ui) {
  const list = (items) => items?.length ? `<ul class="case-context-items">${items.map((item) =>
    `<li>${ui.esc(typeof item === 'string' ? item : JSON.stringify(item))}</li>`).join('')}</ul>` : '无记录';
  const characters = (value) => ui.esc(Number.isInteger(value) ? `${value} 字符` : '待验证');
  return `<details class="details"><summary>查看实际上下文</summary>${fields([
    ['原窗口占用', ui.esc(Number.isInteger(context.used_window) ? `${context.used_window}%` : '待验证')],
    ['字符预算', characters(context.budget)],
    ['装配结果', characters(context.characters)],
  ], ui)}
  <h3>纳入范围</h3>${list(context.included)}<h3>排除范围</h3>${list(context.excluded)}
  ${context.summary ? ui.pre(context.summary) : ''}</details>`;
}

function checkpointInfo(checkpoint, ui) {
  if (!checkpoint) return ui.empty('模型发生中断后保存检查点。');
  return fields([
    ['评审记录', ui.esc(checkpoint.review)],
    ['冻结需求', ui.esc(checkpoint.requirement_version ? `v${checkpoint.requirement_version}` : '待记录')],
    ['分支', code(checkpoint.branch, ui)],
    ['Git 提交', code(checkpoint.commit, ui)],
    ['下一步', ui.esc(checkpoint.next_step)],
    ['业务规则', ui.esc(checkpoint.rule)],
  ], ui);
}

function modelContext(run, ui) {
  if (!run.checkpoint || !ui.canEdit() || run.status === 'superseded') return '';
  const payload = {run: run.key, used_window: 95};
  return `<div class="actions">
    ${ui.btn('查看模型 A 上下文', 'ui:case_context', {...payload, model: 'A'}, 'small')}
    ${ui.btn('查看模型 B 上下文', 'ui:case_context', {...payload, model: 'B'}, 'small')}
    ${ui.btn('查看占用 0% 的预览', 'ui:case_context', {...payload, model: 'A', used_window: 0}, 'small')}</div>`;
}

function integrationState(run) {
  const tests = run.tests ?? [];
  if (!tests.length) return '待验证';
  return tests.every((test) => test.passed) ? 'verified' : 'failed';
}

function integrationTask(data, run, plan, focusedCase, ui, back) {
  const path = routes(run, focusedCase);
  const tests = run.tests ?? [];
  const validate = ui.btn('运行 6 项验收', 'validate', {run: run.key}, 'primary',
    runPermission(data, run, 'test', 'test') && run.status === 'ready_for_tests');
  return ui.heading(`${plan.id} · ${plan.title}`, `${run.id} · 需求 v${run.version}`, back + validate) +
    `<div class="stack case-delivery-page">
      ${ui.documentOrigin?.(run, null, focusedCase) ?? ""}
      ${ui.card('联调提交组合', ui.table(['仓库', '任务', '联调提交'], run.tasks.map((task) => [
        code(task.repo, ui), ui.link(task.id, path.task(task.id), 'small'), code(run.test_commits?.[task.repo], ui),
      ])), ui.badge(integrationState(run)), plan.reason)}
      ${ui.card('联调验收', caseList(data, run, focusedCase, ui, tests, {taskId: plan.id}))}
    </div>`;
}

export function caseTask(data, run, taskId, focusedCase, ui) {
  const path = routes(run, focusedCase);
  const task = run.tasks.find((item) => item.id === taskId);
  const back = ui.link('返回交付详情', path.delivery());
  const catalog = run.version >= 2 ? data.case_catalog : null;
  const plan = catalog?.tasks?.find((item) => item.id === taskId);
  if (!task) {
    if (plan && !plan.repo) return integrationTask(data, run, plan, focusedCase, ui, back);
    return ui.heading('任务运行', '任务记录未找到', back) + ui.empty('请选择当前交付中的仓库任务。');
  }
  const modelTask = task.id === 'T-03' && run.version >= 2;
  const verification = task.verification;
  const tests = run.tests ?? [];
  const dependencies = (plan?.needs ?? []).map((id) => `<a href="#${path.task(id)}">${ui.esc(id)}</a>`).join('、');
  return ui.heading(`${task.id} · ${taskName(task, catalog)}`, `${run.id} · 需求 v${run.version} · ${task.repo}`,
    back + (modelTask ? modelActions(data, run, ui) : '')) +
    `<div class="stack case-delivery-page">
      ${ui.documentOrigin?.(run, task.repo, focusedCase) ?? ""}
      ${ui.card('任务与证据', fields([
        ['仓库', code(task.repo, ui)],
        ['依赖任务', dependencies || '无登记依赖'],
        ['变更来源', ui.esc(task.change ? (task.reused ? '沿用上一需求版本的 Git 提交' : '本地变更') : '待生成')],
        ['交付状态', ui.badge(task.status)],
      ], ui) + (plan?.reason ? `<p class="lead">${ui.esc(plan.reason)}</p>` : ''), '', `需求 v${run.version}`)}
      ${modelTask ? `<div class="grid-two">
        ${ui.card('运行日志', modelLog(run, ui), ui.badge('离线案例演练'))}
        ${ui.card('检查点与接棒', checkpointInfo(run.checkpoint, ui) + modelContext(run, ui))}
      </div>${ui.card('营销服务验证', verification ? fields([
        ['验收场景', ui.link(verification.case, path.scenario(verification.case), 'small')],
        ['验证提交', code(verification.commit, ui)],
      ], ui) + testValues(verification, ui, true) : ui.empty('待模型从检查点执行营销侧验证。'), testStatus(verification, ui))}` : ''}
      ${ui.card('Git 评审详情', changeEvidence(task, ui, true, run.test_commits?.[task.repo]),
        task.change ? ui.badge('本地 Git 评审') : '')}
      ${ui.card('关联验收场景', caseList(data, run, focusedCase, ui, tests, {taskId: task.id}))}
    </div>`;
}

function installedServices(run, ui) {
  const release = run.release;
  return ui.table(['服务', '联调提交', '发布目标', '已写入版本', '回执 / 失败原因', '状态'], run.tasks.map((task) => {
    const receipt = release?.services?.[task.repo];
    const tested = run.test_commits?.[task.repo];
    const target = release?.commits?.[task.repo] ?? receipt?.commit ?? (release ? tested : null);
    const installed = receipt?.state === 'installed' ? receipt.commit : null;
    return [
      code(task.repo, ui),
      code(tested, ui),
      code(target, ui, '待登记'),
      code(installed, ui, '待写入'),
      receipt?.path ? `<details class="details"><summary>${ui.esc(receipt.path)}</summary>${fields([
        ['制品 SHA-256', code(receipt.sha256, ui)],
        ['一致性', ui.esc(tested && installed ? (tested === installed ? '与联调提交一致' : '与联调提交不一致') : '待验证')],
      ], ui)}</details>` : ui.esc(receipt?.reason || '待生成回执'),
      ui.badge(receipt?.state ?? 'pending'),
    ];
  }));
}

function releaseOverview(run, ui) {
  const release = run.release;
  if (!release) return ui.empty('联调通过后可执行本地制品部署。');
  return `<p class="lead">门店入口 ${entryGate(release, ui)}</p>${ui.table(['服务', '实际回执'],
    Object.entries(release.services ?? {}).map(([repo, item]) => [
      code(repo, ui), `${ui.badge(item.state)} ${item.reason ? ui.esc(item.reason) : code(item.commit?.slice(0, 12), ui)}`,
    ]))}`;
}

function canReadRelease(data, run, ui) {
  return data.actor ? runPermission(data, run, 'test', 'read') : ui.isOwner();
}

export function caseReleaseControls(data, run, ui) {
  if (run.status === 'released') {
    return canReadRelease(data, run, ui) ? ui.link('查看能力候选', 'skill/SK-017', 'primary') : '';
  }
  const approval = run.test_approval_required ? approvedTestRelease(run) : null;
  if (run.test_approval_required && !approval) {
    return testApprovalRequest(data, run, ui, ['validated', 'deploying', 'partial'].includes(run.status));
  }
  const payload = approval ? {run: run.key, approval: approval.id} : {run: run.key};
  const actions = {
    validated: ['演练部分部署', 'deploy', 'deploy'],
    deploying: ['继续部署演练', 'deploy', 'deploy'],
    partial: ['恢复营销部署', 'retry_release', 'recover'],
  };
  const action = actions[run.status];
  if (!action || run.status === 'deploying' && run.release?.status !== 'deploying') return '';
  const [label, verb, permission] = action;
  const visible = data.actor ? runPermission(data, run, 'test', permission) : ui.isOwner();
  return ui.btn(label, verb, payload, 'primary', visible);
}

function releaseHistory(run, ui) {
  const history = run.release?.history ?? [];
  if (!history.length) return ui.empty('此版本暂无已登记的发布阶段回执。');
  const names = {deploying: '保存发布计划', partial: '部分部署', verified: '恢复并复验', validation_failed: '制品复验失败'};
  return history.map((record, index) => {
    const services = Object.entries(record.services ?? {});
    const verification = record.verification ?? [];
    const result = verification.length ? `${verification.filter((test) => test.passed).length}/${verification.length} 通过` : '待验证';
    return `<details class="details"${index === history.length - 1 ? ' open' : ''}>
      <summary>${ui.esc(names[record.status] ?? record.status)}${record.at ? ` · ${ui.esc(ui.time(record.at))}` : ''}</summary>
      ${fields([
        ['门店入口', entryGate({flag_open: record.flag}, ui)],
        ['制品复验', ui.esc(result)],
      ], ui)}
      ${ui.table(['服务', '写入提交或回执'], services.map(([name, receipt]) => [
        code(name, ui), `${ui.badge(receipt.state)} ${receipt.state === 'installed' ? code(receipt.commit, ui) : ui.esc(receipt.reason ?? '')}`,
      ]))}</details>`;
  }).join('');
}

export function caseRelease(data, run, focusedCase, ui) {
  const path = routes(run, focusedCase);
  const req = data.requirements[run.requirement];
  const release = run.release;
  const verification = releaseTests(release);
  const passed = verification.filter((test) => test.passed).length;
  return ui.heading('发布详情', `${req.title} · ${run.id} · 需求 v${run.version}`,
    ui.link('返回交付详情', path.delivery()) + caseReleaseControls(data, run, ui)) +
    `<div class="stack case-delivery-page">
      ${testApprovalCard(data, run, ui)}
      ${ui.card('本地部署与业务入口', fields([
        ['发布记录', code(release?.id, ui)],
        ...(release?.approval ? [['审批记录', code(release.approval, ui)]] : []),
        ['环境', ui.esc(release?.environment ?? '待登记')],
        ['发布状态', ui.badge(release?.status ?? '待验证')],
        ['门店入口', entryGate(release, ui)],
        ['恢复验收', verification.length ? ui.esc(`${passed}/${verification.length} 通过`) : ui.esc('待验证')],
      ], ui), '', '以已写入的制品及复验回执核定门店入口状态')}
      ${focusCard(data, run, focusedCase, ui, true)}
      ${ui.card('逐服务版本与实际回执', installedServices(run, ui), '', '已写入版本为本地制品使用的 Git 提交')}
      ${ui.card('联调与制品复验', caseList(data, run, focusedCase, ui, verification, {release: true}),
        verification.length ? ui.badge(`${passed}/${verification.length} 通过`) : ui.badge('待验证'),
        '已记录的复验结果来自部署目录中的制品，可回到交付详情核对原联调。')}
      ${ui.card('部分部署与恢复记录', releaseHistory(run, ui))}
    </div>`;
}
