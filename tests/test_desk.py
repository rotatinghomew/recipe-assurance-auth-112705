"""配方台身份保证与配方签领的回归测试。

测试直接对应项目资料中的纪律：
- 不把登录方声称的等级当本地权限，按本地 assurance_policy 重新解释；
- 因子用真实交互时刻，不用签发时间冒充；
- 不拼接不同交互/不同登录方的因子；
- 浏览权限有独立依据，不受强核验映射影响；
- 加强核验结果绑定主体/组织/应用/待办/用途，不能只按登录名接回；
- 更正只撤强核验依据，已发件留存并提示复核，不自动换认证方；
- 跨合作社信息隐藏，管理员可按来源追查。
"""

import copy
import unittest
from pathlib import Path

from fertdesk.desk import ISSUED, READY, REVIEW, WAITING, RecipeDesk
from fertdesk.directory import IdentityDirectory
from fertdesk.feeds import load_feeds
from fertdesk.methods import MethodRegistry
from fertdesk.policy import APP_AUDIENCE, AssuranceEngine, AssurancePolicy, parse_factors
from fertdesk.store import Store

ROOT = Path(__file__).resolve().parents[1]
FEEDS = ROOT / "feeds"
ADMINS = {"li-19": {"coop-cedar", "coop-olive"}, "li-20": {"coop-cedar"}}


def make_desk(extra_corrections_ingested=()):
    feeds = load_feeds(str(FEEDS))
    store = Store(":memory:")
    desk = RecipeDesk(feeds, store, admins=ADMINS)
    for row in extra_corrections_ingested:
        desk.ingest_correction(row, row["received"], "test-admin")
    return desk, feeds, store


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        self.feeds = load_feeds(str(FEEDS))
        self.directory = IdentityDirectory(self.feeds["identity"])

    def test_resolve_uses_issuer_subject_audience_org_and_validity(self):
        entry = self.directory.resolve("samlagri", "u19", "fert-lab", "coop-cedar", 20)
        self.assertEqual(entry.person, "li-19")
        self.assertEqual(entry.id, "id-a")
        # 同 subject 不同 issuer 是不同的人
        other = self.directory.resolve("north-oidc", "u19", "fert-lab", "coop-cedar", 20)
        self.assertEqual(other.person, "li-20")

    def test_resolve_respects_validity_window(self):
        # id-d 第 5 分钟才开始
        self.assertIsNone(
            self.directory.resolve("samlagri", "u19", "fert-lab", "coop-olive", 4)
        )
        self.assertEqual(
            self.directory.resolve("samlagri", "u19", "fert-lab", "coop-olive", 5).person,
            "li-19",
        )
        self.assertIsNone(
            self.directory.resolve("samlagri", "u19", "fert-lab", "coop-cedar", 101)
        )

    def test_resolve_rejects_wrong_audience(self):
        self.assertIsNone(
            self.directory.resolve("samlagri", "u19", "fert-other", "coop-cedar", 20)
        )

    def test_person_can_belong_to_two_cooperatives(self):
        self.assertEqual(
            self.directory.organizations_of("li-19", 20),
            {"coop-cedar", "coop-olive"},
        )


class MethodRegistryTests(unittest.TestCase):
    def setUp(self):
        self.feeds = load_feeds(str(FEEDS))

    def test_mapping_is_scoped_per_issuer(self):
        registry = MethodRegistry(self.feeds["methods"], [])
        self.assertEqual(
            registry.mapping_for("samlagri", "smartcard").recognized_factor,
            "possession",
        )
        # north-oidc 没有 smartcard 这个方法，不能套用 samlagri 的映射
        self.assertIsNone(registry.mapping_for("north-oidc", "smartcard"))

    def test_correction_only_counts_after_received(self):
        registry = MethodRegistry(self.feeds["methods"], self.feeds["corrections"])
        m6 = registry.mapping_for("north-oidc", "mobile")
        # t=42 时 co-1（received=50）尚不知晓，依据有效
        ok, _, _ = registry.is_strong_basis(m6, 39, known_at=42)
        self.assertTrue(ok)
        # t=50 受理后：交互时刻 39 >= 37，撤据
        ok, correction_id, code = registry.is_strong_basis(m6, 39, known_at=50)
        self.assertFalse(ok)
        self.assertEqual(correction_id, "co-1")
        self.assertEqual(code, "corrected_method")
        # 更正生效前的历史交互（auth_time < not_trusted_since）不受影响
        ok, _, _ = registry.is_strong_basis(m6, 36, known_at=50)
        self.assertTrue(ok)


