"""Bind managed repositories for the duration of an existing development operation."""

import json
import re
from contextlib import nullcontext
from copy import copy, deepcopy

from . import (acceptance_examples, business_repair, development, field_examples, java_sandbox, model_handoff_context,
               model_transport, quality_scan, record_fields, repair_skills, spring_cases, spring_sandbox,
               spring_service, transaction_cases)
from .development import Development
from .domain import PlatformError
from .models import QWEN_ID, QWEN_MODEL, is_local


REPOSITORY_HEADING = re.compile(r"##[ \t]+([a-z0-9-]+)([ \t]*仓(?:库)?)?[ \t]*")
MARKDOWN_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
QUALITY_REPLACEMENT = re.compile(r"^> 最终验收[：:](?:收到 quality_gate_feedback 后，)?在 (\S+) 中精确替换 "
                                 r"`([^`\n]{10,240})` 为 `([^`\n]{10,480})`[。.]?$", re.MULTILINE)
QUALITY_STRATEGY = "scoped-quality-findings-v1"
QUALITY_STRATEGY_V2 = "scoped-quality-findings-v2"


def _legacy_repository_headings(source, aliases):
    """Map explicit 仓/仓库 headings to the unchanged local proposer's repository labels."""
    lines = source.splitlines(keepends=True)
    fence = None
    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        if marker := MARKDOWN_FENCE.fullmatch(body):
            if fence is None:
                fence = marker[1]
            elif marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            continue
        heading = REPOSITORY_HEADING.fullmatch(body)
        if not heading or heading[1] not in aliases:
            continue
        if fence and not heading[2]:
            # The legacy splitter cannot distinguish a bare marker embedded in a code example.
            return source
        if not fence and heading[2]:
            lines[index] = f"## {heading[1]}" + line[len(body):]
    return "".join(lines)


def approved_quality_notes(plan):
    if not plan or plan["status"] != "approved":
        return {}
    clauses = {clause["id"]: clause for clause in plan["clauses"]}
    return {task["repo"]: clause["note"] for task in plan["tasks"]
            if len(task["items"]) == 1 and (clause := clauses[task["items"][0]])
            and clause["repos"] == [task["repo"]] and clause["note"]}


def _approved_quality_replacement(requirement, files, *, note=None):
    source = ("\n".join("> " + line for line in note.splitlines()) if note is not None
              else development._local_requirement(requirement)["source"])
    matches = QUALITY_REPLACEMENT.findall(source)
    if len(matches) != 1 or len(files) != 1:
        return None
    path, old, new = matches[0]
    if (path not in files or files[path].count(old) != 1 or old == new or quality_scan.PLACEHOLDER in new
            or not any(row["repo"] == requirement["repository"] and row["path"] == path
                       and row["rule"] == "unreviewed-delivery-placeholder"
                       for row in requirement["quality_gate_feedback"]["findings"])):
        return None
    return {"path": path, "old": old, "new": new}


def _approved_anchor_prompt(skill, requirement, base, replacement):
    findings = requirement["quality_gate_feedback"]
    data = {"git_baseline": base,
            "requirement": {"repository": requirement["repository"], "quality_gate_feedback": findings},
            "files": {replacement["path"]: replacement["old"]},
            "quality_gate_phase": "REMEDIATION",
            "quality_repair_skill": {**skill, "mode": "approved_replacement"},
            "approved_replacement": replacement}
    schema = deepcopy(development.SCHEMA)
    edits = schema["properties"]["edits"]
    edits.update(minItems=1, maxItems=1)
    for field, value in replacement.items():
        edits["items"]["properties"][field]["enum"] = [value]
    instruction = ("Return one source edit using the exact approved path, old anchor and new text. "
                   "The old anchor belongs to the frozen baseline. Preserve all other bytes. "
                   "The quality feedback is evidence of a rejected candidate.")
    return instruction, data, schema


def _submit_quality(model, instruction, data, schema, authorize):
    body = {"model": model["model"], "temperature": 0, "max_tokens": 2400,
            "messages": [{"role": "system", "content": instruction},
                         {"role": "user", "content": json.dumps(data, ensure_ascii=False)}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "source_edits", "schema": schema, "strict": True}}}
    return development._local_repair_response(model_transport.chat(model, body, authorize=authorize, timeout=125))


