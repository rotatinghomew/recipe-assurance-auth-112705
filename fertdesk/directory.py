"""机构名录：站外登录身份到本地人员/合作社的核定归属。

名录条目是“某签发方的某主体在某依赖方、某有效期内可以代表某合作社的
某内部人员”。同一个人（li-19）在两个合作社、两个登录方下各有独立条目；
同名 subject 在不同 issuer 下也可能是不同的人（north-oidc/u19 是 li-20）。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class DirectoryEntry:
    id: str
    issuer: str
    subject: str
    person: str
    organization: str
    audience: str
    starts: int
    ends: int

    def valid_at(self, minute: int) -> bool:
        return self.starts <= minute <= self.ends


class IdentityDirectory:
    def __init__(self, rows: list[dict]):
        self._entries = [
            DirectoryEntry(
                id=row["id"],
                issuer=row["issuer"],
                subject=row["subject"],
                person=row["person"],
                organization=row["organization"],
                audience=row["audience"],
                starts=row["starts"],
                ends=row["ends"],
            )
            for row in rows
        ]

    def resolve(
        self,
        issuer: str,
        subject: str,
        audience: str,
        organization: str,
        at: int,
    ) -> DirectoryEntry | None:
        """按声明四元组找当前有效的名录归属，任何一维不符都不归属。"""
        for entry in self._entries:
            if (
                entry.issuer == issuer
                and entry.subject == subject
                and entry.audience == audience
                and entry.organization == organization
                and entry.valid_at(at)
            ):
                return entry
        return None

    def memberships(self, person: str, at: int) -> list[DirectoryEntry]:
        """该内部人员在时刻 at 仍有效的全部机构归属（低风险浏览依据）。"""
        return [e for e in self._entries if e.person == person and e.valid_at(at)]

    def organizations_of(self, person: str, at: int) -> set[str]:
        return {e.organization for e in self.memberships(person, at)}
