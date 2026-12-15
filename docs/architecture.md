# 架构说明

> 本文回答三个问题：**系统由哪些部分组成**、**一次研究请求怎么流动**、**为什么这样分层**。
> 只描述已实现的代码，不做未来规划。

---

## 1. 全局视图

```
┌──────────────────────────────────────────────────────────────────────┐
│ React 19 + TS + Vite (frontend/)                                      │
│   Sessions │ Conversation + Timeline │ Artifact Panel                 │
│                     ↕ Zustand（事件归约单 store）                       │
└───────────────┬──────────────────────────────┬───────────────────────┘
                │ REST                         │ SSE (Last-Event-ID)
┌───────────────▼──────────────────────────────▼───────────────────────┐
│ FastAPI (backend/app/api/)                                            │
│   /runs · /messages · /clarifications · /interrupt · /resume          │
│   /events · /artifacts · /report · /sources · /settings · /health      │
│   RunManager：内存 task 注册表 + EventBus（asyncio.Queue）              │
└───────────────┬───────────────────────────────────────────────────────┘
                │
┌───────────────▼───────────────────────────────────────────────────────┐
│ LangGraph Runtime (backend/app/agent/research_graph.py)               │
│                                                                        │
│   Clarify ──→ Planner ──→ Researcher ──→ Verifier ──┬─→ Reporter → END │
│   (可选)                     ↑                      │                  │
│                              └──── insufficient ─────┘                  │
│                                                                        │
│   Memory（工作记忆）· SteerQueue（插话）· Guard（步数/预算/去重）        │
└───────────────┬───────────────────────────────────────────────────────┘
                │ MCP Client (stdio) 或 直调
┌───────────────▼───────────────────────────────────────────────────────┐
│ Tool Layer                                                            │
│   直调：backend/app/tools/registry.py + 4 个工具                       │
│   MCP ：backend/mcp_server/server.py（stdio，同一批工具）               │
└───────────────┬───────────────────────────────────────────────────────┘
                │
┌───────────────▼───────────────────────────────────────────────────────┐
│ SQLite (backend/data/app.db)                                          │
│   runs · messages · clarifications · events · memory_items            │
│   sources · artifacts · traces · settings                             │
└───────────────────────────────────────────────────────────────────────┘
```

---

## 2. 一次研究请求的完整流动

以「比较 LangGraph、CrewAI、AutoGen」为例：

### 阶段 1：创建与澄清

```
POST /runs {question, skip_clarify:false}
  → RunManager.create()        建 RunRecord + 落库 runs 表 + 写入 goal 记忆
  → RunManager.start()         起 asyncio.Task，立即返回 201（不阻塞）
  → 后台 _drive():
      generate_clarification()  LLM 从 6 个固定维度里挑 2-4 个
      → 先落库 clarifications 表，再切状态 clarifying，再发事件
      → 停在 clarifying，等前端 POST /clarifications
```

**为什么先落库再切状态**：反过来的话，前端看到 `status=clarifying` 时数据库里还没有卡片，
刷新页面会看到「等待澄清但没有卡片」的空窗（实测踩过这个竞态）。

### 阶段 2：流水线

```
Planner   → complete_structured(Plan)          → apply_budget() 按题裁剪任务数
Researcher→ 每个 Task 内跑受限工具循环          → 工具结果转 Evidence，逐条发事件 + 落 sources 表
Verifier  → complete_structured(Verification)  → sufficient=false 且有 follow_up → 回环
Reporter  → complete_structured(Report)        → normalize → 校验 → 悬空引用剔除/补齐
```

**状态推进的唯一入口**是 `EventHooks.on_phase()`：图在节点入口调它，它再调
`RunManager._transition()`。早期版本在 `_run_pipeline` 里手工 transition，
漏了 `researching → verifying` 这一跳，导致 `researching → writing` 被判非法、整个 run 失败。

#### 2.1 证据质量：三层门控

「搜到了」不等于「查清了」。这条链路上有三个各自独立的失败点，
任何一层出问题，表现都一样：**报告看起来正常，但结论虚**。

```
工具层   只能搜网页 → 拿不到「v1.2.0 于某日发布、新增了什么」
         ↓ 新增 github_releases / github_file
证据层   30 条全是摘要、webpage=0，词典/电商站也进池
         ↓ 域名分层 + 相关性打分 + junk 丢弃；只有 webpage/github 算实质证据
流程层   Verifier 判「不足」却从不回环
         ↓ 修掉 looks_simple() 误判（它会把复杂题压成 max_rounds=1）
```

