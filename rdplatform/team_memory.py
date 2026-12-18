"""Product-scoped memory. Shared text and verified execution evidence have distinct origins."""

from hashlib import sha256
import json
import re

from . import access, business_gates, manual_completion, requirement_intake, requirement_review, rule_conflicts, team_evidence
from .domain import now


ROLES = {r["id"]: r for r in team_evidence.ROLES}
PROTECTED = {"engineering", "qa"}
SOURCES = {
    "decision": ("product", "decision", "已核对条款"),
    "engineering": ("engineering", "receipt", "研发回执"),
    "qa": ("qa", "receipt", "测试回执"),
}


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def scope(state, product, req, version, template, record):
    # Keep the signatures of pre-memory publications verifiable.
    return digest([state["workspace"], product["id"], req["project"], req["id"], version["number"],
                   version["source"], template, record["fingerprint"]])


def _safe(fields):
    return {label: value for label, value in fields.items() if value and not team_evidence._SENSITIVE.search(value)}


def _decisions(state, req, version, sheet, link):
    if version["status"] != "confirmed":
        return {}
    rules, decisions = [], []
    if sheet.get("decisions"):
        items = requirement_review.public(req, version, state["projects"][req["project"]], sheet)["items"]
        for item in items:
            if item["decision"] != "adopted":
                continue
            if item["kind"] == "rule":
                rules.append(item["text"])
            if item["note"]:
                decisions.append(f"第 {item['start_line']} 行 · {item['note']}")
    if (link.get("check") and link.get("requirement") == req["id"] and link.get("number") == version["number"]
            and link.get("source_sha256") == sha256(version["source"].encode()).hexdigest()):
        for question, answer in zip(link.get("questions", []), link["check"].get("answers", [])):
            if not question.get("attachment") and answer["decision"] == "answered":
                decisions.append(f"{question['text']} {answer['note']}")
    return _safe({"业务规则": "\n".join(rules), "产品决策": "\n".join(decisions)})


def _receipts(state, req, number):
    repos = set(access.project_repositories(state["projects"][req["project"]]))
    run = team_evidence._delivery(state, req, number, repos)
    if run.get("kind") != "tracked":
        return {}
    group = manual_completion._registered_group(state, run)
    if not group:
        return {}
    if not run.get("commit_group"):
        rows = run.get("validation") or []
        if len(group["commits"]) != 1 or len(rows) != 1:
            return {}
        check, commit = rows[0], group["commits"][0]
        if (check.get("repo") != commit["repo"] or check.get("commit") != commit["commit"]
                or type(check.get("returncode")) is not int or check.get("passed") is not (check["returncode"] == 0)):
            return {}
        result = "通过" if check["passed"] else "失败"
        return {"qa": {"仓库检查": f"{commit['repo']} 仓库检查{result}", "提交组": group["id"],
                       "各仓提交": f"{commit['repo']} · {commit['commit']}"}}
    integration = ((run.get("workflow") or {}).get("development") or {}).get("integration") or run.get("integration") or {}
    script = integration.get("sha256", "")
    if not isinstance(script, str) or not re.fullmatch("[a-f0-9]{64}", script):
        return {}
    # Do not archive logs, model replies, a bare commit set or a human's claim of a pass.
    result = {}
    for role, stage in (("engineering", "review"), ("qa", "test")):
        outcome = team_evidence._joint(run, group, stage)
        if role == "qa" and business_gates.failure(run):
            # Automatic return clears the live test slot in this same transaction.
            # Retain only the sealed business result, with the original group's template digest.
            receipt = run[business_gates.RECEIPTS][-1]
            if receipt["template"]["test"]["script_sha256"] == script:
                outcome = "模板联调通过，业务验收失败"
        if not outcome:
            continue
        fields = {"联调结论": outcome, "提交组": group["id"], "联调脚本": script,
                  "各仓提交": "\n".join(f"{c['repo']} · {c['commit']}" for c in group["commits"])}
        if role == "qa":
            _, checks, risks = team_evidence._results(state, run)
            fields.update({"验证明细": "\n".join(checks[2:]), "风险": "\n".join(risks)})
        result[role] = _safe(fields)
    return result


def _facts(state, req, version):
    number = version["number"]
    key = f"{req['id']}/{number}"
    sheet = state.get("requirement_reviews", {}).get(req["id"], {}).get(str(number), {})
    link = state.get("document_links", {}).get(key, {})
    facts = _receipts(state, req, number)
    if sheet.get("decisions") or link.get("check"):
        facts["decision"] = _decisions(state, req, version, sheet, link)
    return {k: v for k, v in facts.items() if v}


