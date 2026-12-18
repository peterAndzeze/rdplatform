import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from rdplatform import development, maintenance
from rdplatform.domain import Actor, PlatformError, project, seed
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import RepoBinding


class ManagedTemplateDeliveryTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.actor = Actor("Owner", "engineering", "owner")
        external = GitWorkspace(self.root / "fixtures")
        external.ensure(self.actor.workspace, "orders")
        self.external = external.directory(self.actor.workspace, "orders")
        self.bindings = {(self.actor.workspace, "orders"): RepoBinding(self.external, ())}
        self.platform = Platform(self.root / "state", tracked_repos=self.bindings)

    def action(self, operation, **payload):
        return self.platform.apply(self.actor, operation, payload)

    def start(self, parent, **payload):
        req = self.action("create_requirement", project=parent["id"], title="模板服务交付", source="# 验收\n固定服务契约")
        self.action("confirm", requirement=req["id"], version=1)
        return self.action("start_delivery", requirement=req["id"], version=1, **payload)

    def test_managed_start_and_restart_bind_project_repository_not_the_global_alias(self):
        left = self.action("create_project", name="左侧模板", mode="new", repos="orders,audit")
        right = self.action("create_project", name="右侧模板", mode="new", repos="orders")
        first = self.start(left)
        second = self.start(right)
        self.assertEqual([task["repo"] for task in first["tasks"]], ["orders", "audit"])
        self.assertNotEqual(first["tasks"][0]["managed_repo"], second["tasks"][0]["managed_repo"])
        with self.assertRaises(PlatformError):
            self.start(right, managed_repo=first["tasks"][0]["managed_repo"])
        self.platform = Platform(self.root / "state", tracked_repos=self.bindings)
        view = self.platform.view(self.actor)
        self.assertTrue(view["projects"][left["id"]]["delivery_repositories_accessible"])
        self.assertEqual([item["binding_status"] for item in view["projects"][left["id"]]["repos"]], ["托管 Git 已绑定"] * 2)
        first, second = [view["runs"][item["key"]] for item in (first, second)]
        first_orders = self.platform.tracked.binding_for_task(self.actor.workspace, first["tasks"][0])
        second_orders = self.platform.tracked.binding_for_task(self.actor.workspace, second["tasks"][0])
        self.assertNotEqual(first_orders.path, second_orders.path)
        self.assertNotEqual(first_orders.path, self.external)
        self.assertEqual(self.platform.tracked._repository(self.actor.workspace, "orders").path, self.external)
        with self.assertRaises(PlatformError):
            self.platform.tracked.binding_for_task(self.actor.workspace, {**first["tasks"][0], "repo": "audit"})

    def test_development_scopes_keep_only_frozen_repositories_and_dependencies(self):
        left = self.action("create_project", name="两个托管仓库", mode="new", repos="orders,audit")
        right = self.action("create_project", name="相同别名的另一项目", mode="new", repos="orders")
        first, second = self.start(left), self.start(right)
        workspace = self.actor.workspace
        tracked = self.platform.tracked
        self.platform.models["fixture"] = {"id": "fixture", "model": "fixture", "label": "Fixture model",
                                           "provider": "local", "base_url": "http://127.0.0.1:12345/v1",
                                           "workspaces": [workspace]}
        configuration = self.platform.development.configure(workspace, first, {
            "development_model": "fixture", "source_paths": "orders:service.py\naudit:service.py",
            "dependencies": "orders:audit",
        }, preview=True)
        self.assertEqual(configuration["integration"]["repo"], "audit")
        self.assertIs(self.platform.development.tracked, tracked)
        old_orders = first["tasks"][0].copy()
        audit = first["tasks"][1]
        nested = tracked.scoped_for_development(workspace, first["tasks"])
        parallel = tracked.scoped_for_development(workspace, second["tasks"])
        first["tasks"][0]["managed_repo"] = second["tasks"][0]["managed_repo"]
        self.assertEqual(nested._repository(workspace, "orders").managed_repo, old_orders["managed_repo"])
        self.assertEqual(parallel._repository(workspace, "orders").managed_repo, second["tasks"][0]["managed_repo"])
        self.assertEqual(tracked._repository(workspace, "orders").path, self.external)
        for scoped, namespace, target in (
                (nested, "other-space", old_orders), (parallel, workspace, audit), (nested, workspace, first["tasks"][0])):
            with self.subTest(namespace=namespace, repo=target["repo"]), self.assertRaises(PlatformError):
                scoped.binding_for_task(namespace, target)
        with self.assertRaises(PlatformError):
            parallel.scoped_for_development(workspace, [audit])
        with patch.object(nested, "check_snapshot", return_value=(0, "fixture", 0)) as checked:
            self.assertEqual(nested.check_candidate(workspace, "orders", old_orders["base"], {"audit": audit["base"]}, ())[0], 0)
            self.assertIsNotNone(checked.call_args.kwargs.get("manifest"))
            with self.assertRaises(PlatformError):
                parallel.check_candidate(workspace, "orders", second["tasks"][0]["base"], {"audit": audit["base"]}, ())
        with nested.group_snapshot(workspace, {"orders": old_orders["base"]}) as root:
            self.assertIn(old_orders["managed_repo"], (root / "orders" / "contract.txt").read_text())

    def test_local_proposals_keep_common_and_acceptance_sections_but_not_other_repo_sections(self):
        project = self.action("create_project", name="两仓需求", mode="new", repos="orders,audit")
        run = self.start(project)
        shared = "# 共用规则\n保持接口版本不变。\n"
        order = "\n## orders 仓\n补齐订单记录。\n### 订单实现\n保留兼容字段。\n"
        audit = "\n## audit 仓库\n记录核对结果。\n"
        acceptance = "\n## AC-01 验收\n两个仓库互通。\n"
        source = shared + order + audit + acceptance
        requirement = {"source": source, "checked_dependencies": {"audit": {"commit": "fixed-audit"}},
                       "delivery_repositories": ["orders", "audit"]}
        original = self.platform.development.tracked
        local = {"provider": "local", "base_url": "http://127.0.0.1:12345/v1"}
        external = {"provider": "chat", "base_url": "https://model.example.invalid/v1"}
        files = {"service.py": "fixture code"}
        authorizer = object()
        sent = []

        def model_stub(model, current, base, proposed_files, **options):
            if model is local:
                current = development._local_requirement(current)
            sent.append((current, base, proposed_files, options))

        self.platform.development.propose = model_stub

        def execute(scoped, workspace, snapshot, lock_fds, is_current, **options):
            for model, alias in ((local, "orders"), (local, "audit"), (external, "orders")):
                scoped.propose(model, {**requirement, "repository": alias}, "base", files, authorize=authorizer)
            unscoped = "## orders 的变更示例\n遵循共同约定。\n"
            scoped.propose(local, {**requirement, "source": unscoped, "repository": "orders"}, "base", files)
            fenced = "~~~text\n## orders 仓\n这只是标题格式示例。\n~~~\n"
            scoped.propose(local, {**requirement, "source": fenced, "repository": "audit"}, "base", files)

        with patch.object(development.Development, "execute", autospec=True, side_effect=execute):
            self.platform.development.execute(self.actor.workspace, run, ())
        order_source, audit_source, external_source, unscoped_source, fenced_source = [entry[0]["source"] for entry in sent]
        for rendered in (order_source, audit_source):
            self.assertIn(shared, rendered)
            self.assertIn("## AC-01 验收", rendered)
            self.assertIn("两个仓库互通。", rendered)
        self.assertIn("补齐订单记录", order_source)
        self.assertNotIn("记录核对结果", order_source)
        self.assertIn("记录核对结果", audit_source)
        self.assertNotIn("补齐订单记录", audit_source)
        self.assertEqual(external_source, source)
        self.assertEqual(unscoped_source, "## orders 的变更示例\n遵循共同约定。\n")
        self.assertEqual(fenced_source, "~~~text\n## orders 仓\n这只是标题格式示例。\n~~~\n")
        for current, base, proposed_files, options in sent[:3]:
            self.assertIs(current["checked_dependencies"], requirement["checked_dependencies"])
            self.assertEqual((base, proposed_files, options), ("base", files, {"authorize": authorizer}))
        self.assertEqual(requirement["source"], source)
        self.assertIs(self.platform.development.tracked, original)
        self.assertIs(self.platform.development.propose, model_stub)

    def test_managed_checks_are_fixed_and_use_all_scoped_logical_aliases(self):
        parent = self.action("create_project", name="受管联调", mode="new", repos="orders,audit")
        run = self.start(parent)
        workspace, tasks = self.actor.workspace, run["tasks"]
        targets = {task["repo"]: self.platform.tracked.binding_for_task(workspace, task) for task in tasks}
        self.assertTrue(all("check_service.py" in item.protected_paths for item in targets.values()))
        self.assertTrue(all("check_integration.py" in item.protected_paths for item in targets.values()))
        tracked = self.platform.tracked
        with patch.object(tracked, "binding_for_task", wraps=tracked.binding_for_task) as lookup:
            config = tracked.integration_config(workspace, reversed(tasks))
        self.assertEqual(lookup.call_count, len(tasks))
        # Never share the verified input across checks, roles or revocations.
        with patch.object(tracked, "binding_for_task", side_effect=PlatformError("已撤权")):
            with self.assertRaisesRegex(PlatformError, "已撤权"):
                tracked.integration_config(workspace, tasks)
        self.assertEqual((config["repo"], config["script"]), ("audit", "check_integration.py"))
        commits = {task["repo"]: task["base"] for task in tasks}
        with self.platform.tracked.group_snapshot(workspace, commits, tasks=tasks) as root:
            for repo in commits:
                self.assertIn("def build_record", (root / repo / "service.py").read_text())
        path = targets["orders"].path
        (path / "check_service.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
        GitWorkspace.git(path, "add", "check_service.py")
        GitWorkspace.git(path, "commit", "-m", "Alter the protected check")
        changed = GitWorkspace.git(path, "rev-parse", "HEAD").stdout.strip()
        with self.assertRaisesRegex(PlatformError, "受保护"):
            self.platform.tracked.check_candidate(workspace, "orders", changed, {}, (), tasks=tasks)

    def test_candidate_checks_overlap_but_a_bad_second_repository_publishes_nothing(self):
        parent = self.action("create_project", name="并行提交核验", mode="new", repos="orders,audit")
        run = self.start(parent)
        checkout = self.platform.tracked
        receipts, paths = [], []
        for task in run["tasks"]:
            path = checkout.binding_for_task(self.actor.workspace, task).path
            paths.append(path)
            tree = GitWorkspace.git(path, "rev-parse", "HEAD^{tree}").stdout.strip()
            commit = GitWorkspace.git(path, "commit-tree", tree, "-p", task["base"], "-m", "Candidate").stdout.strip()
            receipts.append({"repo": task["repo"], "base": task["base"], "commit": commit, "check": {"returncode": 0}})
        receipts[1]["check"]["returncode"] = 1
        barrier = Barrier(2, timeout=3)
        resolve = checkout.binding_for_task

        def concurrent_check(workspace, task):
            binding = resolve(workspace, task)
            barrier.wait()
            return binding

        with self.platform.store.transaction(write=False) as db:
            state = self.platform.store.load(db, self.actor.workspace)
        with patch.object(checkout, "binding_for_task", side_effect=concurrent_check):
            with self.assertRaisesRegex(PlatformError, "候选提交"):
                checkout.record_candidates(state, run, receipts)
        self.assertTrue(all(not task["change"] for task in run["tasks"]))
        for path in paths:
            self.assertEqual(GitWorkspace.git(path, "for-each-ref", "refs/ai-rd/").stdout, "")

    def test_contract_reads_are_batched_and_revalidate_the_next_baseline(self):
        parent = self.action("create_project", name="双仓快检", mode="new", repos="orders")
        task, = self.start(parent)["tasks"]
        resolve = self.platform.tracked.binding_for_task
        with patch.object(GitWorkspace, "git", wraps=GitWorkspace.git) as git:
            binding = resolve(self.actor.workspace, task)
        self.assertTrue(binding.test_command)
        # Bound process launches for a main-branch binding, including the root and ref checks.
        self.assertLessEqual(git.call_count, 4)
        path = binding.path
        for filename in ("check_service.py", "check_integration.py", "contract.txt"):
            source = path / filename
            old = source.read_bytes()
            source.write_bytes(old[:-1] + b"!")
            GitWorkspace.git(path, "commit", "-am", "Change protected input without changing its size")
            changed = GitWorkspace.git(path, "rev-parse", "HEAD").stdout.strip()
            with self.assertRaises(PlatformError):
                resolve(self.actor.workspace, {**task, "base": changed})
            source.write_bytes(old)
            GitWorkspace.git(path, "commit", "-am", "Restore protected input")

    def test_legacy_baseline_starts_but_retains_truthful_missing_checks(self):
        identifier, logical = "P-AABBCCDD", "orders"
        managed = "p-aabbccdd-orders-1c168adb00"
        self.assertEqual(GitWorkspace.managed_key(identifier, logical), managed)
        base = self.platform.git.ensure(self.actor.workspace, managed)
        legacy = project("旧模板", "new", (logical,), identifier)
        legacy["repos"][0]["baseline"] = base
        with self.platform.store.transaction() as db:
            state = seed(self.actor.workspace)
            state["projects"][identifier] = legacy
            self.platform.store.save(db, self.actor.workspace, state)
        run = self.start(legacy)
        task, = run["tasks"]
        self.assertEqual((task["base"], task["managed_repo"]), (base, managed))
        self.assertFalse(self.platform.tracked.binding_for_task(self.actor.workspace, task).test_command)
        self.assertEqual(self.platform.git.branch_commit(self.actor.workspace, managed, "main"), base)

    def test_zero_exit_does_not_replace_completion_of_protected_checks(self):
        parent = self.action("create_project", name="检查完成性", mode="new", repos="audit,orders")
        run = self.start(parent)
        workspace, tasks = self.actor.workspace, run["tasks"]
        binding = self.platform.tracked.binding_for_task(workspace, tasks[0])
        with self.platform.tracked.snapshot(binding, tasks[0]["base"]) as root:
            code, _, _ = self.platform.tracked.check_snapshot(binding, root, ())
            self.assertEqual(code, 0)
        (binding.path / "service.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
        GitWorkspace.git(binding.path, "add", "service.py")
        GitWorkspace.git(binding.path, "commit", "-m", "Exit before the contract is exercised")
        candidate = GitWorkspace.git(binding.path, "rev-parse", "HEAD").stdout.strip()
        with self.platform.tracked.snapshot(binding, candidate) as root:
            code, output, _ = self.platform.tracked.check_snapshot(binding, root, ())
            self.assertNotEqual(code, 0)
            self.assertIn("did not return its result", output)
        commits = {"audit": candidate, "orders": tasks[1]["base"]}
        with self.platform.tracked.group_snapshot(workspace, commits, group="managed-fixture", tasks=tasks) as root:
            result = subprocess.run([sys.executable, "-I", "-B", str(root / "audit" / "check_integration.py"),
                                     str(root / "manifest.json")], capture_output=True, text=True, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("did not return its result", result.stderr)

    def test_partial_project_scope_marks_full_launch_unavailable(self):
        parent = self.action("create_project", name="部分授权", mode="new", repos="orders,audit")
        editor = Actor("Editor", self.actor.workspace, "editor", "editor")
        maintenance.register_bootstrap(self.platform.store, (self.actor, editor))
        self.action("set_access_grant", project=parent["id"], kind="member", subject=editor.identity,
                    repos=["orders"], environments={"test": ["read"]})
        view = self.platform.view(editor)["projects"][parent["id"]]
        self.assertFalse(view["delivery_repositories_accessible"])
        self.assertEqual([item["name"] for item in view["repos"]], ["orders"])
