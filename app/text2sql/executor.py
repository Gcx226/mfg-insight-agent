"""安全执行层：占位符参数 + 行数上限 + JSON 可序列化。"""

import re
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import config


class ParamError(Exception):
    """SQL 里的占位符在意图中找不到对应值（消息回灌自纠错）。"""


# 匹配 :name 占位符；(?<![:\w]) 排除 :: 类型转换和普通标识符
PLACEHOLDER_RE = re.compile(r"(?<![:\w]):([a-zA-Z_]\w*)")

# 允许注入的参数名 —— 与 AskIntent 字段一一对应，模型不能自造参数
ALLOWED_PARAMS = {"start", "end", "line", "product"}


def build_params(sql: str, intent) -> dict:
    """从已解析的意图构建参数。占位符没有对应值 → ParamError（触发自纠错）。"""
    params: dict = {}
    for name in sorted(set(PLACEHOLDER_RE.findall(sql))):
        if name not in ALLOWED_PARAMS:
            raise ParamError(
                f"不允许的参数 :{name}（只能用 {sorted(ALLOWED_PARAMS)}）"
            )
        value = getattr(intent, name, None)
        if value in (None, ""):
            raise ParamError(
                f"SQL 用了 :{name}，但当前意图里没有 {name} 值；请去掉该条件或换写法"
            )
        # 日期转 ISO 字符串（SQLite 的 DATE 列存的就是 ISO 文本）
        params[name] = value.isoformat() if isinstance(value, date) else str(value)
    return params


def _jsonable(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def execute_sql(db: Session, sql: str, params: dict) -> list[dict]:
    """执行只读 SQL，返回 list[dict]。SQL 错误向上抛（进入自纠错循环）。"""
    try:
        result = db.execute(text(sql), params or {})
    except SQLAlchemyError as exc:
        # 把驱动报错翻译成能回灌给模型的信息（截断防刷屏）
        raise RuntimeError(f"SQL 执行失败: {str(exc)[:300]}") from exc

    columns = list(result.keys())
    rows = [
        {c: _jsonable(v) for c, v in zip(columns, row)}
        for row in result.fetchmany(config.SQL_MAX_ROWS)
    ]
    return rows
