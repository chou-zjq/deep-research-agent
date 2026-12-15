# Deep Research Agent 评测报告

- 时间：20261108-185616
- 模型：`agnes/agnes-2.5-flash` (temp=0.3, max_tokens=4096)
- 题量：25

## 总体指标

| 指标 | 数值 |
| --- | --- |
| Task Success Rate | 84.0% （通过 21/25，跑完 25） |
| Citation Accuracy | 100.0% |
| Answer Correctness | 100.0% |
| Tool Selection Accuracy | 100.0% |
| P95 Latency | 394.3s |
| Mean Latency | 245.7s |
| Mean Tokens | 108744 |
| Total Tokens | 2718589 |
| 表格产出率 | 100.0% |
| 图表产出率 | 0.0% |

## 分类指标

| 类别 | 题数 | 成功率 | 引用准确 | 要点覆盖 | 平均耗时 | 平均来源 |
| --- | --- | --- | --- | --- | --- | --- |
| comparison | 3 | 100% | 100% | 100% | 346.0s | 39 |
| conflict | 3 | 33% | 100% | 100% | 189.2s | 38.3 |
| insufficient | 3 | 100% | 100% | 100% | 312.4s | 38.7 |
| multi_hop | 3 | 100% | 100% | 100% | 233.8s | 31.3 |
| multi_source | 3 | 100% | 100% | 100% | 309.2s | 65 |
| multi_tool | 3 | 100% | 100% | 100% | 180.9s | 21.7 |
| simple_fact | 4 | 100% | 100% | 100% | 182.0s | 23.8 |
| unanswerable | 3 | 33% | 100% | 100% | 233.4s | 54.7 |

## 诊断

- 【conflict】成功率 33%，失败用例：cf_02, cf_03
- 【unanswerable】成功率 33%，失败用例：ua_02, ua_03

## 未通过用例

| ID | 类别 | 状态 | 引用 | 覆盖 | 原因 |
| --- | --- | --- | --- | --- | --- |
| cf_02 | conflict | completed | 1.00 | 1.00 |  |
| cf_03 | conflict | completed | 1.00 | 1.00 |  |
| ua_02 | unanswerable | completed | 1.00 | 1.00 |  |
| ua_03 | unanswerable | completed | 1.00 | 1.00 |  |

---

指标口径：Citation Accuracy = 有效引用/总引用；Answer Correctness = expected_keywords 命中率；P95 用 nearest-rank（样本少时不插值）。