"""Versioned full directory snapshots. Only deployment policy defines effective grants."""

import hashlib
import json
import re
import secrets

from . import access, maintenance
from .domain import Actor, PlatformError, activity, now, seed
from .git_workspace import segment


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _valid(value, limit=120):
    return isinstance(value, str) and 0 < len(value) <= limit and value.strip() == value and value.isprintable()


def _subject(value):
    return isinstance(value, str) and re.fullmatch(r"[!-~]{1,255}", value)


def _replace_grants(state, principal, desired):
    matrix = access.matrix(state)
    for project in set(matrix["grants"]) | set(desired):
        grants = matrix["grants"].setdefault(project, {}).setdefault("member", {})
        target = desired.get(project)
        if target == grants.get(principal):
            continue
        if target is None:
            grants.pop(principal, None)
        else:
            grants[principal] = target
        versions = matrix.setdefault("generations", {}).setdefault(project, {}).setdefault("member", {})
        versions[principal] = versions.get(principal, 0) + 1


def _grants(org):
    return {pid: value for pid, value in org["grants"].items()
            if org["active"] and pid not in org["blocked_projects"]}


def override(db, state, actor, action, project, principal, org):
    if action == "set_access_grant":
        raise PlatformError("企业成员只可使用目录映射的授权", 403)
    if not org["active"] or project not in org["grants"]:
        raise PlatformError("成员没有本项目的有效组织授权", 409)
    blocked = set(org["blocked_projects"])
    if action == "revoke_access_grant" and project not in blocked:
        blocked.add(project)
        title = "撤销组织项目授权"
    elif action == "restore_directory_grant" and project in blocked:
        blocked.remove(project)
        title = "恢复组织项目授权"
    else:
        raise PlatformError("授权状态已变化，请刷新后再操作", 409)
    org["blocked_projects"] = sorted(blocked)
    _replace_grants(state, principal, _grants(org))
    db.execute("""UPDATE workspace_members SET organization=?, auth_revision=auth_revision+1,
                  session_epoch=session_epoch+1 WHERE workspace=? AND principal=?""",
               (json.dumps(org), actor.workspace, principal))
    maintenance._audit(state, actor, title, principal, project)
    return {"project": project, "kind": "member", "subject": principal, "grant": _grants(org).get(project)}


def _existing(db, workspace):
    return {key: (name, role, json.loads(org)) for key, name, role, org in db.execute(
        "SELECT principal,name,role,organization FROM workspace_members WHERE workspace=? AND organization IS NOT NULL",
        (workspace,))}


def _disable(db, state, principal, org):
    org.update(active=False, grants={})
    _replace_grants(state, principal, {})
    db.execute("""UPDATE workspace_members SET organization=?, role='viewer', available=0,
                  auth_revision=auth_revision+1, session_epoch=session_epoch+1
                  WHERE workspace=? AND principal=?""", (json.dumps(org), state["workspace"], principal))


def reconcile(store, current):
    """Removing/changing a configured source revokes its jobs before any server workers start."""
    with store.transaction() as db:
        if current:
            summary = dict(label=current.label, version=0, synced_at=None, active=0, disabled=0,
                           changes=dict(added=0, transferred=0, disabled=0, restored=0), history=[])
            db.execute("INSERT OR IGNORE INTO enterprise_sync VALUES(?,?,0,'',?)",
                       (current.workspace, current.binding, json.dumps(summary)))
        for workspace, binding, summary in db.execute("SELECT workspace,binding,summary FROM enterprise_sync").fetchall():
            # A restart takes over the same policy without changing member epochs.
            # Legacy bindings contain just the policy digest.
            if not binding or (current and current.workspace == workspace
                               and current.policy_digest == binding.partition(":")[0]):
                continue
            state = store.load(db, workspace) or seed(workspace)
            for principal, (_, _, org) in _existing(db, workspace).items():
                if org["active"]:
                    _disable(db, state, principal, org)
            info = json.loads(summary)
            info.update(active=0, disabled=info["active"] + info["disabled"])
            db.execute("UPDATE enterprise_sync SET binding='',summary=? WHERE workspace=?",
                       (json.dumps(info), workspace))
            activity(state, "企业目录配置变更", "已暂停原有企业身份，等待新快照", workspace,
                     actor=Actor("企业目录", workspace, "system", "enterprise-sync"))
            state["activity"][-1]["kind"] = "maintenance"
            store.save(db, workspace, state)
        if current:
            # Keep the version watermark, but a suspended source must send a new
            # snapshot even if its previous data happens to match byte-for-byte.
            db.execute("""UPDATE enterprise_sync SET binding=?, digest=CASE WHEN binding='' THEN '' ELSE digest END
                          WHERE workspace=?""", (current.binding, current.workspace))
        return bool(db.execute("SELECT 1 FROM enterprise_sync LIMIT 1").fetchone())


