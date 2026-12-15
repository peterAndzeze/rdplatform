import hashlib
import json
from dataclasses import dataclass
import secrets
from collections.abc import Mapping
from uuid import uuid4

from .domain import Actor, PlatformError, activity, seed, text


ACTIONS = frozenset({"rename_workspace", "create_workspace", "invite_member", "set_member_role", "set_member_status"})
ROLE_RANK = {"viewer": 0, "editor": 1, "owner": 2}
ROLES = frozenset(ROLE_RANK)
_MEMBER_FIELDS = "principal, name, role, enabled, available"


@dataclass(frozen=True)
class SessionActor(Actor):
    epoch: int = 0


def initialize(store):
    with store.transaction() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS workspace_metadata (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS workspace_members (
                workspace TEXT NOT NULL,
                principal TEXT NOT NULL,
                name TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('owner', 'editor', 'viewer')),
                enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
                available INTEGER NOT NULL DEFAULT 1 CHECK (available IN (0, 1)),
                token_digest BLOB UNIQUE,
                configured_role TEXT,
                override_role TEXT,
                auth_revision INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (workspace, principal)
            )
        """)
        columns = {row[1] for row in db.execute("PRAGMA table_info(workspace_members)")}
        for column in ("configured_role", "override_role"):
            if column not in columns:
                db.execute(f"ALTER TABLE workspace_members ADD COLUMN {column} TEXT")
        if "organization" not in columns:
            db.execute("ALTER TABLE workspace_members ADD COLUMN organization TEXT")
        if "session_epoch" not in columns:
            db.execute("ALTER TABLE workspace_members ADD COLUMN session_epoch INTEGER NOT NULL DEFAULT 0")
        db.execute("""CREATE TABLE IF NOT EXISTS enterprise_sync (
            workspace TEXT PRIMARY KEY, binding TEXT NOT NULL, version INTEGER NOT NULL,
            digest TEXT NOT NULL, summary TEXT NOT NULL)""")
        if "auth_revision" not in columns:
            db.execute("ALTER TABLE workspace_members ADD COLUMN auth_revision INTEGER NOT NULL DEFAULT 0")


def register_bootstrap(store, actors):
    configured = actors.values() if isinstance(actors, Mapping) else actors
    with store.transaction() as db:
        # Preserve decisions applied through maintenance while tracking which configured accounts can authenticate.
        unconfigured = set(db.execute("""
            SELECT workspace, principal FROM workspace_members WHERE token_digest IS NULL AND organization IS NULL AND available = 1
        """))
        for actor in configured:
            if actor.identity.startswith("oidc-"):
                raise ValueError("企业身份标识不可用作本地账号")
            unconfigured.discard((actor.workspace, actor.identity))
            saved = db.execute("""
                SELECT token_digest, override_role FROM workspace_members WHERE workspace = ? AND principal = ?
            """, (actor.workspace, actor.identity)).fetchone()
            if saved and saved[0] is not None:
                raise ValueError("配置账号的身份标识与工作空间成员重复")
            override = saved[1] if saved else None
            effective = min(override, actor.role, key=ROLE_RANK.get) if override else actor.role
            db.execute("""
                INSERT INTO workspace_members (workspace, principal, name, role, configured_role)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (workspace, principal) DO UPDATE SET
                    auth_revision = workspace_members.auth_revision + CASE
                      WHEN workspace_members.available = 0 OR workspace_members.role != excluded.role THEN 1 ELSE 0 END,
                    available = 1, name = excluded.name, role = excluded.role,
                    configured_role = excluded.configured_role
            """, (actor.workspace, actor.identity, actor.name, effective, actor.role))
        db.executemany("""
            UPDATE workspace_members SET available = 0, auth_revision = auth_revision + 1
            WHERE workspace = ? AND principal = ?
        """, unconfigured)


def _member(db, workspace, principal):
    return db.execute(f"SELECT {_MEMBER_FIELDS} FROM workspace_members WHERE workspace = ? AND principal = ?",
                      (workspace, principal)).fetchone()


def authorization_revision(db, workspace, principal):
    row = db.execute("SELECT auth_revision FROM workspace_members WHERE workspace = ? AND principal = ?",
                     (workspace, principal)).fetchone()
    return row[0] if row else None


def independently_configured(db, workspace, principal):
    return db.execute("""
        SELECT 1 FROM workspace_members WHERE workspace = ? AND principal = ?
        AND configured_role IS NOT NULL AND enabled = 1 AND available = 1
    """, (workspace, principal)).fetchone() is not None


def _actor(workspace, member):
    if member and member[3] and member[4]:
        return Actor(member[1], workspace, member[2], member[0])
    return None


def organization(db, workspace, principal):
    row = db.execute("SELECT organization FROM workspace_members WHERE workspace=? AND principal=?",
                     (workspace, principal)).fetchone()
    return json.loads(row[0]) if row and row[0] else None


def session_actor(db, actor):
    current = refresh_actor(db, actor, registered=True)
    epoch = db.execute("SELECT session_epoch FROM workspace_members WHERE workspace=? AND principal=?",
                       (actor.workspace, actor.identity)).fetchone()[0]
    return SessionActor(current.name, current.workspace, current.role, current.identity, epoch)


def refresh_actor(db, actor, *, registered=False):
    row = _member(db, actor.workspace, actor.identity)
    if row is None and not registered and not isinstance(actor, SessionActor):
        return actor
    current = _actor(actor.workspace, row)
    if current is None:
        raise PlatformError("需要有效会话", 401)
    if isinstance(actor, SessionActor):
        epoch = db.execute("SELECT session_epoch FROM workspace_members WHERE workspace=? AND principal=?",
                           (actor.workspace, actor.identity)).fetchone()[0]
        if actor.epoch != epoch:
            raise PlatformError("会话授权已变化，请重新登录", 401)
        return SessionActor(current.name, current.workspace, current.role, current.identity, epoch)
    return current


def resolve_actor(store, actor):
    if actor is None:
        return None
    with store.transaction(write=False) as db:
        if isinstance(actor, SessionActor):
            return refresh_actor(db, actor, registered=True)
        return _actor(actor.workspace, _member(db, actor.workspace, actor.identity))


def lookup_actor(store, token):
    if not isinstance(token, str) or not token.startswith("rdm_") or len(token) != 52 or not token.isascii():
        return None
    digest = _token_digest(token)
    with store.transaction(write=False) as db:
        row = db.execute(f"SELECT workspace, {_MEMBER_FIELDS} FROM workspace_members WHERE token_digest = ?",
                         (digest,)).fetchone()
    return _actor(row[0], row[1:]) if row else None


def check_actor(db, actor, *, owner=False, registered=False):
    current = refresh_actor(db, actor, registered=registered)
    if current.role not in ({"owner"} if owner else {"owner", "editor"}):
        raise PlatformError("当前角色无此操作权限", 403)
    return current


def _public(row):
    principal, name, role, enabled, available = row
    status = "unconfigured" if not available else "active" if enabled else "disabled"
    return {"id": principal, "name": name, "role": role, "status": status}


def view(db, actor):
    actor = refresh_actor(db, actor)
    name = db.execute("SELECT name FROM workspace_metadata WHERE id = ?", (actor.workspace,)).fetchone()
    own = _member(db, actor.workspace, actor.identity)
    can_manage = actor.role == "owner" and own is not None
    if can_manage:
        members = db.execute(f"""
            SELECT {_MEMBER_FIELDS}, organization FROM workspace_members
            WHERE workspace = ? ORDER BY available DESC, enabled DESC, name, principal
        """, (actor.workspace,))
        visible = []
        for member in members:
            person = _public(member[:5])
            if member[5]:
                org = json.loads(member[5])
                person["organization"] = {k: org[k] for k in ("department", "position", "active", "blocked_projects")}
                person["organization"]["blocked_projects"] = sorted(set(org["blocked_projects"]) & org["grants"].keys())
            visible.append(person)
    else:
        visible = [_public(own or (actor.identity, actor.name, actor.role, True, True))]
    default_name = "门店研发空间" if actor.workspace == "store-demo" else actor.workspace
    result = {"id": actor.workspace, "name": name[0] if name else default_name, "members": visible,
            "can_manage": can_manage}
    if can_manage:
        row = db.execute("SELECT summary FROM enterprise_sync WHERE workspace=?", (actor.workspace,)).fetchone()
        if row:
            result["directory"] = json.loads(row[0])
    return result


def _token_digest(token):
    return hashlib.sha256(token.encode("ascii")).digest()


def _issue(db, workspace, name, role):
    token = "rdm_" + secrets.token_urlsafe(36)
    principal = "member-" + uuid4().hex
    db.execute("""
        INSERT INTO workspace_members (workspace, principal, name, role, token_digest)
        VALUES (?, ?, ?, ?, ?)
    """, (workspace, principal, name, role, _token_digest(token)))
    return {"access_token": token, "workspace": workspace, "member": _public((principal, name, role, True, True))}


def _audit(state, actor, title, detail, target):
    activity(state, title, detail, target, actor=actor)
    state["activity"][-1]["kind"] = "maintenance"


def _rename_workspace(db, state, actor, payload):
    name = text(payload, "name", 120)
    db.execute("""
        INSERT INTO workspace_metadata (id, name) VALUES (?, ?)
        ON CONFLICT (id) DO UPDATE SET name = excluded.name
    """, (actor.workspace, name))
    _audit(state, actor, "更改空间名称", name, actor.workspace)
    return {"id": actor.workspace, "name": name}


def _create_workspace(store, db, state, actor, payload):
    name = text(payload, "name", 120)
    owner_name = text(payload, "owner_name", 120) if "owner_name" in payload else actor.name
    workspace = "space-" + uuid4().hex
    db.execute("INSERT INTO workspace_metadata (id, name) VALUES (?, ?)", (workspace, name))
    store.save(db, workspace, seed(workspace))
    result = _issue(db, workspace, owner_name, "owner")
    _audit(state, actor, "创建工作空间", name, workspace)
    return result


def _role(payload):
    role = text(payload, "role", 12)
    if role not in ROLES:
        raise PlatformError("请选择有效角色", 400)
    return role


def _invite_member(db, state, actor, payload):
    result = _issue(db, actor.workspace, text(payload, "name", 120), _role(payload))
    member = result["member"]
    _audit(state, actor, "邀请空间成员", member["name"], member["id"])
    return result


def _update_member(db, state, actor, action, payload):
    principal = text(payload, "member", 120)
    member = _member(db, actor.workspace, principal)
    if member is None:
        raise PlatformError("成员不存在或超出当前范围", 404)
    _, name, previous_role, was_enabled, available = member
    org = organization(db, actor.workspace, principal)
    if not org and organization(db, actor.workspace, actor.identity):
        raise PlatformError("本地账号只能由本地管理员维护", 403)
    if org and (action == "set_member_role" or not org["active"]):
        raise PlatformError("角色和在职状态由企业目录管理", 403)
    role, enabled = previous_role, was_enabled
    if action == "set_member_role":
        role = _role(payload)
        configured_role = db.execute("""
            SELECT configured_role FROM workspace_members WHERE workspace = ? AND principal = ?
        """, (actor.workspace, principal)).fetchone()[0]
        if configured_role and ROLE_RANK[role] > ROLE_RANK[configured_role]:
            raise PlatformError("角色超出该账号的服务端授权上限", 403)
        title = "更改成员权限"
        detail = f"{name} · {previous_role} → {role}"
    else:
        status = text(payload, "status", 12)
        if status not in {"active", "disabled"}:
            raise PlatformError("请选择有效成员状态", 400)
        enabled = status == "active"
        title = "启用空间成员" if enabled else "禁用空间成员"
        detail = name
    if role == previous_role and enabled == was_enabled:
        return _public(member)
    if previous_role == "owner" and was_enabled and available and (role != "owner" or not enabled):
        another_owner = db.execute("""
            SELECT 1 FROM workspace_members WHERE workspace = ? AND principal != ?
                AND role = 'owner' AND enabled = 1 AND available = 1 AND (? OR organization IS NULL) LIMIT 1
        """, (actor.workspace, principal, bool(org))).fetchone()
        if not another_owner:
            raise PlatformError("工作空间必须保留至少一位可登录的管理员", 409)
    if action == "set_member_role":
        override = role if configured_role and configured_role != role else None
        db.execute("""
            UPDATE workspace_members SET role = ?, override_role = ?, auth_revision = auth_revision + 1
            WHERE workspace = ? AND principal = ?
        """, (role, override, actor.workspace, principal))
    else:
        db.execute("""
            UPDATE workspace_members SET enabled = ?, auth_revision = auth_revision + 1, session_epoch = session_epoch + 1
            WHERE workspace = ? AND principal = ?
        """, (enabled, actor.workspace, principal))
    _audit(state, actor, title, detail, principal)
    return _public((principal, name, role, enabled, available))


def apply(store, db, state, actor, action, payload):
    actor = check_actor(db, actor, owner=True, registered=True)
    if action in {"create_workspace", "invite_member"} and organization(db, actor.workspace, actor.identity):
        raise PlatformError("仅本地管理员可以签发独立本地凭据", 403)
    if action == "rename_workspace":
        return _rename_workspace(db, state, actor, payload)
    if action == "create_workspace":
        return _create_workspace(store, db, state, actor, payload)
    if action == "invite_member":
        return _invite_member(db, state, actor, payload)
    if action in {"set_member_role", "set_member_status"}:
        return _update_member(db, state, actor, action, payload)
    raise PlatformError("未知维护操作", 400)
