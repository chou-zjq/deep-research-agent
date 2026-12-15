# Deep Research Agent 评测报告

- 时间：20261104-172229
- 模型：`None/None` (temp=None, max_tokens=None)
- 题量：3

## 总体指标

| 指标 | 数值 |
| --- | --- |
| Task Success Rate | 100.0% （通过 3/3，跑完 3） |
| Citation Accuracy | 100.0% |
| Answer Correctness | 100.0% |
| Tool Selection Accuracy | 100.0% |
| P95 Latency | 319.3s |
| Mean Latency | 267.3s |
| Mean Tokens | 114761 |
| Total Tokens | 344283 |
| 表格产出率 | 100.0% |
| 图表产出率 | 0.0% |

## 分类指标

| 类别 | 题数 | 成功率 | 引用准确 | 要点覆盖 | 平均耗时 | 平均来源 |
| --- | --- | --- | --- | --- | --- | --- |
| comparison | 2 | 100% | 100% | 100% | 280.8s | 59 |
| multi_tool | 1 | 100% | 100% | 100% | 240.1s | 16 |

---

指标口径：Citation Accuracy = 有效引用/总引用；Answer Correctness = expected_keywords 命中率；P95 用 nearest-rank（样本少时不插值）。