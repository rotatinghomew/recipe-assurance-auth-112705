"""本地身份保证规则与声明评估。

配方台按自己的 assurance_policy 解释各登录方交付的实际认证方法：
- browse（低风险浏览）只要求现行的机构身份，不依赖任何强核验映射；
- issue（签领配方单）要求同一次可证实交互中实际具备 possession 与
  knowledge 两类因子，且每类因子的真实交互时刻仍在新鲜度上限内。

关键纪律：
* 因子时刻取 ``raw_method@真实交互时刻``，不用 issued_at 冒充；
* 同一声明里交互时刻不一致的因子不构成“同一认证过程”，不能拼成强核验；
* 更不能把 A 登录方的第一因子与 B 登录方（未核定为同一过程）的第二因子拼接；
* 映射只按各自 issuer 解释；更正后的方法撤去强核验资格，但不影响浏览。
"""

from dataclasses import dataclass, field

from .directory import IdentityDirectory
from .methods import MethodRegistry

APP_AUDIENCE = "fert-lab"


@dataclass(frozen=True)
class AssurancePolicy:
    id: str
    purpose: str
    required_factors: frozenset[str]
    max_age: int
    actor_match: str

    @classmethod
    def from_row(cls, row: dict) -> "AssurancePolicy":
        factors = frozenset(
            () if row["actual_factors"] == "none"
            else tuple(row["actual_factors"].split(","))
        )
        return cls(
            id=row["id"],
            purpose=row["purpose"],
            required_factors=factors,
            max_age=row["max_age"],
            actor_match=row["actor_match"],
        )


@dataclass(frozen=True)
class FactorDetail:
    raw_method: str
    auth_time: int
    mapping_id: str | None
    factor_class: str | None
    fresh: bool
    strong_basis: bool
    correction_id: str | None
    problems: tuple[str, ...] = ()


@dataclass
class CandidateAssessment:
    """对一条身份声明能否支撑某用途的评估结论（保留来源与证实内容）。"""

    assertion_id: str
    issuer: str
    subject: str
    auth_event: str
    session: str
    request: str | None
    issued_at: int
    eligible: bool
    reason_codes: list[str] = field(default_factory=list)
    factors: list[FactorDetail] = field(default_factory=list)
    person: str | None = None
    organization: str | None = None
    directory_id: str | None = None
    event_time: int | None = None

    def provenance(self) -> dict:
        """留存用的来源与已证实内容快照。"""
        return {
            "assertion": self.assertion_id,
            "issuer": self.issuer,
            "subject": self.subject,
            "auth_event": self.auth_event,
            "session": self.session,
            "request": self.request,
            "issued_at": self.issued_at,
            "event_time": self.event_time,
            "directory_id": self.directory_id,
            "person": self.person,
            "organization": self.organization,
            "factors": [
                {
                    "raw_method": f.raw_method,
                    "auth_time": f.auth_time,
                    "mapping_id": f.mapping_id,
                    "factor_class": f.factor_class,
                    "fresh": f.fresh,
                    "strong_basis": f.strong_basis,
                    "correction_id": f.correction_id,
                    "problems": list(f.problems),
                }
                for f in self.factors
            ],
            "reason_codes": list(self.reason_codes),
        }


def parse_factors(factors_field: str) -> list[tuple[str, int]]:
    """``smartcard@24,interact-pin@24`` -> [('smartcard', 24), ...]。"""
    parsed = []
    for item in factors_field.split(","):
        raw, _, minute = item.partition("@")
        parsed.append((raw, int(minute)))
    return parsed


