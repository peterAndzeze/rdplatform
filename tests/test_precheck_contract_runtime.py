"""Check optional guarded protocol registration without actual model or service calls."""

import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch

from rdplatform import development, precheck_contract_guard, precheck_profiles, server
from rdplatform.domain import PlatformError
from tests.test_precheck_profiles import FILES, MODEL, PATCH, REQUIREMENT as FIXTURE_REQUIREMENT


BASE = "1" * 40
REQUIREMENT = {**FIXTURE_REQUIREMENT, "precheck_feedback": {**FIXTURE_REQUIREMENT["precheck_feedback"], "base": BASE}}
LEGACY_BASE = "4000ff2154159d8284492b4d533ae584155730e43be6df34f72088dd15d5e5f2"
LEGACY_STRUCTURED = "a0343a6c49dfc88c940b3624d721bdb988ba1f59d8b8588e572c3397ed05c788"
FLAG = "--precheck-contract-guard"


class ContractRuntimeTests(unittest.TestCase):
    def start(self, *flags):
        with patch.object(sys, "argv", ["rdplatform.server", "--scenario", *flags]), \
             patch.object(server, "Platform") as constructor, redirect_stdout(io.StringIO()):
            constructor.return_value.start_scenario.return_value = {
                "runs": {"req-042-v2": {"status": "released", "model_history": [], "tests": [],
                                        "release": {"status": "verified", "flag_open": True}}},
                "evolution": {"status": "review", "evaluation": {"candidate_passed": 1}},
            }
            server.main()
        return constructor.call_args.kwargs.get("precheck_strategies", {})

    def test_optional_startup_keeps_existing_legacy_pin_and_registers_distinct_candidate(self):
        self.assertEqual(self.start(), {})
        legacy = self.start("--precheck-evaluation")
        enabled = self.start("--precheck-evaluation", FLAG)
        self.assertEqual(enabled.keys(), {*legacy, precheck_contract_guard.STRATEGY})
        self.assertEqual({key: enabled[key] for key in legacy}, legacy)
        self.assertEqual(legacy["structured-v2"][0], LEGACY_STRUCTURED)
        manifest = development.Development(None, {}, precheck_strategies=enabled).precheck_manifest
        self.assertEqual(manifest["baseline"], LEGACY_BASE)
        digest = manifest[precheck_contract_guard.STRATEGY]
        self.assertRegex(digest, r"^[a-f0-9]{64}$")
        self.assertNotIn(digest, (LEGACY_BASE, LEGACY_STRUCTURED))

    def test_explicit_guard_flag_requires_existing_evaluation_opt_in(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as failure:
            self.start(FLAG)
        self.assertEqual(failure.exception.code, 2)

    def test_installed_strategy_labels_supported_guard_and_preserves_ordinary_fallback(self):
        from rdplatform import precheck_contract_runtime as runtime

        verify, authorize = Mock(), Mock()
        with patch.object(precheck_contract_guard, "propose", return_value=(PATCH, {"request": "guarded"})) as guarded, \
             patch.object(development, "propose", return_value=(PATCH, {"request": "ordinary"})) as ordinary:
            result, receipt = runtime.propose(MODEL, REQUIREMENT, BASE, FILES, authorize=authorize,
                                              max_tokens=740, verify=verify)
            self.assertEqual((result, receipt), (PATCH, {"request": "guarded", "precheck_strategy": runtime.STRATEGY}))
            guarded.assert_called_once_with(MODEL, REQUIREMENT, BASE, FILES,
                                            authorize=authorize, max_tokens=740, verify=verify)
            ordinary.assert_not_called()

            wider = {**FILES, "details.txt": "Other authorized source"}
            result, receipt = runtime.propose(MODEL, REQUIREMENT, BASE, wider, authorize=authorize,
                                              max_tokens=740, verify=verify)
            self.assertEqual((result, receipt), (PATCH, {"request": "ordinary", "precheck_strategy": "baseline"}))
            ordinary.assert_called_once_with(MODEL, REQUIREMENT, BASE, wider, authorize=authorize)
            self.assertEqual(guarded.call_count, 1)
            verify.assert_not_called()

    def test_comparisons_never_fall_back_on_wider_or_uninstalled_input(self):
        from rdplatform import precheck_contract_runtime as runtime

        self.assertEqual(precheck_profiles.STRUCTURED, "structured-v2")
        path = next(iter(FILES))
        point = {"paths": [path], "draft": "d" * 40, "requirement": "REQ-01", "version": 1}
        revision = {"number": 1, "source": "Retain existing boundary behavior"}
        state = {"requirements": {"REQ-01": {"revisions": [revision]}}}
        binding = object()
        tracked = Mock()
        tracked.original_file.return_value = ("100644", FILES[path].encode())
        platform = SimpleNamespace(development=SimpleNamespace(precheck_strategies=runtime.builtin()), tracked=tracked)
        runtime.require_frozen_scope(platform, binding, point, runtime.STRATEGY, state=state)
        tracked.original_file.assert_called_once_with(binding, point["draft"], path, maximum=16000, local_only=True)
        tracked.reset_mock()

        with self.assertRaises(PlatformError):
            runtime.require_frozen_scope(platform, binding, {**point, "paths": [path, "details.txt"]}, runtime.STRATEGY,
                                         state=state)
        revision["source"] = "For records whose `input` is `git_archive`, `elapsed_ms` is required."
        with self.assertRaisesRegex(PlatformError, "旧回执"):
            runtime.require_frozen_scope(platform, binding, point, runtime.STRATEGY, state=state)
        tracked.original_file.assert_not_called()
        platform.development.precheck_strategies = {runtime.STRATEGY: ("a" * 64, Mock())}
        with self.assertRaises(PlatformError):
            runtime.require_frozen_scope(platform, binding, point, runtime.STRATEGY, state=state)
        tracked.original_file.assert_not_called()
