"""schema 路由：按指标的相关表生成 prompt 用的表子集。

两个层面不要混淆（面试点）：
- 这里做的是"上下文供给优化"（省 token、减干扰）—— 只给相关表
- 安全边界仍然是 guard 的全量表白名单 —— 路由不放松安全
  模型就算写了子集外的表，guard 一样校验（白名单内非相关表放行但极不常见，
  白名单外一律拒绝）
"""

TABLE_DOCS: dict[str, str] = {
    "lines": "-- 产线 lines(id, code, name, workshop)  -- code: L1/L2/L3/L4",
    "products": "-- 产品 products(id, code, name)",
    "production_records": (
        "-- 批次产量（核心表，一行 = 某天某班某线某产品的一个批次）\n"
        "production_records(id, record_date, shift, line_id -> lines.id, "
        "product_id -> products.id, lot_code, input_qty, qualified_qty, "
        "rework_qty, scrap_qty)\n"
        "-- 恒等式: qualified_qty + rework_qty + scrap_qty = input_qty"
    ),
    "rework_results": (
        "-- 返工回流（口径陷阱表！）\n"
        "rework_results(id, lot_code -> production_records.lot_code, "
        "return_date, requalified_qty)"
    ),
    "defect_records": (
        "-- 缺陷记录（不绑批次！）\n"
        "defect_records(id, record_date, line_id -> lines.id, "
        "product_id -> products.id, defect_type, qty)"
    ),
    "work_orders": (
        "-- 工单\n"
        "work_orders(id, order_code, product_id, line_id, planned_qty, "
        "completed_qty, status, created_date)"
    ),
    "wip_snapshots": (
        "-- 在制品每日快照（存量，禁止跨天 SUM）\n"
        "wip_snapshots(id, snap_date, line_id, product_id, wip_qty)"
    ),
}

# 与 guard.ALLOWED_TABLES 对齐的全量表清单（安全边界在这里定义）
ALL_TABLES = tuple(TABLE_DOCS.keys())


def schema_subset(tables: list[str] | tuple[str, ...]) -> str:
    """按指标的 tables 输出子集描述，顺序稳定（TABLE_DOCS 定义序）。"""
    wanted = set(tables)
    return "\n".join(doc for name, doc in TABLE_DOCS.items() if name in wanted)
