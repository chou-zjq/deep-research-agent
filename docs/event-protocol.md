# 事件协议 v1

> 前后端唯一契约。**字段只增不改**；新增能力用新 `type`，不改已有字段语义。

---

## 1. 信封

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

| 字段 | 类型 | 说明 |
|---|---|---|
| `seq` | int | 每个 run 内从 1 开始单调递增，**连续无洞** |
| `run_id` | str | run 标识 |
| `ts` | str | 带时区偏移的 ISO 时间（前端直接显示，不猜时区） |
| `type` | str | 事件类型，见下表 |
| `node` | str \| null | 产生事件的节点：`clarify` / `planner` / `researcher` / `verifier` / `reporter` / `runtime` |
| `status` | str \| null | 该事件语义下的状态，见各事件说明 |
| `duration_ms` | int \| null | 仅耗时类事件有值 |
| `payload` | object | 事件负载，结构由 `type` 决定 |

### 为什么 `seq` 必须连续

SSE 断线重连时前端带 `Last-Event-ID: N`，服务端补发 `seq > N` 的全部事件。
如果 seq 有洞，前端无法判断「是漏了还是本来就没有」，只能全量重拉。
`EventBus.emit()` 是唯一分配 seq 的地方，`dao.append_event()` 只负责持久化，
两者不会产生分叉。

---

## 2. 事件类型全集（v1，共 20 个）

### 生命周期

| type | node | payload | 说明 |
|---|---|---|---|
| `run_started` | runtime | `{question, model}` | run 启动。`model` 是本次快照 |
| `run_finished` | runtime | `{status, duration_ms, evidence_count, report_version, error}` | 终态。`status` ∈ completed/failed/paused/cancelled |
| `error` | 任意 | `{message, code?, node}` | 可恢复错误。run 级错误码见 §4 |

### 澄清（§4.2）

| type | node | payload | 说明 |
|---|---|---|---|
| `clarification_asked` | clarify | `{clarification: Clarification}` | 卡片已落库后才发。结构见 §3.1 |
| `clarification_answered` | clarify | `{answers, summary, source, skipped?}` | `source` ∈ user/default；`skipped=true` 表示 0 问 |
| `clarification_timeout` | clarify | `{message, answers}` | 等待超时，已自动采用默认值 |

### 规划

| type | node | payload | 说明 |
|---|---|---|---|
| `plan_created` | planner | `{plan: Plan}` | 任务列表，结构见 §3.2 |
| `plan_updated` | planner | `{plan?, note}` | 计划因插话/验证结果调整 |

### 执行

| type | node | payload | 说明 |
|---|---|---|---|
| `task_started` | researcher | `{task_id, question, index, total}` | |
| `task_finished` | researcher | `{task_id, status, evidence_count, error?}` | `status` ∈ done/failed/skipped |
| `tool_call` | researcher | `{tool, args, ok, error?, error_code?}` + `duration_ms` | 每次工具调用一条 |
| `tool_result` | researcher | `{tool, truncated, ...}` | 预留，当前版本未单独发（结果并在 `tool_call` 里） |
| `evidence_added` | researcher | `{evidence: SourceItem}` | 一条证据一个事件，结构见 §3.3 |

### 验证

| type | node | payload | 说明 |
|---|---|---|---|
| `verification` | verifier | `{sufficient, confidence, missing[], conflicts[], follow_up_questions[], reason, round, max_rounds}` | `conflicts` 非空表示来源矛盾 |

### 记忆与产物

| type | node | payload | 说明 |
|---|---|---|---|
| `memory_updated` | clarify/任意 | `{memory: Memory, summary}` | 记忆变更 |
| `artifact_updated` | runtime | `{kind}` 或 `{status, from, note}` 或 `{phase}` | 见 §5 |

### 交互

| type | node | payload | 说明 |
|---|---|---|---|
| `interrupt_received` | runtime | `{reason, evidence_count}` | 硬中断。证据已保留 |
| `steer_applied` | runtime | `{message, note, queue_depth?}` | 软插话。`note` 固定为「已收到，将在下一步生效」 |

### 流式与统计

| type | node | payload | 说明 |
|---|---|---|---|
| `report_delta` | reporter | `{text}` | 报告正文增量（打字机效果） |
| `token_usage` | runtime | `{total_tokens, guard}` | 收尾时发一次 |

---

## 3. 关键 payload 结构

### 3.1 Clarification

