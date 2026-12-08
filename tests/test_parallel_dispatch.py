import json
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from threading import Condition, Event, Thread
from time import monotonic
from unittest.mock import patch

from rdplatform import access, maintenance, models
from rdplatform.domain import Actor
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import RepoBinding


@unittest.skipUnless(sys.platform == "darwin", "native development checks use macOS isolation")
class ParallelDispatchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir="/private/tmp")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.root = root
        self.owner = Actor("Parallel fixture owner", "parallel-fixture", "owner")
        self.names = ("inventory", "orders", "promotion")
        self.repositories = {}
        self.baselines = {}
        bindings = {}
        for name in self.names:
            repo = root / name
            repo.mkdir()
            GitWorkspace.git(repo, "init", "--initial-branch=main")
            (repo / "service.py").write_text(f"VALUE = '{name}-baseline'\n")
            (repo / "check.py").write_text(f"from service import VALUE\nassert VALUE == '{name}-verified'\n")
            GitWorkspace.git(repo, "add", "service.py", "check.py")
            GitWorkspace.git(repo, "commit", "-m", f"Fixture baseline for {name}")
            self.repositories[name] = repo
            self.baselines[name] = GitWorkspace.git(repo, "rev-parse", "HEAD").stdout.strip()
            bindings[(self.owner.workspace, name)] = RepoBinding(repo, ("/usr/bin/python3", "-B", "check.py"))

        self.calls = []
        self.active = Counter()
        self.peak = 0
        self.ready = Condition()
        self.releases = {name: Event() for name in self.names}
        self.errors = []
        self.requirements = {}
        self.expected_models = {}
        self.deliveries = {}
        self.stopped = Event()
        self.platform = Platform(root / "state", bindings, self.propose)
        self.model = {"id": "local-fixture", "provider": "local", "label": "Local fixture",
                      "model": "fixture", "base_url": "http://127.0.0.1:12345/v1", "workspaces": [self.owner.workspace]}
        self.platform.models[self.model["id"]] = self.model
        self.employees = self.action("configure_employees")
        developer = next(employee for employee in self.employees if employee["role"] == "业务系统开发")
        self.developers = {name: {**developer, "name": f"Developer for {name}"} for name in self.names}
        store = self.platform.store
        with store.transaction() as db:
            state = store.load(db, self.owner.workspace)
            state["agents"].extend(self.developers.values())
            store.save(db, self.owner.workspace, state)

    def action(self, operation, **payload):
        return self.platform.apply(self.owner, operation, payload)

    def create_delivery(self, name, *, model_id=None, manual=False, publish_pr=False):
        project = self.action("create_project", name=f"Parallel {name}", mode="existing", repos=name)["id"]
        req = self.action("create_requirement", project=project, title=f"Verify {name}",
                          source=f"# 验收\n{name} 需要产生一条独立的测试回执。")["id"]
        self.action("confirm", requirement=req, version=1)
        run = self.action("start_delivery", requirement=req, version=1)["key"]
        self.requirements[req] = name
        self.deliveries[name] = (project, run)
        for employee in [*(row for row in self.employees if row["role"] != "业务系统开发"), self.developers[name]]:
            self.action("set_access_grant", project=project, kind="employee", subject=access.employee_id(employee),
                        repos=[name], write_repos=[name] if employee["role"] == "业务系统开发" else [],
                        environments={"test": ["test"]} if employee["role"] == "测试" else {})
        if manual:
            checkout = self.repositories[name]
            (checkout / "service.py").write_text(f"VALUE = '{name}-verified'\n")
            GitWorkspace.git(checkout, "add", "service.py")
            GitWorkspace.git(checkout, "commit", "-m", f"Independently verify {name}")
            commit = GitWorkspace.git(checkout, "rev-parse", "HEAD").stdout.strip()
            self.action("tracked_commit", run=run, repo=name, commit=commit)
            self.action("start_workflow", run=run)
            return commit
        self.expected_models[name] = model_id or self.model["id"]
        self.action("start_workflow", run=run, development_model=self.expected_models[name], source_paths="service.py",
                    publish_pull_requests=publish_pr)

    def propose(self, model, requirement, base, files):
        name = self.requirements[requirement["id"]]
        self.assertEqual(model["id"], self.expected_models[name])
        self.assertEqual(base, self.baselines[name])
        self.assertEqual(files, {"service.py": f"VALUE = '{name}-baseline'\n"})
        with self.ready:
            self.calls.append(name)
            self.active[name] += 1
            self.peak = max(self.peak, self.active.total())
            self.ready.notify_all()
        try:
            if not self.releases[name].wait(30):
                raise RuntimeError(f"Timed out waiting to release {name}")
            return {"edits": [{"path": "service.py", "old": f"'{name}-baseline'", "new": f"'{name}-verified'"}]}, {
                "request": f"parallel-fixture-{name}",
            }
        finally:
            with self.ready:
                self.active[name] -= 1

    def start_dispatch(self):
        def serve():
            try:
                self.platform.dispatch.serve(self.stopped, workers=2)
            except Exception as error:
                with self.ready:
                    self.errors.append(error)
                    self.ready.notify_all()

        supervisor = Thread(target=serve, daemon=True)
        supervisor.start()
        self.addCleanup(self.stop_dispatch, supervisor)
        return supervisor

    def stop_dispatch(self, supervisor):
        self.stopped.set()
        for release in self.releases.values():
            release.set()
        supervisor.join(10)
        self.assertFalse(supervisor.is_alive(), "dispatcher did not stop after its in-flight leases returned")

    def wait_for_calls(self, count):
        with self.ready:
            ready = self.ready.wait_for(lambda: len(self.calls) >= count or self.errors, timeout=15)
            self.assertFalse(self.errors, self.errors)
            self.assertTrue(ready, f"expected {count} dispatches, saw {self.calls}")

    def read_delivery(self, name):
        return self.platform.view(self.owner)["runs"][self.deliveries[name][1]]

    def wait_for_delivery(self, name, predicate):
        deadline = monotonic() + 15
        while True:
            delivery = self.read_delivery(name)
            if predicate(delivery):
                return delivery
            if self.errors or monotonic() >= deadline:
                break
            self.stopped.wait(0.04)
        self.fail(f"delivery {name} did not reach its expected state: {delivery['workflow']['stages']!r}, {self.errors!r}")

    def assert_verified(self, name, delivery):
        self.assertEqual(delivery["status"], "tracked_verified")
        self.assertEqual([(stage["id"], stage["status"]) for stage in delivery["workflow"]["stages"]],
                         [(stage, "completed") for stage in ("product", "development", "review", "test")])
        self.assertEqual([handoff["target_role"] for handoff in delivery["handoffs"]],
                         ["产品", "业务系统开发", "研发", "测试"])
        task, = delivery["tasks"]
        receipt, = delivery["validation"]
        commit = task["change"]["commit"]
        self.assertEqual((receipt["repo"], receipt["commit"], receipt["passed"]), (name, commit, True))
        self.assertEqual(GitWorkspace.git(self.repositories[name], "rev-parse", task["change"]["candidate_ref"]).stdout.strip(), commit)
        self.assertEqual(GitWorkspace.git(self.repositories[name], "rev-parse", "HEAD").stdout.strip(), self.baselines[name])
        self.assertEqual(GitWorkspace.git(self.repositories[name], "show", f"{commit}:service.py").stdout,
                         f"VALUE = '{name}-verified'\n")

    def test_distinct_deliveries_overlap_and_never_exceed_the_worker_limit(self):
        for name in self.names:
            self.create_delivery(name)
        self.start_dispatch()
        self.wait_for_calls(2)
        with self.ready:
            self.assertEqual(self.active.total(), 2)
            active = tuple(self.calls)
        self.assertEqual(len(set(active)), 2)
        pending, = set(self.names) - set(active)
        self.assertIn(self.read_delivery(pending)["workflow"]["stages"][1]["status"], ("queued", "waiting_worker"))
        for name in active:
            workflow = self.read_delivery(name)["workflow"]
            self.assertEqual([stage["status"] for stage in workflow["stages"]],
                             ["completed", "developing", "queued", "queued"])
            self.assertEqual(workflow["stages"][1]["assignee"]["id"], access.employee_id(self.developers[name]))
        with self.platform.store.transaction(write=False) as db:
            state = self.platform.store.load(db, self.owner.workspace)
            leases = {name: [stage["lease"]["token"]
                             for stage in state["runs"][self.deliveries[name][1]]["workflow"]["stages"] if "lease" in stage]
                      for name in self.names}
        self.assertEqual({name: len(tokens) for name, tokens in leases.items()},
                         {name: int(name in active) for name in self.names})
        self.assertEqual(len({token for tokens in leases.values() for token in tokens}), 2)
        for release in self.releases.values():
            release.set()
        for name in self.names:
            outcome = self.wait_for_delivery(name, lambda row: row["workflow"]["status"] in {"completed", "blocked"})
            self.assert_verified(name, outcome)
        self.assertEqual(Counter(self.calls), Counter(self.names))
        self.assertEqual(self.peak, 2)

    def test_revoked_development_lease_cannot_publish_while_other_worker_finishes(self):
        revoked, allowed = self.names[:2]
        for name in (revoked, allowed):
            self.create_delivery(name)
        supervisor = self.start_dispatch()
        self.wait_for_calls(2)
        self.action("revoke_access_grant", project=self.deliveries[revoked][0], kind="employee",
                    subject=access.employee_id(self.developers[revoked]))
        self.releases[allowed].set()
        permitted = self.wait_for_delivery(allowed, lambda row: row["workflow"]["status"] in {"completed", "blocked"})
        self.assert_verified(allowed, permitted)
        with self.ready:
            self.assertEqual(self.active[revoked], 1)
        self.releases[revoked].set()
        self.wait_for_delivery(revoked, lambda row: row["workflow"]["stages"][1]["status"] == "waiting_employee")
        self.stop_dispatch(supervisor)
        outcome = self.read_delivery(revoked)
        self.assertIsNone(outcome["tasks"][0]["change"])
        self.assertIsNone(outcome["validation"])
        self.assertEqual(GitWorkspace.git(self.repositories[revoked], "for-each-ref", "refs/ai-rd/").stdout, "")
        self.assertEqual(Counter(self.calls), Counter((revoked, allowed)))

    def test_shared_qwen_runtime_admits_one_development_and_leaves_a_worker_for_test(self):
        first, waiting, independent = self.names
        runtime_parent = self.root / "runtime-parent"
        runtime = runtime_parent / "qwen"
        runtime.mkdir(mode=0o700, parents=True)
        alias_parent = self.root / "runtime-alias"
        alias_parent.symlink_to(runtime_parent, target_is_directory=True)
        entries = [{**self.model, "id": name, "model": models.QWEN_MODEL,
                    "runtime": "managed-qwen", "runtime_dir": str(directory)}
                   for name, directory in ((first, runtime), (waiting, alias_parent / "qwen"))]
        with patch.dict("os.environ", {"AI_RD_MODELS_JSON": json.dumps(entries), "AI_RD_QWEN_URL": ""}):
            configured = models.configured_models()
        self.assertEqual([configured[name]["runtime_dir"] for name in (first, waiting)], [str(runtime)] * 2)
        self.platform.models.update(configured)

        self.create_delivery(first, model_id=first)
        self.start_dispatch()
        self.wait_for_calls(1)
        self.assertEqual(self.calls, [first])
        self.create_delivery(waiting, model_id=waiting)
        self.wait_for_delivery(waiting, lambda row: row["workflow"]["stages"][0]["status"] == "completed")
        manual_commit = self.create_delivery(independent, manual=True)
        allowed = self.wait_for_delivery(independent, lambda row: row["workflow"]["status"] in {"completed", "blocked"}
                                         or len(self.calls) > 1)
        with self.ready:
            self.assertEqual((self.calls, self.active[first]), ([first], 1))
        self.assertEqual((allowed["workflow"]["status"], allowed["status"]), ("completed", "tracked_verified"))
        result, = allowed["validation"]
        self.assertEqual((result["repo"], result["commit"], result["passed"]), (independent, manual_commit, True))

        self.releases[first].set()
        self.wait_for_calls(2)
        with self.ready:
            self.assertEqual((self.calls, self.active.total(), self.peak), ([first, waiting], 1, 1))
        self.releases[waiting].set()
        for name in (first, waiting):
            outcome = self.wait_for_delivery(name, lambda row: row["workflow"]["status"] in {"completed", "blocked"})
            self.assert_verified(name, outcome)

    def test_external_development_requires_an_idle_native_dispatcher_until_it_returns(self):
        first, remote, next_check = self.names
        dispatch = self.platform.dispatch
        execute = dispatch._execute_job
        claimed = {name: Event() for name in self.names}
        maintenance.register_bootstrap(self.platform.store, (self.owner,))
        first_commit = self.create_delivery(first, manual=True)

        def controlled_execution(job, *args, **kwargs):
            name = job.snapshot["tasks"][0]["repo"]
            claimed[name].set()
            if name == remote:
                if self.releases[first].is_set():
                    self.assertTrue(self.releases[name].wait(10), "fixture did not release external candidate")
                return {"error": "Fixture stops before sending code or publishing a PR"}
            if name == first:
                self.assertTrue(self.releases[name].wait(10), "fixture did not release the first local check")
            return execute(job, *args, **kwargs)

        def claim_async(name):
            worker = Thread(target=dispatch.tick, daemon=True)
            worker.start()
            self.addCleanup(self.stop_dispatch, worker)
            self.assertTrue(claimed[name].wait(5), f"did not claim {name}")
            return worker

        with patch.object(dispatch, "_execute_job", side_effect=controlled_execution):
            for _ in range(4):
                self.assertTrue(dispatch.tick())
            first_worker = claim_async(first)
            remote_plan = {remote: {"repository": "fixture/orders", "target": "main", "workflows": [1]}}
            with patch("rdplatform.remote_pr.plan", return_value=remote_plan):
                self.create_delivery(remote, publish_pr=True)
            self.assertTrue(dispatch.tick())  # Confirm the product stage while the independent test is running.
            self.assertFalse(dispatch.tick(), "external development claimed a lease during the first native check")
            self.assertFalse(claimed[remote].is_set())
            self.assertEqual(self.read_delivery(remote)["workflow"]["stages"][1]["status"], "queued")

            self.releases[first].set()
            first_worker.join(5)
            self.assertFalse(first_worker.is_alive())
            first_receipt, = self.read_delivery(first)["validation"]
            self.assertEqual((first_receipt["commit"], first_receipt["passed"]), (first_commit, True))
            remote_worker = claim_async(remote)
            self.assertEqual(self.read_delivery(remote)["workflow"]["stages"][1]["status"], "developing")
            next_commit = self.create_delivery(next_check, manual=True)
            for _ in range(5):
                if not dispatch.tick():
                    break
            self.assertFalse(claimed[next_check].is_set(), "a local test overlapped the exclusive external developer")
            self.assertIsNone(self.read_delivery(next_check)["validation"])

            self.releases[remote].set()
            remote_worker.join(5)
            self.assertFalse(remote_worker.is_alive())
            self.assertEqual(self.read_delivery(remote)["workflow"]["status"], "blocked")
            for _ in range(5):
                if not dispatch.tick():
                    break
            passed, = self.read_delivery(next_check)["validation"]
            self.assertEqual((passed["commit"], passed["passed"]), (next_commit, True))


if __name__ == "__main__":
    unittest.main()