class AssuranceEngine:
    def __init__(
        self,
        directory: IdentityDirectory,
        registry: MethodRegistry,
        policies: list[AssurancePolicy],
        step_up_rows: list[dict],
    ):
        self.directory = directory
        self.registry = registry
        self.policies = {p.purpose: p for p in policies}
        # 加强核验路由：(request_id, issuer) -> 登记行
        self.routes = {
            (row["id"], row["issuer"]): row for row in step_up_rows
        }

    def policy(self, purpose: str) -> AssurancePolicy:
        return self.policies[purpose]

    def evaluate_browse(
        self, issuer: str, subject: str, audience: str, organization: str, at: int
    ) -> dict:
        """低风险浏览：只看现行机构身份，与强核验映射是否确定无关。"""
        entry = self.directory.resolve(issuer, subject, audience, organization, at)
        if entry is None:
            return {
                "allowed": False,
                "reason_codes": ["no_current_organization_identity"],
                "person": None,
                "organization": None,
                "directory_id": None,
            }
        return {
            "allowed": True,
            "reason_codes": [],
            "person": entry.person,
            "organization": entry.organization,
            "directory_id": entry.id,
        }

    def evaluate_issue(
        self,
        assertion: dict,
        *,
        request_id: str,
        employee: str,
        organization: str,
        now: int,
        known_at: int | None = None,
    ) -> CandidateAssessment:
        """评估一条声明能否为指定待办（request_id）的签领作强核验。"""
        known_at = now if known_at is None else known_at
        reasons: list[str] = []
        issuer = assertion["issuer"]
        subject = assertion["subject"]
        raw_factors = parse_factors(assertion["factors"])
        event_time = max(time for _, time in raw_factors)

        assessment = CandidateAssessment(
            assertion_id=assertion["id"],
            issuer=issuer,
            subject=subject,
            auth_event=assertion["auth_event"],
            session=assertion["session"],
            request=assertion["request"],
            issued_at=assertion["issued_at"],
            eligible=False,
            event_time=event_time,
        )

        # 1. 依赖方必须是本配方台
        if assertion["audience"] != APP_AUDIENCE:
            reasons.append("audience_mismatch")

        # 2. 必须是对该待办发起的加强核验交互，常规登录不得用于签领
        if assertion["request"] != request_id:
            reasons.append("request_not_bound")

        # 3. 必须接回到该待办在该登录方下实际启用的核验路由
        route = self.routes.get((request_id, issuer))
        if route is None:
            reasons.append("no_step_up_route")
        else:
            if assertion["issued_at"] < route["opened"]:
                reasons.append("assertion_before_route_opened")
            if any(time < route["opened"] for _, time in raw_factors):
                reasons.append("factor_before_route_opened")
            if route["organization"] != organization or route["person"] != employee:
                reasons.append("route_scope_mismatch")

        # 4. 名录归属：主体/组织/应用/有效期必须核定到本人本社
        entry = self.directory.resolve(
            issuer, subject, APP_AUDIENCE, organization, event_time
        )
        if entry is None:
            reasons.append("no_directory_membership")
        else:
            assessment.person = entry.person
            assessment.organization = entry.organization
            assessment.directory_id = entry.id
            if entry.person != employee:
                reasons.append("actor_not_same_employee")

        # 5. 因子级核验：同 issuer 映射、同一交互时刻、类别、新鲜度、更正状态
        policy = self.policy("issue")
        factor_times = {time for _, time in raw_factors}
        if len(factor_times) > 1:
            reasons.append("factors_not_same_interaction")

        seen_classes: set[str] = set()
        for raw_method, auth_time in raw_factors:
            problems: list[str] = []
            mapping = self.registry.mapping_for(issuer, raw_method)
            if mapping is None:
                problems.append("unmapped_method")
                assessment.factors.append(
                    FactorDetail(
                        raw_method=raw_method,
                        auth_time=auth_time,
                        mapping_id=None,
                        factor_class=None,
                        fresh=False,
                        strong_basis=False,
                        correction_id=None,
                        problems=tuple(problems),
                    )
                )
                reasons.append("unmapped_method")
                continue

            age = now - auth_time
            fresh = age <= policy.max_age and age <= mapping.expires_after
            if not fresh:
                problems.append("stale_factor")
            strong, correction_id, trust_code = self.registry.is_strong_basis(
                mapping, auth_time, known_at
            )
            if not strong:
                problems.append(trust_code or "method_untrusted")
            if mapping.recognized_factor in seen_classes:
                problems.append("duplicate_factor_class")
            seen_classes.add(mapping.recognized_factor)

            assessment.factors.append(
                FactorDetail(
                    raw_method=raw_method,
                    auth_time=auth_time,
                    mapping_id=mapping.id,
                    factor_class=mapping.recognized_factor,
                    fresh=fresh,
                    strong_basis=strong,
                    correction_id=correction_id,
                    problems=tuple(problems),
                )
            )

        # 只有“新鲜且保有强核验资格”的因子才算满足该类别；
        # 被更正/不受信任/过期的因子仍保留其分类用于展示，但不能占位。
        classes = {
            f.factor_class
            for f in assessment.factors
            if f.factor_class is not None and f.fresh and f.strong_basis
        }
        missing = policy.required_factors - classes
        if missing:
            reasons.append("missing_factor_classes:" + ",".join(sorted(missing)))
        if any(not f.fresh for f in assessment.factors):
            reasons.append("factor_outside_max_age")
        if any(not f.strong_basis for f in assessment.factors):
            reasons.append("factor_not_strong_basis")

        # 去重保序
        assessment.reason_codes = list(dict.fromkeys(reasons))
        assessment.eligible = not assessment.reason_codes
        return assessment
