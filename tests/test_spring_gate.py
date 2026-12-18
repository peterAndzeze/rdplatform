from contextlib import nullcontext
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4
from rdplatform import acceptance_reviews, business_gates, spring_cases, spring_sandbox
from rdplatform.domain import PlatformError
from tests.test_transaction_cases import MODEL, REPOS, RAW, reply
from tests.spring_scenario import SOURCE


def sample():
    return {k: dict(v, faults=v["faults"]+["restart"]) for k,v in RAW.items()}


def generated():
    with patch("rdplatform.model_transport.chat", return_value=reply(sample())):
        return spring_cases.generate(MODEL, SOURCE, REPOS, nullcontext)[0]


class SpringGate(TestCase):
    def test_fifth_fault_is_explicit_required_and_sealed(self):
        self.assertIs(acceptance_reviews.adapter(SOURCE), spring_cases)
        for example in ("> ## Spring Boot 事务验收", "示例 Spring Boot 事务验收", "~~~\n## Spring Boot 事务验收\n~~~"):
            self.assertFalse(spring_cases.declared(example))
        with patch("rdplatform.model_transport.chat", return_value=reply(RAW)), self.assertRaises(PlatformError):
            spring_cases.generate(MODEL, SOURCE, REPOS, nullcontext)
        cases = generated()
        self.assertEqual(len(cases), 15)
        self.assertEqual([c['fault'] for c in cases], list(spring_sandbox.FAULTS)*3)
        for alternate in [cases[:-1], cases[:4]+cases[5:], cases[::-1]]:
            with self.assertRaises(PlatformError):
                spring_cases.validate(SOURCE, REPOS, alternate)
        with patch("rdplatform.model_transport.chat") as send, self.assertRaises(PlatformError):
            spring_cases.generate(dict(MODEL, provider="openai", runtime="external"), SOURCE, REPOS, nullcontext)
        send.assert_not_called()

    def test_restart_requires_pending_before_crash_and_an_independent_new_process(self):
        case = generated()[4]
        self.assertEqual(case["fault"], "restart")
        e = dict(local_count=1, external_count=1, local_total=1200, external_total=1200, attempts=1,
                 rolled_back=False, timed_out=False, control_passed=True, intermediate_local=1, intermediate_external=0,
                 intermediate_pending=1, requests=1, acknowledged=1, operation_id=str(uuid4()), pending=0, restarts=1,
                 database="MySQL", runtime="Spring Boot", sandbox="MockWebServer", process_before=202, process_after=203)
        row = spring_sandbox.result(case, e)
        self.assertTrue(row["passed"])
        for change in [dict(process_after=202), dict(restarts=True), dict(restarts=0), dict(intermediate_pending=0),
                       dict(local_total=2400), dict(external_count=0), dict(pending=1), dict(control_passed=False)]:
            self.assertFalse(spring_sandbox.validate_evidence(case, dict(row, evidence=e|change)))
        missed = spring_sandbox.result(case, dict(e, attempts=0, external_count=0, external_total=0, pending=1, acknowledged=0))
        self.assertFalse(missed["passed"])
        self.assertTrue(spring_sandbox.validate_evidence(case, missed))

    def test_cross_repository_request_cannot_be_spliced(self):
        cases = generated()
        ids = {f:str(uuid4()) for f in spring_sandbox.FAULTS}
        results = [dict(repo=c["repo"], evidence=dict(operation_id=ids[c["fault"]])) for c in cases]
        self.assertTrue(business_gates.same_transactions(cases, results, spring_sandbox.FAULTS))
        results[4]["evidence"]["operation_id"] = str(uuid4())
        self.assertFalse(business_gates.same_transactions(cases, results, spring_sandbox.FAULTS))

    def test_noop_or_out_of_scope_patch_never_becomes_a_commit(self):
        from rdplatform import development, spring_service
        rows = generated()[:5]
        path = spring_service.PATH
        files = {path: spring_service.damaged("stable")}
        old, change = spring_service.repair_alternatives()["stable"]
        req = dict(repository="refund", approved_cases=rows)
        for choice in ["unsafe_duplicate_effect", old, change+"\n// unapproved", None]:
            with patch("rdplatform.model_transport.chat", return_value=reply({"stable":choice})):
                with self.assertRaises(development.RepairPatchError):
                    spring_cases.propose(MODEL, req, files, nullcontext)
        with patch("rdplatform.model_transport.chat", return_value=reply({"stable":"reuse_business_key"})) as call:
            with self.assertRaises(PlatformError):
                spring_cases.propose(MODEL, req, files|{"pom.xml":"secret"}, nullcontext)
            call.assert_not_called()
            proposal, _ = spring_cases.propose(MODEL, req, files, nullcontext)
        self.assertEqual(proposal, dict(edits=[dict(path=path, old=old, new=change)]))

    def test_wrong_script_and_withdrawn_permission_stop_before_database_start(self):
        cases = generated()
        plan = dict(profile=spring_cases.PROFILE, cases=cases, blocked="", script_sha256=spring_cases.SCRIPT)
        def deny():
            raise PlatformError("withdrawn", 403)
        with patch("rdplatform.spring_database.instance") as start:
            with self.assertRaises(PlatformError):
                spring_sandbox.execute(".", dict(plan, script_sha256="0"*64), lambda: None)
            with self.assertRaisesRegex(PlatformError, "withdrawn"):
                spring_sandbox.execute(".", plan, deny)
            start.assert_not_called()

    def test_separate_service_and_restart_processes_cannot_be_replaced_by_one(self):
        rows = [dict(repo=repo, evidence=dict(process_before=i, process_after=i+10 if fault=="restart" else i))
                for i,repo in enumerate(REPOS, 1) for fault in spring_sandbox.FAULTS]
        self.assertTrue(spring_sandbox.independent_services(rows))
        rows[-1]["evidence"]["process_after"] = 11
        self.assertFalse(spring_sandbox.independent_services(rows))
        rows[-1]["evidence"]["process_after"] = 13
        rows[0]["evidence"].update(process_before=21, process_after=21)
        self.assertFalse(spring_sandbox.independent_services(rows))

    def test_sandbox_infrastructure_errors_are_separate_from_business_failures(self):
        from rdplatform import spring_service
        cases = generated()
        pins = spring_service.trust_digest({r:[] for r in REPOS})
        plan = dict(profile=spring_cases.PROFILE, cases=cases, blocked="", script_sha256=spring_cases.SCRIPT,
                    service_pins_sha256=pins)
        with patch("rdplatform.spring_service.checked_sources"), \
                patch("rdplatform.spring_database.instance", side_effect=OSError("private path")), \
                self.assertRaises(spring_sandbox.ProbeUnavailable) as result:
            spring_sandbox.execute(".", plan, lambda:None)
        self.assertIn("MySQL", str(result.exception))
        self.assertNotIn("private", str(result.exception))
