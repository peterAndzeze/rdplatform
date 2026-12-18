"""Disposable service variants for the assisted delivery. The business clock is fixed, never the wall clock."""
from hashlib import sha256
import json
from pathlib import Path

from rdplatform import spring_service as service
from rdplatform.git_workspace import GitWorkspace
from tests.spring_project import domain_source, project_bindings

CANCELLED = "2026-12-10T23:59:59Z"
EXPIRES = "2026-12-11T00:00:00Z"
REPLAYED = "2026-12-11T00:00:01Z"
REPOS = ("refund", "stock", "coupon")


def source(repo, text, *, cancelled=CANCELLED):
    text = domain_source(repo, text)
    if repo != "coupon":
        return text
    # Persist eligibility during apply. On restart the same database is reopened by a new JVM.
    text = text.replace("operation_id VARCHAR(64) NOT NULL, amount BIGINT NOT NULL, returned_coupons",
                        "operation_id VARCHAR(64) NOT NULL, amount BIGINT NOT NULL, "
                        "cancelled_at BIGINT NOT NULL, expires_at BIGINT NOT NULL, returned_coupons")
    text = text.replace("INSERT INTO ledger (dedup, operation_id, amount) VALUES (?, ?, ?)\", dedup, operation, amount",
                        'INSERT INTO ledger (dedup, operation_id, amount, cancelled_at, expires_at) VALUES (?, ?, ?, ?, ?)\", '
                        f'dedup, operation, amount, java.time.Instant.parse("{cancelled}").getEpochSecond(), '
                        f'java.time.Instant.parse("{EXPIRES}").getEpochSecond()')
    # Only a publication restored in a new process bypasses apply on this service instance.
    text = text.replace("private final JdbcTemplate db;", "private volatile boolean restored = true; private final JdbcTemplate db;")
    text = text.replace("String dedup = ", "restored = false; String dedup = ")
    needle = "private void publish(Pending row) throws IOException {"
    return text.replace(needle, needle + """
        if (restored) {
            long replay = java.time.Instant.parse("@REPLAY@").getEpochSecond();
            Integer eligible = db.queryForObject("SELECT COUNT(*) FROM ledger WHERE dedup = ? "
                    + "AND cancelled_at < expires_at AND expires_at <= ?", Integer.class, row.dedup(), replay);
            if (eligible == null || eligible != 1) return;
        }""".replace("@REPLAY@", REPLAYED))


def bindings(directory):
    config = project_bindings(directory, business=True)
    coupon = Path(directory) / "coupon"
    target = coupon / service.PATH
    target.write_text(source("coupon", service.starter_files()[service.PATH]), encoding="utf8")
    GitWorkspace.git(coupon, "add", "--", service.PATH)
    GitWorkspace.git(coupon, "commit", "-m", "Record cancellation and coupon expiry in the transaction")
    return config


def attested(project):
    catalog = {}
    for repo in REPOS:
        variants = []
        for original in (service.starter_files()[service.PATH], service.healthy()):
            files = service.starter_files() | {service.PATH: source(repo, original)}
            variants.append({k: sha256(v.encode()).hexdigest() for k, v in files.items()})
        catalog[f"lab/{project}/{repo}"] = variants
    return json.dumps(catalog)
