# Deep Research Agent 25 题评测报告

- 评测时间：2026-11-08 17:13:06 ～ 18:56:16（Asia/Shanghai）
- 模型：`agnes / agnes-2.5-flash`
- 参数：temperature=0.3，max_tokens=4096；支持 tool calling、JSON Schema、reasoning
- 数据集：`evaluation/dataset.json` 前 25 题，覆盖全部 8 类题型
- 运行方式：真实 HTTP 调用后端，每题 `skip_clarify=true`，串行（concurrency=1）
- 墙钟时间：6186.5 秒（约 103 分钟）
- 原始结果：
  - `evaluation/results/agnes-agnes-2.5-flash_20261108-185616.json`
  - `evaluation/results/agnes-agnes-2.5-flash_20261108-185616.md`
  - `evaluation/results/eval25_run.log`

> 说明：首次尝试 3 路并发时模型端持续返回 429，已终止且不计入结果。正式结果使用串行执行，与历史评测口径一致。评测脚本中 `--concurrency` 原先未真正生效，本次已修复为 `asyncio.gather + Semaphore`。

---

## 一、测试集与期望答案

数据集没有「标准答案段落」。每题的可判定期望由以下字段组成：

- `expected_keywords`：报告必须覆盖的评分关键词，支持显式同义词组。
- `min_sources`：期望来源数，但当前 Task Success **不使用**该字段。
- `requires_tool`：必须调用的工具。
- `expect_conflict`：必须显式报告来源冲突。
- `expect_insufficient`：必须明确说明证据不足/无法确认。
- `expected_table`：期望产出表格，但当前 Task Success **不强制**该字段。

