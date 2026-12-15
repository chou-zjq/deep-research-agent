# Deep Research Agent 评测报告

- 时间：20261103-194938
- 模型：`None/None` (temp=None, max_tokens=None)
- 题量：5

## 总体指标

| 指标 | 数值 |
| --- | --- |
| Task Success Rate | 100.0% (5/5) |
| Citation Accuracy | 100.0% |
| Answer Correctness | 80.0% |
| Tool Selection Accuracy | 100.0% |
| P95 Latency | 376.6s |
| Mean Latency | 269.8s |
| Mean Tokens | 113782 |
| Total Tokens | 568909 |
| 表格产出率 | 100.0% |
| 图表产出率 | 0.0% |

## 分类指标

| 类别 | 题数 | 成功率 | 引用准确 | 要点覆盖 | 平均耗时 | 平均来源 |
| --- | --- | --- | --- | --- | --- | --- |
| multi_hop | 2 | 100% | 100% | 100% | 277.6s | 33 |
| simple_fact | 3 | 100% | 100% | 67% | 264.7s | 20 |

## 诊断

- 【全局】图表产出率极低，检查 output_form=chart 的下游传递

---

指标口径：Citation Accuracy = 有效引用/总引用；Answer Correctness = expected_keywords 命中率；P95 用 nearest-rank（样本少时不插值）。