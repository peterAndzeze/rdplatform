# AI 研发平台 Implementation Plan

> For agentic workers: use superpowers:executing-plans to implement inline and run the acceptance suite before closing each task.

**Goal** 交付可在本地运行的研发工作台，以门店订单部分取消为验收案例，贯通需求版本、多仓协作、模型接力、发布恢复和能力进化。

**Architecture** Python HTTP 和 SQLite 保留命名空间内的任务与运行证据。Git 工作区由本地执行器管理。模型通过独立接口接入，任务与交接由平台自身管理。浏览器工作台和命令行验收调用相同的应用服务。

**Tech Stack** Python 3.11+ 标准库、Git、SQLite、原生 HTML CSS 和 JavaScript。

**Spec** [AI 研发平台产品设计文档 v0.1](../../../../AI研发平台产品设计文档-v0.1.docx)。

## 全局约束

- 新项目位于独立目录并使用本地功能分支。
- 默认数据和三仓库均为独立演示资源。工单、模型和部署适配器的运行方式必须在界面与验收记录中标明。
- 需求修订、CI 回执、模型调用和能力评测按实际版本记录。生产环境由后续对接配置确定。
- 所有 AI 员工使用同一个探索机制，员工授权由命名空间与角色共同决定。

## 重点检查

1. v2 启动后，迟到的 v1 回执只进入 v1 阶段。
2. A 创建营销变更后中断，B 使用同一 Git 变更和 PR 记录完成验证。
3. 发布中途失败时功能开关关闭，重试保留已有服务回执。
4. 当前模板与全局升级同时修改一个节点时，项目配置保持生效，界面显示冲突。
5. 不同空间互相隔离，评测、审批和接棒动作在服务端受角色约束。

## Task 1 业务场景和真实评测

- [x] Add tests in `tests/test_cases.py` covering AC-01 to AC-06 plus candidate scoring on independent cases. Run `python3 -m unittest tests.test_cases -v` and observe missing implementations.
- [x] Implement `rdplatform/cases.py` with `run_acceptance()` and `evaluate_skill()`. Both execute scenario inputs and derive observed results, expected results and pass or fail evidence.
- [x] Run the focused tests and confirm pass.

## Task 2 存储和交付领域

- [x] Add `tests/test_platform.py` exercising revision binding, Git artifacts, interrupted execution, release recovery, permission isolation, and ability rollback. Record the failing run.
- [x] Implement `rdplatform/store.py`, `rdplatform/platform.py`, `rdplatform/git_workspace.py` and `rdplatform/models.py`. Provide `Platform(data_dir)`, `view(actor)` and `apply(actor, action, payload)`.
- [x] 验证模型 HTTP 接入。工单和交接能力采用本地实现，详见 [原生交接方案](2026-11-28-native-handoff.md)。
- [x] Run the domain suite. Preserve Git commit evidence and replay results.

## Task 3 HTTP 与七个工作区

- [x] Add `tests/test_http.py` covering auth, JSON API status, static page assets and correct scoping. Record the failing run.
- [x] Implement `rdplatform/server.py` and `web/`. Expose `GET /api/workspace`, `POST /api/actions` and a loopback-origin UI. Include workbench, requirements, delivery, knowledge, employees, capability and settings views. Each operation uses the application service through the API.
- [x] Run all automated tests and complete browser acceptance on a separate temporary data directory.

## Task 4 发布验收和交付

- [x] Document setup, scenario actions, architecture and adapter boundaries in `README.md`.
- [x] Run the full unittest suite, CLI scenario, browser checks, and an independent implementation review. Fix confirmed issues and re-run affected checks.
- [x] Record the local deliverable in Git. Keep storage and temporary evidence outside version control.
