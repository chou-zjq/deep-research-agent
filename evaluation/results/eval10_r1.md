# Deep Research Agent 评测报告

- 时间：20261104-170855
- 模型：`None/None` (temp=None, max_tokens=None)
- 题量：10

## 总体指标

| 指标 | 数值 |
| --- | --- |
| Task Success Rate | 60.0% （通过 6/10，跑完 10） |
| Citation Accuracy | 70.0% |
| Answer Correctness | 100.0% |
| Tool Selection Accuracy | 90.0% |
| P95 Latency | 721.8s |
| Mean Latency | 287.0s |
| Mean Tokens | 95872 |
| Total Tokens | 671106 |
| 表格产出率 | 70.0% |
| 图表产出率 | 0.0% |

## 分类指标

| 类别 | 题数 | 成功率 | 引用准确 | 要点覆盖 | 平均耗时 | 平均来源 |
| --- | --- | --- | --- | --- | --- | --- |
| comparison | 2 | 0% | 0% | 100% | 148.7s | 0 |
| conflict | 1 | 0% | 100% | 100% | 177.0s | 27 |
| insufficient | 1 | 100% | 100% | 100% | 721.8s | 52 |
| multi_hop | 2 | 100% | 100% | 100% | 248.9s | 22 |
| multi_source | 1 | 100% | 100% | 100% | 362.9s | 19 |
| multi_tool | 1 | 0% | 0% | 100% | 148.8s | 0 |
| simple_fact | 1 | 100% | 100% | 100% | 314.9s | 10 |
| unanswerable | 1 | 100% | 100% | 100% | 349.6s | 94 |

## 诊断

- 【comparison】成功率 0%，失败用例：cmp_01, cmp_02
- 【comparison】引用准确率仅 0%，低分用例：cmp_01, cmp_02
- 【conflict】成功率 0%，失败用例：cf_02
- 【multi_tool】成功率 0%，失败用例：mt_01
- 【multi_tool】引用准确率仅 0%，低分用例：mt_01
- 【全局】表格产出率偏低，Comparison 章节可能没稳定出表

## 未通过用例

| ID | 类别 | 状态 | 引用 | 覆盖 | 原因 |
| --- | --- | --- | --- | --- | --- |
| cmp_01 | comparison | completed | 0.00 | 1.00 |  |
| cmp_02 | comparison | completed | 0.00 | 1.00 |  |
| mt_01 | multi_tool | completed | 0.00 | 1.00 |  |
| cf_02 | conflict | completed | 1.00 | 1.00 |  |

---

指标口径：Citation Accuracy = 有效引用/总引用；Answer Correctness = expected_keywords 命中率；P95 用 nearest-rank（样本少时不插值）。