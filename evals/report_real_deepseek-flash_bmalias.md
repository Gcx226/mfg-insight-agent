# Golden Set 评测报告

- 用例数：32
- 通过：32（通过率 100%）
- 数据：seed=42，60 天，结束日 2026-12-31（完全可复现）
- Provider：deepseek-flash @ https://api.deepseek.com/v1

## 模型侧信号

- 降级到兜底查询的用例：0（Text2SQL 自纠错用尽后由确定性查询接管）
- 平均自纠错轮次：0.05（0 = 一次生成即可执行）
- 用例累计墙钟耗时：118 秒（含前置问）

## 分维度通过率

| 维度 | 通过/总数 |
|------|-----------|
| 数值正确（对标手写查询） | 14/14 |
| 异常检测 | 3/3 |
| 意图识别（指标正确） | 20/20 |
| knowledge | 2/2 |
| 参数解析（产线/时间窗口） | 19/19 |
| 拒答正确（口径拦截/澄清） | 6/6 |

## 用例明细

| 用例 | 问题 | 结果 | 失败原因 | 实际意图 | 纠错轮次 | 耗时(ms) |
|---|---|---|---|---|---|---|
| yield_l3_7d | L3 最近一周的良率 | PASS |  | yield_with_rework / L3 / 2026-12-25 / 2026-12-31 | 0 | 4368 |
| fpy_l3_7d | L3 最近一周的直通率 | PASS |  | fpy / L3 / 2026-12-25 / 2026-12-31 | 0 | 4374 |
| prod_lines_yesterday | 各产线昨天的产量 | PASS |  | production / 2026-12-30 / 2026-12-30 | 0 | 3292 |
| wip_now | 现在的 WIP 是多少 | PASS |  | wip | 0 | 3531 |
| prod_l2_7d | L2 最近一周的产量 | PASS |  | production / L2 / 2026-12-25 / 2026-12-31 | 0 | 4083 |
| yield_l1_30d | L1 最近 30 天的良率 | PASS |  | yield_with_rework / L1 / 2026-12-02 / 2026-12-31 | 0 | 14252 |
| fpy_all_7d | 全部产线最近一周的直通率 | PASS |  | fpy / 2026-12-25 / 2026-12-31 | 0 | 3324 |
| prod_today | 今天的产量 | PASS |  | production / 2026-12-31 / 2026-12-31 | 0 | 2664 |
| wip_30d | 最近一个月的 WIP | PASS |  | wip / 2026-12-02 / 2026-12-31 | 0 | 5225 |
| yield_l4_yesterday | L4 昨天的良率 | PASS |  | yield_with_rework / L4 / 2026-12-30 / 2026-12-30 | 0 | 2273 |
| defect_all | 所有产线的缺陷密度怎么样 | PASS |  | defect_density | 0 | 8975 |
| scrap_l2_yesterday | 昨天 L2 的报废率 | PASS |  | scrap_rate / L2 / 2026-12-30 / 2026-12-30 | 0 | 2748 |
| scrap_lines_30d | 上个月各产线的报废率 | PASS |  | scrap_rate / 2026-12-02 / 2026-12-31 | 0 | 3519 |
| fpy_l3_30d | 上个月 L3 的直通率 | PASS |  | fpy / L3 / 2026-12-02 / 2026-12-31 | 0 | 6983 |
| wip_recent | 最近的在制品情况 | PASS |  | wip | 0 | 3372 |
| yield_all_7d | 最近一周的良率 | PASS |  | yield_with_rework / 2026-12-25 / 2026-12-31 | 0 | 4566 |
| fpy_l1_yesterday | 昨天 L1 的直通率 | PASS |  | fpy / L1 / 2026-12-30 / 2026-12-30 | 0 | 2430 |
| yield_l2_30d | L2 最近 30 天的良率 | PASS |  | yield_with_rework / L2 / 2026-12-02 / 2026-12-31 | 0 | 8947 |
| prod_last_week | 上周的产量怎么样 | PASS |  | production / 2026-12-25 / 2026-12-31 | 0 | 3674 |
| anomaly_l3 | L3 最近有什么异常 | PASS |  | anomaly / L3 | — | 897 |
| anomaly_l3_30d | L3 最近 30 天有什么异常 | PASS |  | anomaly / L3 / 2026-12-02 / 2026-12-31 | — | 656 |
| anomaly_none | L3 12 月 5 号到 12 月 10 号有什么异常 | PASS |  | anomaly / L3 / 2026-12-05 / 2026-12-10 | — | 877 |
| ambiguous_yield | 上周的合格率怎么样 | PASS |  | yield / 2026-12-25 / 2026-12-31 | — | 497 |
| unregistered | 交付达成率怎么样 | PASS |  | delivery_rate | — | 462 |
| empty_wip | 2020年初的WIP | PASS |  | wip / 2020-01-01 / 2020-03-31 | — | 4992 |
| empty_prod | 2020 年的产量 | PASS |  | production / 2020-01-01 / 2020-12-31 | — | 1494 |
| unknown_oee | 现在的设备稼动率 | PASS |  | unknown / 2026-12-31 / 2026-12-31 | — | 826 |
| unknown_weather | 今天天气怎么样 | PASS |  | unknown | — | 635 |
| knowledge_yield | 良率怎么算 | PASS |  | knowledge | — | 2718 |
| knowledge_no_evidence | 设备稼动率怎么算 | PASS |  | knowledge | — | 495 |
| merge_group_by | 按产线分呢 | PASS |  | yield_with_rework / L3 / 2026-12-25 / 2026-12-31 | 1 | 6159 |
| merge_window | 那最近一周呢 | PASS |  | production / 2026-12-25 / 2026-12-31 | 0 | 4863 |
