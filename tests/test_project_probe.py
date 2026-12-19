"""Collector isolation, replay protection and two-JVM, Git-bound verification."""
from copy import deepcopy
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import patch

from rdplatform import project_probe as probe, rule_java
from rdplatform.coordination import commit_group
from rdplatform.domain import PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.store import Store
from tests import project_probe_live as driver


class ProbeTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root / "platform.sqlite3")
        self.cases = [dict(id="limit", inputs=[5], expected=[1, 1], source_ac="AC-01", target_ac="AC-02"),
                      dict(id="late", inputs=[6], expected=[0, 0], source_ac="AC-03", target_ac="AC-02")]
        self.prepare({"orders": "1"*40, "stock": "2"*40}, {"reminders": "3"*40})

    def prepare(self, source, target):
        state = dict(workspace="unit", projects={}, product_teams={"p": dict(projects=["A", "B"])},
                     requirements={}, runs={})
        material = dict(scope="a"*64, attempt=1)
        for side, project, commits in (("source", "A", source), ("target", "B", target)):
            rid = "REQ-" + project
            key = rid.lower() + "-v1"
            state["projects"][project] = dict(repos=[dict(name=r) for r in commits])
            state["requirements"][rid] = dict(id=rid, active=1, project=project,
                                               revisions=[dict(number=1, status="confirmed")])
            tasks = [dict(repo=r, base="f"*len(sha), change=dict(commit=sha)) for r, sha in commits.items()]
            group = commit_group("unit", key, tasks)
            state["runs"][key] = dict(key=key, requirement=rid, version=1, status="checked",
                                      tasks=tasks, commit_group=group)
            material[side] = dict(project=project, run=key, commits=commits, group=group["id"],
                                  criteria=sorted({r[side+"_ac"] for r in self.cases}))
        self.material = material
        with self.store.transaction() as db:
            self.store.save(db, "unit", state)
        probe.configure(self.root, "unit", "A", "B", self.cases)
        self.ticket = self.challenge()

    def challenge(self, **changes):
        with self.store.transaction(write=False) as db:
            collector = probe.source(db, "unit", "A", "B")
            return probe.challenge(collector, "unit", deepcopy(self.material) | changes)

    def results(self, ticket=None):
        return [dict(id=c["id"], inputs=c["inputs"], source_ac=c["source_ac"], target_ac=c["target_ac"],
                     actual=c["expected"], trace=secrets.token_hex(16), nonce=(ticket or self.ticket)["nonce"])
                for c in self.cases]

    def consume(self, ticket=None):
        with self.store.transaction() as db:
            return probe.consume(db, ticket or self.ticket)

    def test_immutable_failure_retry_and_replay(self):
        first = self.results()
        first[1]["actual"] = [0, 1]
        failed = probe.publish(self.root, self.ticket, first)
        self.assertFalse(failed["passed"])
        self.assertEqual(probe.publish(self.root, self.ticket, first), failed)
        with self.assertRaises(PlatformError):
            probe.publish(self.root, self.ticket, self.results())
        self.assertEqual(self.consume(), failed)
        with self.assertRaises(PlatformError):
            self.consume()
        with self.assertRaises(PlatformError):
            probe.publish(self.root, self.ticket, self.results())
        next_ticket = self.challenge(attempt=2)
        for attack in (first, [dict(r, nonce=next_ticket["nonce"]) for r in first]):
            with self.assertRaises(PlatformError):
                probe.publish(self.root, next_ticket, attack)
        probe.publish(self.root, next_ticket, self.results(next_ticket))
        self.assertTrue(self.consume(next_ticket)["passed"])

    def test_rejects_missing_extra_changed_or_self_reported_results(self):
        first, second = self.results()
        for result in ([first], [second, first], [first, second, second], True, {"passed": True}):
            with self.assertRaises(PlatformError):
                probe.publish(self.root, self.ticket, result)
        for altered in (dict(passed=True), dict(expected=[0]), dict(actual=[True, 1]), dict(actual=[1]),
                        dict(actual=[1.0, 1]), dict(actual=[2**32, 0]), dict(actual=["secret=xxx", 0]),
                        dict(inputs=[6]), dict(inputs=[False]), dict(id="late"), dict(source_ac="AC-03"),
                        dict(target_ac="AC-09"), dict(trace="0"*32), dict(trace=second["trace"]),
                        dict(nonce="1"*64), dict(log="private")):
            with self.subTest(fields=list(altered)), self.assertRaises(PlatformError):
                probe.publish(self.root, self.ticket, [first | altered, second])
        with self.assertRaises(PlatformError):
            self.consume()

    def test_challenge_binds_every_scope_field_and_current_group(self):
        self.assertNotIn("key", self.ticket)
        self.assertNotIn("expected", str(self.ticket))
        with self.store.transaction(write=False) as db:
            self.assertIsNone(probe.source(db, "unit", "B", "A"))
            self.assertIsNone(probe.source(db, "other", "A", "B"))
        for changed in (dict(scope="c"*64), dict(workspace="other"), dict(collector="c"*32), dict(attempt=True),
                        dict(passed=True), dict(nonce="e"*64), dict(source=None), dict(target={})):
            with self.assertRaises(PlatformError):
                probe.publish(self.root, self.ticket | changed, self.results())
        for side in ("source", "target"):
            for change in (dict(group="CG-"+"d"*64), dict(commits={"reminders":"2"*40}),
                           dict(criteria=[]), dict(criteria=["AC-01", "AC-01"]), dict(run="req-other-v1")):
                with self.subTest(side=side, change=change), self.assertRaises(PlatformError):
                    altered = self.challenge(**{side: self.material[side] | change})
                    probe.publish(self.root, altered, self.results(altered))
        probe.publish(self.root, self.ticket, self.results())
        with self.assertRaises(PlatformError):
            self.consume(self.challenge(scope="c"*64))
        with self.store.transaction() as db:
            state = self.store.load(db, "unit")
            state["runs"]["req-b-v1"]["tasks"][0]["change"]["commit"] = "0"*40
            self.store.save(db, "unit", state)
        with self.assertRaises(PlatformError):
            self.consume()

    def test_source_rotation_tampering_and_unknown_cases(self):
        for cases in ([], [self.cases[0]] * 2, [dict(self.cases[0], expected=[True])],
                      [dict(self.cases[0], inputs=[1], text="secret")]):
            with self.assertRaises(PlatformError):
                probe.configure(self.root, "unit", "A", "B", cases)
        for pair in (("A","A"), ("A","C")):
            with self.assertRaises(PlatformError):
                probe.configure(self.root, "unit", *pair, self.cases)
        probe.publish(self.root, self.ticket, self.results())
        with self.store.transaction() as db:
            db.execute("UPDATE project_probe_receipts SET payload='{}'")
        with self.assertRaises(PlatformError):
            self.consume()
        probe.configure(self.root, "unit", "A", "B", self.cases)
        with self.assertRaises(PlatformError):
            self.consume()
        with self.assertRaises(PlatformError):
            probe.publish(self.root, self.ticket, self.results())

    def test_current_pair_authority_required_for_publish_and_consume(self):
        from rdplatform import project_repair

        authority = dict(id="applicant", name="applicant", role="editor", generation=1)
        pair = dict(product="p", collector=self.ticket["collector"], invited=authority, reader=authority,
                    accepted=authority, receipts=[], source=self.material["source"], target=self.material["target"])
        with self.store.transaction() as db:
            state = self.store.load(db, "unit")
            state[project_repair.LEDGER] = {"pair": pair}
            self.store.save(db, "unit", state)
        results = self.results()
        with patch.object(project_repair, "_material", return_value=self.material):
            probe.publish(self.root, self.ticket, results)
        with patch.object(project_repair, "_material", return_value=self.material | {"attempt": 2}):
            with self.assertRaises(PlatformError):
                self.consume()
        # The old actor's real grant generation differs even if access was restored.
        with self.store.transaction() as db:
            state = self.store.load(db, "unit")
            state["access"] = dict(generations={"A": {"member": {"applicant": 3}}}, grants={})
            self.store.save(db, "unit", state)
        with self.assertRaisesRegex(PlatformError, "协同修复"):
            probe.publish(self.root, self.ticket, results)
        with self.assertRaisesRegex(PlatformError, "协同修复"):
            self.consume()

    def test_expected_values_are_bound_even_if_case_ids_stay_the_same(self):
        altered = [self.cases[0], dict(self.cases[1], expected=[0, 1])]
        with self.store.transaction() as db:
            db.execute("UPDATE project_probe_sources SET cases=?", (json.dumps(altered),))
        self.assertNotEqual(self.ticket["nonce"], self.challenge()["nonce"])
        with self.assertRaises(PlatformError):
            probe.publish(self.root, self.ticket, self.results())

    def test_operator_cli_only_accepts_strict_stdin_without_echo(self):
        def command(action, raw):
            return subprocess.run([sys.executable, "-B", "-m", "rdplatform.project_probe", action,
                                   "--data", str(self.root)], cwd=Path(__file__).resolve().parents[1],
                                  text=True, capture_output=True, input=raw, timeout=20)

        setup = dict(workspace="unit", source_project="A", target_project="B", cases=self.cases)
        result = command("configure", json.dumps(setup))
        self.assertEqual(result.returncode, 0, result.stderr)
        ticket = self.challenge()
        self.assertNotEqual(ticket["nonce"], self.ticket["nonce"])
        raw = json.dumps(dict(ticket=ticket, results=self.results(ticket)))
        for attack in ('{"password":"DO_NOT_ECHO",' + raw[1:], '{"ticket":"DO_NOT_ECHO",' + raw[1:],
                       '{"results":[true],"ticket":"DO_NOT_ECHO"}'):
            result = command("publish", attack)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("DO_NOT_ECHO", result.stdout + result.stderr)
        result = command("publish", raw)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(ticket["nonce"], result.stdout + result.stderr)
        self.assertTrue(self.consume(ticket)["passed"])

    def test_expiry_requires_a_fresh_trace_and_consume_is_transactional(self):
        results = self.results()
        with patch("rdplatform.project_probe.time.time", return_value=1000):
            probe.publish(self.root, self.ticket, results)
        with patch("rdplatform.project_probe.time.time", return_value=1000 + probe.TTL):
            with self.assertRaises(PlatformError):
                self.consume()
        with self.assertRaises(PlatformError):
            probe.publish(self.root, self.ticket, results)
        fresh = probe.publish(self.root, self.ticket, self.results())
        with self.assertRaises(RuntimeError), self.store.transaction() as db:
            self.assertEqual(fresh, probe.consume(db, self.ticket))
            raise RuntimeError("workspace update failed")
        self.assertEqual(fresh, self.consume())

    @skipUnless(rule_java.java_command(), "JDK 17+ required")
    def test_real_committed_store_and_reminder_code_over_loopback(self):
        from tests import java_graph_live as store, project_repair_live as reminder

        def fixture(repo, filename, body):
            root = self.root / repo
            if not root.exists():
                root.mkdir()
                GitWorkspace.git(root, "init", "--initial-branch=main", "--template=")
            (root / filename).write_text(body, encoding="utf-8")
            GitWorkspace.git(root, "add", filename)
            GitWorkspace.git(root, "commit", "-m", "fixture")
            return GitWorkspace.git(root, "rev-parse", "HEAD").stdout.strip()

        repos = {r: self.root / r for r in store.FILES}
        source = {r: fixture(r, name, store.FIXED[r]) for r, name in store.FILES.items()}
        reminders = self.root / reminder.REPO
        old = {reminder.REPO: fixture(reminder.REPO, reminder.FILE, reminder.SOURCE)}
        new = {reminder.REPO: fixture(reminder.REPO, reminder.FILE, reminder.FIXED)}
        bad = {reminder.REPO: fixture(reminder.REPO, reminder.FILE, reminder.FIXED + "// unexpected\n")}
        with self.assertRaises(ValueError):
            driver.measure(source, bad, repos, reminders, nonce="0"*64)
        self.cases = driver.CASES
        self.prepare(source, old)
        driver.publish(self.root, self.ticket, repos, reminders)
        failed = self.consume()
        self.assertFalse(failed["passed"])
        self.assertEqual([r["inputs"] for r in failed["results"] if not r["passed"]], [[8], [14]])
        self.prepare(source, new)
        driver.publish(self.root, self.ticket, repos, reminders, clock_skew=1)
        skew = self.consume()
        self.assertEqual([r["inputs"] for r in skew["results"] if not r["passed"]], [[7], [-1]])
        ticket = self.challenge(attempt=2)
        driver.publish(self.root, ticket, repos, reminders)
        result = self.consume(ticket)
        self.assertTrue(result["passed"])
        self.assertEqual([r["actual"] for r in result["results"]], [c["expected"] for c in driver.CASES])
