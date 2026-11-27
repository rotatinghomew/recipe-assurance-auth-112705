"""配方台：把来源资料、本地保证规则与本地状态库接成业务服务。

对外的主要能力：
- 打开配方待办、按人按社做可见性过滤；
- 评估某张待办当前缺哪类核验、应去哪个登录方的哪条路由办理；
- 对等待签领的单发起加强核验并接回结果（结果严格绑定
  主体/组织/应用/待办/用途，不能只按登录名接回）；
- 受理签发方更正，重新判断在等与已认证未签领的单；
- 已发原件按发生时资料留存，更正只提示负责人复核，不自动换认证方作证；
- 按来源（issuer）追查会话与发件，并对无权合作社隐藏信息。
"""

from dataclasses import dataclass

from .directory import IdentityDirectory
from .feeds import load_feeds
from .methods import MethodRegistry
from .policy import APP_AUDIENCE, AssuranceEngine, AssurancePolicy
from .store import Store

# 待办状态
WAITING = "waiting"          # 等待签领，尚未取得合格强核验
READY = "ready"              # 已取得合格强核验，尚未签领
ISSUED = "issued"            # 已向农户发出原件
REVIEW = "review"            # 已发件，后到更正指向当时依据，待负责人复核

# 评估失败原因到面向工作人员的中文指引
REASON_GUIDANCE = {
    "audience_mismatch": "声明的依赖方不是本配方台，不能用于本地业务",
    "request_not_bound": "该证据来自常规登录或绑定了别的待办，请对本单发起加强核验",
    "no_step_up_route": "本单在该登录方没有加强核验路由，请到已登记的登录方办理",
    "assertion_before_route_opened": "声明签发早于该路由实际启用时刻，需重新核验",
    "factor_before_route_opened": "因子交互早于该路由实际启用时刻，需重新核验",
    "route_scope_mismatch": "路由绑定的人员或合作社与本单不一致，不能接回",
    "no_directory_membership": "名录中查不到该主体对本社本应用的有效归属",
    "actor_not_same_employee": "核验到的实际使用人与待办员工不是同一人",
    "factors_not_same_interaction": "各因子来自不同交互时刻，不能拼成同一次强核验",
    "unmapped_method": "该原始方法在本地没有映射，请改用本平台认可的方法",
    "stale_factor": "因子已超过新鲜度上限，需要重新核验",
    "factor_outside_max_age": "存在超过 max_age 的因子，需要重新核验",
    "factor_not_strong_basis": "因子已被签发方更正或不受信任，不能作为强核验依据",
    "method_untrusted": "该方法当前不受信任",
    "corrected_method": "该方法已被正式更正，撤去强核验依据",
    "deadline_passed": "已超过待办办理时限",
}


@dataclass
class RecipeView:
    recipe: dict
    status: str
    assessment: dict | None
    next_steps: list[str]
    evidence: dict | None = None
    hidden: bool = False