def propose_quality(model, requirement, base, files, *, authorize=None, skill=None, approved_note=None):
    if not is_local(model) or model.get("runtime") != "managed-qwen":
        raise PlatformError("质量门禁回执仅用于已授权的本机 Qwen 重试", 403)
    if (skill and skill["strategy"] == QUALITY_STRATEGY_V2 and approved_note
            and (replacement := _approved_quality_replacement(requirement, files, note=approved_note))
            and all(row["repo"] == requirement["repository"] and row["path"] == replacement["path"]
                    and row["rule"] == "unreviewed-delivery-placeholder"
                    for row in requirement["quality_gate_feedback"]["findings"])):
        instruction, data, schema = _approved_anchor_prompt(skill, requirement, base, replacement)
        return _submit_quality(model, instruction, data, schema, authorize)
    scoped = development._local_requirement(requirement)
    anchors = {part for part in re.findall(r"\x60([^\x60\n]+)\x60", scoped["source"]) if 10 <= len(part) <= 240}
    exact = {path: sorted(anchor for anchor in anchors if source.count(anchor) == 1)
             for path, source in files.items()}
    schema = deepcopy(development.SCHEMA)
    edits = schema["properties"]["edits"]["items"]["properties"]
    edits["path"]["enum"] = list(files)
    if len(files) == 1 and (single := next(iter(exact.values()))):
        edits["old"]["enum"] = single
    if dependencies := scoped.get("checked_dependencies"):
        scoped = {**scoped, "checked_dependencies": {
            repo: {**row, "files": {path: development._local_source_excerpt(source, anchors)
                                  for path, source in row["files"].items()}}
            for repo, row in dependencies.items()}}
    if any(item["rule"] == "unreviewed-delivery-placeholder"
           for item in scoped["quality_gate_feedback"]["findings"]):
        sentences = re.split(r"(?<=[。！？])|(?<=[.!?])(?=\s)", scoped["source"])
        scoped = {**scoped, "source": "".join(sentence for sentence in sentences
                                             if quality_scan.PLACEHOLDER not in sentence)}
    data = {"git_baseline": base, "requirement": scoped, "exact_source_anchors": exact,
            "files": {path: development._local_source_excerpt(source, anchors) for path, source in files.items()},
            "quality_gate_phase": "REMEDIATION: implement the final acceptance behavior. "
                                  "Any first-candidate exercise in the specification is already complete."}
    if (skill and skill["strategy"] == QUALITY_STRATEGY
            and (replacement := _approved_quality_replacement(scoped, files))):
        for field, value in replacement.items():
            edits[field]["enum"] = [value]
        schema["properties"]["edits"].update(minItems=1, maxItems=1)
        data["quality_repair_skill"] = {**skill, "mode": "approved_replacement"}
        data["approved_replacement"] = replacement
    instruction = development.INSTRUCTION + development.LOCAL_INSTRUCTION + (
        " Implement the same approved requirement from the original frozen Git baseline."
        " The quality findings describe a rejected candidate. Copy old only from the target files."
        " Do not reproduce rejected content or copy old from findings or an upstream repository."
        " Ignore first-candidate examples that lead to an already reported failure."
        " Satisfy the final approved business acceptance and quality rules within authorized files.")
    return _submit_quality(model, instruction, data, schema, authorize)


def _transaction_plan(run):
    plan = (run.get("business_policy") or {}).get("plan", {})
    return plan if plan.get("profile") in (java_sandbox.PROFILE, spring_cases.PROFILE) else None


def _require_java_scope(plan, config):
    model = (config or {}).get("model", {})
    if (model.get("id") != QWEN_ID or model.get("model") != QWEN_MODEL or model.get("destination") != "local"
            or model.get("transport") != "managed-qwen"):
        raise PlatformError("事务交付仅允许使用受管本机 Qwen。", 403)
    path = spring_service.PATH if plan["profile"] == spring_cases.PROFILE else "Effect.java"
    entries = config.get("repositories") or []
    if ({e["repo"] for e in entries} != {c["repo"] for c in plan["cases"]}
            or any(list(e["paths"]) != [path] for e in entries)):
        raise PlatformError(f"事务交付每仓仅可授权 {path}，且须覆盖全部复核用例。", 403)


