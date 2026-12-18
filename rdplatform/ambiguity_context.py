"""Project-scoped rule citations and static evidence. Never expose raw code to the model."""

from hashlib import sha256
import re

from . import access, document_decisions, maintenance, spring_service, tracked_knowledge
from .domain import PlatformError
from .git_workspace import GIT_OBJECT_ID, GitWorkspace


def _team(state, project):
    return next((row["id"] for row in state.get("product_teams", {}).values() if project in row["projects"]), None)


def _prior(state, req):
    # A later requirement can never become a source of evidence for an earlier one.
    for row in state["requirements"].values():
        if row.get("project") == req["project"] and row.get("revisions"):
            yield row
        if row.get("id") == req["id"]:
            break


def scope(state, req, rev):
    """Cheap state-only pin. Do not couple the review to execution, answers, QA or Git worktrees."""
    from . import team_memory
    project = state["projects"][req["project"]]
    bases = [[r["name"], r.get("baseline"), r.get("git_source")] for r in project["repos"]]
    team = _team(state, req["project"])
    parts = [state["workspace"], req["project"], project["mode"], bases, team, req["id"], req["title"], rev["number"]]
    if team:
        for row in _prior(state, req):
            rid = row["id"]
            for version in row["revisions"]:
                number = version["number"]
                key = f"{rid}/{number}"
                review = state.get("requirement_reviews", {}).get(rid, {}).get(str(number), {})
                link = state.get("document_links", {}).get(key, {})
                outputs = state.get("team_outputs", {}).get(key, {})
                decisions = state.get("team_archive", {}).get(key, {}).get("decision", [])
                rulings = state.get("team_rulings", {}).get(key, [])
                if rulings or decisions or review.get("decisions") or link.get("check") or outputs.get("product"):
                    parts.append([rid, row["title"], len(row["revisions"]), number, version["status"],
                                  sha256(version["source"].encode()).hexdigest(), review.get("decisions"),
                                  link.get("check"), link.get("digest"), link.get("check_subject"),
                                  link.get("source_sha256"), link.get("document"), link.get("version"),
                                  outputs.get("intake", [])[-1:], outputs.get("product", [])[-1:],
                                  len(decisions), decisions[-1:], rulings])
    return team_memory.digest(parts)


def _citation(pin, **row):
    from . import team_memory
    return dict(row, digest=team_memory.digest([pin, row]))


def _document_pin(db, state, project, link):
    from . import team_memory
    doc = db.execute("""SELECT l.generation FROM project_documents d JOIN document_layout l USING(workspace,id)
                        WHERE d.workspace=? AND d.id=? AND d.project=? AND d.latest=? AND l.trash_root IS NULL""",
                     (state["workspace"], link["document"], project, link["version"])).fetchone()
    if not doc or ("facts" in link and not document_decisions.valid(db, state, state["projects"][project], link)):
        return
    return team_memory.digest([state["workspace"], project, link["document"], link["version"], doc[0],
                               link.get("digest"), link.get("check_subject")])


def current(db, state, project, scan):
    """Re-check document deletion/restore and author re-grants outside the workspace JSON."""
    links = state.get("document_links", {})
    pins = {r["source_key"]: r["document_pin"] for r in scan.get("context", ()) if "source_key" in r}
    return all(pin and key in links and _document_pin(db, state, project, links[key]) == pin
               for key, pin in pins.items())


def _knowledge(db, state, actor, req, rev):
    from . import decision_graph, rule_semantics, team_memory
    team = _team(state, req["project"])
    if not team:
        return
    # Reuse the team's authority, conflict and supersession logic. Never project a promotion,
    # delivery receipt, assistance record or an arbitrary role draft into the prompt.
    prior = {row["id"]: row for row in _prior(state, req)}
    local = dict(state, requirements=prior, runs={}, team_archive={}, team_outputs={})
    for rid, row in prior.items():
        for version in row["revisions"]:
            key = f"{rid}/{version['number']}"
            archive = state.get("team_archive", {}).get(key, {})
            outputs = state.get("team_outputs", {}).get(key, {})
            if archive.get("decision"):
                local["team_archive"][key] = {"decision": archive["decision"]}
            if outputs.get("product"):
                local["team_outputs"][key] = {role: outputs[role] for role in ("intake", "product") if role in outputs}
    library = team_memory.Library(local, actor, dict(id=team, projects=[req["project"]]), lambda *_: "")
    sources = library.references(req, rev)["product"]
    seen = set()
    for item in sources:
        if item["role"] != "product" or item["kind"] not in {"decision", "output", "ruling"}:
            continue
        rid, number = item["requirement"], item["version"]
        if prior[rid]["revisions"][number - 1]["status"] != "confirmed":
            continue
        key = f"{rid}/{number}"
        # A changed specification is a proposal until its affected methods have
        # passed both roles' checks. Only decision_graph may relay that output.
        if decision_graph.pending_source(state, item, req["id"]):
            continue
        origin = {}
        if link := state.get("document_links", {}).get(key):
            if not (pin := _document_pin(db, state, req["project"], link)):
                continue
            origin = dict(source_key=key, document_pin=pin)
        label = f"{item['label']} · {rid} v{number}"
        for field in ("业务规则", "产品决策"):
            kind = "decision" if item["kind"] == "ruling" or field == "产品决策" else "knowledge"
            content = item["fields"].get(field, "")
            if item["kind"] == "decision" and field == "产品决策":
                content = re.sub(r"(?m)^第 \d+ 行 · ", "", content)
            for _, _, text in rule_semantics._rows(content):
                if len(text) > 360 or (label, text) in seen:
                    continue
                seen.add((label, text))
                yield _citation(item["digest"], label=label, kind=kind, text=text, **origin)


