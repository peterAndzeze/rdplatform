"""Only live project knowledge and attested Git statements can back an inference."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from rdplatform import access, ambiguity_context as context, maintenance, spring_service
from rdplatform.domain import PlatformError
from rdplatform.platform import Platform
from tests import assistance_project as services, test_team_rules as rules
from tests.spring_scenario import SOURCE
from tests.transaction_delivery_live import OWNER
from tests.workspace_cleanup import cleanup_workspace


def collect(app, actor, rid, **options):
    with app.store.transaction(write=False) as db:
        state = app.store.load(db, actor.workspace)
        req = state["requirements"][rid]
        version = req["revisions"][-1]
        before = deepcopy(state)
        repos = [r["name"] for r in state["projects"][req["project"]]["repos"]]
        rows = context.collect(app, db, state, actor, req, version, options.get("repos", repos))
        assert before == state
        return rows, state, req, version


class ProjectSources(unittest.TestCase):
    def setUp(self):
        case = rules.RuleTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.setup_rules()
        case.decide("new")
        case.share(1, rules=rules.NEW + "\n退款时限为24小时。", decisions="token=should-not-be-shared")
        self.rid = case.create(case.src, "私有订单", "按原退款时限受理。")["requirement"]
        self.case = case

    def test_scope_ignores_receipts_but_follows_rule_revisions(self):
        case = self.case
        rows, state, req, rev = collect(case.app, case.owner, self.rid)
        self.assertTrue(any(r["kind"] == "decision" and r["text"] == rules.NEW for r in rows), rows)
        self.assertTrue(any(r["kind"] == "knowledge" and "24小时" in r["text"] for r in rows))
        for marker in (rules.OLD, "should-not-be-shared", case.dst):
            self.assertNotIn(marker, str(rows))
        digest = context.scope(state, req, rev)
        history = f'{case.source["requirement"]}/2'
        state["team_outputs"][history]["qa"] = [dict(fields={"note":"changed"})]
        state["runs"]["tmp"] = {"workflow":{"receipt": True}}
        state.setdefault("team_archive", {}).setdefault(history, {})["qa"] = ["a new receipt"]
        state["projects"][case.dst]["repos"][0]["baseline"] = "3"*40
        self.assertEqual(context.scope(state, req, rev), digest)
        state["team_outputs"][history]["product"][-1]["fields"]["rules"] = "退款时限为48小时。"
        self.assertNotEqual(context.scope(state, req, rev), digest)
        case.base = case.source
        case.decide("old")
        refreshed, *rest = collect(case.app, case.owner, self.rid)
        self.assertNotEqual(context.scope(*rest), digest)
        self.assertNotIn("24小时", str(refreshed))
        self.assertNotIn(rules.NEW, str(refreshed))

    def test_no_partial_repo_actor_or_lateral_access(self):
        case = self.case
        case.key = case.src
        case.grant(case.writer, repos=["order"])
        with self.assertRaises(PlatformError):
            collect(case.app, case.writer, self.rid, repos=["order"])
        with self.assertRaises(PlatformError):
            collect(case.app, case.owner, self.rid, repos=["order", "stock", "foreign"])
        target = case.create(case.dst, "私有订单", "按原退款时限受理。")["requirement"]
        self.assertEqual(collect(case.app, case.recipient, target)[0], [])

    def test_shared_examples_quotations_and_fences_are_not_authority(self):
        case = self.case
        case.base = case.source
        case.share(1, rules=rules.NEW + "\n> 退款时限为3小时。\n~~~\n退款时限为4小时。\n~~~\n# 示例\n退款时限为5小时。")
        rows, *_ = collect(case.app, case.owner, self.rid)
        self.assertFalse(any("退款时限" in row["text"] for row in rows))
        self.assertIn(rules.NEW, str(rows))

    def test_repeated_adopted_notes_from_different_lines_supply_one_decision(self):
        case = self.case
        origin = case.create(case.src, "单独售后", "# 业务规则\n- 允许部分退货\n- 订单号必填")
        sheet = case.do("preview_requirement_design", **origin)
        for item in sheet["items"]:
            sheet = case.do("review_requirement_item", **origin, item=item["id"], decision="adopted",
                            repos=["order"], expected_revision=sheet["revision"], note="退款时限为72小时。")
        current = case.create(case.src, "单独售后", "沿用历史时限。")
        rows, *_ = collect(case.app, case.owner, current["requirement"])
        notes = [r["text"] for r in rows if r["kind"] == "decision"]
        self.assertEqual(notes, ["退款时限为72小时。"])

    def test_trashed_restored_and_revoked_documents_require_new_evidence(self):
        case = self.case
        doc = case.do("save_document", title="产品规则", project=case.src, expected_version=0,
                      blocks=[dict(type="paragraph", text=rules.NEW)])
        _, state, req, rev = collect(case.app, case.owner, self.rid)
        key = f'{case.source["requirement"]}/2'
        with case.app.store.transaction(write=False) as db:
            reviewer = access.subject(db, state, case.writer, case.src)
        # Bind a historical decision to the real document only in this isolated in-memory projection.
        state.setdefault("document_links", {})[key] = dict(document=doc["id"], version=doc["version"],
                                                          check_subject=reviewer, facts=[], check={"revision":1})

        def scan():
            with case.app.store.transaction(write=False) as db:
                rows = context.collect(case.app, db, state, case.owner, req, rev, ["order", "stock"])
                return dict(context=rows)

        def current(value):
            with case.app.store.transaction(write=False) as db:
                return context.current(db, state, case.src, value)

        original = scan()
        self.assertTrue(original["context"] and current(original))
        case.do("trash_document", document=doc["id"], proof=case.do("get_document_library")["proof"])
        self.assertFalse(current(original))
        self.assertFalse(scan()["context"])
        case.do("restore_document", document=doc["id"], proof=case.do("get_document_library")["proof"])
        self.assertFalse(current(original))
        restored = scan()
        self.assertTrue(restored["context"] and current(restored))
        case.key = case.src
        case.grant(case.writer, repos=["stock"])
        case.grant(case.writer)
        with case.app.store.transaction(write=False) as db:
            state["access"] = case.app.store.load(db, case.owner.workspace)["access"]
        self.assertFalse(current(restored))
        self.assertFalse(scan()["context"])


class BaselineEvidence(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, temp)
        self.root = Path(temp.name)
        self.app = Platform(self.root / "data", **services.bindings(self.root))
        maintenance.register_bootstrap(self.app.store, [OWNER])
        self.pid = self.app.apply(OWNER, "create_project", dict(
            name="门店", mode="existing", repos=",".join(services.REPOS)))["id"]
        self.rid = self.app.apply(OWNER, "create_requirement", dict(
            title="部分取消", project=self.pid, source=SOURCE))["id"]
        self.app.apply(OWNER, "confirm", dict(requirement=self.rid, version=1))

    def test_attested_code_is_pinned_to_git_not_a_dirty_worktree(self):
        path = self.root / "coupon" / spring_service.PATH
        original = path.read_text()
        path.write_text("token=should-not-be-shared")
        with patch.dict("os.environ", AI_RD_SPRING_TRUST_JSON=services.attested(self.pid)):
            rows, state, req, rev = collect(self.app, OWNER, self.rid)
        row, = [x for x in rows if x["kind"] == "code" and "补发" in x["text"]]
        self.assertEqual((row["repo"], row["path"]), ("coupon", spring_service.PATH))
        self.assertIn("cancelled_at < expires_at", original.splitlines()[row["line"]-1])
        self.assertIn("publish", row["label"])
        self.assertNotIn("cancelled_at", str(rows))
        self.assertNotIn("should-not-be-shared", str(rows))
        repos = state["projects"][self.pid]["repos"]
        self.assertEqual(row["commit"], repos[-1]["baseline"])
        digest = context.scope(state, req, rev)
        repos[0]["baseline"] = "8"*40
        self.assertNotEqual(digest, context.scope(state, req, rev))

    def test_untrusted_versions_ignored_even_if_just_the_controller_changed(self):
        catalog = json.loads(services.attested(self.pid))
        for pins in catalog[f"lab/{self.pid}/coupon"]:
            pins["pom.xml"] = "a"*64
        with patch.dict("os.environ", AI_RD_SPRING_TRUST_JSON=json.dumps(catalog)):
            rows, *_ = collect(self.app, OWNER, self.rid)
        self.assertEqual({x["repo"] for x in rows}, {"refund", "stock"})
        self.assertTrue(any("随机" in x["text"] for x in rows))

    def test_expiry_evidence_requires_the_live_sql_predicate_and_guard(self):
        source = services.source("coupon", spring_service.healthy())

        def rows(text):
            return [s for _, _, s in context._signals(text) if "补发" in s]

        self.assertTrue(rows(source.replace("cancelled_at < expires_at", "cancelled_at<expires_at")))
        self.assertFalse(rows(source.replace("cancelled_at < expires_at", "cancelled_at <= expires_at")))
        self.assertFalse(rows(source.replace("if (eligible", "// if (eligible")))
        self.assertFalse(rows(source.replace("if (restored)", "if (!restored)")))
