/** 后端 API 客户端。统一走 /api 前缀（vite proxy → 127.0.0.1:8000）。 */

import type {
  AnswerMap,
  Clarification,
  ModelEntry,
  ProviderPreset,
  ReportPayload,
  RunDetail,
  RunSummary,
  SourceItem,
  TestResult,
  AppEvent,
  MemoryItem,
  Plan,
} from '../types'

const BASE = '/api'

export class ApiError extends Error {
  status: number
  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      ...(init?.headers ?? {}),
    },
  })
  if (!res.ok) {
    let detail = `HTTP ${res.status}`
    try {
      const body = await res.json()
      detail = body.detail ?? body.message ?? JSON.stringify(body)
    } catch {
      // 非 JSON 错误体，保留 HTTP 状态
    }
    throw new ApiError(detail, res.status)
  }
  if (res.status === 204) return undefined as T
  return (await res.json()) as T
}

export const api = {
  health: () => request<{ status: string; database: string; version: string }>('/health'),

  // --- runs ---
  listRuns: () => request<RunSummary[]>('/runs'),
  getRun: (id: string) => request<RunDetail>(`/runs/${id}`),
  createRun: (body: {
    question: string
    skip_clarify?: boolean
    force_clarify?: boolean
    clarification_answers?: AnswerMap | null
    parent_run_id?: string | null
  }) =>
    request<RunSummary>('/runs', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  deleteRun: (id: string) => request<void>(`/runs/${id}`, { method: 'DELETE' }),

  // --- 澄清 ---
  submitClarification: (id: string, answers: AnswerMap, clientMsgId: string) =>
    request<{ accepted: boolean; summary: string; settings: Record<string, unknown> }>(
      `/runs/${id}/clarifications`,
      {
        method: 'POST',
        body: JSON.stringify({ answers, client_msg_id: clientMsgId }),
      },
    ),

  // --- 插话 / 中断 / 恢复 ---
  postMessage: (id: string, content: string, clientMsgId: string) =>
    request<{
      accepted: boolean
      applied: boolean
      kind: 'steer' | 'interrupt' | 'duplicate' | 'ignored'
      note: string
      message_id: string | null
    }>(`/runs/${id}/messages`, {
      method: 'POST',
      body: JSON.stringify({ content, client_msg_id: clientMsgId }),
    }),
  interrupt: (id: string) =>
    request<{
      interrupted: boolean
      status: string
      evidence_count: number
      completed_tasks: string[]
    }>(`/runs/${id}/interrupt`, { method: 'POST' }),
  resume: (id: string, newGoal?: string) =>
    request<RunSummary>(`/runs/${id}/resume`, {
      method: 'POST',
      body: JSON.stringify({ new_goal: newGoal ?? null }),
    }),

  // --- 产物 ---
  listArtifacts: (id: string) =>
    request<{ id: string; kind: string; version: number; created_at: string }[]>(
      `/runs/${id}/artifacts`,
    ),
  getPlan: (id: string) => request<{ content: Plan }>(`/runs/${id}/artifacts/plan`),
  getReport: (id: string, version?: number) =>
    request<ReportPayload>(
      `/runs/${id}/report${version != null ? `?version=${version}` : ''}`,
    ),
  listSources: (id: string) =>
    request<{ count: number; sources: SourceItem[] }>(`/runs/${id}/sources`),
  listMemory: (id: string) =>
    request<{ count: number; items: MemoryItem[] }>(`/runs/${id}/memory`),
  listTraces: (id: string) =>
    request<{
      traces: {
        id: string
        node: string
        input_digest: string
        output_digest: string
        latency_ms: number
        tokens: number
        ts: string
      }[]
    }>(`/runs/${id}/artifacts/trace`),
  eventHistory: (id: string, afterSeq = 0) =>
    request<{ count: number; events: AppEvent[] }>(
      `/runs/${id}/events/history?after_seq=${afterSeq}`,
    ),

  // --- 模型盒子 ---
  listModels: () => request<ModelEntry[]>('/settings/models'),
  saveModel: (body: Record<string, unknown>) =>
    request<ModelEntry[]>('/settings/models', {
      method: 'PUT',
      body: JSON.stringify(body),
    }),
  testModel: (body: Record<string, unknown> = {}) =>
    request<TestResult>('/settings/models/test', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  listProviders: () =>
    request<{ providers: ProviderPreset[] }>('/settings/providers'),

  exportUrl: (id: string, fmt: 'markdown' | 'json') =>
    `${BASE}/runs/${id}/export?fmt=${fmt}`,
}

export type { Clarification }
