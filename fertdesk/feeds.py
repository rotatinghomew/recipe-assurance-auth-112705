"""来源资料加载。

资料目录由 index.json 描述，每个来源是一个 UTF-8 JSON 数组。
加载后保持来源原始标识，不做任何跨来源合并——合并是身份保证
评估层的职责，且必须保留出处。
"""

import json
from pathlib import Path
from urllib.request import urlopen

FEED_NAMES = (
    "identity",
    "methods",
    "assertions",
    "recipes",
    "corrections",
    "assurance_policy",
    "step_up",
)


class FeedError(ValueError):
    """来源资料缺失或形状不符。"""


def _read_json(base: str, name: str):
    if base.startswith(("http://", "https://")):
        url = base.rstrip("/") + "/" + name + ".json"
        with urlopen(url, timeout=10) as resp:  # noqa: S310 演练只读服务
            if resp.status != 200:
                raise FeedError(f"来源 {url} 返回 {resp.status}")
            return json.loads(resp.read().decode("utf-8"))
    path = Path(base) / (name + ".json")
    if not path.is_file():
        raise FeedError(f"缺少资料文件: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def load_index(base: str) -> dict:
    """读取资料目录 index.json。"""
    if base.startswith(("http://", "https://")):
        with urlopen(base.rstrip("/") + "/index.json", timeout=10) as resp:
            index = json.loads(resp.read().decode("utf-8"))
    else:
        index = json.loads((Path(base) / "index.json").read_text(encoding="utf-8"))
    missing = set(FEED_NAMES) - set(index.get("sources", {}))
    if missing:
        raise FeedError(f"index.json 未登记来源: {sorted(missing)}")
    return index


def load_feeds(base: str) -> dict:
    """加载 index.json 及其登记的全部来源数组。"""
    index = load_index(base)
    feeds = {"index": index}
    for name in FEED_NAMES:
        rows = _read_json(base, name)
        if not isinstance(rows, list) or not rows:
            raise FeedError(f"来源 {name} 必须是非空 JSON 数组")
        feeds[name] = rows
    return feeds
