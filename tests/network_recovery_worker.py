"""Disposable Linux guest, no worker disk state. Only a fixed loopback tunnel."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import platform


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def run(config):
    def post(path):
        conn = HTTPConnection("127.0.0.1", config["port"], timeout=45)
        try:
            conn.request("POST", path, headers={"Authorization": "Bearer " + config["token"]})
            response = conn.getresponse()
            if response.status != 200:
                raise RuntimeError("posting rejected", response.status)
            return json.loads(response.read(2048))
        finally:
            conn.close()

    def apply(operation):
        return {
            project: post("/" + operation + "/" + project)["receipt"] for project in config["projects"]
        }

    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    name = platform.node()
    print("RECOVERY_BOOT", name, boot, flush=True)
    first = config["operations"][0]
    seen = {}
    if config["lead"]:
        seen[first] = apply(first)
    post("/ready")
    jobs = config["operations"] * config["copies"]
    with ThreadPoolExecutor(config["clients"]) as pool:
        for operation, result in zip(jobs, pool.map(apply, jobs)):
            if seen.setdefault(operation, result) != result:
                raise RuntimeError("receipt changed")
    print(
        "RECOVERY_DONE",
        json.dumps(
            dict(
                host=name,
                boot=boot,
                receipts=digest(seen),
                attempts=(len(jobs) + int(config["lead"])) * len(config["projects"]),
            )
        ),
        flush=True,
    )


if __name__ == "__main__":
    run(json.loads(Path("worker.json").read_text()))
