"""本地状态库（SQLite，标准库 sqlite3）。

来源 feeds 是只读的；合作社继续登记的资料、签领留存、更正受理与
审计追踪写入本地库。所有留存都带出处（assertion/source），
已发原件的证据快照不可变，更正只触发重判与复核提示，不改写历史。
"""

import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS recipes (
    id TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    origin TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS step_up (
    id TEXT NOT NULL,
    issuer TEXT NOT NULL,
    payload TEXT NOT NULL,
    origin TEXT NOT NULL,
    PRIMARY KEY (id, issuer)
);
CREATE TABLE IF NOT EXISTS assertions (
    id TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    origin TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evidence (
    recipe_id TEXT PRIMARY KEY,
    collected_at INTEGER NOT NULL,
    snapshot TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS corrections_received (
    id TEXT PRIMARY KEY,
    received_at INTEGER NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    at_minute INTEGER NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    organization TEXT,
    detail TEXT NOT NULL
);
"""


class Store:
    def __init__(self, path: str | Path = ":memory:"):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ---------- 登记 ----------
    def upsert_recipe(self, row: dict, origin: str) -> None:
        self.conn.execute(
            "INSERT INTO recipes(id, payload, origin) VALUES(?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET payload=excluded.payload, origin=excluded.origin",
            (row["id"], json.dumps(row, ensure_ascii=False), origin),
        )
        self.conn.commit()

    def local_recipes(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT payload, origin FROM recipes WHERE origin != 'feed'"
        ).fetchall()
        return [
            {**json.loads(r["payload"]), "_origin": r["origin"]}
            for r in rows
        ]

    def upsert_step_up(self, row: dict, origin: str) -> None:
        self.conn.execute(
            "INSERT INTO step_up(id, issuer, payload, origin) VALUES(?,?,?,?) "
            "ON CONFLICT(id, issuer) DO UPDATE SET "
            "payload=excluded.payload, origin=excluded.origin",
            (row["id"], row["issuer"], json.dumps(row, ensure_ascii=False), origin),
        )
        self.conn.commit()

    def local_step_up(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT payload, origin FROM step_up WHERE origin != 'feed'"
        ).fetchall()
        return [
            {**json.loads(r["payload"]), "_origin": r["origin"]}
            for r in rows
        ]

    def upsert_assertion(self, row: dict, origin: str) -> None:
        self.conn.execute(
            "INSERT INTO assertions(id, payload, origin) VALUES(?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET payload=excluded.payload, origin=excluded.origin",
            (row["id"], json.dumps(row, ensure_ascii=False), origin),
        )
        self.conn.commit()

    def local_assertions(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT payload, origin FROM assertions WHERE origin != 'feed'"
        ).fetchall()
        return [
            {**json.loads(r["payload"]), "_origin": r["origin"]}
            for r in rows
        ]

    # ---------- 签领留存 ----------
    def save_evidence(self, recipe_id: str, collected_at: int, snapshot: dict) -> None:
        self.conn.execute(
            "INSERT INTO evidence(recipe_id, collected_at, snapshot) VALUES(?,?,?) "
            "ON CONFLICT(recipe_id) DO NOTHING",
            (recipe_id, collected_at, json.dumps(snapshot, ensure_ascii=False)),
        )
        self.conn.commit()

    def evidence(self, recipe_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT collected_at, snapshot FROM evidence WHERE recipe_id=?",
            (recipe_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "collected_at": row["collected_at"],
            "snapshot": json.loads(row["snapshot"]),
        }

    # ---------- 更正受理 ----------
    def receive_correction(self, row: dict, received_at: int) -> bool:
        existed = self.conn.execute(
            "SELECT 1 FROM corrections_received WHERE id=?", (row["id"],)
        ).fetchone()
        if existed:
            return False
        self.conn.execute(
            "INSERT INTO corrections_received(id, received_at, payload) VALUES(?,?,?)",
            (row["id"], received_at, json.dumps(row, ensure_ascii=False)),
        )
        self.conn.commit()
        return True

    def received_corrections(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT payload FROM corrections_received ORDER BY received_at"
        ).fetchall()
        return [json.loads(r["payload"]) for r in rows]

    # ---------- 审计 ----------
    def audit(
        self,
        at_minute: int,
        actor: str,
        action: str,
        organization: str | None,
        detail: dict,
    ) -> None:
        self.conn.execute(
            "INSERT INTO audit_log(at_minute, actor, action, organization, detail) "
            "VALUES(?,?,?,?,?)",
            (at_minute, actor, action, organization, json.dumps(detail, ensure_ascii=False)),
        )
        self.conn.commit()

    def audit_rows(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM audit_log ORDER BY seq"
        ).fetchall()
        return [
            {
                "seq": r["seq"],
                "at_minute": r["at_minute"],
                "actor": r["actor"],
                "action": r["action"],
                "organization": r["organization"],
                "detail": json.loads(r["detail"]),
            }
            for r in rows
        ]