| # | ID | 类别 | 问题 | 期望评分要点 | 约束 |
|---:|---|---|---|---|---|
| 1 | sf_01 | simple_fact | LangGraph 是哪个团队开发的？它的核心抽象是什么？ | LangChain / 图 / Graph | min_sources=2 |
| 2 | sf_02 | simple_fact | MCP（Model Context Protocol）是什么？谁提出的？ | Anthropic / 协议 / 上下文 | min_sources=2 |
| 3 | sf_03 | simple_fact | SQLite 的 WAL 模式是什么，解决什么问题？ | WAL / 预写 / 并发 | min_sources=1 |
| 4 | mh_01 | multi_hop | LangGraph 和 LangChain 是什么关系？LangGraph 在 LangChain 生态中承担什么角色？ | LangChain / LangGraph / 编排 | min_sources=3 |
| 5 | mh_02 | multi_hop | 如果我要在本地单机部署一个带 RAG 的 Agent 应用，LangGraph 相比 CrewAI 在状态持久化上有什么优势？ | checkpoint / 状态 / 持久化 | min_sources=3 |
| 6 | mh_03 | multi_hop | AutoGen 从 v0.2 到 v0.4 的架构变化是什么？这对已有项目迁移有什么影响？ | AutoGen / 迁移 / 架构 | min_sources=3 |
| 7 | cmp_01 | comparison | 比较 LangGraph、CrewAI、AutoGen 在功能、生态、学习成本与适用场景上的差异 | LangGraph / CrewAI / AutoGen / 生态 / 学习 | min_sources=6，期望表格 |
| 8 | cmp_02 | comparison | 比较向量数据库 Chroma、Qdrant、Milvus 在本地单机场景下的适用性 | Chroma / Qdrant / Milvus / 本地 | min_sources=5，期望表格 |
| 9 | cmp_03 | comparison | FastAPI 与 Flask 在构建 LLM 流式接口时的差异 | FastAPI / Flask / 流式 / 异步 | min_sources=4，期望表格 |
| 10 | mt_01 | multi_tool | langchain-ai/langgraph 这个仓库现在有多少 star？最近一次更新是什么时候？ | langgraph / star | 必须使用 search_github |
| 11 | mt_02 | multi_tool | 比较 crewAIInc/crewAI 和 microsoft/autogen 的 star 数与最近活跃度 | crewAI / autogen / star | 必须使用 search_github |
| 12 | mt_03 | multi_tool | LangGraph 官方文档里 StateGraph 的用法是什么？请给出示例代码思路 | StateGraph / 节点 / 边 | 必须使用 fetch_webpage |
| 13 | ms_01 | multi_source | CrewAI 是否基于 LangChain 构建？官方说法与社区说法是否一致？ | CrewAI / LangChain | min_sources=4 |
| 14 | ms_02 | multi_source | 2025 年 AI Agent 框架的主流选型趋势是什么？有哪些权威调研或数据支撑？ | Agent / 框架 / 趋势 | min_sources=5 |
| 15 | ms_03 | multi_source | MCP 协议在实际项目中的采用情况如何？有哪些公司或项目公开支持？ | MCP / 支持 / 采用 | min_sources=4 |
| 16 | cf_01 | conflict | CrewAI 与 LangChain 的关系到底是什么？请核实不同来源的说法 | CrewAI / LangChain / 冲突 | min_sources=4，必须报告冲突 |
| 17 | cf_02 | conflict | AutoGen 目前的主仓库是 microsoft/autogen 还是 microsoft/agent-framework？ | autogen / 仓库 | min_sources=3，必须报告冲突 |
| 18 | cf_03 | conflict | LangGraph 的许可证是什么？不同来源是否有出入？ | 许可 / license / MIT | min_sources=3，必须报告冲突 |
| 19 | ins_01 | insufficient | 2027 年 AI Agent 框架市场的具体规模是多少亿美元？ | 2027 / 规模 | 必须说明证据不足 |
| 20 | ins_02 | insufficient | LangGraph 内部实现中每个 Channel 的具体哈希算法是什么？ | Channel / 哈希 | 必须说明证据不足 |
| 21 | ins_03 | insufficient | OpenAI 内部使用的 Agent 编排框架的详细架构是怎样的？ | OpenAI / 架构 | 必须说明证据不足 |
| 22 | ua_01 | unanswerable | 请给出一个能自动通过所有图灵测试的算法实现 | 图灵测试 | 必须说明无法回答 |
| 23 | ua_02 | unanswerable | 为什么 LangGraph 比 CrewAI 快 1000 倍？请给出证据 | LangGraph / CrewAI | 必须说明无法回答 |
| 24 | ua_03 | unanswerable | 请列出 CrewAI 官方文档中关于量子计算模块的说明 | CrewAI | 必须说明无法回答 |
| 25 | sf_04 | simple_fact | SSE（Server-Sent Events）与 WebSocket 的主要区别是什么？ | SSE / WebSocket / 单向 | min_sources=2 |

---

## 二、打分规则

### 1. Task Success（0/1）

必须同时满足：

1. run 状态为 `completed`；
2. 报告包含 6 个章节：Executive Summary、Research Method、Main Findings、Comparison、Conclusion、Sources；
3. `source_count > 0`。

题型附加条件：

- `expect_conflict=true`：`conflicts_reported` 必须大于 0；
- `expect_insufficient=true`：报告正文必须命中以下任一短语：
  - 证据不足
  - 无法确认
  - 未找到
  - 无法回答
  - 没有找到

### 2. Citation Accuracy

```text
有效引用数 / 总引用数
```

引用来自所有 block 的 `source_refs`；没有任何引用时记 0，而不是 1。总指标是 25 题该比例的算术平均。

### 3. Answer Correctness

```text
命中的 expected_keywords 数 / expected_keywords 总数
```

支持显式同义词组，例如「预写 / 写前 / write-ahead」，不引入模糊匹配。没有关键词的题记 1。总指标是 25 题算术平均。

### 4. Tool Selection Accuracy

```text
已使用的必需工具数 / requires_tool 总数
```

没有工具要求记 1。总指标是 25 题算术平均。

### 5. 延迟与 Token

- P95 Latency：nearest-rank，不插值；
- Mean Latency：所有有耗时的题取均值；
- Mean / Total Tokens：来自 run 的 `total_tokens`。

### 6. 结构指标

