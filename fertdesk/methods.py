"""认证方法映射与签发方更正。

映射只在“该身份方”范围内有效：samlagri 的 smartcard 与 north-oidc 的
hwkey 各自映射，不能跨签发方套用。更正（correction）由认证来源管理员
正式发出，只撤去指定方法作为强核验依据的资格，不自动替代为别的方法；
历史时刻是否可用，按“当时已知”的更正判断（received 之后才生效于判断）。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class MethodMapping:
    id: str
    issuer: str
    raw_method: str
    recognized_factor: str
    expires_after: int
    current_trust: str

    @property
    def trusted_now(self) -> bool:
        return self.current_trust == "yes"


@dataclass(frozen=True)
class Correction:
    id: str
    method_ref: str
    not_trusted_since: int
    received: int
    note: str


class MethodRegistry:
    def __init__(self, method_rows: list[dict], correction_rows: list[dict]):
        self._methods = {
            row["id"]: MethodMapping(
                id=row["id"],
                issuer=row["issuer"],
                raw_method=row["raw_method"],
                recognized_factor=row["recognized_factor"],
                expires_after=row["expires_after"],
                current_trust=row["current_trust"],
            )
            for row in method_rows
        }
        self._corrections = [
            Correction(
                id=row["id"],
                method_ref=row["method_ref"],
                not_trusted_since=row["not_trusted_since"],
                received=row["received"],
                note=row["note"],
            )
            for row in correction_rows
        ]

    def replace_corrections(self, correction_rows: list[dict]) -> None:
        """就地替换已受理更正集合，保证已持有本 registry 的引擎同步生效。"""
        self._corrections = [
            Correction(
                id=row["id"],
                method_ref=row["method_ref"],
                not_trusted_since=row["not_trusted_since"],
                received=row["received"],
                note=row["note"],
            )
            for row in correction_rows
        ]

    def mapping_for(self, issuer: str, raw_method: str) -> MethodMapping | None:
        """返回该签发方下原始方法的本地映射；别家的同名方法不算数。"""
        for mapping in self._methods.values():
            if mapping.issuer == issuer and mapping.raw_method == raw_method:
                return mapping
        return None

    def corrections_known_at(self, at: int) -> list[Correction]:
        return [c for c in self._corrections if c.received <= at]

    def is_strong_basis(
        self,
        mapping: MethodMapping,
        auth_time: int,
        known_at: int,
    ) -> tuple[bool, str | None, str | None]:
        """判断某映射在真实交互时刻能否作为强核验依据。

        判定以判断时刻 known_at 已经收到的更正为准：
        未收到的更正不能追溯影响当时的办理（已发原件按发生时资料留存）。
        返回 (是否可用, 撤据更正id, 原因码)。
        """
        if not mapping.trusted_now:
            return False, None, "method_untrusted"
        for correction in self.corrections_known_at(known_at):
            if correction.method_ref != mapping.id:
                continue
            if auth_time >= correction.not_trusted_since:
                return False, correction.id, "corrected_method"
        return True, None, None