class FactorParsingTests(unittest.TestCase):
    def test_parse_factors_keeps_real_interaction_minutes(self):
        self.assertEqual(
            parse_factors("smartcard@24,interact-pin@24"),
            [("smartcard", 24), ("interact-pin", 24)],
        )
        self.assertEqual(
            parse_factors("interact-pin@35,daily-mobile@9"),
            [("interact-pin", 35), ("daily-mobile", 9)],
        )


class BrowseAssuranceTests(unittest.TestCase):
    def test_browse_needs_only_current_organization_identity(self):
        desk, _, _ = make_desk()
        allowed = desk.browse("samlagri", "u19", "coop-cedar", 20)
        self.assertTrue(allowed["allowed"])
        self.assertEqual(allowed["person"], "li-19")

    def test_browse_independent_of_strong_factor_uncertainty(self):
        # 即便所有强核验方法都被更正，浏览仍然只依赖名录身份
        feeds = load_feeds(str(FEEDS))
        desk = RecipeDesk(feeds, Store(":memory:"), admins=ADMINS)
        for correction in feeds["corrections"]:
            desk.ingest_correction(correction, correction["received"], "admin")
        result = desk.browse("north-oidc", "u88", "coop-cedar", 55)
        self.assertTrue(result["allowed"])

    def test_browse_denied_without_directory_membership(self):
        desk, _, _ = make_desk()
        result = desk.browse("samlagri", "u19", "coop-olive", 2)
        self.assertFalse(result["allowed"])
        self.assertEqual(result["reason_codes"], ["no_current_organization_identity"])