三个关键实现细节，都是踩坑后才补的：

| 机制 | 位置 | 为什么必须这样 |
| --- | --- | --- |
| changelog 自动跟进 | `tools/github_ext.py::_follow_changelog` | release body 常只有一句「详见 changelog」+ 链接。指望模型自己跟进不可靠（实测经常只引用不读），改成工具内确定性动作 |
| URL 模板推导 | `_learn_changelog_template` | 有的 release body 一个链接都没有（如 MCP `2025-03-26`）。从同批 release 学 `.../{tag}/changelog` 模板再套用，而非硬编码某项目 URL |
| 首版无 changelog | `changelog_status="absent_initial_revision"` | 首个发布版本没有 changelog 是**必然**的。不显式标注，Verifier 会连烧 3 轮要求补一份不存在的东西 |

#### 2.2 Verifier 的基准是「用户问题」，不是「计划任务」

计划由 LLM 生成，可能包含超出问题范围的探索项（问「版本演进」却排了
「各客户端支持情况」「star 趋势」）。若拿计划当验收标准，Verifier 会因
「用户没问的东西没查到」反复判不足，白烧回环预算。
因此 prompt 里明确区分：**问题 = 判断基准，计划 = 手段**。

#### 2.3 evidence_brief 的取样与截断语义

Verifier 只看得到证据的一个窗口（`max_items` + 每条字符配额）。
这里踩过两次同一类错误，都是「证据在库里、但没进窗口」：

1. 按收集顺序取前 N 条 → `github_releases` 的版本记录排在第 15 条之后全被截掉
2. 只按 `(relevance, len)` 排序 → 4 条 star/fork 指标（rel 0.90，几十字）
   挤掉 20k 字的 changelog（rel 0.85）

现在的规则：相关度为主，**内容 ≥1500 字的证据等效 +0.05 相关度**（有上限）。
另外截断必须显式标注「…(本条另有 N 字未展示，证据本身是完整的)」——
否则 Verifier 会把展示配额误判成数据缺失，连续要求「读取被截断的部分」。

#### 2.4 大文件读取

`github_file` 读 CHANGELOG 这类几十万字的文件时，
前 15k 字可能全是自动生成的目录（Kubernetes 就是）。原实现只保留前 N 字，
结果「读了 CHANGELOG 却查不到任何废弃条目」。现在：

- `_strip_generated_toc` 剥掉文件前部的 `MUNGE:GENERATED_TOC` 块
- `_smart_truncate` 保留头 70% + 尾 20%（长文档的结论总在末尾）
- `focus` 参数按关键词返回命中片段（`focus="Deprecated"` 实测取到 40 处真实条目）

### 阶段 3：收尾

```
_finish(completed)
  → 发 token_usage / run_finished
  → sync_memory / sync_report / sync_evidence_artifact 落库
  → runs.status = completed
```

---

## 3. 事件协议：前后端唯一契约

```json
{
  "seq": 42,
  "run_id": "r_01JABCD",
  "ts": "2026-10-27T20:22:15.123+08:00",
  "type": "tool_call",
  "node": "researcher",
  "status": "running",
  "duration_ms": null,
  "payload": {}
}
```

- **只增不改**：新增能力用新 `type`，不改已有字段语义
- `seq` 单调递增且**连续无洞**，是 SSE 断线补发的依据
- 每个事件同时：① 进内存 `EventBus` 队列（实时推送）② 写 `events` 表（补发/审计）
- 前端 `reduceEvent(state, event) → state` 是纯函数，所有 UI 状态都由它推导

详见 [event-protocol.md](./event-protocol.md)。

---

## 4. 关键分层决策

### 4.1 为什么事件是唯一契约

前端要画的东西（进度条、时间线、工具卡、报告、Trace）全部能从事件流推导。
如果每个视图各调一个接口，就会出现「进度条说 3/5，时间线显示 4 个任务」这种不一致。
一套事件流 + 一个 reducer，天然不会自相矛盾。

### 4.2 为什么 RunManager 持有 asyncio.Task

单进程单用户，不需要外部队列。`{run_id: Task}` + `{run_id: Queue}` 就是全部运行态。
进程重启时把残留的 running 标为 paused（`persistence.recover_on_startup()`），
用户点「继续」从 checkpoint 恢复。生产化才需要换消息队列，现在不做。

