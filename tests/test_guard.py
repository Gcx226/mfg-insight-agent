"""SQL 安全闸门测试：每条防线一个用例。"""

import pytest

from app.text2sql.guard import SQLGuardError, check_and_rewrite


def test_valid_select_gets_limit_injected():
    out = check_and_rewrite("SELECT * FROM production_records")
    assert "LIMIT 200" in out.upper()


def test_existing_small_limit_kept():
    out = check_and_rewrite("SELECT * FROM production_records LIMIT 10")
    assert "LIMIT 10" in out.upper()


def test_existing_big_limit_clamped():
    out = check_and_rewrite("SELECT * FROM production_records LIMIT 100000")
    assert "LIMIT 200" in out.upper()


def test_update_rejected():
    with pytest.raises(SQLGuardError, match="SELECT"):
        check_and_rewrite("UPDATE production_records SET input_qty = 0")


def test_delete_rejected():
    with pytest.raises(SQLGuardError):
        check_and_rewrite("DELETE FROM production_records")


def test_drop_rejected():
    with pytest.raises(SQLGuardError):
        check_and_rewrite("DROP TABLE production_records")


def test_non_whitelist_table_rejected():
    """模型幻觉出系统表/不存在的表：白名单拦截。"""
    with pytest.raises(SQLGuardError, match="未授权"):
        check_and_rewrite("SELECT * FROM sqlite_master")


def test_two_statements_rejected():
    """多语句（语句拼接注入）：拦截。"""
    with pytest.raises(SQLGuardError, match="一条"):
        check_and_rewrite("SELECT 1; SELECT 2")


def test_garbage_rejected():
    with pytest.raises(SQLGuardError):
        check_and_rewrite("这不是SQL")


def test_empty_rejected():
    with pytest.raises(SQLGuardError):
        check_and_rewrite("")


def test_subquery_tables_also_checked():
    """子查询里的表也要过白名单。"""
    with pytest.raises(SQLGuardError):
        check_and_rewrite(
            "SELECT * FROM production_records WHERE id IN (SELECT id FROM secrets)"
        )


def test_placeholders_survive_rewrite():
    """占位符 :start/:end/:line 经 AST 改写后必须保留（参数注入依赖它）。"""
    sql = (
        "SELECT p.record_date FROM production_records p "
        "WHERE p.record_date BETWEEN :start AND :end"
    )
    out = check_and_rewrite(sql)
    assert ":start" in out and ":end" in out


def test_wip_latest_subquery_pattern_passes():
    """项目里真实出现的"最新快照"模式（含标量子查询）必须放行。"""
    sql = (
        "SELECT w.snap_date, l.code, w.wip_qty FROM wip_snapshots w "
        "JOIN lines l ON w.line_id = l.id "
        "WHERE w.snap_date = (SELECT MAX(snap_date) FROM wip_snapshots) "
        "ORDER BY l.code"
    )
    out = check_and_rewrite(sql)
    assert "LIMIT 200" in out.upper()