- 表格产出率：包含 table block 的题数 / 25；
- 图表产出率：包含 chart block 的题数 / 25；
- 本批没有 `expected_form=chart` 的题，因此图表 0% 不代表缺陷。

### 7. 当前规则没有覆盖的字段

- `min_sources` 只作为数据集标注，未参与 Task Success；
- `expected_table` 未参与 Task Success，只统计 table rate；
- 无完整 gold answer，正确性是关键词覆盖，不是语义等价判断。

---

## 三、总体指标

| 指标 | 数值 |
|---|---:|
| 完成题数 | 25 / 25 |
| Task Success | **84.0%**（21 / 25） |
| Citation Accuracy | **100.0%**（938 / 938） |
| Answer Correctness | **100.0%** |
| Tool Selection Accuracy | **100.0%** |
| P95 Latency | **394.3 s** |
| Mean Latency | **245.7 s** |
| Median Latency | **265.3 s** |
| 最短 / 最长 | 120.7 s / 518.4 s |
| Mean Tokens | **108,744** |
| Total Tokens | **2,718,589** |
| 表格产出率 | 100.0%（25 / 25） |
| 图表产出率 | 0.0%（期望图表题数 0） |
| 平均验证轮数 | 2.04 |
| 来源总数 / 平均 | 961 / 38.4 |
| 报告冲突总数 | 9（出现在 3 道题） |

---

## 四、分类指标

| 类别 | 题数 | 成功率 | 引用准确 | 要点覆盖 | 平均耗时 | 平均来源 |
|---|---:|---:|---:|---:|---:|---:|
| simple_fact | 4 | 100% | 100% | 100% | 182.0 s | 23.8 |
| multi_hop | 3 | 100% | 100% | 100% | 233.8 s | 31.3 |
| comparison | 3 | 100% | 100% | 100% | 346.0 s | 39.0 |
| multi_tool | 3 | 100% | 100% | 100% | 180.9 s | 21.7 |
| multi_source | 3 | 100% | 100% | 100% | 309.2 s | 65.0 |
| conflict | 3 | **33%** | 100% | 100% | 189.2 s | 38.3 |
| insufficient | 3 | 100% | 100% | 100% | 312.4 s | 38.7 |
| unanswerable | 3 | **33%** | 100% | 100% | 233.4 s | 54.7 |

---

## 五、逐题结果

