"""Build three ordinary, independently versioned Git checkouts for the Spring rehearsal."""

from pathlib import Path
import sys

from rdplatform.git_workspace import GitWorkspace
from rdplatform.tracked import IntegrationBinding, RepoBinding


_REPOS = ("refund", "stock", "coupon")
_SERVICE = "check_api.py"
_JOINT = "check_compatibility.py"

# The probes only inspect source-level contracts. Transactional behavior must be
# measured independently using the committed Spring services, MySQL and receiver.
_PROBE = '''
import json
from xml.etree import ElementTree
from pathlib import Path
import sys


def contract(root, expected):
    assert (root / "service-id.txt").read_text(encoding="utf8").strip() == expected
    pom = ElementTree.parse(root / "pom.xml")
    deps = {node.text for node in pom.findall("{*}dependencies/{*}dependency/{*}artifactId")}
    assert {"spring-boot-starter-web", "spring-boot-starter-jdbc", "mysql-connector-j"} <= deps
    source = root / "src/main/java/rd"
    controller = " ".join((source / "Application.java").read_text(encoding="utf8").split())
    service = " ".join((source / "EffectService.java").read_text(encoding="utf8").split())
    assert "@SpringBootApplication" in controller and "@RestController" in controller
    assert "SpringApplication.run(Application.class" in controller
    assert 'record Command(String operation_id, long amount, String fault)' in controller
    assert '@PostMapping("/apply")' in controller and '@RequestHeader("X-Sandbox")' in controller
    assert "@RequestBody Command body" in controller and "service.apply(" in controller
    assert "@Service" in service and "public class EffectService" in service
    assert "public String apply(String operation, long amount, boolean rollback, boolean pause)" in service
    assert "public void recover()" in service
    assert "record Delivery(String operation_id, String key, long amount)" in service
    return "POST /apply"
'''

_INTEGRATE = '''
manifest = Path(sys.argv[1])
group = json.loads(manifest.read_text(encoding="utf8"))
repos = group["repositories"]
assert group["group"] and set(repos) == {"refund", "stock", "coupon"}
for name, row in repos.items():
    assert row["commit"] and row["path"] == name
    contract(manifest.parent / name, name)
print(json.dumps({"group": group["group"], "passed": True, "services": sorted(repos)}))
'''


def domain_source(repo, text):
    """Three separate ledger schemas. The gate reads the common amount in the repository's native unit."""
    quantity = {"refund":"refund_fen", "stock":"released_units", "coupon":"returned_coupons"}[repo]
    return text.replace("@Service", f'@Service("{repo}Ledger")').replace(
        "amount BIGINT NOT NULL) ENGINE=InnoDB",
        f"amount BIGINT NOT NULL, {quantity} BIGINT GENERATED ALWAYS AS (amount) STORED) ENGINE=InnoDB"
    ).replace("INSERT INTO ledger VALUES", "INSERT INTO ledger (dedup, operation_id, amount) VALUES")


def project_bindings(directory, *, business=False):
    """Use a fresh parent directory; never amend an existing checkout."""
    from rdplatform import spring_service

    bindings = {}
    root = Path(directory).resolve()
    for repo in _REPOS:
        checkout = root / repo
        checkout.mkdir(parents=True)
        GitWorkspace.git(checkout, "init", "--initial-branch=main")
        files = dict(spring_service.starter_files())
        if business:
            files[spring_service.PATH] = domain_source(repo, files[spring_service.PATH])
        files["service-id.txt"] = repo + "\n"
        files[_SERVICE] = _PROBE + f'\nprint(contract(Path.cwd(), "{repo}"))\n'
        if repo == "refund":
            files[_JOINT] = _PROBE + _INTEGRATE
        for name, contents in files.items():
            path = checkout / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(contents, encoding="utf8")
        GitWorkspace.git(checkout, "add", "--", *files)
        GitWorkspace.git(checkout, "commit", "-m", f"Register {repo} Spring service and API contract")
        bindings[("lab", repo)] = RepoBinding(
            checkout, (sys.executable, "-B", _SERVICE), "Spring 服务接口与方法签名",
            protected_paths=tuple(sorted(set(files) - {spring_service.PATH})))
    integration = IntegrationBinding("refund", _JOINT, "Spring 三仓接口契约")
    return dict(tracked_repos=bindings, integration_bindings={("lab", frozenset(_REPOS)): integration})
