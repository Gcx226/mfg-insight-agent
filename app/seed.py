"""模拟 MES 数据生成器。

三条设计原则：
1. **确定性**：固定 seed => 同样的数据。这是后面 golden set 评测的前提
   —— 数据变了，评测基线就漂了。
2. **口径陷阱**：返工数据回流到 rework_results，"良率"出现两种合法算法。
3. **可讲故事**：故意在 L3 组装线最后 14 天注入质量劣化（报废率 1~3% → 8~14%），
   给 M5 的异常预警工具留一个"必须能被查出来"的真异常。
"""

import random
from datetime import date, timedelta

from sqlalchemy.orm import Session

from app.models import (
    DefectRecord,
    Line,
    Product,
    ProductionRecord,
    ReworkResult,
    WipSnapshot,
    WorkOrder,
)

SHIFTS = ("早班", "中班", "夜班")

LINES = [
    ("L1", "SMT-1", "一号车间"),
    ("L2", "SMT-2", "一号车间"),
    ("L3", "组装线", "二号车间"),
    ("L4", "包装线", "二号车间"),
]

PRODUCTS = [
    ("P101", "主控板 A"),
    ("P102", "主控板 B"),
    ("P201", "电源模块"),
    ("P202", "驱动板"),
    ("P301", "传感器组件"),
    ("P302", "显示屏模组"),
    ("P401", "外壳组件"),
    ("P402", "线束组件"),
    ("P501", "散热模块"),
    ("P502", "包装套件"),
]

DEFECT_TYPES = ("连锡", "虚焊", "偏移", "少料", "划伤", "异物")

# 异常注入参数：L3 最近 N 天质量劣化
ANOMALY_LINE = "L3"
ANOMALY_LAST_DAYS = 14
NORMAL_SCRAP = (0.005, 0.03)  # 正常报废率区间
ANOMALY_SCRAP = (0.08, 0.14)  # 异常期报废率区间
NORMAL_REWORK = (0.02, 0.05)
ANOMALY_REWORK = (0.06, 0.10)
REWORK_RETURN_RATE = 0.7  # 70% 的返工批次会回流
REWORK_PASS_RATE = (0.70, 0.95)  # 返工批次再合格比例


def generate_data(
    db: Session,
    days: int = 90,
    seed: int = 42,
    end_date: date | None = None,
) -> dict[str, int]:
    """清空并重建全部模拟数据，返回各表行数。

    幂等：重复调用结果一致（先删后建 + 固定种子）。
    """
    rng = random.Random(seed)
    end = end_date or date.today()
    start = end - timedelta(days=days - 1)

    # 注意：chat_messages（对话历史）不在此列 —— 重灌的是 MES 模拟数据，
    # 用户对话记录跨重灌保留
    for table in (
        WipSnapshot,
        WorkOrder,
        DefectRecord,
        ReworkResult,
        ProductionRecord,
        Product,
        Line,
    ):
        db.query(table).delete()

    lines = [Line(code=c, name=n, workshop=w) for c, n, w in LINES]
    products = [Product(code=c, name=n) for c, n in PRODUCTS]
    db.add_all(lines)
    db.add_all(products)
    db.flush()  # 拿自增 id

    anomaly_start = end - timedelta(days=ANOMALY_LAST_DAYS - 1)

    n_prod = n_rework = n_defect = n_order = n_wip = 0
    order_seq = 0

    for d_offset in range(days):
        d = start + timedelta(days=d_offset)
        is_anomaly_day = d >= anomaly_start

        for line in lines:
            is_anomaly = is_anomaly_day and line.code == ANOMALY_LINE

            for shift_idx, shift in enumerate(SHIFTS):
                for i in range(rng.randint(1, 2)):  # 每线每班 1~2 个批次
                    product = rng.choice(products)
                    input_qty = rng.randrange(400, 2000, 50)

                    scrap_rate = rng.uniform(
                        *(ANOMALY_SCRAP if is_anomaly else NORMAL_SCRAP)
                    )
                    rework_rate = rng.uniform(
                        *(ANOMALY_REWORK if is_anomaly else NORMAL_REWORK)
                    )
                    scrap = round(input_qty * scrap_rate)
                    rework = round(input_qty * rework_rate)
                    qualified = input_qty - scrap - rework

                    lot_code = f"LOT{d:%Y%m%d}-{line.code}-{chr(65 + shift_idx)}{i + 1}"
                    db.add(
                        ProductionRecord(
                            record_date=d,
                            shift=shift,
                            line_id=line.id,
                            product_id=product.id,
                            lot_code=lot_code,
                            input_qty=input_qty,
                            qualified_qty=qualified,
                            rework_qty=rework,
                            scrap_qty=scrap,
                        )
                    )
                    n_prod += 1

                    # 返工回流（次日，70% 概率）
                    if rework > 0 and rng.random() < REWORK_RETURN_RATE:
                        db.add(
                            ReworkResult(
                                lot_code=lot_code,
                                return_date=d + timedelta(days=1),
                                requalified_qty=round(
                                    rework * rng.uniform(*REWORK_PASS_RATE)
                                ),
                            )
                        )
                        n_rework += 1

                    # 缺陷记录：报废+返工拆到缺陷类型上（不绑批次）
                    remaining = scrap + rework
                    for defect_type in rng.sample(
                        DEFECT_TYPES, k=rng.randint(1, min(3, len(DEFECT_TYPES)))
                    ):
                        if remaining <= 0:
                            break
                        qty = rng.randint(1, max(1, remaining // 2))
                        remaining -= qty
                        db.add(
                            DefectRecord(
                                record_date=d,
                                line_id=line.id,
                                product_id=product.id,
                                defect_type=defect_type,
                                qty=qty,
                            )
                        )
                        n_defect += 1

            # 工单：每线每天 0~1 个
            if rng.random() < 0.5:
                order_seq += 1
                product = rng.choice(products)
                planned = rng.randrange(5000, 20000, 500)
                done = rng.random() < 0.85
                db.add(
                    WorkOrder(
                        order_code=f"WO-{d:%Y%m%d}-{line.code}-{order_seq:04d}",
                        product_id=product.id,
                        line_id=line.id,
                        planned_qty=planned,
                        completed_qty=planned if done else round(planned * rng.uniform(0.3, 0.9)),
                        status="done" if done else "open",
                        created_date=d,
                    )
                )
                n_order += 1

            # WIP 每日快照：每线每天 1 条（绑定随机产品）
            db.add(
                WipSnapshot(
                    snap_date=d,
                    line_id=line.id,
                    product_id=rng.choice(products).id,
                    wip_qty=rng.randrange(200, 3000, 50),
                )
            )
            n_wip += 1

    db.flush()
    return {
        "production_records": n_prod,
        "rework_results": n_rework,
        "defect_records": n_defect,
        "work_orders": n_order,
        "wip_snapshots": n_wip,
        "products": len(products),
        "lines": len(lines),
    }
