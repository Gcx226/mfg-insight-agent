"""SQL 安全闸门：sqlglot AST 校验 + 改写。

三道防线（每道都是面试题）：
1. 只允许单条 SELECT —— DML/DDL/PRAGMA/多语句一律拒绝
2. 表白名单 —— 模型幻觉出 `sqlite_master`、`users` 等表直接拦截
3. 强制 LIMIT —— 没有就注入，超上限就钳制（防止全表扫描打爆服务）

注意：这是"静态防线"。参数值永远不进模型输出 —— 模型只写 :start/:end/:line
占位符，具体值由代码从已解析的意图注入（结构化防注入，比转义字符串可靠）。
"""

import sqlglot
from sqlglot import exp

from app import config
from app.text2sql.schema_desc import SCHEMA_TEXT  # noqa: F401 (re-export 供 prompt 使用)

ALLOWED_TABLES = {
    "lines",
    "products",
    "production_records",
    "rework_results",
    "defect_records",
    "work_orders",
    "wip_snapshots",
}

SQL_DIALECT = "sqlite"


class SQLGuardError(Exception):
    """SQL 未通过安全校验（消息会回灌给模型自纠错）。"""


def check_and_rewrite(sql: str) -> str:
    """校验一条 SQL 并返回改写后的安全版本。不通过则抛 SQLGuardError。"""
    sql = (sql or "").strip().rstrip(";").strip()
    if not sql:
        raise SQLGuardError("空 SQL")

    # 防多语句：只接受恰好一条语句
    try:
        statements = sqlglot.parse(sql, read=SQL_DIALECT)
    except sqlglot.errors.ParseError as exc:
        raise SQLGuardError(f"SQL 解析失败: {str(exc)[:200]}") from exc
    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        raise SQLGuardError("只允许一条 SQL 语句")
    tree = statements[0]

    # 防线 1：顶层必须是 SELECT（顺带挡掉 INSERT/UPDATE/DELETE/DROP/PRAGMA…）
    if not isinstance(tree, exp.Select):
        raise SQLGuardError(
            f"只允许 SELECT 查询，收到: {tree.key.upper()}"
        )

    # 防线 2：所有引用的表（含子查询/CTE 里的）都必须在白名单
    tables = {t.name for t in tree.find_all(exp.Table)}
    illegal = tables - ALLOWED_TABLES
    if illegal:
        raise SQLGuardError(f"访问了未授权的表: {sorted(illegal)}")

    # 防线 3：强制行数上限
    limit_node = tree.args.get("limit")
    if limit_node is not None:
        try:
            current = int(limit_node.args["expression"].this)
        except (KeyError, AttributeError, ValueError, TypeError):
            current = None
        if current is None or current > config.SQL_MAX_ROWS:
            tree = tree.limit(config.SQL_MAX_ROWS)
    else:
        tree = tree.limit(config.SQL_MAX_ROWS)

    rewritten = tree.sql(dialect=SQL_DIALECT)
    return rewritten