def _implementation(platform, state, project, repo):
    """Read three fixed paths from the registered commit, verifying their joint attestation."""
    key, base = repo["name"], repo.get("baseline")
    if not isinstance(base, str) or not GIT_OBJECT_ID.fullmatch(base):
        return
    versions = spring_service.trusted_versions(state["workspace"], project, key)
    paths = spring_service.starter_files()
    binding = platform.tracked._repository(state["workspace"], key)
    platform.tracked.require_source(binding, repo)
    git = GitWorkspace.git
    if git(binding.path, "cat-file", "-t", base, local_only=True).stdout.strip() != "commit":
        return
    tree = git(binding.path, "--literal-pathspecs", "ls-tree", "-l", "-z", base, "--", *paths,
               binary=True, local_only=True).stdout
    files = []
    for entry in tree.split(b"\0")[:-1]:
        header, _, path = entry.partition(b"\t")
        mode, kind, oid, size = header.split()
        if (mode not in (b"100644", b"100755") or kind != b"blob" or int(size) > 131072 or
                len(oid) != len(base) or not GIT_OBJECT_ID.fullmatch(oid.decode())):
            return
        files.append((path.decode(), oid, int(size)))
    if len(files) != len(paths) or {p for p, *_ in files} != paths.keys():
        return
    blobs = dict(tracked_knowledge.baseline_blobs(binding.path, files))
    source = blobs[spring_service.PATH].decode()
    if versions:
        if {p: sha256(v).hexdigest() for p, v in blobs.items()} not in versions:
            return
    else:
        # Same default allowlist as spring_service.checked_sources, without a filesystem checkout.
        for path, text in paths.items():
            if path != spring_service.PATH and blobs[path] != text.encode():
                return
        normalized = source
        for old, fixed in spring_service.repair_alternatives().values():
            normalized = normalized.replace(old, fixed)
        if normalized != spring_service.healthy():
            return
    return source


# Require the actual restored-service branch, bound parameters and rejection guard.
# SQL strings alone (including examples, comments and alternate boundaries) cannot be evidence.
_ELIGIBILITY = re.compile(
    r"(?m)^\s*if\s*\(\s*restored\s*\)\s*\{\s*"
    r"long\s+replay\s*=\s*(?:java\.time\.)?Instant\.(?:parse\(\"[0-9:T.Z+-]+\"\)|now\(\))\.getEpochSecond\(\);\s*"
    r"Integer\s+eligible\s*=\s*db\.queryForObject\(\s*"
    r'"SELECT COUNT\(\*\) FROM ledger WHERE dedup\s*=\s*\?\s*(?:"\s*\+\s*")?'
    r'AND\s+(?P<clock>cancelled_at)\s*<\s*expires_at\s+AND\s+expires_at\s*<=\s*\?",\s*'
    r"Integer\.class,\s*row\.dedup\(\),\s*replay\);\s*"
    r"if\s*\(\s*eligible\s*==\s*null\s*\|\|\s*eligible\s*!=\s*1\s*\)\s*return;\s*\}")


def _signals(source):
    """Report only recognized statements in the attested service, never arbitrary source fragments."""
    if "/*" in source or '"""' in source:
        return
    for method, signature in (("apply", "public String apply("), ("publish", "private void publish(")):
        start = source.find("\n    " + signature)
        end = source.find("\n    }", start + 1)
        if start < 0 or end < 0:
            continue
        body = source[start:end]
        offset = source.count("\n", 0, start) + 1
        if method == "publish" and (match := _ELIGIBILITY.search(body)):
            line = offset + body.count("\n", 0, match.start("clock"))
            yield method, line, "返券补发判断要求取消时未到期，补发时可已到期。"
        for n, line in enumerate(body.splitlines(), offset):
            value = line.strip()
            if method == "apply":
                value = value.removeprefix("restored = false; ")
                if value == "String dedup = operation;":
                    yield method, n, "本地去重键取自原业务号。"
                if value == "String dedup = UUID.randomUUID().toString();":
                    yield method, n, "本地去重键为随机值。"
            elif value == "String key = row.operation();":
                yield method, n, "重试沿用原业务号作为幂等键。"
            elif value == "String key = UUID.randomUUID().toString();":
                yield method, n, "每次重试重新生成随机幂等键。"


def collect(platform, db, state, actor, req, rev, repos):
    """Collect review evidence, never sources from a different project or an unbound checkout."""
    from . import spring_cases
    actor = maintenance.check_actor(db, actor, registered=True)
    pid = req["project"]
    if actor.workspace != state["workspace"] or req != state["requirements"].get(req["id"]):
        raise PlatformError("需求与授权空间不匹配。", 403)
    state = dict(state)  # Legacy grant initialization must stay local to this read.
    project = state["projects"][pid]
    allowed = access.project_repositories(project)
    access.require(state, actor, pid, repos=allowed, environment="test")
    if (set(repos) != set(allowed) or rev != req["revisions"][-1]
            or rev["status"] != "confirmed" or req.get("active") != rev["number"]):
        raise PlatformError("歧义检查的仓库或需求版本不匹配。", 409)
    result = list(_knowledge(db, state, actor, req, rev))
    if project["mode"] == "existing" and spring_cases.declared(rev["source"]):
        for repo in project["repos"]:
            try:
                source = _implementation(platform, state, pid, repo)
            except tracked_knowledge.READ_ERRORS:
                continue
            if source:
                for method, line, text in _signals(source):
                    result.append(_citation(pid, kind="code", label=f"{repo['name']} · EffectService.{method}",
                                            text=text, repo=repo["name"], path=spring_service.PATH, line=line,
                                            commit=repo["baseline"]))
    return result