class Directory:
    def __init__(self, workspace, issuer, label, groups, owner_subjects=None, *, client_id=""):
        self.workspace, self.issuer = segment(workspace), issuer
        self.label = label
        if (not _valid(label, 48) or not _valid(issuer, 2048) or not isinstance(groups, dict) or not groups
                or len(groups) > 200 or owner_subjects is not None and
                (not isinstance(owner_subjects, list) or not all(_subject(item) for item in owner_subjects))):
            raise ValueError("企业身份配置无效")
        self.owners = set(owner_subjects or [])
        self.groups = groups
        self.policy_digest = _digest([workspace, issuer, client_id, groups, sorted(self.owners)])
        self.binding = self.policy_digest + ":" + secrets.token_hex(16)
        for name, rule in groups.items():
            if (not _valid(name) or not isinstance(rule, dict) or set(rule) != {"role", "grants"}
                    or rule["role"] not in ("viewer", "editor", "owner") or not isinstance(rule["grants"], list)
                    or rule["role"] == "owner" and rule["grants"]):
                raise ValueError("目录权限映射无效")

    def _principal(self, sub):
        return "oidc-" + _digest([self.issuer, sub])

    def _policies(self, state):
        policies = {}
        for name, rule in self.groups.items():
            grants = {}
            for grant in rule["grants"]:
                if (not isinstance(grant, dict) or set(grant) - {"project", "repos", "write_repos", "environments"}
                        or not isinstance(pid := grant.get("project"), str) or pid in grants
                        or pid not in state["projects"]):
                    raise PlatformError("企业授权引用了无效或重复的项目", 400)
                value = access.validated_grant(state["projects"][pid], "member", grant)
                if rule["role"] == "viewer" and (value["write_repos"] or any(
                        p != ["read"] for p in value["environments"].values())):
                    raise PlatformError("只读岗位不能获得写入或执行授权", 400)
                grants[pid] = value
            policies[name] = (rule["role"], grants)
        return policies

    def login(self, store, sub, *, version=None):
        with store.transaction(write=False) as db:
            current = db.execute("SELECT binding,version FROM enterprise_sync WHERE workspace=?",
                                 (self.workspace,)).fetchone()
            if (current and current[0] == self.binding and (version is None or current[1] == version)
                    and _subject(sub)):
                principal = self._principal(sub)
                org = maintenance.organization(db, self.workspace, principal)
                member = maintenance._member(db, self.workspace, principal)
                actor = maintenance._actor(self.workspace, member)
                if actor and org and org["active"]:
                    return maintenance.session_actor(db, actor)
        raise PlatformError("当前账号未同步、已停用或目录已变化", 401)

    def version(self, store):
        with store.transaction(write=False) as db:
            row = db.execute("SELECT version FROM enterprise_sync WHERE workspace=? AND binding=?",
                             (self.workspace, self.binding)).fetchone()
        return row[0] if row else 0

    def _parse(self, snapshot):
        if (not isinstance(snapshot, dict) or set(snapshot) != {"version", "members"}
                or type(snapshot["version"]) is not int or not 0 < snapshot["version"] < 2**53
                or not isinstance(snapshot["members"], list) or len(snapshot["members"]) > 2000):
            raise PlatformError("需要带版本的完整组织快照", 400)
        people = {}
        for item in snapshot["members"]:
            if (not isinstance(item, dict) or set(item) != {"sub", "name", "department", "position", "group", "active"}
                    or not _subject(item["sub"]) or type(item["active"]) is not bool
                    or not all(_valid(item[field]) for field in ("name", "department", "position", "group"))):
                raise PlatformError("组织成员格式无效", 400)
            principal = self._principal(item["sub"])
            if principal in people:
                raise PlatformError("组织成员重复", 400)
            people[principal] = item
        return people

    def sync(self, store, snapshot):
        people = self._parse(snapshot)
        version, digest = snapshot["version"], _digest(people)
        with store.transaction() as db:
            previous = db.execute("SELECT version,digest,binding,summary FROM enterprise_sync WHERE workspace=?",
                                  (self.workspace,)).fetchone()
            # A request may have been verified by the old process before takeover.
            if previous and previous[2] != self.binding:
                raise PlatformError("目录实例已失效，请使用当前服务同步", 409)
            if previous and previous[0] >= version:
                if previous[:2] == (version, digest):
                    return json.loads(previous[3])
                raise PlatformError("组织快照过期或同版本内容不一致", 409)
            state = store.load(db, self.workspace) or seed(self.workspace)
            policies = self._policies(state)
            existing = _existing(db, self.workspace)
            counts = dict(added=0, transferred=0, disabled=0, restored=0)
            active = 0
            for principal, item in people.items():
                old = existing.get(principal)
                if not old and maintenance._member(db, self.workspace, principal):
                    raise PlatformError("身份标识与本地账号冲突", 409)
                role, grants = policies.get(item["group"], ("viewer", {}))
                allowed = item["active"] and item["group"] in policies and (
                    role != "owner" or (item["sub"] in self.owners and not (old and old[2]["blocked_projects"])))
                if not allowed:
                    role, grants = "viewer", {}
                org = {k: item[k] for k in ("department", "position", "group")}
                org.update(active=allowed, grants=grants, blocked_projects=old[2]["blocked_projects"] if old else [])
                changed = old is not None and (old[2] != org or old[1] != role)
                if not old:
                    counts["added"] += 1
                elif changed:
                    change = "transferred" if old[2]["active"] == allowed else "restored" if allowed else "disabled"
                    counts[change] += 1
                active += int(allowed)
                db.execute("""INSERT INTO workspace_members(workspace,principal,name,role,available,organization)
                              VALUES(?,?,?,?,?,?) ON CONFLICT(workspace,principal) DO UPDATE SET
                              name=excluded.name, role=excluded.role, available=excluded.available,
                              organization=excluded.organization, auth_revision=auth_revision+?, session_epoch=session_epoch+?""",
                           (self.workspace, principal, item["name"], role, allowed, json.dumps(org), changed, changed))
                _replace_grants(state, principal, _grants(org))
            for principal in existing.keys() - people.keys():
                if existing[principal][2]["active"]:
                    _disable(db, state, principal, existing[principal][2])
                    counts["disabled"] += 1
            at = now()
            history = json.loads(previous[3])["history"] if previous else []
            history.insert(0, dict(version=version, at=at, **counts))
            summary = dict(label=self.label, version=version, synced_at=at, active=active,
                           disabled=len(existing.keys() | people.keys()) - active, changes=counts, history=history[:12])
            db.execute("INSERT OR REPLACE INTO enterprise_sync VALUES(?,?,?,?,?)",
                       (self.workspace, self.binding, version, digest, json.dumps(summary)))
            activity(state, "同步企业目录", f"版本 {version} · 调岗 {counts['transferred']} · 停用 {counts['disabled']}",
                     self.workspace, actor=Actor("企业目录", self.workspace, "system", "enterprise-sync"))
            state["activity"][-1]["kind"] = "maintenance"
            store.save(db, self.workspace, state)
            return summary
