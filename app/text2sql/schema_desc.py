"""供给给模型的 schema 描述。

设计要点：不是把全库 DDL 原样塞给模型（token 爆炸 + 干扰多），
而是"带业务注释的精简版"——尤其把口径陷阱写进注释，这是 M4 语义层的过渡形态。

M4 之后这里会被"按指标路由的相关表子集"替代：问良率只给良率相关的 3 张表。
"""

SCHEMA_TEXT = """-- 产线
lines(id, code, name, workshop)  -- code: L1/L2/L3/L4

-- 产品
products(id, code, name)

-- 批次产量（核心表，一行 = 某天某班某线某产品的一个批次）
production_records(
  id, record_date,        -- 生产日期
  shift,                  -- 早班/中班/夜班
  line_id -> lines.id, product_id -> products.id,
  lot_code,               -- 批次号，全库唯一
  input_qty,              -- 投入数
  qualified_qty,          -- 一次合格数
  rework_qty,             -- 送返工数
  scrap_qty               -- 报废数
)
-- 恒等式: qualified_qty + rework_qty + scrap_qty = input_qty

-- 返工回流（口径陷阱表！）
rework_results(id, lot_code -> production_records.lot_code, return_date, requalified_qty)
-- 良率口径：
--   直通率 FPY = SUM(qualified_qty) / SUM(input_qty)
--   良率(含返工) = (SUM(qualified_qty) + SUM(requalified_qty)) / SUM(input_qty)
--   requalified 必须按 lot_code 关联回批次，再按批次的生产日期分组

-- 缺陷记录（不绑批次！与 production_records 只能按 日期+产线 对齐）
defect_records(id, record_date, line_id -> lines.id, product_id -> products.id, defect_type, qty)

-- 工单
work_orders(id, order_code, product_id, line_id, planned_qty, completed_qty, status, created_date)

-- 在制品每日快照（存量，禁止跨天 SUM）
wip_snapshots(id, snap_date, line_id, product_id, wip_qty)"""