### 4.3 为什么 Reporter 输出块数组而不是 Markdown

- 表格能排序/导出 CSV，图表能点回来源 —— Markdown 字符串做不到
- 引用能结构化校验（悬空引用直接让模型重生成）
- 导出 Markdown 是**降级路径**，不是主路径

### 4.4 为什么工具实现只有一份

MCP 路径和直调路径共用 `app/tools/` 里的执行器。MCP server 只是「另一条发现通道」。
如果各写一份，两条路径的结果迟早漂移（L7 验收要求「同一 query 结果一致」）。

### 4.5 为什么降级路径这么多

实测中真实出现过：
- 模型不输出 block 的 `type` 字段 → 15 个块全报 `union_tag_not_found` → 整篇报告作废
- 模型把约束说明拼进 `title` → 超 120 字 → 整个 run 变 `failed`
- 模型完全不给 `source_refs` → 引用准确率 0
- 模型给的 option id 是 `overview`/`report` 而不是我们的 `brief`/`standard` → 用户选择静默失效

这些都不是「模型不听话」的道德问题，而是**必须在代码里兜住的工程问题**。
每一处都在 `report_normalizer.py` / `reporter.py` / `clarify.py` 里有对应处理，
并在 `tests/` 里有回归测试。

---

## 5. 数据模型要点

| 表 | 作用 | 关键设计 |
|---|---|---|
| `runs` | 会话主体 | `model_snapshot_json` 记录本次用的模型，评测可比性的前提 |
| `events` | 事件流 | `(run_id, seq)` 唯一，SSE 补发的数据源 |
| `sources` | 证据 | 按 `(run_id, url_fingerprint)` 去重；**物理主键是 `run_id:evidence_id`**；`relevance` 落库（漏了它排序/筛选全失效） |
| `artifacts` | plan/report/trace/evidence | 统一容器，侧栏加视图不用加表 |
| `memory_items` | 工作记忆 | 物理主键同样带 run 前缀 |
| `settings` | 模型盒子 | 存 api_key 明文（本地单机），但读接口一律掩码 |

> **两个踩过的坑**：`sources.id` 和 `memory_items.id` 最初直接用 `S1`/`m1` 当全局主键，
> 第二个 run 就撞 UNIQUE 约束。现在都用 `{run_id}:{short_id}` 作物理主键，
> 对外仍返回短 id（前端用它做引用角标）。

---

## 6. 预算与保护

| 闸 | 默认值 | 触顶行为 |
|---|---|---|
| `max_steps` | 40 | 发 `error` 事件，优雅收尾 |
| `max_tool_calls` | 60 | 同上 |
| 单工具超时 | 5–55s（按工具） | 该步标记 failed，流水线继续 |
| run 总时长 | 900s | 主动中止 |
| 相同 (tool,args) | 去重 | 检出即终止该任务 |
| token 预算 | 400k | 主动收尾 |

另外两处**按题收紧**的预算（不是隐藏降级，是显式取舍）：
- `apply_budget()`：简单事实题任务数裁到 2，对比题保留 4
- `effective_rounds()`：简单事实题只验证 1 轮

实测效果：简单题平均耗时 240s → 133s，引用准确率反而从 92% 升到 100%
（轮数少了，模型没机会在后续轮次里丢掉引用格式）。

---

## 7. 目录与职责

```
backend/app/
├─ api/          REST 路由（runs/events/artifacts/settings/health）
├─ agent/        Agent 核心
│   ├─ loop.py            L2 手写循环（保留作对照）
│   ├─ graph.py           L4 单 Agent 图
│   ├─ research_graph.py  L5 研究流水线
│   ├─ clarify.py         澄清卡生成 + 答案→约束映射
│   ├─ memory.py          工作记忆（上限/淘汰/注入预算）
│   ├─ events.py          事件信封 + EventBus
│   ├─ runtime_manager.py RunManager（状态机/插话/中断）
│   ├─ persistence.py     内存态 ↔ SQLite 桥接
│   ├─ guard.py           防跑飞
│   └─ reporter.py        报告生成 + 校验 + 降级
├─ tools/        工具注册表 + 4 个工具实现
├─ database/     SQLAlchemy 模型 + DAO
└─ services/     LLM Client / 模型配置 / 掩码 / TLS

backend/mcp_server/   MCP server（stdio）
evaluation/           评测数据集 + 执行器 + 指标
frontend/src/         React 工作台
```