def _requests(state):
    # Skill evaluations can retain project/requirement pointers without a versioned document.
    return (row for row in state["requirements"].values() if row.get("revisions"))


def capture(state):
    """In the workspace transaction, retain changed machine facts even when the run is later retried."""
    projects = {p for t in state.get("product_teams", {}).values() for p in t["projects"]}
    if not projects:
        return
    for req in _requests(state):
        if req["project"] not in projects:
            continue
        for version in req["revisions"]:
            key = f"{req['id']}/{version['number']}"
            facts = _facts(state, req, version)
            existing = state.get("team_archive", {}).get(key, {})
            for kind in SOURCES:
                value = facts.get(kind, {})
                history = existing.get(kind, [])
                if (history[-1]["fields"] if history else {}) == value:
                    continue
                # An empty revision withdraws the old source. Restoring it later is a new revision.
                archive = state.setdefault("team_archive", {}).setdefault(key, {})
                archive.setdefault(kind, []).append(dict(fields=value, at=now()))


def pin(item):
    return {key: item[key] for key in ("id", "digest", "requirement", "title", "version", "role", "revision",
                                       "kind", "label")}


def _match(req, version, other, other_version):
    a, b = (requirement_intake._title_key(row["title"]) for row in (req, other))
    if a and a == b:
        return 3, "同项目同名需求"
    if min(len(a), len(b)) >= 4 and (a in b or b in a):
        return 2, "需求标题包含相同业务主题"
    if requirement_intake._similar(requirement_intake._body_lines(version["source"]), other_version["source"]):
        return 1, "需求原文有多条相同约定"
    return 0, ""


