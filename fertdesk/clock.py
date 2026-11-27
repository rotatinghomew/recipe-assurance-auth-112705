"""时间工具：资料中所有时刻都是相对 time_origin 的分钟整数。

声明里的认证时刻以因子自带的 ``方法@真实交互时刻`` 为准，
``issued_at``（签发时间）不能冒充实际核验时间。
"""

from datetime import datetime, timedelta, timezone


def parse_origin(origin: str) -> datetime:
    """解析 index.json 中的 ISO 起点字符串为感知 UTC 时间。"""
    text = origin.replace("Z", "+00:00")
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_iso(origin: str, minute: int | None) -> str | None:
    """把相对分钟数还原为 UTC ISO 字符串，仅用于展示与留存。"""
    if minute is None:
        return None
    return (parse_origin(origin) + timedelta(minutes=int(minute))).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