class IssueEvaluationTests(unittest.TestCase):
    def test_rp1_blocked_at_36_s02_mixes_interactions_and_stale_factor(self):
        desk, feeds, _ = make_desk()
        rp1 = next(r for r in feeds["recipes"] if r["id"] == "rp-1")
        view = desk.evaluate_recipe(rp1, 36)
        self.assertEqual(view.status, WAITING)
        s02 = next(a for a in view.assessment["candidates"] if a["assertion"] == "s02")
        codes = set(s02["reason_codes"])
        self.assertIn("factors_not_same_interaction", codes)
        self.assertIn("factor_outside_max_age", codes)
        self.assertIn("factor_before_route_opened", codes)
        # 此时 co-2 尚未受理（received=53），daily-mobile 仍保有强核验资格，
        # 不能把未来的更正提前施加到当前判断
        self.assertNotIn("factor_not_strong_basis", codes)
        # 受理 co-2 后重判：co-2 明确 m3 自第 30 分钟起才撤据，s02 的
        # daily-mobile 交互在第 9 分钟，不受影响；更正不溯及生效前的交互。
        co2 = next(c for c in feeds["corrections"] if c["id"] == "co-2")
        desk.ingest_correction(co2, 53, "admin")
        view2 = desk.evaluate_recipe(
            rp1, 36, known_at=53
        )
        s02_after = next(
            a for a in view2.assessment["candidates"] if a["assertion"] == "s02"
        )
        mobile_factor = next(
            f for f in s02_after["factors"] if f["raw_method"] == "daily-mobile"
        )
        self.assertTrue(mobile_factor["strong_basis"])
        self.assertNotIn("factor_not_strong_basis", s02_after["reason_codes"])
        # 而第 30 分钟之后的 m3 交互会被撤据（直接核验映射规则）
        m3 = desk.registry.mapping_for("samlagri", "daily-mobile")
        ok, correction_id, _ = desk.registry.is_strong_basis(m3, 30, known_at=53)
        self.assertFalse(ok)
        self.assertEqual(correction_id, "co-2")
        # 指引里要告诉工作人员下一步去哪个登录方的哪条路由办理
        guidance = " ".join(view.next_steps)
        self.assertIn("samlagri", guidance)
        self.assertIn("north-oidc", guidance)
        self.assertIn("各因子来自不同交互时刻", guidance)

    def test_rp1_ready_at_40_via_north_oidc_o01_same_interaction(self):
        desk, feeds, _ = make_desk()
        rp1 = next(r for r in feeds["recipes"] if r["id"] == "rp-1")
        view = desk.evaluate_recipe(rp1, 40)
        self.assertEqual(view.status, READY)
        self.assertEqual(view.assessment["assertion"], "o01")
        self.assertEqual(view.assessment["issuer"], "north-oidc")
        classes = {f["factor_class"] for f in view.assessment["factors"]}
        self.assertEqual(classes, {"possession", "knowledge"})
        self.assertTrue(all(f["fresh"] for f in view.assessment["factors"]))

    def test_future_assertion_cannot_be_used_before_delivery(self):
        # o01 issued_at=40，t=39 时不得提前当作可用证据
        desk, feeds, _ = make_desk()
        rp1 = next(r for r in feeds["recipes"] if r["id"] == "rp-1")
        self.assertEqual(desk.evaluate_recipe(rp1, 39).status, WAITING)

    def test_o03_rejected_wrong_audience_and_different_person(self):
        desk, feeds, _ = make_desk()
        o03 = next(a for a in feeds["assertions"] if a["id"] == "o03")
        assessment = desk.engine.evaluate_issue(
            o03, request_id="sr-1", employee="li-19",
            organization="coop-cedar", now=40,
        )
        self.assertFalse(assessment.eligible)
        self.assertIn("audience_mismatch", assessment.reason_codes)
        self.assertIn("actor_not_same_employee", assessment.reason_codes)
        self.assertIn("assertion_before_route_opened", assessment.reason_codes)

    def test_s02_daily_mobile_predates_route_and_cannot_be_stitched(self):
        desk, feeds, _ = make_desk()
        s02 = next(a for a in feeds["assertions"] if a["id"] == "s02")
        assessment = desk.engine.evaluate_issue(
            s02, request_id="sr-1", employee="li-19",
            organization="coop-cedar", now=36,
        )
        self.assertFalse(assessment.eligible)
        # daily-mobile@9 早于 samlagri 路由 opened=30，且与 pin@35 不是同一交互
        self.assertIn("factor_before_route_opened", assessment.reason_codes)
        self.assertIn("factors_not_same_interaction", assessment.reason_codes)

    def test_regular_login_assertion_cannot_back_issue(self):
        # s01 是常规登录（request=null），即便双因子也不能用于签领
        desk, feeds, _ = make_desk()
        s01 = next(a for a in feeds["assertions"] if a["id"] == "s01")
        assessment = desk.engine.evaluate_issue(
            s01, request_id="sr-1", employee="li-19",
            organization="coop-cedar", now=25,
        )
        self.assertIn("request_not_bound", assessment.reason_codes)
        self.assertFalse(assessment.eligible)

    def test_freshness_boundary_is_inclusive(self):
        # hwkey@39 在 now=49 时龄差正好 10，含上限，仍新鲜；50 分钟则过期
        desk, feeds, _ = make_desk()
        o01 = next(a for a in feeds["assertions"] if a["id"] == "o01")
        fresh = desk.engine.evaluate_issue(
            o01, request_id="sr-1", employee="li-19",
            organization="coop-cedar", now=49,
        )
        self.assertTrue(fresh.eligible)
        stale = desk.engine.evaluate_issue(
            o01, request_id="sr-1", employee="li-19",
            organization="coop-cedar", now=50,
        )
        self.assertFalse(stale.eligible)
        self.assertIn("factor_outside_max_age", stale.reason_codes)

    def test_issue_requires_same_employee(self):
        desk, feeds, _ = make_desk()
        o01 = next(a for a in feeds["assertions"] if a["id"] == "o01")
        assessment = desk.engine.evaluate_issue(
            o01, request_id="sr-1", employee="li-20",
            organization="coop-cedar", now=40,
        )
        self.assertIn("actor_not_same_employee", assessment.reason_codes)


