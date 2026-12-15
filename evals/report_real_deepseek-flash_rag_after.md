# Golden Set 评测报告

- 用例数：32
- 通过：30（通过率 94%）
- 数据：seed=42，60 天，结束日 2026-12-31（完全可复现）
- Provider：deepseek-flash @ https://api.deepseek.com/v1

## 模型侧信号

- 降级到兜底查询的用例：0（Text2SQL 自纠错用尽后由确定性查询接管）
- 平均自纠错轮次：0.14（0 = 一次生成即可执行）
- 用例累计墙钟耗时：121 秒（含前置问）

## 分维度通过率

| 维度 | 通过/总数 |
|------|-----------|
| 数值正确（对标手写查询） | 14/14 |
| 异常检测 | 2/3（67%） |
| 意图识别（指标正确） | 19/20（95%） |
| knowledge | 1/2（50%） |
| 参数解析（产线/时间窗口） | 19/19 |
| 拒答正确（口径拦截/澄清） | 6/6 |

## 用例明细

| 用例 | 问题 | 结果 | 失败原因 | 实际意图 | 纠错轮次 | 耗时(ms) |
|---|---|---|---|---|---|---|
| yield_l3_7d | L3 最近一周的良率 | PASS |  | yield_with_rework / L3 / 2026-12-25 / 2026-12-31 | 0 | 5336 |
| fpy_l3_7d | L3 最近一周的直通率 | PASS |  | fpy / L3 / 2026-12-25 / 2026-12-31 | 0 | 2666 |
| prod_lines_yesterday | 各产线昨天的产量 | PASS |  | production / 2026-12-30 / 2026-12-30 | 0 | 4362 |
| wip_now | 现在的 WIP 是多少 | PASS |  | wip / 2026-12-31 / 2026-12-31 | 0 | 4542 |
| prod_l2_7d | L2 最近一周的产量 | PASS |  | production / L2 / 2026-12-25 / 2026-12-31 | 0 | 3690 |
| yield_l1_30d | L1 最近 30 天的良率 | PASS |  | yield_with_rework / L1 / 2026-12-02 / 2026-12-31 | 0 | 8517 |
| fpy_all_7d | 全部产线最近一周的直通率 | PASS |  | fpy / 2026-12-25 / 2026-12-31 | 0 | 3127 |
| prod_today | 今天的产量 | PASS |  | production / 2026-12-31 / 2026-12-31 | 0 | 3280 |
| wip_30d | 最近一个月的 WIP | PASS |  | wip / 2026-12-02 / 2026-12-31 | 0 | 4628 |
| yield_l4_yesterday | L4 昨天的良率 | PASS |  | yield_with_rework / L4 / 2026-12-30 / 2026-12-30 | 0 | 2875 |
| defect_all | 所有产线的缺陷密度怎么样 | PASS |  | defect_density | 2 | 16017 |
| scrap_l2_yesterday | 昨天 L2 的报废率 | PASS |  | scrap_rate / L2 / 2026-12-30 / 2026-12-30 | 0 | 2586 |
| scrap_lines_30d | 上个月各产线的报废率 | PASS |  | scrap_rate / 2026-12-02 / 2026-12-31 | 0 | 3201 |
| fpy_l3_30d | 上个月 L3 的直通率 | PASS |  | fpy / L3 / 2026-12-02 / 2026-12-31 | 0 | 4527 |
| wip_recent | 最近的在制品情况 | PASS |  | wip / 2026-12-25 / 2026-12-31 | 0 | 3345 |
| yield_all_7d | 最近一周的良率 | PASS |  | yield_with_rework / 2026-12-25 / 2026-12-31 | 0 | 3256 |
| fpy_l1_yesterday | 昨天 L1 的直通率 | PASS |  | fpy / L1 / 2026-12-30 / 2026-12-30 | 0 | 2116 |
| yield_l2_30d | L2 最近 30 天的良率 | PASS |  | yield_with_rework / L2 / 2026-12-02 / 2026-12-31 | 0 | 5157 |
| prod_last_week | 上周的产量怎么样 | PASS |  | production / 2026-12-25 / 2026-12-31 | 0 | 5199 |
| anomaly_l3 | L3 最近有什么异常 | FAIL | 异常天数: 期望 14，实际 0 | anomaly / L3 / 2026-12-25 / 2026-12-31 | — | 1040 |
| anomaly_l3_30d | L3 最近 30 天有什么异常 | PASS |  | anomaly / L3 / 2026-12-02 / 2026-12-31 | — | 911 |
| anomaly_none | L3 12 月 5 号到 12 月 10 号有什么异常 | PASS |  | anomaly / L3 / 2026-12-05 / 2026-12-10 | — | 1033 |
| ambiguous_yield | 上周的合格率怎么样 | PASS |  | yield / 2026-12-25 / 2026-12-31 | — | 661 |
| unregistered | 交付达成率怎么样 | PASS |  | delivery_rate | — | 1179 |
| empty_wip | 2020年初的WIP | PASS |  | wip / 2020-01-01 / 2020-03-31 | — | 2318 |
| empty_prod | 2020 年的产量 | PASS |  | production / 2020-01-01 / 2020-12-31 | — | 2223 |
| unknown_oee | 现在的设备稼动率 | PASS |  | unknown / 2026-12-31 / 2026-12-31 | — | 1176 |
| unknown_weather | 今天天气怎么样 | PASS |  | unknown | — | 744 |
| knowledge_yield | 良率怎么算 | FAIL | 回答缺少关键词「Mock 知识问答」<br>知识问答应带出处，实际为空 | knowledge | — | 3751 |
| knowledge_no_evidence | 设备稼动率怎么算 | PASS |  | knowledge | — | 1003 |
| merge_group_by | 按产线分呢 | PASS |  | yield_with_rework / L3 / 2026-12-25 / 2026-12-31 | 1 | 10128 |
| merge_window | 那最近一周呢 | PASS |  | production / 2026-12-25 / 2026-12-31 | 0 | 5991 |
