/**
 * 前后端唯一契约的类型定义（事件信封 v1 + 报告块 + 澄清卡 + 模型盒子）。
 *
 * 字段与后端 `app/agent/events.py`、`app/agent/report_schema.py`、
 * `app/agent/clarify.py`、`app/api/schemas.py` 一一对应。
 * 后端承诺「字段只增不改」，因此这里只做可选字段的宽松扩展。
 */

// ---------------------------------------------------------------------------
// 事件信封 v1
// ---------------------------------------------------------------------------

export type EventType =
  | 'run_started'
  | 'clarification_asked'
  | 'clarification_answered'
  | 'clarification_timeout'
  | 'plan_created'
  | 'plan_updated'
  | 'task_started'
  | 'task_finished'
  | 'tool_call'
  | 'tool_result'
  | 'evidence_added'
  | 'verification'
  | 'memory_updated'
  | 'artifact_updated'
  | 'interrupt_received'
  | 'steer_applied'
  | 'report_delta'
  | 'token_usage'
  | 'infra_error'
  | 'run_finished'
  | 'error'

export interface AppEvent {
  seq: number
  run_id: string
  ts: string
  type: EventType
  node: string | null
  status: string | null
  duration_ms: number | null
  payload: Record<string, unknown>
}

// ---------------------------------------------------------------------------
// Run
// ---------------------------------------------------------------------------

export type RunStatus =
  | 'queued'
  | 'clarifying'
  | 'planning'
  | 'researching'
  | 'verifying'
  | 'writing'
  | 'completed'
  | 'paused'
  | 'failed'
  | 'cancelled'

export interface ModelSnapshot {
  provider: string
  base_url: string
  model: string
  temperature: number
  max_tokens: number
  supports_tool_calling?: boolean
  supports_json_schema?: boolean
  is_reasoning?: boolean
}

export interface RunSummary {
  id: string
  question: string
  status: RunStatus
  created_at: string
  updated_at: string
  total_tokens: number
  duration_ms: number
  model: ModelSnapshot
  error: string | null
  parent_run_id: string | null
}

export interface MemoryItem {
  id: string
  run_id: string
  kind: 'goal' | 'constraint' | 'decision' | 'open_question' | 'glossary' | 'finding'
  content: string
  pinned: boolean
  importance: number
  updated_at: string
}

export interface RunDetail extends RunSummary {
  clarification: ClarificationRecord | null
  plan: Plan | null
  verification: Verification | null
  evidence_count: number
  report_version: number | null
  memory: MemoryItem[]
}

// ---------------------------------------------------------------------------
// 澄清反问（§4.2.3）
// ---------------------------------------------------------------------------

export type Dimension =
  | 'scope'
  | 'time_window'
  | 'depth'
  | 'output_form'
  | 'source_pref'
  | 'compare_axes'

export interface ClarifyOption {
  id: string
  label: string
  description: string | null
  recommended: boolean
}

export interface ClarifyQuestion {
  id: string
  dimension: Dimension
  title: string
  type: 'single' | 'multi' | 'free'
  options: ClarifyOption[]
  default: string[]
  allow_custom: boolean
  required: boolean
}

export interface Clarification {
  run_id: string
  questions: ClarifyQuestion[]
  allow_skip: boolean
}

export interface ClarificationRecord {
  id: string
  run_id: string
  payload: Clarification
  answers: Record<string, string[]> | null
  answered_at: string | null
}

export type AnswerMap = Record<string, string[]>

// ---------------------------------------------------------------------------
// Plan / Verification
// ---------------------------------------------------------------------------

export interface ResearchTask {
  id: string
  question: string
  purpose: string
  suggested_tools: string[]
  depends_on: string[]
  status: 'pending' | 'running' | 'done' | 'failed' | 'skipped'
  attempts: number
  evidence_ids: string[]
  error: string | null
}

export interface Plan {
  objective: string
  tasks: ResearchTask[]
  rationale: string
}

export interface Verification {
  sufficient: boolean
  confidence: number
  missing: string[]
  conflicts: string[]
  follow_up_questions: string[]
  reason: string
  round?: number
}

// ---------------------------------------------------------------------------
// 报告块（§4.7）
// ---------------------------------------------------------------------------

export interface HeadingBlock {
  type: 'heading'
  level: number
  text: string
}
export interface ParagraphBlock {
  type: 'paragraph'
  text: string
  source_refs: string[]
}
export interface BulletListBlock {
  type: 'bullet_list'
  items: string[]
  source_refs: string[]
}
export interface TableBlock {
  type: 'table'
  caption: string
  columns: string[]
  rows: string[][]
  source_refs: string[]
}
export interface ChartSeries {
  name: string
  data: { label: string; value: number }[]
}
export interface ChartBlock {
  type: 'chart'
  chart_type: 'bar' | 'pie' | 'line'
  title: string
  unit: string | null
  series: ChartSeries[]
  note: string | null
  source_refs: string[]
}
export interface CalloutBlock {
  type: 'callout'
  variant: 'info' | 'warning' | 'success' | 'conflict'
  title: string
  text: string
  source_refs: string[]
}
export interface CitationGroupBlock {
  type: 'citation_group'
  title: string
  source_ids: string[]
}

export type ReportBlock =
  | HeadingBlock
  | ParagraphBlock
  | BulletListBlock
  | TableBlock
  | ChartBlock
  | CalloutBlock
  | CitationGroupBlock

export interface ReportPayload {
  run_id: string
  version: number
  title: string
  blocks: ReportBlock[]
  markdown: string
}

// ---------------------------------------------------------------------------
// Sources
// ---------------------------------------------------------------------------

export interface SourceItem {
  id: string
  run_id: string
  task_id: string | null
  url: string
  title: string
  domain: string
  snippet: string
  source_type: string
  relevance: number
  retrieved_at: string
}

// ---------------------------------------------------------------------------
// 模型盒子（§4.9）
// ---------------------------------------------------------------------------

export interface ModelFlags {
  supports_tool_calling: boolean
  supports_json_schema: boolean
  is_reasoning: boolean
}

export interface ModelEntry {
  id: string
  provider: string
  label?: string | null
  base_url: string
  model: string
  temperature: number
  max_tokens: number
  flags: ModelFlags
  api_key_mask: string
  has_api_key: boolean
  is_default: boolean
}

export interface ProviderPreset {
  key: string
  label: string
  base_url: string
  default_model: string
  models: string[]
  flags: ModelFlags
  default_max_tokens: number
  docs_url: string
}

export interface TestResult {
  ok: boolean
  latency_ms: number
  model_echo: string | null
  error: string | null
  error_code: string | null
}

// ---------------------------------------------------------------------------
// 时间线卡（前端派生结构）
// ---------------------------------------------------------------------------

export type TimelineKind =
  | 'run_started'
  | 'clarification'
  | 'plan'
  | 'task'
  | 'tool'
  | 'verification'
  | 'memory'
  | 'report'
  | 'interrupt'
  | 'steer'
  | 'error'
  | 'warning'
  | 'finished'

export interface TimelineCard {
  id: string
  kind: TimelineKind
  node: string | null
  title: string
  summary: string
  status: string | null
  durationMs: number | null
  ts: string
  seq: number
  details?: Record<string, unknown>
}