class StepUpBindingTests(unittest.TestCase):
    def test_issuer_switch_keeps_two_routes_and_both_can_bind(self):
        desk, feeds, _ = make_desk()
        routes = {(r["id"], r["issuer"]): r for r in desk._step_up_rows()}
        self.assertIn(("sr-1", "samlagri"), routes)
        self.assertIn(("sr-1", "north-oidc"), routes)
        # 两条路由 opened 不同：切换前的交互不能接回到切换后的路由
        self.assertEqual(routes[("sr-1", "samlagri")]["opened"], 30)
        self.assertEqual(routes[("sr-1", "north-oidc")]["opened"], 37)

    def test_cannot_rebind_by_login_name_alone(self):
        # north-oidc/u19 在名录上是 li-20，不能凭同名 subject 接回 li-19 的待办
        desk, feeds, _ = make_desk()
        o03 = next(a for a in feeds["assertions"] if a["id"] == "o03")
        assessment = desk.engine.evaluate_issue(
            o03, request_id="sr-1", employee="li-19",
            organization="coop-cedar", now=40,
        )
        self.assertIn("actor_not_same_employee", assessment.reason_codes)

    def test_open_step_up_validates_scope(self):
        desk, _, _ = make_desk()
        with self.assertRaises(ValueError):
            desk.open_step_up({
                "id": "sr-9", "recipe": "rp-1", "person": "li-20",
                "organization": "coop-cedar", "audience": "fert-lab",
                "issuer": "north-oidc", "opened": 45,
            }, "li-20", 45)
        with self.assertRaises(ValueError):
            desk.open_step_up({
                "id": "sr-9", "recipe": "rp-1", "person": "li-19",
                "organization": "coop-cedar", "audience": "fert-other",
                "issuer": "north-oidc", "opened": 45,
            }, "li-19", 45)


