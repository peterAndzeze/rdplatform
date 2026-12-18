"""Trusted starter source and checks for the platform's managed template repos."""

SERVICE_CHECK = "check_service.py"
INTEGRATION_CHECK = "check_integration.py"
CHECK_SUITE = "托管服务契约"
INTEGRATION_SUITE = "托管跨仓服务契约"

_SERVICE_PROBE = '''
import json
import sys
from runpy import run_path

inputs = json.load(sys.stdin)
service = run_path(sys.argv[1])
records = [service["build_record"](reference, quantity) for reference, quantity in inputs]
print(json.dumps({"version": service["CONTRACT_VERSION"], "records": records}))
'''

_SUPERVISOR = f'''
import json
import subprocess
import sys
import tempfile
from pathlib import Path

_SERVICE_PROBE = {_SERVICE_PROBE!r}


def check_service(path, inputs):
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        probe = subprocess.run([sys.executable, "-I", "-B", "-c", _SERVICE_PROBE, str(path)],
                               input=json.dumps(inputs).encode(), stdout=output, stderr=errors,
                               timeout=8, check=False)
        if probe.returncode:
            errors.seek(max(0, errors.tell() - 1000))
            raise AssertionError(errors.read().decode("utf-8", errors="replace") or "service probe failed")
        assert output.tell() <= 65536, "service probe produced too much output"
        output.seek(0)
        try:
            result = json.load(output)
        except (UnicodeError, ValueError) as error:
            raise AssertionError("service probe did not return its result") from error
    assert isinstance(result, dict) and set(result) == {{"version", "records"}}, "invalid service probe result"
    assert type(result["version"]) is int and result["version"] == 1, "managed service contract version changed"
    results = result["records"]
    assert isinstance(results, list) and len(results) == len(inputs), "service probe did not complete every case"
    for record, (reference, quantity) in zip(results, inputs, strict=True):
        assert isinstance(record, dict), "service record must be a dictionary"
        assert record.get("reference") == reference, "service record lost the reference"
        assert type(record.get("quantity")) is int and record["quantity"] == quantity, "service record changed the quantity"
    return results

'''

STARTER_FILES = {
    "Effect.java": "// Pending reviewed transaction implementation.\n",
    "service.py": '''"""Starter contract for this service."""

CONTRACT_VERSION = 1


def build_record(reference: str, quantity: int) -> dict:
    """Build the service's record for a reference and quantity."""
    return {"reference": reference, "quantity": quantity}
''',
    SERVICE_CHECK: '''"""Verify the stable fields of the managed service contract."""\n''' + _SUPERVISOR + '''
check_service(Path(__file__).resolve().with_name("service.py"), (("QA-order-01", 2), ("门店-QA-02", 0)))
print("Managed service contract passed")
''',
    INTEGRATION_CHECK: '''"""Round-trip one contract record across the exact archived Git snapshots."""\n''' + _SUPERVISOR + '''
manifest = Path(sys.argv[1])
scope = json.loads(manifest.read_text(encoding="utf-8"))
assert scope["group"], "missing immutable commit group"
repositories = scope["repositories"]
assert len(repositories) >= 2, "cross-repository check requires at least two repositories"
reference, quantity = "跨仓-QA-01", 3
record = {"reference": reference, "quantity": quantity}
for name, repository in sorted(repositories.items()):
    assert repository["path"] == name and repository["commit"], "invalid archive manifest"
    record, = check_service(manifest.parent / name / "service.py", ((record["reference"], record["quantity"]),))
print(json.dumps({"group": scope["group"], "passed": True, "repositories": len(repositories)}))
''',
}
PROTECTED_PATHS = ("contract.txt", SERVICE_CHECK, INTEGRATION_CHECK)
