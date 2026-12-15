"""MES 领域模型。

设计说明（这段就是面试时"数据模型为什么这么设计"的答案）：

1. production_records 以"批次(lot)"为粒度 —— 制造业的最小追溯单元。
   一行 = 某天某班某线某产品的一个批次：投入/合格/返工/报废。
2. rework_results 独立成表（而不是并回原批次）—— 这就是**口径陷阱**：
   - 直通率 FPY = 合格数 / 投入数（返工不算合格）
   - 良率(含返工) = (合格数 + 返工合格数) / 投入数
   两个口径在真实工厂里都存在，报错口径的取数 90% 出在这里。
   Text2SQL 模型如果不知道口径，写出来的 SQL 必然二选一瞎猜。
3. wip_snapshots 是"每日快照"而不是流水累计 —— WIP 是存量不是流量，
   快照表才能回答"某天的在制品是多少"。
4. defect_records 只挂在产线+日期上（不绑批次）—— 故意留的 schema linking 难度：
   缺陷数与批次合格数不能直接 join 出"批次良率"，模型必须理解两表口径。
"""

from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Product(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(100))


class Line(Base):
    __tablename__ = "lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(10), unique=True)
    name: Mapped[str] = mapped_column(String(50))
    workshop: Mapped[str] = mapped_column(String(50))


class ProductionRecord(Base):
    """批次粒度的产量记录。"""

    __tablename__ = "production_records"

    id: Mapped[int] = mapped_column(primary_key=True)
    record_date: Mapped[date] = mapped_column(Date, index=True)
    shift: Mapped[str] = mapped_column(String(10))  # 早班/中班/夜班
    line_id: Mapped[int] = mapped_column(ForeignKey("lines.id"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    lot_code: Mapped[str] = mapped_column(String(40), unique=True, index=True)

    input_qty: Mapped[int] = mapped_column(Integer)  # 投入数
    qualified_qty: Mapped[int] = mapped_column(Integer)  # 一次合格数
    rework_qty: Mapped[int] = mapped_column(Integer)  # 送返工数
    scrap_qty: Mapped[int] = mapped_column(Integer)  # 报废数

    # 恒等式: qualified + rework + scrap == input（生成器保证）


class ReworkResult(Base):
    """返工批次回流结果。注意：与 production_records 是 1:1（按 lot_code 关联），
    但业务上"返工可能分多次回流"——M4 的语义层会处理这个口径。"""

    __tablename__ = "rework_results"

    id: Mapped[int] = mapped_column(primary_key=True)
    lot_code: Mapped[str] = mapped_column(String(40), index=True)
    return_date: Mapped[date] = mapped_column(Date, index=True)
    requalified_qty: Mapped[int] = mapped_column(Integer)  # 返工后合格数


class DefectRecord(Base):
    """缺陷记录（按产线+日期，不绑批次 —— 刻意的 schema linking 难度）。"""

    __tablename__ = "defect_records"

    id: Mapped[int] = mapped_column(primary_key=True)
    record_date: Mapped[date] = mapped_column(Date, index=True)
    line_id: Mapped[int] = mapped_column(ForeignKey("lines.id"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    defect_type: Mapped[str] = mapped_column(String(50))  # 连锡/虚焊/偏移/...
    qty: Mapped[int] = mapped_column(Integer)


class WorkOrder(Base):
    """工单。"""

    __tablename__ = "work_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_code: Mapped[str] = mapped_column(String(30), unique=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    line_id: Mapped[int] = mapped_column(ForeignKey("lines.id"))
    planned_qty: Mapped[int] = mapped_column(Integer)
    completed_qty: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20))  # open / done
    created_date: Mapped[date] = mapped_column(Date)


class WipSnapshot(Base):
    """在制品每日快照：WIP 是存量，不是累计流量。"""

    __tablename__ = "wip_snapshots"
    __table_args__ = (UniqueConstraint("snap_date", "line_id", "product_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    snap_date: Mapped[date] = mapped_column(Date, index=True)
    line_id: Mapped[int] = mapped_column(ForeignKey("lines.id"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    wip_qty: Mapped[int] = mapped_column(Integer)


class ChatMessage(Base):
    """对话消息持久化（M6+）：会话的每一轮问/答都落库。

    设计：
    - session_id 与 SSE 的会话 id 一致；重启后按它恢复
    - intent_json 存"该轮已合并的意图"——服务重启、内存 SessionStore 丢失后，
      下一轮追问仍能从库里恢复 merge 上下文（多轮不因重启而断）
    - 只存对话文本与意图，不存中间事件（SQL/trace 在 trace 层）——
      历史恢复的目的是"继续聊"，不是"回放调试"
    """

    __tablename__ = "chat_messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(String(20), index=True)
    role: Mapped[str] = mapped_column(String(10))  # user / assistant
    content: Mapped[str] = mapped_column(Text)
    intent_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    metric: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, index=True
    )
