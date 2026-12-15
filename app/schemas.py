"""API schema（DTO 层）。"""

from datetime import date

from pydantic import BaseModel, ConfigDict, Field


class SummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    table_counts: dict[str, int]
    date_range: dict[str, date | None]
    lines: list[dict[str, str]]
    products: list[dict[str, str]]


class ReseedRequest(BaseModel):
    days: int = Field(default=90, ge=1, le=365)
    seed: int = Field(default=42)


class ProductionDailyRow(BaseModel):
    date: date
    input_qty: int
    qualified_qty: int
    rework_qty: int
    scrap_qty: int


class YieldRow(BaseModel):
    """一行口径对比：故意把 FPY 和含返工良率并排返回，
    这是语义层价值的第一次具象化 —— 同一份数据，两个"正确答案"。"""

    date: date
    input_qty: int
    qualified_qty: int
    requalified_qty: int
    fpy: float  # 直通率 = 一次合格 / 投入
    yield_with_rework: float  # 良率(含返工) = (一次合格 + 返工合格) / 投入


class WipRow(BaseModel):
    date: date
    line: str
    product: str
    wip_qty: int