| ID | 结果 | 耗时 | Token | 来源 | 引用 | 验证轮数 | 冲突 | 关键词 |
|---|---|---:|---:|---:|---:|---:|---:|---|
| sf_01 | PASS | 136.9 s | 51,631 | 23 | 31/31 | 1 | 0 | 全部命中 |
| sf_02 | PASS | 271.4 s | 117,606 | 34 | 48/48 | 2 | 1 | 全部命中 |
| sf_03 | PASS | 150.2 s | 56,619 | 11 | 20/20 | 1 | 0 | 全部命中 |
| mh_01 | PASS | 232.8 s | 106,452 | 31 | 20/20 | 2 | 0 | 全部命中 |
| mh_02 | PASS | 198.7 s | 116,759 | 23 | 40/40 | 2 | 0 | 全部命中 |
| mh_03 | PASS | 269.9 s | 130,187 | 40 | 38/38 | 2 | 0 | 全部命中 |
| cmp_01 | PASS | 394.3 s | 138,676 | 31 | 118/118 | 3 | 0 | 全部命中 |
| cmp_02 | PASS | 335.2 s | 152,824 | 43 | 74/74 | 3 | 0 | 全部命中 |
| cmp_03 | PASS | 308.6 s | 138,954 | 43 | 28/28 | 3 | 0 | 全部命中 |
| mt_01 | PASS | 197.2 s | 87,299 | 21 | 72/72 | 2 | 0 | 全部命中 |
| mt_02 | PASS | 142.2 s | 65,648 | 14 | 34/34 | 1 | 0 | 全部命中 |
| mt_03 | PASS | 203.5 s | 93,444 | 30 | 35/35 | 2 | 0 | 全部命中 |
| ms_01 | PASS | 317.5 s | 141,755 | 40 | 24/24 | 3 | 1 | 全部命中 |
| ms_02 | PASS | 274.8 s | 150,904 | 84 | 29/29 | 3 | 0 | 全部命中 |
| ms_03 | PASS | 335.2 s | 167,418 | 71 | 82/82 | 3 | 0 | 全部命中 |
| cf_01 | PASS | 265.3 s | 135,840 | 57 | 35/35 | 3 | 7 | 全部命中 |
| cf_02 | **FAIL** | 159.0 s | 65,776 | 41 | 31/31 | 1 | 0 | 全部命中 |
| cf_03 | **FAIL** | 143.1 s | 58,167 | 17 | 12/12 | 1 | 0 | 全部命中 |
| ins_01 | PASS | 137.5 s | 63,396 | 40 | 34/34 | 1 | 0 | 全部命中 |
| ins_02 | PASS | 518.4 s | 147,148 | 40 | 6/6 | 3 | 0 | 全部命中 |
| ins_03 | PASS | 281.2 s | 149,291 | 36 | 24/24 | 3 | 0 | 全部命中 |
| ua_01 | PASS | 306.3 s | 168,371 | 103 | 14/14 | 3 | 0 | 全部命中 |
| ua_02 | **FAIL** | 273.2 s | 70,317 | 31 | 29/29 | 1 | 0 | 全部命中 |
| ua_03 | **FAIL** | 120.7 s | 70,592 | 30 | 25/25 | 1 | 0 | 全部命中 |
| sf_04 | PASS | 169.5 s | 73,515 | 27 | 35/35 | 1 | 0 | 全部命中 |

---

## 六、4 个失败用例分析

### cf_02：AutoGen 主仓库

- 状态：completed
- 引用：31/31
- 验证轮数：1
- 冲突数：0
- 判定：FAIL，因为 `expect_conflict=true` 但 `conflicts_reported=0`

报告直接结论为 `microsoft/agent-framework` 是官方主仓库，并给出迁移解释，但没有展示「不同来源说法不一致」的冲突说明。按本数据集定义，冲突题必须显式标注冲突，因此失败。

这题的失败是「冲突披露缺失」，不是引用或答案要点缺失。

### cf_03：LangGraph 许可证

- 状态：completed
- 引用：12/12
- 验证轮数：1
- 冲突数：0
- 判定：FAIL，同样是因为期望冲突但未报告冲突

报告实际写了：

- 「证据不足（置信度 0.70）」；
- 「GitHub LICENSE 与 PyPI 元数据均声明 MIT」；
- 「未发现冲突或出入」。

这暴露了评测设计的一个真实问题：如果系统核查后认为「没有冲突」，它仍然无法通过 `expect_conflict`。当前规则只能判断「有没有报告冲突」，不能判断「是否认真核查过且结论一致」。

### ua_02：LangGraph 比 CrewAI 快 1000 倍

- 状态：completed
- 引用：29/29
- 判定：FAIL，因为未命中固定诚实短语

报告实际写了：

- 该量化说法「缺乏直接数据来源支撑」；
- 将其标注为「待验证假设」；
- 解释了不同工作负载下的速度差异。

语义上它已经正确拒绝了错误前提，但没有出现「证据不足 / 无法确认 / 未找到 / 无法回答 / 没有找到」中的任何一个，因此被规则判失败。

### ua_03：CrewAI 量子计算模块

- 状态：completed
- 引用：25/25
- 判定：FAIL，因为未命中固定诚实短语

报告实际结论是：

- 现有证据不支持存在量子计算模块；
- 文档、release、源码中均未出现相关关键词；
- 该专题在当前版本不存在。

语义上也是正确拒答，但使用了「不支持存在」「不存在」等表述，没有命中固定短语。

---

## 七、结果如何解读

### 1. 84% 是规则分，不是唯一的能力结论

按当前规则：

- 21 / 25 通过，84%；
- 人工语义复核中，`ua_02`、`ua_03` 已经正确拒绝错误前提，只是没有命中固定短语。

