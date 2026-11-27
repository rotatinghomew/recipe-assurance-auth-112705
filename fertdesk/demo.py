"""按联调资料时序演示完整业务流程。

运行：
    python3 -m fertdesk.demo [feeds目录] [sqlite文件，默认内存库]

时间均为相对 time_origin 的分钟数；演示只读 feeds，过程数据写本地库。
"""

import sys
from pathlib import Path

from .clock import to_iso
from .desk import RecipeDesk, ISSUED, READY, REVIEW, WAITING
from .store import Store

ADMINS = {
    "li-19": {"coop-cedar", "coop-olive"},
    "li-20": {"coop-cedar"},
}


def line(title: str) -> None:
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


def show(view) -> None:
    r = view.recipe
    print(f"[{view.status:7}] {r['id']} {r['organization']}/{r['employee']} "
          f"待办={r['verification_ref']} 时限={r['deadline']}")
    for step in view.next_steps:
        print("    ->", step)


def main() -> None:
    base = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parents[1] / "feeds")
    db_path = sys.argv[2] if len(sys.argv) > 2 else ":memory:"
    store = Store(db_path)
    desk = RecipeDesk.from_base(base, store, admins=ADMINS)
    origin = desk.time_origin

    line("一、低风险浏览：只要求现行机构身份，与强核验映射无关")
    for args in [
        ("samlagri", "u19", "coop-cedar", 20),
        ("north-oidc", "u88", "coop-cedar", 20),
        ("north-oidc", "u11", "coop-olive", 20),
        ("north-oidc", "u19", "coop-cedar", 20),   # 名录上是 li-20，仍可浏览本社公开建议
        ("samlagri", "u19", "coop-olive", 2),      # 名录第 5 分钟才生效
    ]:
        res = desk.browse(*args)
        print(args, "=>", res)

    line("二、rp-1 在 t=36：s02 拼接不同时刻因子且 mobile 已不新鲜，不能签领")
    rp1 = desk.get_recipe("rp-1")
    show(desk.evaluate_recipe(rp1, 36))

    line("三、rp-1 在 t=40：north-oidc 的 o01 是同一交互的双因子，可签领")
    view = desk.evaluate_recipe(rp1, 40)
    show(view)
    assert view.status == READY

    line("四、o03 依赖方是 fert-other、且 north-oidc/u19 名录为 li-20，均被拒")
    bad = desk.engine.evaluate_issue(
        next(a for a in desk.feeds["assertions"] if a["id"] == "o03"),
        request_id="sr-1", employee="li-19", organization="coop-cedar", now=40,
    )
    print("o03 原因码:", bad.reason_codes)

    line("五、rp-2 在 t=42 签领（co-1 第 50 分钟才收到，按发生时资料有效）")
    rp2 = desk.get_recipe("rp-2")
    show(desk.evaluate_recipe(rp2, 42))
    issued = desk.issue("rp-2", "li-19", 42)
    print("签领结果:", issued.status, "原件时刻:", to_iso(origin, 42))

    line("六、rp-3 在 t=44 签领：s04 同交互双因子，samlagri 路由第 40 分钟启用")
    show(desk.issue("rp-3", "li-19", 44))

    line("七、t=45 正式签领 rp-1，留存来源与已证实内容快照")
    show(desk.issue("rp-1", "li-19", 45))
    print("证据快照:", store.evidence("rp-1")["snapshot"]["basis"]["assertion"],
          store.evidence("rp-1")["snapshot"]["basis"]["issuer"])

    line("八、t=50 受理 co-1（m6=mobile 自 37 起撤强核验资格）")
    co1 = next(c for c in desk.feeds["corrections"] if c["id"] == "co-1")
    result = desk.ingest_correction(co1, 50, "admin-li19")
    for item in result["changed"]:
        print("   重判:", item)

    line("九、rp-2 已发件：提示负责人复核，不自动换认证方；rp-1/rp-3 不受牵连")
    show(desk.evaluate_recipe(desk.get_recipe("rp-2"), 55))
    show(desk.evaluate_recipe(desk.get_recipe("rp-1"), 55))
    show(desk.evaluate_recipe(desk.get_recipe("rp-3"), 55))

    line("十、t=53 受理 co-2（m3=daily-mobile 自 30 起撤据），其余单继续有效")
    co2 = next(c for c in desk.feeds["corrections"] if c["id"] == "co-2")
    for item in desk.ingest_correction(co2, 53, "admin-li19")["changed"]:
        print("   重判:", item)

    line("十一、可见性：olive 身份看不到 cedar 的登录与配方信息")
    print("li-19 可见待办:", [r["id"] for r in desk.visible_recipes("li-19", 55)])
    print("li-20 可见待办:", [r["id"] for r in desk.visible_recipes("li-20", 55)])
    try:
        desk.issue("rp-1", "li-20", 55)
    except PermissionError as exc:
        print("跨社签领被拒:", exc)

    line("十二、管理员按来源追查会话与发件（其他合作社数据隐藏）")
    trace = desk.trace_by_issuer("north-oidc", "li-19", 55)
    print("li-19 可见机构:", trace["visible_organizations"])
    print("会话:", [(s["assertion"], s["session"], s["organization"]) for s in trace["sessions"]])
    print("发件:", [(d["recipe"], d["session"]) for d in trace["dispatches"]])
    cedar_only = desk.trace_by_issuer("north-oidc", "li-20", 55)
    print("li-20（仅 cedar 管理员）可见机构:", cedar_only["visible_organizations"])
    print("会话:", [(s["assertion"], s["session"], s["organization"]) for s in cedar_only["sessions"]])
    print("被隐藏的他社条目数:", cedar_only["hidden_count"], "（olive 的 o02 不展示）")

    line("十三、合作社继续登记新资料并发起加强核验")
    desk.register_recipe({
        "id": "rp-4", "verification_ref": "sr-4", "organization": "coop-olive",
        "employee": "li-19", "created": 56, "purpose": "issue",
        "deadline": 80, "collected_at": None,
    }, "li-19", 56)
    desk.open_step_up({
        "id": "sr-4", "recipe": "rp-4", "person": "li-19",
        "organization": "coop-olive", "audience": "fert-lab",
        "issuer": "north-oidc", "opened": 56,
    }, "li-19", 56)
    pending = desk.evaluate_recipe(desk.get_recipe("rp-4"), 57)
    show(pending)
    print("状态常量检查:",
          {WAITING, READY, ISSUED, REVIEW} <= {"waiting", "ready", "issued", "review"})

    store.close()
    print("\n演示完成。")


if __name__ == "__main__":
    main()