class IssueWorkflowTests(unittest.TestCase):
    def test_issue_saves_immutable_evidence_with_provenance(self):
        desk, feeds, store = make_desk()
        view = desk.issue("rp-1", "li-19", 45)
        self.assertEqual(view.status, ISSUED)
        evidence = store.evidence("rp-1")
        self.assertEqual(evidence["collected_at"], 45)
        basis = evidence["snapshot"]["basis"]
        self.assertEqual(basis["assertion"], "o01")
        self.assertEqual(basis["issuer"], "north-oidc")
        self.assertEqual(basis["subject"], "u88")
        self.assertEqual(basis["session"], "sess-3")
        # 真实交互时刻 39 被留存，而不是签发时刻 40
        self.assertTrue(all(f["auth_time"] == 39 for f in basis["factors"]))

    def test_rp2_valid_at_42_then_flagged_for_review_after_co1(self):
        desk, feeds, store = make_desk()
        self.assertEqual(desk.issue("rp-2", "li-19", 42).status, ISSUED)
        # 受理前评估：历史有效
        self.assertEqual(
            desk.evaluate_recipe(desk.get_recipe("rp-2"), 49).status, ISSUED
        )
        co1 = next(c for c in feeds["corrections"] if c["id"] == "co-1")
        result = desk.ingest_correction(co1, 50, "admin-li19")
        effects = {item["recipe"]: item["effect"] for item in result["changed"]}
        self.assertEqual(effects["rp-2"], "flag_review")
        view = desk.evaluate_recipe(desk.get_recipe("rp-2"), 55)
        self.assertEqual(view.status, REVIEW)
        # 原件留存不被改写，也没有自动换成别的认证方
        self.assertEqual(store.evidence("rp-2")["snapshot"]["basis"]["assertion"], "o02")

    def test_correction_does_not_taint_independent_evidence(self):
        desk, feeds, _ = make_desk()
        desk.issue("rp-1", "li-19", 45)
        desk.issue("rp-3", "li-19", 44)
        for correction in feeds["corrections"]:
            desk.ingest_correction(correction, correction["received"], "admin")
        # co-1 针对 m6（north-oidc mobile），co-2 针对 m3（samlagri daily-mobile）；
        # rp-1 用 hwkey/password，rp-3 用 smartcard/pin，均为独立依据，继续有效
        self.assertEqual(
            desk.evaluate_recipe(desk.get_recipe("rp-1"), 60).status, ISSUED
        )
        self.assertEqual(
            desk.evaluate_recipe(desk.get_recipe("rp-3"), 60).status, ISSUED
        )

    def test_pending_recipe_reevaluated_when_only_basis_corrected(self):
        # 构造一张只能靠 m6(mobile) 支撑的待办，更正后必须从 ready 退回 waiting
        desk, feeds, store = make_desk()
        desk.register_recipe({
            "id": "rp-x", "verification_ref": "sr-x", "organization": "coop-olive",
            "employee": "li-19", "created": 30, "purpose": "issue",
            "deadline": 80, "collected_at": None,
        }, "li-19", 30)
        desk.open_step_up({
            "id": "sr-x", "recipe": "rp-x", "person": "li-19",
            "organization": "coop-olive", "audience": "fert-lab",
            "issuer": "north-oidc", "opened": 31,
        }, "li-19", 31)
        desk.register_assertion({
            "id": "o0x", "issuer": "north-oidc", "subject": "u11",
            "audience": "fert-lab", "organization": "coop-olive",
            "auth_event": "interactive-x", "session": "sess-x",
            # 交互在 38：晚于 co-1 的 not_trusted_since=37，且在 48 前仍新鲜
            "request": "sr-x", "factors": "mobile@38,password@38", "issued_at": 39,
        }, "li-19", 39)
        self.assertEqual(
            desk.evaluate_recipe(desk.get_recipe("rp-x"), 40).status, READY
        )
        co1 = next(c for c in feeds["corrections"] if c["id"] == "co-1")
        result = desk.ingest_correction(co1, 50, "admin")
        effects = {item["recipe"]: item["effect"] for item in result["changed"]}
        self.assertEqual(effects["rp-x"], WAITING)
        # 在因子仍新鲜的时刻重判，更正撤据是独立可见的失败原因
        view_fresh = desk.evaluate_recipe(
            desk.get_recipe("rp-x"), 48, known_at=50
        )
        self.assertEqual(view_fresh.status, WAITING)
        candidate = view_fresh.assessment["candidates"][0]
        self.assertIn("factor_not_strong_basis", candidate["reason_codes"])
        corrected = next(
            f for f in candidate["factors"] if f["raw_method"] == "mobile"
        )
        self.assertFalse(corrected["strong_basis"])
        self.assertEqual(corrected["correction_id"], "co-1")
        # possession 依据被撤后，工作人员能看到明确的缺类提示和办理路由
        self.assertIn("缺少因子类别：possession", " ".join(view_fresh.next_steps))
        self.assertIn("north-oidc", " ".join(view_fresh.next_steps))
        # 更晚时刻重判，新鲜度与撤据原因同时报告
        view = desk.evaluate_recipe(desk.get_recipe("rp-x"), 51)
        self.assertEqual(view.status, WAITING)
        self.assertIn("存在超过 max_age 的因子", " ".join(view.next_steps))

    def test_correction_idempotent(self):
        desk, feeds, _ = make_desk()
        co1 = next(c for c in feeds["corrections"] if c["id"] == "co-1")
        first = desk.ingest_correction(copy.deepcopy(co1), 50, "admin")
        second = desk.ingest_correction(copy.deepcopy(co1), 51, "admin")
        self.assertTrue(first["new"])
        self.assertFalse(second["new"])

    def test_deadline_blocks_issue(self):
        desk, feeds, _ = make_desk()
        rp1 = desk.get_recipe("rp-1")
        view = desk.evaluate_recipe(rp1, 61)
        self.assertEqual(view.status, WAITING)
        self.assertIn("已超过待办办理时限", view.next_steps)


