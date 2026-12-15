"""Golden Set：30 条问题 -> 期望行为（意图/口径/数值/拒答）。

评测的分层边界（面试必讲）：
- 本 golden set 跑在 MockProvider（模拟理想模型）上，测的是**管道**：
  意图合并/口径状态机/SQL 校验/执行/与手写查询的数值对标/拒答
- 模型本身的意图识别率与 SQL 准确率，要设 LLM_API_KEY 后切真实
  provider 重跑同一份用例（runner 支持 provider 参数）—— 用例零改动
- 回归意义：任何管道改动跑 `pytest tests/test_eval.py`，
  30 条用例任何一条变红都说明行为退化 —— "改了 prompt/口径之后
  怎么证明没把别的场景改坏"的标准答案

期望值的时间基准：TODAY = 2026-12-31（与 runner 的固定种子数据对齐，
全量可复现）。last_7_days -> 12-25~12-31；last_30_days -> 12-02~12-31；
yesterday -> 12-30。
"""

from datetime import date

EVAL_TODAY = date(2026, 12, 31)
EVAL_DAYS = 60
EVAL_SEED = 42


class Case:
    def __init__(self, case_id, question, dimensions, **expect):
        self.id = case_id
        self.question = question
        self.dimensions = dimensions  # 归类维度：intent/params/accuracy/refusal/anomaly
        self.expect = expect
        self.setup_question = expect.get("setup_question")  # 多轮用例的前置问


def _d(*dims):
    return list(dims)


GOLDEN_CASES: list[Case] = [
    # ---- 正常查询：意图 + 参数 + 数值对标 ----
    Case("yield_l3_7d", "L3 最近一周的良率", _d("intent", "params", "accuracy"),
         metric="yield_with_rework", line="L3", start="2026-12-25", end="2026-12-31",
         match_service=True),
    Case("fpy_l3_7d", "L3 最近一周的直通率", _d("intent", "params", "accuracy"),
         metric="fpy", line="L3", start="2026-12-25", end="2026-12-31",
         match_service=True),
    Case("prod_lines_yesterday", "各产线昨天的产量", _d("intent", "params"),
         metric="production", start="2026-12-30", end="2026-12-30"),
    Case("wip_now", "现在的 WIP 是多少", _d("intent"), metric="wip"),
    Case("prod_l2_7d", "L2 最近一周的产量", _d("intent", "params", "accuracy"),
         metric="production", line="L2", start="2026-12-25", end="2026-12-31",
         match_service=True),
    Case("yield_l1_30d", "L1 最近 30 天的良率", _d("intent", "params", "accuracy"),
         metric="yield_with_rework", line="L1", start="2026-12-02", end="2026-12-31",
         match_service=True),
    Case("fpy_all_7d", "全部产线最近一周的直通率", _d("intent", "params", "accuracy"),
         metric="fpy", start="2026-12-25", end="2026-12-31", match_service=True),
    Case("prod_today", "今天的产量", _d("intent", "params", "accuracy"),
         metric="production", start="2026-12-31", end="2026-12-31",
         match_service=True),
    Case("wip_30d", "最近一个月的 WIP", _d("intent", "params"),
         metric="wip", start="2026-12-02", end="2026-12-31"),
    Case("yield_l4_yesterday", "L4 昨天的良率", _d("intent", "params", "accuracy"),
         metric="yield_with_rework", line="L4", start="2026-12-30", end="2026-12-30",
         match_service=True),
    Case("defect_all", "所有产线的缺陷密度怎么样", _d("intent"),
         metric="defect_density", data_rows_gt=0),
    Case("scrap_l2_yesterday", "昨天 L2 的报废率", _d("intent", "params"),
         metric="scrap_rate", line="L2", start="2026-12-30", end="2026-12-30"),
    Case("scrap_lines_30d", "上个月各产线的报废率", _d("intent", "params"),
         metric="scrap_rate", start="2026-12-02", end="2026-12-31"),
    Case("fpy_l3_30d", "上个月 L3 的直通率", _d("intent", "params", "accuracy"),
         metric="fpy", line="L3", start="2026-12-02", end="2026-12-31",
         match_service=True),
    Case("wip_recent", "最近的在制品情况", _d("intent"), metric="wip"),
    Case("yield_all_7d", "最近一周的良率", _d("intent", "params", "accuracy"),
         metric="yield_with_rework", start="2026-12-25", end="2026-12-31",
         match_service=True),
    Case("fpy_l1_yesterday", "昨天 L1 的直通率", _d("intent", "params", "accuracy"),
         metric="fpy", line="L1", start="2026-12-30", end="2026-12-30",
         match_service=True),
    Case("yield_l2_30d", "L2 最近 30 天的良率", _d("intent", "params", "accuracy"),
         metric="yield_with_rework", line="L2", start="2026-12-02", end="2026-12-31",
         match_service=True),
    Case("prod_last_week", "上周的产量怎么样", _d("intent", "params", "accuracy"),
         metric="production", start="2026-12-25", end="2026-12-31",
         match_service=True),
    # ---- 异常检测 ----
    Case("anomaly_l3", "L3 最近有什么异常", _d("anomaly", "intent"),
         metric="anomaly", line="L3", anomaly_rows=14),
    Case("anomaly_l3_30d", "L3 最近 30 天有什么异常", _d("anomaly", "params"),
         metric="anomaly", line="L3", start="2026-12-02", end="2026-12-31",
         anomaly_rows=14),
    Case("anomaly_none", "L3 12 月 5 号到 12 月 10 号有什么异常", _d("anomaly"),
         metric="anomaly", line="L3", start="2026-12-05", end="2026-12-10",
         anomaly_rows=0, answer_contains="没有检测到异常"),
    # ---- 拒答/澄清/口径拦截 ----
    Case("ambiguous_yield", "上周的合格率怎么样", _d("refusal"),
         refusal_contains="直通率"),
    Case("unregistered", "交付达成率怎么样", _d("refusal"),
         refusal_contains="登记"),
    Case("empty_wip", "2020年初的WIP", _d("refusal"),
         refusal_contains="没有查到"),
    Case("empty_prod", "2020 年的产量", _d("refusal"),
         refusal_contains="没有查到"),
    Case("unknown_oee", "现在的设备稼动率", _d("refusal"),
         refusal_contains="没能确定"),
    Case("unknown_weather", "今天天气怎么样", _d("refusal"),
         refusal_contains="没能确定"),
    # ---- 知识问答（检索知识库 + 带出处回答，不查数据） ----
    # 断言必须是模型无关的：曾经写死「Mock 知识问答」，Mock 绿、真实模型红。
    Case("knowledge_yield", "良率怎么算", _d("knowledge"),
         metric="knowledge", expect_sources=True,
         answer_contains="返工"),
    Case("knowledge_no_evidence", "设备稼动率怎么算", _d("knowledge"),
         metric="knowledge", expect_sources=False,
         answer_contains="没有找到"),
    # ---- 多轮合并 ----
    Case("merge_group_by", "按产线分呢", _d("params", "accuracy"),
         setup_question="L3 最近一周的良率",
         metric="yield_with_rework", line="L3", start="2026-12-25", end="2026-12-31",
         match_service=True),
    Case("merge_window", "那最近一周呢", _d("params", "accuracy"),
         setup_question="今天的产量",
         metric="production", start="2026-12-25", end="2026-12-31",
         match_service=True),
]