```json
{
  "run_id": "r_x",
  "allow_skip": true,
  "questions": [
    {
      "id": "q_output_form",
      "dimension": "output_form",
      "title": "产出形态？",
      "type": "single",
      "options": [
        {"id": "table", "label": "对比表为主", "description": "便于逐项比较", "recommended": true},
        {"id": "chart", "label": "图表为主", "description": "柱/饼图呈现", "recommended": false}
      ],
      "default": ["table"],
      "allow_custom": true,
      "required": true
    }
  ]
}
```

约束（由 Pydantic 强制）：
- `dimension` 只能是 6 个固定值之一，**不允许发明新维度**
- `questions` 最多 4 个，同一维度不能问两次
- `single`/`multi` 的 `options` 必须 2–4 个
- `default` 必须引用存在的 option id
- `label` ≤ 12 字，`description` ≤ 20 字，`title` ≤ 20 字

### 3.2 Plan

```json
{
  "objective": "比较三个框架的差异",
  "rationale": "按功能/生态/学习成本/场景四维并行检索",
  "tasks": [
    {
      "id": "T1",
      "question": "LangGraph 的核心架构是什么",
      "purpose": "建立基础事实",
      "suggested_tools": ["search_web", "fetch_webpage"],
      "depends_on": [],
      "status": "pending",
      "attempts": 0,
      "evidence_ids": [],
      "error": null
    }
  ]
}
```

### 3.3 SourceItem（evidence）

```json
{
  "id": "S1",
  "title": "LangGraph 官方文档",
  "url": "https://langchain-ai.github.io/langgraph/",
  "domain": "langchain-ai.github.io",
  "source_type": "webpage",
  "retrieved_at": "2026-10-27T20:22:15+08:00",
  "task_id": "T1",
  "snippet": "LangGraph is a low-level orchestration framework..."
}
```

---

## 4. 错误码

| code | 含义 | 可恢复 |
|---|---|---|
| `max_steps` | 超过最大步数 | 提高预算后重试 |
| `max_tool_calls` | 超过工具调用上限 | 同上 |
| `token_budget` | 超过 token 预算 | 同上 |
| `timeout` | run 总时长超限 | 缩小问题范围 |
| `invalid_args` | 工具参数不合法 | 改参数 |
| `auth_failed` | LLM 鉴权失败 | 换 key |
| `connect_error` | 网络不通 | 检查网络/代理 |
| `json_schema_unsupported` | 模型不支持结构化输出 | 已自动降级 |

---

## 5. `artifact_updated` 的三种 payload

这个事件承担三种语义，用 payload 形状区分（前端按字段判断）：

```json
// ① 产物变更
{"kind": "report", "version": 2}

// ② 状态流转
{"status": "researching", "from": "planning", "note": "进入 researching 阶段"}

// ③ 阶段提示
{"phase": "writing", "total": 4}
```

---

## 6. SSE 传输

```
GET /runs/{run_id}/events
Last-Event-ID: 42        ← 浏览器 EventSource 自动带；也支持 ?last_event_id=42
```

响应（标准 SSE 帧）：

```
id: 43
event: tool_call
data: {"seq":43,"run_id":"r_x","ts":"...","type":"tool_call",...}

```

- 每 15s 一次心跳注释行，防止代理掐断
- 断线后：先按 `Last-Event-ID` 从 `events` 表补发，再挂实时流
- 已终态的 run 不会挂 SSE（否则页面永远不 idle）

### 幂等保证

前端 `reduceEvent` 用 `seq` 判重：`event.seq <= state.seq` 直接跳过。
即使补发与实时流有重叠，也不会重复渲染。

---

## 7. 兼容性规则

1. **加字段安全**：前端必须忽略不认识的字段
2. **加事件类型安全**：前端 `default` 分支丢弃未知类型
3. **改字段语义 = 破坏性变更**：必须发 v2，靠 `type` 或新端点区分
4. **删字段禁止**：至少保留一个版本周期

---

## 8. 前端消费示例

```ts
// 事件归约（frontend/src/store/eventReducer.ts）
export function reduceEvent(state: RunLiveState, event: AppEvent): RunLiveState {
  if (event.seq <= state.seq) return state  // 幂等
  switch (event.type) {
    case 'clarification_asked':
      return { ...state, status: 'clarifying', clarification: event.payload.clarification }
    case 'evidence_added':
      return { ...state, sources: [...state.sources, event.payload.evidence] }
    // ...
    default:
      return { ...state, seq: event.seq }  // 未知类型只推进 seq
  }
}
```