class ManagedDevelopment(Development):
    _record_targets = None
    _check_examples = False
    _iteration = None
    _business_repair = None
    _spring_versions = None

    def _develop_repository(self, workspace, key, model, requirement, task, paths, dependencies, lock_fds,
                            require_current, candidate_write, authorize_model, approval, *, precheck_skill=None):
        if self._business_repair and not requirement["repair"]["output"] and not requirement["repair"].get("previous_check"):
            requirement["repair"]["reuse_reason"] = "no_scoped_finding"
        if self._iteration and task["repo"] in self._iteration["reuse"]:
            if not is_local(model):
                raise PlatformError("跨版本提交复用仅限已授权本机模型", 403)
            return self._reuse_iteration(workspace, task, paths, dependencies, lock_fds, self._iteration,
                                         require_current)
        return super()._develop_repository(workspace, key, model, requirement, task, paths, dependencies,
                                           lock_fds, require_current, candidate_write, authorize_model, approval,
                                           precheck_skill=precheck_skill)

    def _reuse_iteration(self, workspace, task, paths, context, lock_fds, iteration, require_current):
        repo, base = task["repo"], task["base"]
        commit = iteration["reuse"][repo]
        key = iteration["previous_run"]
        change = {"commit": commit, "candidate_ref": f"refs/ai-rd/{workspace}/{key}/{commit}"}
        binding = self._check_scope(workspace, repo, paths)
        self.tracked.require_source(binding, task)
        fixed = {**task, "change": change}
        self.tracked._require_test_input(binding, fixed)
        if self.tracked._git(binding, "rev-list", "--parents", "-n", "1", commit).stdout.split() != [commit, base]:
            raise PlatformError("复用提交与本轮 Git 基线不一致", 409)
        changed = self.tracked._git(binding, "diff", "--no-ext-diff", "--no-renames", "--name-only",
                                    base, commit).stdout.splitlines()
        if not changed or set(changed) - set(paths):
            raise PlatformError("复用变更超出本轮授权文件", 403)
        dependencies = {name: data["commit"] for name, data in context.items()}
        require_current()
        code, log, elapsed = self.tracked.check_candidate(workspace, repo, commit, dependencies, lock_fds)
        self.tracked._require_test_input(binding, fixed)
        require_current()
        if code:
            raise PlatformError(f"复用候选未通过本轮预设检查 · {repo}", 409)
        with self.tracked.snapshot(binding, commit) as root:
            development._read_files(root, changed, maximum=development.MODEL_RESULT_BYTES)
            for path in changed:
                _, original = self.tracked.original_file(binding, commit, path, maximum=development.MODEL_RESULT_BYTES)
                (root / path).write_bytes(original)
            files = development._read_files(root, changed, maximum=development.MODEL_RESULT_BYTES)
        return {"repo": repo, "base": base, "files": changed, "commit": commit, "dependencies": dependencies,
                "iteration_source": key, "reused": True, "previous_commit": commit,
                "check": {"suite": binding.suite, "returncode": code, "elapsed_ms": elapsed, "output": log}}, files

    def _local_repair_proposal(self, model, requirement, base, files, original, require_current, authorize):
        if self._business_repair:
            require_current()
            if self._business_repair.get("suite") == spring_cases.PROFILE:
                return spring_cases.propose(model, requirement, files, authorize, failure=self._business_repair,
                                            versions=self._spring_versions[requirement["repository"]])
            if self._business_repair.get("suite") == transaction_cases.PROFILE:
                return transaction_cases.propose(model, requirement, files, original, authorize,
                                                 failure=self._business_repair)
            if decisions := getattr(self, "_verified_decisions", None):
                requirement = dict(requirement, verified_decisions=decisions)
            if result := business_repair.propose(model, requirement, files, original, authorize,
                                                 failure=self._business_repair):
                return result
        if self._record_targets:
            target = self._record_targets.get(requirement["repository"])
            require_current()
            if result := record_fields.propose(model, requirement, base, files, original, target,
                                               check_examples=self._check_examples):
                return result
        return super()._local_repair_proposal(model, requirement, base, files, original, require_current, authorize)

    def _scoped(self, workspace, tasks):
        tracked = self.tracked.scoped_for_development(workspace, tasks)
        if tracked is self.tracked:
            return self
        scoped = copy(self)
        scoped.tracked = tracked
        return scoped

    def configure(self, workspace, run, payload, *, preview=False):
        scoped = self._scoped(workspace, run.get("tasks", ()))
        config = Development.configure(scoped, workspace, run, payload, preview=preview)
        if plan := _transaction_plan(run):
            _require_java_scope(plan, config)
            if plan["profile"] == spring_cases.PROFILE:
                if not spring_sandbox.available():
                    raise PlatformError("请检查 JDK、Spring Boot、MySQL 和 MockWebServer 受信依赖。", 503)
            elif not java_sandbox.available():
                raise PlatformError("事务验收需要 JDK 17 及以上和已校验的 H2 2.2.224，请先配置本机运行环境。", 503)
        return config

    def check_current_scope(self, workspace, tasks, configuration, *, repair=False):
        return Development.check_current_scope(self._scoped(workspace, tasks), workspace, tasks, configuration,
                                               repair=repair)

    def execute(self, workspace, snapshot, lock_fds, is_current=None, *, candidate_write=nullcontext, authorize_model=None):
        tasks = snapshot.get("tasks", ())
        scoped = self._scoped(workspace, tasks)
        targets = snapshot.get("record_fields") if self.propose in (development.propose, model_handoff_context.propose) else None
        fixes = snapshot.get("rule_repairs")
        business = ((snapshot.get("repair") or {}).get("failure") or {}).get("failure_kind") == "business"
        transaction = _transaction_plan(snapshot)
        if transaction:
            _require_java_scope(transaction, snapshot["development"])
        decisions = snapshot.get("verified_decisions", [])
        if fixes or business or decisions:
            model = self.models.get(snapshot["development"]["model"]["id"])
            if not is_local(model) or model.get("id") != QWEN_ID or model.get("runtime") != "managed-qwen":
                raise PlatformError("规则修复仅允许使用受管本机 Qwen", 403)
        if scoped is self and (decisions or transaction or business or targets or fixes or snapshot.get("requirement", {}).get("quality_gate_feedback")):
            scoped = copy(self)
        if scoped is not self:
            if transaction and transaction["profile"] == spring_cases.PROFILE:
                project = snapshot["business_policy"]["project"]
                scoped._spring_versions = {t["repo"]:spring_service.trusted_versions(workspace, project, t["repo"])
                                           for t in tasks}
                if spring_service.trust_digest(scoped._spring_versions) != transaction["service_pins_sha256"]:
                    raise PlatformError("Spring 服务登记已变化，需重新复核。", 409)
            scoped._verified_decisions = decisions
            scoped._business_repair = snapshot["repair"]["failure"] if business else None
            scoped._record_targets = None if business else targets
            skill = (snapshot.get("repair") or {}).get("skill", {})
            scoped._check_examples = bool(targets and skill.get("strategy") == repair_skills.FIELD)
            if scoped._check_examples and skill.get("protocol_sha256") != field_examples.digest():
                raise PlatformError("整数样例修复制品与冻结策略不一致", 409)
            aliases = {task["repo"] for task in tasks}
            proposal = scoped.propose

            def propose(model, requirement, base, files, **options):
                if (decisions and not snapshot.get("repair") and not snapshot.get("precheck_feedback")
                        and not fixes and not requirement.get("quality_gate_feedback")
                        and proposal in (development.propose, model_handoff_context.propose)
                        and set(files) == {"service.py"}):
                    plan = snapshot["business_policy"]["plan"]
                    if (plan.get("profile") == acceptance_examples.PROFILE
                            and any(c["repo"] == requirement.get("repository") for c in plan["cases"])):
                        generated = business_repair.initial(model, requirement, files["service.py"], plan,
                                                            decisions, candidate_write)
                        if generated:
                            return generated
                        options["authorize"] = candidate_write
                if transaction and not snapshot.get("repair"):
                    repo = requirement["repository"]
                    cases = [c for c in transaction["cases"] if c["repo"] == repo]
                    request = {"repository": repo, "approved_cases": cases, "source": cases[0]["label"]}
                    if proposal in (development.propose, model_handoff_context.propose):
                        if transaction["profile"] == spring_cases.PROFILE:
                            return spring_cases.propose(model, request, files, candidate_write,
                                                        versions=scoped._spring_versions[repo])
                        return transaction_cases.initial(model, request, files, candidate_write)
                    return proposal(model, request, base, files, authorize=candidate_write)
                if is_local(model) and requirement.get("repository") in aliases and isinstance(requirement.get("source"), str):
                    requirement = {**requirement, "source": _legacy_repository_headings(requirement["source"], aliases)}
                if fixes and not snapshot.get("repair") and not snapshot.get("precheck_feedback"):
                    from . import rule_code
                    # Attach evidence only after the worker has opened its authorized files.
                    repo = requirement.get("repository") or (tasks[0]["repo"] if len(tasks) == 1 else None)
                    task = next((t for t in tasks if t["repo"] == repo and t["base"] == base), None)
                    if task and (rows := rule_code.for_repository(fixes, task, files)):
                        requirement = {**requirement, "rule_repairs": rows}
                if quality := requirement.get("quality_gate_feedback"):
                    repo = requirement.get("repository")
                    requirement = {**requirement, "quality_gate_feedback": {**quality, "findings": [
                        row for row in quality["findings"] if row["repo"] == repo and row["path"] in files]}}
                    if proposal in (development.propose, model_handoff_context.propose):
                        return propose_quality(model, requirement, base, files,
                                               skill=snapshot.get("quality_gate_skill"),
                                               approved_note=snapshot.get("quality_gate_skill_notes", {}).get(repo), **options)
                return proposal(model, requirement, base, files, **options)

            scoped.propose = propose
        if (snapshot.get("iteration_plan") or {}).get("reuse"):
            # Keep the plan job-local, including when two workers share this developer.
            scoped = copy(scoped)
            scoped._iteration = snapshot["iteration_plan"]
        return Development.execute(scoped, workspace, snapshot, lock_fds, is_current,
                                   candidate_write=candidate_write, authorize_model=authorize_model)