class Library:
    """Resolve local citations in creation order plus explicitly released target projections."""

    def __init__(self, state, actor, product, review_issue, publications=()):
        self.items, self.reviews, self.status, self.valid = [], [], {}, {}
        self.requests = {}
        self.positions = {}
        self.active = {}
        self.proof = {}
        self.publications = publications
        self.conflicts = {}
        for item in publications:
            self.items.append(item)
            self.active[item["id"]] = item
        # The workspace JSON preserves insertion order, even when two requests have the same timestamp.
        for req in _requests(state):
            project = req["project"]
            if project not in product["projects"] or not access.allowed(
                    state, actor, project, repos=access.project_repositories(state["projects"][project])):
                continue
            rid = req["id"]
            self.positions[rid] = len(self.positions)
            self.requests[rid] = req
            protected = access.allowed(state, actor, project, environment="test")
            for version in req["revisions"]:
                number = version["number"]
                key = f"{rid}/{number}"
                archive = state.get("team_archive", {}).get(key, {})
                ledger = state.get("team_outputs", {}).get(key, {})
                facts = _facts(state, req, version)
                rulings = state.get("team_rulings", {}).get(key, [])
                conflicts = []
                if rulings or (self.active and any(rule_conflicts._lines(version["source"]))):
                    previous = self.references(req, version)["product"]
                    conflicts = rule_conflicts.detect(req, version, previous, rulings)
                self.conflicts[rid, number] = conflicts
                if not ledger and not archive and not facts and not rulings:
                    continue
                current = number == len(req["revisions"])
                self.valid[rid, number] = []
                for row in rulings:
                    self._add(req, number, "ruling", "product", row["revision"], "业务裁决", row,
                              {"业务规则": row["rule"]}, current, any(c["decision"] is row for c in conflicts))
                if archive or facts:
                    # Pre-upgrade workspaces may have verified results but no archive yet.
                    for kind in SOURCES:
                        entries = archive.get(kind, [])
                        if not entries and kind in facts:
                            entries = [dict(fields=facts[kind], at="")]
                        role, category, label = SOURCES[kind]
                        if role in PROTECTED and not protected:
                            continue
                        for rev, entry in enumerate(entries, 1):
                            valid = rev == len(entries) and facts.get(kind) == entry["fields"]
                            if kind == "decision" and conflicts:
                                valid = valid and all(c["decision"] for c in conflicts) and all(
                                    rule_conflicts.effective(v, conflicts) == v for v in entry["fields"].values())
                            self._add(req, number, category, role, rev, label, entry, entry["fields"], current, valid)
                if not ledger:
                    continue
                proof = team_evidence.evidence(state, req, version)
                self.proof[rid, number] = proof
                issue = review_issue(req, version, state.get("document_links", {}).get(key))
                upstream, missing = [], ""
                for role, template in ROLES.items():
                    if role in PROTECTED and not protected:
                        continue
                    history = ledger.get(role, [])
                    last = history[-1] if history else None
                    status, reason, review = "empty", "", ""
                    if last:
                        status = last["status"]
                        review = self._changed(req, number, last)
                        if role == "product" and conflicts:
                            expected = [c["decision"]["revision"] if c["decision"] else None for c in conflicts]
                            if None in expected or last.get("rulings", []) != expected:
                                review = review or "业务规则裁决已变化，请复核产品规格"
                        if last["scope"] != scope(state, product, req, version, template, proof[role]):
                            reason = "本岗依据或交付回执已变更"
                        elif last["upstream"] != upstream or missing:
                            reason = f"请核对{missing or '上游的新修订'}"
                        if review or last["upstream"] != upstream or (status == "shared" and (reason or issue)):
                            status = "stale"
                        if current and status == "stale":
                            self.reviews.append(dict(requirement=rid, title=req["title"], version=number,
                                                     role=role, reason=review or issue or reason))
                    self.status[rid, number, role] = status, review
                    for entry in history:
                        if entry["status"] != "shared":
                            continue
                        fields = {col["label"]: entry["fields"][col["id"]] for col in template["fields"]}
                        self._add(req, number, "output", role, entry["revision"], template["output"], entry,
                                  fields, current, entry is last and status == "shared")
                    if status != "shared" and not missing:
                        missing = template["output"]
                    upstream.append(dict(role=role, revision=len(history)))
        self.items.sort(key=lambda x: (x["current"], x["at"], x["revision"]), reverse=True)

    def _add(self, req, number, kind, role, rev, label, entry, fields, current, valid):
        fields = _safe(fields)
        if not fields or team_evidence._SENSITIVE.search(req["title"]):
            return
        rid = req["id"]
        key = f"{rid}/{number}/{kind}/{role}/{rev}"
        item = dict(id=key, project=req["project"], requirement=rid, title=req["title"], version=number,
                    role=role, revision=rev, kind=kind, label=label, fields=fields, at=entry["at"],
                    digest=digest([key, fields, entry.get("scope")]), current=current and valid)
        self.items.append(item)
        if valid:
            self.valid[rid, number].append(item)
            self.active[key] = item

    def _changed(self, req, number, last):
        for ref in last.get("references", []):
            source = self.active.get(ref["id"])
            if ref["kind"] == "promotion":
                if not source or source["digest"] != ref["digest"]:
                    return "跨项目规则已停用或适用依据变化，请核对后重新共享"
                continue
            same = ref["requirement"] == req["id"]
            if same and ref["kind"] == "ruling" and ref["version"] == number:
                if not source or source["digest"] != ref["digest"]:
                    return "本版业务裁决已变更或失效，请核对后重新共享"
                continue
            if (not source or source["digest"] != ref["digest"] or
                    not (source["version"] == number - 1 if same else source["current"])):
                return f"引用的{ref['label']}（{ref['requirement']} v{ref['version']}）已变更或失效，请核对后重新共享"
        return last.get("review_reason", "") if last["status"] == "draft" else ""

    def references(self, req, version):
        rid, number = req["id"], version["number"]
        candidates = []
        if (rid, number-1) in self.valid:
            candidates.append((4, 0, rid, number - 1, "本需求上一版"))
        for other, row in self.requests.items():
            if other == rid:
                break
            if row["project"] != req["project"] or not self.valid.get((other, len(row["revisions"]))):
                continue
            score, reason = _match(req, version, row, row["revisions"][-1])
            if score:
                candidates.append((score, self.positions[other], other, len(row["revisions"]), reason))
        result = {role: [] for role in ROLES}
        positions = list(ROLES)
        for _, _, other, n, reason in sorted(candidates, reverse=True)[:2]:
            for item in self.valid[other, n]:
                for role in positions[positions.index(item["role"]):]:
                    result[role].append(dict(item, reason=reason))
        topic = (req["title"] + "\n" + version["source"]).casefold()
        for item in self.publications:
            if item["project"] == req["project"] and item["fields"]["匹配关键词"].casefold() in topic:
                for role in ("product", "engineering", "qa"):
                    result[role].append(dict(item, reason="目标项目已授权，命中适用关键词"))
        conflicts = self.conflicts.get((rid, number), [])
        if conflicts:
            for role in ("product", "engineering", "qa"):
                # A losing proposal remains auditable in the original record, not in active context.
                result[role] = [item for item in result[role] if all(
                    rule_conflicts.effective(v, conflicts) == v for v in item["fields"].values())]
                result[role].extend(dict(item, reason="本版业务规则裁决")
                                    for item in self.valid.get((rid, number), []) if item["kind"] == "ruling")
        return result
