"""Offline verification of independent GitHub commit status receipts."""

from contextlib import nullcontext
from copy import deepcopy
from dataclasses import asdict, replace
from hashlib import sha256
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from rdplatform import remote_git, remote_pr
from rdplatform.domain import PlatformError


class RemoteStatusTests(unittest.TestCase):
    def setUp(self):
        self.required = {"context": "rdplatform/integration", "creator_id": 21}
        self.config = {"api_url": "https://api.github.com", "repository": "team/engine",
                       "branch_prefix": "candidate", "workflows": [], "required_status": self.required,
                       "git_authorization_env": "PUSH", "api_token_env": "TOKEN"}
        self.url = "https://github.com/team/engine.git"
        self.remote = remote_git._remote({"url": self.url, "branch": "main", "publication": self.config})
        self.publication = self.remote.publication
        self.tracked = Mock()
        self.tracked.binding_for_task.return_value.remote = self.remote
        self.commit, self.base = "a" * 40, "b" * 40
        self.tasks = [{"repo": "engine", "base": self.base, "change": {"commit": self.commit}}]
        self.target = {"repo": "engine", "repository": "team/engine", "base": self.base, "commit": self.commit,
                       "branch": f"candidate/dev/run/{self.commit}", "target": "main", "pull": 2}
        self.delivery = remote_pr.bundled("dev", "run", self.tasks, [self.target])
        self.policy = remote_pr.plan(self.tracked, "dev", self.tasks)
        repo = {"full_name": "team/engine"}
        self.pull = {"number": 2, "state": "open", "head": {"ref": self.target["branch"], "sha": self.commit, "repo": repo},
                     "base": {"ref": "main", "sha": self.base, "repo": repo}}
        self.status = {"id": 301, "creator": {"id": 21}, "context": self.required["context"], "state": "success"}
        self.page = {"sha": self.commit, "state": "success", "total_count": 1, "statuses": [self.status]}
        self.expected = {**self.required, "id": 301, "sha": self.commit, "state": "success"}

    def test_status_policy_is_exclusive_and_frozen_without_invalidating_actions(self):
        self.assertEqual(self.policy["engine"]["required_status"], self.required)
        self.assertEqual(self.policy["engine"]["workflows"], [])
        actions = {k: v for k, v in self.config.items() if k != "required_status"}
        action = remote_pr.configure({**actions, "workflows": [19]}, self.url, "main")
        legacy = asdict(action)
        legacy.pop("required_status")
        self.assertEqual(action.identity, sha256(json.dumps(legacy, sort_keys=True).encode()).hexdigest())
        modified = {**self.config, "required_status": {**self.required, "creator_id": 22}}
        self.assertNotEqual(remote_pr.configure(modified, self.url, "main").identity, self.publication.identity)
        invalid = [actions, {**self.config, "workflows": [19]}, {k: v for k, v in self.config.items() if k != "workflows"}]
        invalid += [{**self.config, "required_status": item} for item in
                    (None, {}, {**self.required, "extra": True}, {**self.required, "context": "\n"},
                     {**self.required, "creator_id": True}, {**self.required, "creator_id": 0})]
        for item in invalid:
            with self.subTest(policy=item), self.assertRaises(ValueError):
                remote_pr.configure(item, self.url, "main")
            with self.assertRaises(PlatformError):
                remote_pr._targets(self.delivery["group"], {"engine": {**item, "target": "main"}}, self.delivery)

    def check(self, page, *details, known=None):
        observations = []
        with patch.object(remote_pr, "_request", side_effect=[self.pull, page, *details]) as request:
            result = remote_pr.verify_ci(self.publication, self.target, lambda: None,
                                         observations=observations, known=known)
        self.assertEqual(observations, [])
        self.assertEqual(request.call_args_list[1].args[1], f"/commits/{self.commit}/status")
        if details:
            self.assertEqual(request.call_args_list[2].args[1], f"/commits/{self.commit}/statuses")
        return result

    def test_combined_result_or_exact_creator_lookup_only(self):
        self.assertEqual(self.check(self.page), self.expected)
        no_creator = {key: value for key, value in self.status.items() if key != "creator"}
        page = {**self.page, "statuses": [no_creator]}
        self.assertEqual(self.check(page, [self.status]), self.expected)
        for invalid in ([], [{}], [{**self.status, "state": "failure"}], [{**self.status, "creator": {"id": 22}}],
                        [{**self.status, "id": 302}, self.status], [{**self.status, "context": "other"}]):
            with self.subTest(details=invalid), self.assertRaises(PlatformError):
                self.check(page, invalid)

    def test_untrusted_creator_bad_scope_ambiguous_or_stale_status_cannot_pass(self):
        for mismatch in ({"sha": self.base}, {"repository": {"full_name": "org/other"}}, {"total_count": 2},
                         {"state": "unknown"}, {"statuses": [self.status, self.status], "total_count": 2}):
            with self.subTest(page=mismatch), self.assertRaises(PlatformError):
                self.check({**self.page, **mismatch})
        for mismatch in ({"creator": {"id": 22}}, {"creator": {"id": True}}, {"creator": None}, {"id": -1},
                         {"id": True}, {"id": "301"}, {"sha": self.base}, {"state": None}, {"context": "wrong"}):
            with self.subTest(status=mismatch), self.assertRaises(PlatformError):
                self.check({**self.page, "statuses": [{**self.status, **mismatch}]})
        with self.assertRaisesRegex(remote_pr.CIPending, "较早"):
            self.check(self.page, known={"status": {**self.expected, "id": 302}})

    def test_missing_or_pending_waits_failure_and_error_block(self):
        with self.assertRaises(remote_pr.CIPending):
            self.check({**self.page, "statuses": [], "total_count": 0, "state": "pending"})
        for state, error in (("pending", remote_pr.CIPending), ("failure", remote_pr.CIFailed), ("error", remote_pr.CIFailed)):
            with self.subTest(state=state), self.assertRaises(error):
                self.check({**self.page, "state": state, "statuses": [{**self.status, "state": state}]})

    def verify(self, **kwargs):
        with patch.object(remote_pr, "_request", side_effect=[self.pull, self.page]):
            return remote_pr.verify_bundle(self.tracked, "dev", "run", self.tasks, self.policy,
                                           self.delivery, lambda: None, **kwargs)

    def test_review_test_deployment_and_acceptance_are_bound_to_the_same_status_policy(self):
        review = self.verify(observations=[])
        self.assertEqual(review["repositories"], [{**self.target, "runs": [], "status": self.expected}])
        floor = remote_pr.ci_floor({"review": review})
        self.assertEqual(floor, {"engine": {"status": self.expected}})
        test = self.verify(observations=[], known=floor)
        run = {"commit_group": self.delivery["group"], "remote_delivery": self.delivery,
               "workflow": {"status": "completed", "development": {"remote_pr": self.policy},
                            "stages": [{"id": "review", "status": "completed", "remote_ci": review},
                                       {"id": "test", "status": "completed", "remote_ci": test}]}}
        evidence = remote_pr.deployment_evidence(run)
        release = {"group": self.delivery["group"], "remote_evidence": evidence,
                   "remote_preflight": self.verify(known=floor), "remote_acceptance": self.verify(known=floor)}
        self.assertEqual(len(remote_pr.deployment_verification(release, evidence)), 64)
        for change in ({"state": "failure"}, {"context": "other"}, {"creator_id": 22}, {"id": 300}, {"sha": self.base}):
            corrupted = deepcopy(release)
            corrupted["remote_acceptance"]["repositories"][0]["status"].update(change)
            with self.subTest(field=change), self.assertRaises(PlatformError):
                remote_pr.deployment_verification(corrupted, evidence)
        test["repositories"][0]["runs"] = [{"workflow_id": 19}]
        with self.assertRaises(PlatformError):
            remote_pr.deployment_evidence(run)
        test["repositories"][0]["runs"] = []
        del test["repositories"][0]["status"]
        with self.assertRaises(PlatformError):
            remote_pr.deployment_evidence(run)

    def test_actions_and_status_are_not_interchangeable(self):
        actions = replace(self.publication, workflows=(19,), required_status=None)
        with patch.object(remote_pr, "_request", side_effect=[self.pull, self.page]) as request:
            with self.assertRaises(PlatformError):
                remote_pr.verify_ci(actions, self.target, lambda: None)
            self.assertEqual(request.call_args.args[1], "/actions/workflows/19/runs")
        with self.assertRaises(PlatformError):
            self.check({"workflow_runs": []})
        with patch.object(remote_pr, "_request") as request:
            self.tracked.binding_for_task.return_value.remote = replace(self.remote, publication=actions)
            with self.assertRaisesRegex(PlatformError, "冻结"):
                remote_pr.verify_bundle(self.tracked, "dev", "run", self.tasks, self.policy, self.delivery, lambda: None)
            request.assert_not_called()

    def test_successful_actions_in_one_repository_cannot_replace_the_status_of_another(self):
        actions = replace(self.publication, repository="team/ui", workflows=(19,), required_status=None)
        other = replace(self.remote, url="https://github.com/team/ui.git", publication=actions)
        self.tracked.binding_for_task.side_effect = lambda _, task: SimpleNamespace(
            remote=self.remote if task["repo"] == "engine" else other)
        commit = "c" * 40
        tasks = [*self.tasks, {"repo": "ui", "base": self.base, "change": {"commit": commit}}]
        target = {**self.target, "repo": "ui", "repository": actions.repository, "commit": commit,
                  "branch": f"candidate/dev/run/{commit}", "pull": 3}
        policy = remote_pr.plan(self.tracked, "dev", tasks)
        delivery = remote_pr.bundled("dev", "run", tasks, [self.target, target])
        repo = {"full_name": actions.repository}
        pull = {"number": 3, "state": "open", "head": {"ref": target["branch"], "sha": commit, "repo": repo},
                "base": {"ref": "main", "sha": self.base, "repo": repo}}
        run = {"id": 41, "workflow_id": 19, "run_attempt": 1, "head_sha": commit, "head_branch": target["branch"],
               "status": "completed", "conclusion": "success", "event": "push", "repository": repo, "head_repository": repo}
        args = (self.tracked, "dev", "run", tasks, policy, delivery, lambda: None)
        failed = {**self.page, "state": "failure", "statuses": [{**self.status, "state": "failure"}]}
        observations = []
        with patch.object(remote_pr, "_request", side_effect=[self.pull, failed, pull, {"workflow_runs": [run]}]):
            with self.assertRaises(remote_pr.CIFailed):
                remote_pr.verify_bundle(*args, observations=observations)
        self.assertEqual([row["repo"] for row in observations], ["ui"])
        with patch.object(remote_pr, "_request", side_effect=[self.pull, self.page, pull, {"workflow_runs": [run]}]):
            checks = remote_pr.verify_bundle(*args, observations=[])
        targets = remote_pr._targets(delivery["group"], policy, delivery)
        remote_pr._require_ci_receipt(checks, delivery["group"], policy, targets)
        checks["repositories"][0] = {**self.target, "runs": checks["repositories"][1]["runs"]}
        with self.assertRaises(PlatformError):
            remote_pr._require_ci_receipt(checks, delivery["group"], policy, targets)

    def test_only_github_pr_is_draft_by_default(self):
        for host, draft in (("https://api.github.com", True), ("http://localhost:9000/api", None)):
            binding = SimpleNamespace(remote=replace(self.remote, publication=replace(self.publication, api_url=host)),
                                      path=None)
            result = {"base": self.base, "commit": self.commit, "check": {"returncode": 0}}
            with self.subTest(host=host), patch.object(remote_pr, "_request", side_effect=[[], self.pull]) as request, \
                    patch.object(remote_pr, "_read_ref", side_effect=[self.base, self.commit]), \
                    patch.object(remote_pr.GitWorkspace, "git", return_value=SimpleNamespace(stdout=self.base)):
                remote_pr.publish_repository(binding, "dev", "run", self.tasks[0], result, lambda: None,
                                             lambda *args: nullcontext())
                self.assertIs(request.call_args.kwargs["payload"].get("draft"), draft)
