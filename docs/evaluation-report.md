# 评测报告

> **重要：这不是一次完整评测。**
> 下表来自一次**中途终止**的运行（23/48 题）。终止原因与后续修复见文末「已知问题」。
> 完整 48 题的全量结果尚未产出 —— 单题平均 170 秒、48 题串行约 2.3 小时，
> 期间 GitHub 匿名配额（60 次/小时）会被打满，需要配置 `GITHUB_TOKEN` 才能一次跑完。

## 运行环境

| 项 | 值 |
| --- | --- |
| 模型 | `agnes-2.5-flash`（provider: agnes） |
| 数据集 | `evaluation/dataset.json`，48 题 / 8 类 |
| 并发 | 串行（`--concurrency 1`，避免触发限流） |
| 日期 | 2026-10-30 |
| 原始日志 | `evaluation/results/full_run.log` |

## 结果（23 题样本）

| 指标 | 值 | 口径 |
| --- | --- | --- |
| 已完成题数 | 23 / 48 | 中途终止 |
| 通过（✓） | 18 | 完成 + 6 章节齐全 + 有来源 |
| 未达标（✗） | 4 | 跑完但未满足该类别的判定条件 |
| 异常（!） | 1 | 运行期抛错（见下） |
| Citation Accuracy | **0.988** | 有效引用 / 总引用（n=22，仅统计有引用的题） |
| Answer Correctness | **0.947** | `expected_keywords` 命中率（n=22） |
| P95 Latency | 356.1 s | nearest-rank |
| 中位延迟 | 169.0 s | |

### 分类表现

| 类别 | 通过 | 平均 Citation | 平均 Correctness | 备注 |
| --- | --- | --- | --- | --- |
| simple_fact | 3/3 | 0.98 | 0.89 | |
| multi_hop | 3/3 | 0.99 | 1.00 | |
| comparison | 3/3 | 0.98 | 1.00 | 均产出对比表 |
| multi_tool | 3/3 | 1.00 | 1.00 | GitHub / fetch_webpage 工具均被用上 |
| multi_source | 2/3 | 0.66 | 0.67 | 含唯一一条异常（ms_02） |
| conflict | 1/3 | 0.96 | 0.89 | **最弱项**：3 题里 2 题未显式标注冲突 |
| insufficient | 2/3 | 1.00 | 0.83 | |
| unanswerable | 1/2 | 1.00 | 1.00 | |

## 已知问题

### 1. 异常：`ValidationError for ResearchTask`（ms_02）

```
[14/48] ! ms_02  multi_source  169.0s  src=0  cite=0.00  corr=0.00
        err=ValidationError: 1 validation error for ResearchTask
```

**根因**：Planner 归一化只处理了字段**过长**（`_clip`），没处理**过短**。
`ResearchTask.question` 有 `min_length=4`，模型偶尔给出「RAG」这种 2–3 字的子问题，
构造时直接抛 `ValidationError`，异常冒到 run 级 → 整题 failed。

**已修复**（commit `1ac26c6`）：过短子问题补成「<原问题> 的 <词> 方面」；
一个有效任务都没有时退回内置兜底计划。新增 5 项回归测试。

### 2. conflict 类只过 1/3 —— 真实能力短板

`cf_02` / `cf_03` 都跑完了、引用率也高，但**报告没有显式标注来源冲突**。
这不是流程 bug，是当前实现的真实弱项：

- Verifier 的 `conflicts` 字段经常返回空数组，即使证据里确实存在互相矛盾的说法
- Reporter 只有在收到非空 `conflicts` 时才生成 `callout(variant="conflict")`
- 结果：冲突被「自行调和」了，而协议明确要求「不要自行调和」

未修复。改进方向：让 Verifier 对「同一事实的多个来源表述」做显式比对，
而不是只判断「证据够不够」。

### 3. 终止原因

跑到第 23 题时终止（不是崩溃，是外部限制）：

- 单题平均 170s，累计已超 1 小时
- GitHub 匿名配额 60 次/小时被打满，后续涉及 GitHub 的题会退化为纯网页检索
- 会话超时

## 复现方式

```powershell
# 需先启动后端
cd deep-research-agent
backend\.venv\Scripts\python.exe -m evaluation.evaluate --limit 5      # 冒烟
backend\.venv\Scripts\python.exe -m evaluation.evaluate                # 全量 48 题
backend\.venv\Scripts\python.exe -m evaluation.evaluate --category comparison
```

产物文件名带模型标识（`results/agnes-agnes-2.5-flash_<ts>.json`），保证换模型后指标可比。

> **建议**：跑全量前先在 `.env` 配 `GITHUB_TOKEN`。匿名配额下，
> 48 题里涉及 GitHub 的部分会大面积 403，测出来的指标不能反映真实能力。

## 这轮评测带来的修复

评测不只是打分，它直接暴露了三个真实缺陷，都已修复并加了回归测试：

| 发现 | 修复 |
| --- | --- |
| `ValidationError for ResearchTask`（ms_02） | 子问题过短时补上下文，不再抛错（`1ac26c6`） |
| 证据质量普遍偏低（置信度长期 0.2） | 源质量分层 + changelog 跟进 + 回环修复（见 README「证据质量」章节） |
| 报告「有引用但点不了」 | 块尾统一补来源角标（`d26cfd4`） |