class RecipeDesk:
    def __init__(self, feeds: dict, store: Store, admins: dict[str, set[str]] | None = None):
        # 接回的本地声明并入工作副本（原始 feed 字典不被改写）
        feeds = dict(feeds)
        feeds["assertions"] = list(feeds["assertions"]) + store.local_assertions()
        self.feeds = feeds
        self.store = store
        self.admins = admins or {}
        self.time_origin = feeds["index"]["time_origin"]
        self.directory = IdentityDirectory(feeds["identity"])
        self.registry = MethodRegistry(feeds["methods"], [])
        self._refresh_registry()
        policies = [AssurancePolicy.from_row(r) for r in feeds["assurance_policy"]]
        self.engine = AssuranceEngine(
            self.directory, self.registry, policies, self._step_up_rows()
        )

    @classmethod
    def from_base(cls, base: str, store: Store, admins=None) -> "RecipeDesk":
        return cls(load_feeds(base), store, admins)

    # ---------- 资料合并（只读 feed + 本地登记） ----------
    def _step_up_rows(self) -> list[dict]:
        return list(self.feeds["step_up"]) + self.store.local_step_up()

    def recipe_rows(self) -> list[dict]:
        feed_ids = {r["id"] for r in self.feeds["recipes"]}
        merged = list(self.feeds["recipes"])
        for row in self.store.local_recipes():
            if row["id"] not in feed_ids:
                merged.append(row)
        return merged

    def _refresh_registry(self) -> None:
        # 更正只承认本地“受理”过的：feed 中的更正记录在 ingest 前不影响判断，
        # 保证已发件严格按发生时已知的资料留存。就地更新，保证引擎持有的同一
        # registry 对象立即看到新更正。
        self.registry.replace_corrections(self.store.received_corrections())

    def get_recipe(self, recipe_id: str) -> dict | None:
        for row in self.recipe_rows():
            if row["id"] == recipe_id:
                return row
        return None

    # ---------- 可见性 ----------
    def _can_see(self, recipe: dict, person: str, at: int) -> bool:
        orgs = self.directory.organizations_of(person, at)
        return recipe["organization"] in orgs

    def visible_recipes(self, person: str, at: int) -> list[dict]:
        """工作人员只能看到自己所属合作社的待办与发件。"""
        return [r for r in self.recipe_rows() if self._can_see(r, person, at)]

    # ---------- 低风险浏览（独立依据，不牵连强核验） ----------
    def browse(
        self, issuer: str, subject: str, organization: str, at: int
    ) -> dict:
        result = self.engine.evaluate_browse(
            issuer, subject, APP_AUDIENCE, organization, at
        )
        self.store.audit(
            at,
            f"{issuer}/{subject}",
            "browse",
            organization if result["allowed"] else None,
            result,
        )
        return result

    # ---------- 待办评估 ----------
    def _candidate_assertions(self, recipe: dict, now: int | None = None) -> list[dict]:
        """绑定该待办的声明；评估时刻尚未交付（issued_at 更晚）的不得提前使用。"""
        request_id = recipe["verification_ref"]
        rows = [
            a for a in self.feeds["assertions"]
            if a["request"] == request_id
        ]
        if now is not None:
            rows = [a for a in rows if a["issued_at"] <= now]
        return rows

    def evaluate_recipe(
        self,
        recipe: dict,
        now: int,
        known_at: int | None = None,
    ) -> RecipeView:
        """评估待办：合格则 ready，并说明缺哪类核验、下一步去哪办。

        now 是业务时刻，决定因子新鲜度与哪些声明已交付（issued_at <= now）；
        known_at 是判断时刻，决定适用哪些已受理更正，日常办理时等于 now，
        更正受理后的历史重判可传入更晚的更正受理时刻。业务时刻之后才送达的
        声明不允许穿越回当时。
        """
        known_at = now if known_at is None else known_at
        saved = self.store.evidence(recipe["id"])
        if saved is not None:
            if self._evidence_undermined(saved["snapshot"], known_at or now):
                return RecipeView(
                    recipe=recipe,
                    status=REVIEW,
                    assessment=None,
                    next_steps=self._review_steps(saved),
                    evidence=saved,
                )
            return RecipeView(
                recipe=recipe,
                status=ISSUED,
                assessment=None,
                next_steps=[
                    f"原件已于第 {saved['collected_at']} 分钟发出并留存，可查看或下载"
                ],
                evidence=saved,
            )

        if now > recipe["deadline"]:
            return RecipeView(
                recipe=recipe,
                status=WAITING,
                assessment=None,
                next_steps=[REASON_GUIDANCE["deadline_passed"]],
            )

        # 声明交付过滤：业务时刻 now 之后才送达的声明不得（提前或在历史
        # 重判中穿越）使用；因子新鲜度同样按业务时刻 now 计算，
        # 更正适用范围由 known_at 已受理的更正集合决定。
        assessments = [
            self.engine.evaluate_issue(
                assertion,
                request_id=recipe["verification_ref"],
                employee=recipe["employee"],
                organization=recipe["organization"],
                now=now,
                known_at=known_at,
            )
            for assertion in self._candidate_assertions(recipe, now)
        ]
        eligible = [a for a in assessments if a.eligible]
        if eligible:
            best = max(eligible, key=lambda a: a.event_time or -1)
            return RecipeView(
                recipe=recipe,
                status=READY,
                assessment=best.provenance(),
                next_steps=["核验已满足，可签领配方单"],
            )

        return RecipeView(
            recipe=recipe,
            status=WAITING,
            assessment={"candidates": [a.provenance() for a in assessments]},
            next_steps=self._next_steps(recipe, assessments),
        )

    def _next_steps(self, recipe: dict, assessments: list[dict]) -> list[str]:
        """汇总工作人员指引：缺哪类因子、去哪个登录方的路由办理。"""
        request_id = recipe["verification_ref"]
        route_issuers = {
            row["issuer"]
            for row in self._step_up_rows()
            if row["id"] == request_id
        }
        # 只聚合本单已登记路由上的候选；别的待办、没有路由或依赖方不符的
        # 声明不混入给工作人员的指引
        def _relevant(assessment) -> bool:
            if assessment.issuer not in route_issuers:
                return False
            return "audience_mismatch" not in assessment.reason_codes

        pool = [a for a in assessments if _relevant(a)] or assessments

        missing_classes: set[str] = set()
        for assessment in pool:
            for code in assessment.reason_codes:
                if code.startswith("missing_factor_classes:"):
                    missing_classes.update(code.split(":", 1)[1].split(","))
        steps: list[str] = []
        if missing_classes:
            steps.append("缺少因子类别：" + "、".join(sorted(missing_classes)))
        all_codes = {c for a in pool for c in a.reason_codes}
        for code in sorted(all_codes):
            if code.startswith("missing_factor_classes:"):
                continue
            text = REASON_GUIDANCE.get(code)
            if text and text not in steps:
                steps.append(text)
        routes = [
            row for row in self._step_up_rows()
            if row["id"] == request_id
        ]
        if routes:
            steps.append(
                "可办理的加强核验路由："
                + "；".join(
                    f"{r['issuer']}（自第 {r['opened']} 分钟起启用）" for r in routes
                )
            )
        else:
            steps.append("本单尚未登记任何加强核验路由")
        return steps

    # ---------- 发起加强核验（登记新路由/新声明、新待办） ----------
    def register_recipe(self, row: dict, actor: str, at: int) -> None:
        """合作社继续登记新的配方待办资料。"""
        self.store.upsert_recipe(row, origin=f"local:{actor}")
        self.store.audit(at, actor, "register_recipe", row["organization"], {"id": row["id"]})

    def open_step_up(self, row: dict, actor: str, at: int) -> None:
        """对某张等待签领的单在指定登录方发起加强核验。"""
        recipe = self.get_recipe(row["recipe"])
        if recipe is None:
            raise ValueError(f"待办 {row['recipe']} 不存在")
        if (row["person"], row["organization"]) != (recipe["employee"], recipe["organization"]):
            raise ValueError("加强核验必须绑定待办本人与本合作社")
        if row["audience"] != APP_AUDIENCE:
            raise ValueError("加强核验的依赖方必须是本配方台")
        self.store.upsert_step_up(row, origin=f"local:{actor}")
        self.engine.routes[(row["id"], row["issuer"])] = row
        self.store.audit(
            at, actor, "open_step_up", row["organization"],
            {"request": row["id"], "issuer": row["issuer"], "recipe": row["recipe"]},
        )

    def register_assertion(self, row: dict, actor: str, at: int) -> None:
        """接回登录方交付的已验真声明（来源端验真，本地只登记与解释）。"""
        self.store.upsert_assertion(row, origin=f"local:{actor}")
        self.feeds["assertions"].append(row)
        self.store.audit(
            at, actor, "register_assertion", row.get("organization"),
            {"assertion": row["id"], "issuer": row["issuer"], "request": row.get("request")},
        )

    # ---------- 签领 ----------
    def issue(self, recipe_id: str, actor: str, at: int) -> RecipeView:
        recipe = self.get_recipe(recipe_id)
        if recipe is None:
            raise ValueError(f"待办 {recipe_id} 不存在")
        if not self._can_see(recipe, actor, at):
            self.store.audit(at, actor, "issue_denied_hidden", None, {"recipe": recipe_id})
            raise PermissionError("无权操作其他合作社的配方单")
        view = self.evaluate_recipe(recipe, at)
        if view.status != READY:
            self.store.audit(
                at, actor, "issue_blocked", recipe["organization"],
                {"recipe": recipe_id, "next_steps": view.next_steps},
            )
            return view
        snapshot = {
            "recipe_id": recipe_id,
            "collected_at": at,
            "basis": view.assessment,
            "policy_id": "ap-2",
        }
        self.store.save_evidence(recipe_id, at, snapshot)
        recipe["collected_at"] = at
        self.store.audit(
            at, actor, "issue", recipe["organization"],
            {"recipe": recipe_id, "snapshot": snapshot},
        )
        return self.evaluate_recipe(recipe, at)

    # ---------- 更正受理与重新判断 ----------
    def _evidence_undermined(self, snapshot: dict, known_at: int) -> bool:
        """判断已发件留存的因子依据是否被已知更正指向（只提示，不改写）。"""
        basis = snapshot.get("basis", {})
        for factor in basis.get("factors", []):
            mapping_id = factor.get("mapping_id")
            auth_time = factor.get("auth_time")
            if mapping_id is None or auth_time is None:
                continue
            for correction in self.registry.corrections_known_at(known_at):
                if (
                    correction.method_ref == mapping_id
                    and auth_time >= correction.not_trusted_since
                ):
                    return True
        return False

    def _review_steps(self, saved: dict) -> list[str]:
        return [
            "原件已按发生时资料留存；后到更正指向当时的强核验依据，"
            "请负责人复核该已发件，系统不会自动改用另一认证方替过去作证"
        ]

    def ingest_correction(self, correction_row: dict, received_at: int, actor: str) -> dict:
        """受理正式更正，重判在等与已认证未签领的单；其他单不受牵连。"""
        is_new = self.store.receive_correction(correction_row, received_at)
        if not is_new:
            return {"correction": correction_row["id"], "changed": [], "new": False}
        self._refresh_registry()

        changed: list[dict] = []
        for recipe in self.recipe_rows():
            saved = self.store.evidence(recipe["id"])
            if saved is not None:
                # 已发件：只做复核提示，状态不可自动改写
                if self._evidence_undermined(saved["snapshot"], received_at):
                    changed.append({
                        "recipe": recipe["id"],
                        "effect": "flag_review",
                        "organization": recipe["organization"],
                    })
                    self.store.audit(
                        received_at, actor, "correction_flag_review",
                        recipe["organization"],
                        {"recipe": recipe["id"], "correction": correction_row["id"]},
                    )
                continue
            view = self.evaluate_recipe(
                recipe, received_at, known_at=received_at
            )
            changed.append({
                "recipe": recipe["id"],
                "effect": view.status,
                "organization": recipe["organization"],
                "next_steps": view.next_steps,
            })
            self.store.audit(
                received_at, actor, "correction_reevaluate",
                recipe["organization"],
                {"recipe": recipe["id"], "status": view.status,
                 "correction": correction_row["id"]},
            )
        self.store.audit(
            received_at, actor, "ingest_correction", None,
            {"correction": correction_row["id"]},
        )
        return {"correction": correction_row["id"], "changed": changed, "new": True}

    # ---------- 管理员按来源追查 ----------
    def trace_by_issuer(
        self, issuer: str, person: str, at: int
    ) -> dict:
        """按登录方来源追查会话与发件；跨社数据对无权管理员隐藏。"""
        assertions = [
            a for a in self.feeds["assertions"] if a["issuer"] == issuer
        ]
        visible_orgs = self.directory.organizations_of(person, at)
        admin_orgs = self.admins.get(person, set()) & visible_orgs
        if not admin_orgs:
            raise PermissionError("没有任何合作社的管理员权限")

        sessions = []
        hidden_count = 0
        for assertion in assertions:
            if assertion["organization"] in admin_orgs:
                sessions.append({
                    "assertion": assertion["id"],
                    "session": assertion["session"],
                    "subject": assertion["subject"],
                    "organization": assertion["organization"],
                    "request": assertion["request"],
                    "auth_event": assertion["auth_event"],
                    "issued_at": assertion["issued_at"],
                })
            else:
                # 无权查看的其他合作社：不返回任何可识别内容，仅计数
                hidden_count += 1

        dispatches = []
        for recipe in self.recipe_rows():
            if recipe["organization"] not in admin_orgs:
                continue
            saved = self.store.evidence(recipe["id"])
            if saved is None:
                continue
            basis = saved["snapshot"].get("basis", {})
            if basis.get("issuer") == issuer:
                dispatches.append({
                    "recipe": recipe["id"],
                    "organization": recipe["organization"],
                    "collected_at": saved["collected_at"],
                    "session": basis.get("session"),
                    "assertion": basis.get("assertion"),
                })
        return {
            "issuer": issuer,
            "admin": person,
            "visible_organizations": sorted(admin_orgs),
            "sessions": sessions,
            "dispatches": dispatches,
            "hidden_count": hidden_count,
        }
