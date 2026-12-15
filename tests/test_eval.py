"""Golden Set 回归测试：30 条用例任何一条变红都说明管道行为退化。

这就是"改了口径/prompt/管道之后，怎么证明没把别的场景改坏"的答案。
"""

from evals.runner import run_all


def test_golden_set_full_pass():
    summary = run_all()
    failed = [r for r in summary["results"] if not r["passed"]]
    assert not failed, f"golden set 回归失败: {[(r['id'], r['failures']) for r in failed]}"


def test_golden_set_dimensions_covered():
    summary = run_all()
    dims = set(summary["by_dimension"].keys())
    assert {"intent", "params", "accuracy", "refusal", "anomaly", "knowledge"} <= dims


def test_golden_set_has_32_cases():
    assert summary_count() == 32


def summary_count() -> int:
    from evals.golden_set import GOLDEN_CASES

    return len(GOLDEN_CASES)