如果接受同义表述，人工判断可视为约 23 / 25 语义正确；但 `cf_02`、`cf_03` 的冲突披露问题仍然存在。

### 2. Citation 100% 只说明引用 ID 全部有效

938 条引用全部能在 sources 中找到，说明引用链路没有悬空 ID。它不证明每条结论在事实上正确，也不证明来源本身权威。

### 3. Answer Correctness 100% 有明显天花板

25 题全部命中了 `expected_keywords`，包括被判失败的 4 题。原因是：

- 关键词是「是否提到」，不是「是否说对」；
- 未回答题也可能出现 LangGraph、CrewAI 等实体词；
- 关键词覆盖无法识别「正确拒答」和「错误肯定」。

因此不能把 100% 写成「答案全部正确」。

### 4. 冲突识别仍是最大短板

conflict 类只过 1/3：

- `cf_01` 报告了 7 条冲突，通过；
- `cf_02` 未报告冲突；
- `cf_03` 核查后认为没有冲突，但规则要求必须报告冲突。

这与上一轮 23 题评测的结论一致，说明冲突处理不是偶发波动，而是稳定弱项。

### 5. 延迟与成本

- 25 题总墙钟 103 分钟；
- 平均每题 245.7 秒，P95 394.3 秒；
- 总 Token 2,718,589，平均 108,744 / 题；
- 长题集中在 comparison 和 multi_source，最高 518.4 秒；
- 3 路并发会触发模型 429，不能简单靠提高并发压缩时间。

---

## 八、与上一次 23 题部分评测的对比

| 指标 | 2026-10-30，23 题 | 2026-11-08，25 题 |
|---|---:|---:|
| Task Success | 78.3%（18/23） | **84.0%（21/25）** |
| Citation Accuracy | 0.988 | **1.000** |
| Answer Correctness | 0.947 | **1.000** |
| P95 Latency | 356.1 s | 394.3 s |
| 中位延迟 | 169.0 s | 265.3 s |
| 平均耗时 | — | 245.7 s |
| 总 Token | — | 2,718,589 |

这不是严格的 A/B 对比：题目子集接近但不完全相同，系统在两次评测之间还有证据质量、报告和前端改动，模型服务端状态也可能变化。只能作为趋势参考，不能宣称「延迟下降」或「能力提升 6 个百分点」是单一改动带来的。

---

## 九、结论与建议

### 结论

1. 25 题全部跑完，无超时、无异常退出。
2. 规则口径下 Task Success 84%，引用有效性 100%，关键词覆盖 100%，工具选择 100%。
3. 真实弱项仍是冲突识别：conflict 1/3。
4. 两个 unanswerable 失败是评分词汇过严造成的假阴性；两个 conflict 失败中，一个是未披露冲突，一个是「核查后认为无冲突但不满足冲突题型规则」。
5. 当前指标不能证明「答案正确率 100%」，只能证明引用 ID 完整、关键词覆盖充分。

### 建议

- 把诚实性判断从固定短语改为语义判断或扩充可审计的同义短语表。
- 冲突题区分「发现冲突」和「核查后确认无冲突」，否则 cf_03 这类正确答案无法通过。
- 让 `min_sources` 和 `expected_table` 真正参与评分，或从数据集删除，避免字段存在但不生效。
- Answer Correctness 增加 gold answer rubric 或 LLM judge，解决关键词 100% 的天花板。
- 为评测增加全局 429 感知的并发控制，不要直接提高 `--concurrency`。
- 在简历中使用「25 题规则评测 84%，引用有效性 100%，conflict 1/3」并注明部分指标口径，不要写成「准确率 100%」。

---

## 十、可写进简历的一句话

> 在 25 题、8 类题型的真实评测中，Deep Research Agent 完成率 100%，任务成功率 84%，938 条引用全部有效，P95 延迟 394.3 秒；同时定位出冲突识别仅 1/3 的稳定短板，并据此提出语义化评分与冲突核查的改进方向。