class VisibilityAndAuditTests(unittest.TestCase):
    def test_recipes_filtered_by_cooperative_membership(self):
        desk, _, _ = make_desk()
        li20 = {r["id"] for r in desk.visible_recipes("li-20", 50)}
        self.assertEqual(li20, {"rp-1", "rp-3"})
        li19 = {r["id"] for r in desk.visible_recipes("li-19", 50)}
        self.assertEqual(li19, {"rp-1", "rp-2", "rp-3"})

    def test_cross_organization_issue_denied_and_audited(self):
        desk, _, store = make_desk()
        with self.assertRaises(PermissionError):
            desk.issue("rp-2", "li-20", 50)
        actions = [row["action"] for row in store.audit_rows()]
        self.assertIn("issue_denied_hidden", actions)

    def test_trace_by_issuer_hides_other_cooperatives(self):
        desk, _, _ = make_desk()
        # li-20 只是 cedar 管理员：olive 的 o02 必须隐藏
        trace = desk.trace_by_issuer("north-oidc", "li-20", 55)
        self.assertEqual(trace["visible_organizations"], ["coop-cedar"])
        ids = {s["assertion"] for s in trace["sessions"]}
        self.assertEqual(ids, {"o01", "o03"})
        self.assertEqual(trace["hidden_count"], 1)
        # 发件只含本社且来源匹配的
        self.assertEqual({d["recipe"] for d in trace["dispatches"]}, set())

    def test_trace_requires_admin_role(self):
        desk, _, _ = make_desk()
        # 构造一个无任何管理员身份的人员
        desk.admins = {}
        with self.assertRaises(PermissionError):
            desk.trace_by_issuer("north-oidc", "li-19", 55)

    def test_admin_trace_finds_dispatch_sessions(self):
        desk, _, _ = make_desk()
        desk.issue("rp-1", "li-19", 45)
        desk.issue("rp-2", "li-19", 42)
        trace = desk.trace_by_issuer("north-oidc", "li-19", 55)
        dispatches = {d["recipe"]: d["session"] for d in trace["dispatches"]}
        self.assertEqual(dispatches, {"rp-1": "sess-3", "rp-2": "sess-4"})


class LocalRegistrationTests(unittest.TestCase):
    def test_register_new_recipe_step_up_and_assertion_roundtrip(self):
        desk, _, store = make_desk()
        desk.register_recipe({
            "id": "rp-9", "verification_ref": "sr-9", "organization": "coop-cedar",
            "employee": "li-20", "created": 60, "purpose": "issue",
            "deadline": 90, "collected_at": None,
        }, "li-20", 60)
        desk.open_step_up({
            "id": "sr-9", "recipe": "rp-9", "person": "li-20",
            "organization": "coop-cedar", "audience": "fert-lab",
            "issuer": "north-oidc", "opened": 60,
        }, "li-20", 60)
        desk.register_assertion({
            "id": "o09", "issuer": "north-oidc", "subject": "u19",
            "audience": "fert-lab", "organization": "coop-cedar",
            "auth_event": "interactive-9", "session": "sess-9",
            "request": "sr-9", "factors": "hwkey@61,password@61", "issued_at": 62,
        }, "li-20", 62)
        view = desk.evaluate_recipe(desk.get_recipe("rp-9"), 63)
        self.assertEqual(view.status, READY)
        issued = desk.issue("rp-9", "li-20", 63)
        self.assertEqual(issued.status, ISSUED)
        self.assertEqual(
            store.evidence("rp-9")["snapshot"]["basis"]["assertion"], "o09"
        )

    def test_store_persists_across_connections(self):
        import tempfile
        from fertdesk.store import Store as Store2

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "desk.db"
            store = Store2(db)
            desk = RecipeDesk(load_feeds(str(FEEDS)), store, admins=ADMINS)
            desk.register_recipe({
                "id": "rp-p", "verification_ref": "sr-p",
                "organization": "coop-cedar", "employee": "li-20",
                "created": 1, "purpose": "issue", "deadline": 99,
                "collected_at": None,
            }, "li-20", 1)
            desk.open_step_up({
                "id": "sr-p", "recipe": "rp-p", "person": "li-20",
                "organization": "coop-cedar", "audience": "fert-lab",
                "issuer": "north-oidc", "opened": 1,
            }, "li-20", 1)
            desk.register_assertion({
                "id": "o-p", "issuer": "north-oidc", "subject": "u19",
                "audience": "fert-lab", "organization": "coop-cedar",
                "auth_event": "interactive-p", "session": "sess-p",
                "request": "sr-p", "factors": "hwkey@4,password@4", "issued_at": 5,
            }, "li-20", 5)
            store.close()
            reopened = Store2(db)
            self.assertEqual([r["id"] for r in reopened.local_recipes()], ["rp-p"])
            self.assertEqual([r["id"] for r in reopened.local_assertions()], ["o-p"])
            # 重新装配服务后，接回的声明与路由仍可参与评估
            desk2 = RecipeDesk(load_feeds(str(FEEDS)), reopened, admins=ADMINS)
            view = desk2.evaluate_recipe(desk2.get_recipe("rp-p"), 8)
            self.assertEqual(view.status, READY)
            reopened.close()


if __name__ == "__main__":
    unittest.main()
