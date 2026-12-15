/**
 * 单一 Zustand store：会话列表 + 当前 run 的实时态 + 右栏产物。
 *
 * 设计原则（§5「Zustand（事件归约单 store）」）：
 * - 事件是唯一输入源，状态全部由 reduceEvent 推导
 * - 组件只读 state，不自己拼装业务逻辑
 */

import { create } from 'zustand'
import { api, ApiError } from '../api/client'
import type {
  AppEvent,
  MemoryItem,
  ModelEntry,
  Plan,
  ReportBlock,
  RunDetail,
  RunSummary,
  SourceItem,
} from '../types'
import { emptyRunState, reduceEvent, type RunLiveState } from './eventReducer'

export type ArtifactTab = 'plan' | 'evidence' | 'report' | 'trace' | 'memory'

export interface TraceRow {
  id: string
  node: string
  input_digest: string
  output_digest: string
  latency_ms: number
  tokens: number
  ts: string
}

interface AppStore {
  // 会话
  runs: RunSummary[]
  activeRunId: string | null
  loadingRuns: boolean
  backendStatus: 'checking' | 'online' | 'offline'
  backendError: string | null

  // 当前 run
  live: RunLiveState
  detail: RunDetail | null
  sources: SourceItem[]
  memory: MemoryItem[]
  traces: TraceRow[]
  reportBlocks: ReportBlock[]
  reportVersion: number
  plan: Plan | null

  // UI
  artifactTab: ArtifactTab
  artifactOpen: boolean
  artifactWidth: number
  models: ModelEntry[]
  modelsLoaded: boolean
  drawerOpen: boolean
  toasts: { id: number; text: string; tone: 'info' | 'success' | 'error' }[]

  // actions
  checkBackend: () => Promise<boolean>
  loadRuns: () => Promise<RunSummary[]>
  selectRun: (id: string) => Promise<void>
  /** 新建会话：必须清空所有上一个会话的产物，否则会串台 */
  startNewRun: () => void
  applyEvent: (e: AppEvent) => void
  applyEvents: (list: AppEvent[]) => void
  resetLive: () => void
  setArtifactTab: (tab: ArtifactTab) => void
  setArtifactOpen: (open: boolean) => void
  setArtifactWidth: (w: number) => void
  loadArtifacts: (runId: string) => Promise<void>
  loadModels: () => Promise<void>
  setDrawerOpen: (open: boolean) => void
  showToast: (text: string, tone?: 'info' | 'success' | 'error') => void
  dismissToast: (id: number) => void
}

const MAX_TOAST_MS = 4000
const UI_STORAGE_KEY = 'dra.ui.v1'

function readUiPrefs(): Pick<AppStore, 'artifactTab' | 'artifactOpen' | 'artifactWidth'> {
  const fallback = { artifactTab: 'report' as const, artifactOpen: true, artifactWidth: 500 }
  try {
    const raw = window.localStorage.getItem(UI_STORAGE_KEY)
    if (!raw) return fallback
    const value = JSON.parse(raw) as Partial<typeof fallback>
    return {
      artifactTab: ['plan', 'evidence', 'report', 'trace', 'memory'].includes(value.artifactTab ?? '')
        ? (value.artifactTab as ArtifactTab)
        : fallback.artifactTab,
      artifactOpen: typeof value.artifactOpen === 'boolean' ? value.artifactOpen : true,
      artifactWidth:
        typeof value.artifactWidth === 'number'
          ? Math.min(760, Math.max(380, value.artifactWidth))
          : 500,
    }
  } catch {
    return fallback
  }
}

let persistTimer: number | undefined

function persistUiPrefs(state: AppStore) {
  window.clearTimeout(persistTimer)
  persistTimer = window.setTimeout(() => {
    try {
      window.localStorage.setItem(
        UI_STORAGE_KEY,
        JSON.stringify({
          artifactTab: state.artifactTab,
          artifactOpen: state.artifactOpen,
          artifactWidth: state.artifactWidth,
        }),
      )
    } catch {
      // 隐私模式或存储满时保持当前会话可用。
    }
  }, 150)
}

const uiPrefs = readUiPrefs()

export const useStore = create<AppStore>((set, get) => ({
  runs: [],
  activeRunId: null,
  loadingRuns: false,
  backendStatus: 'checking',
  backendError: null,

  live: emptyRunState(),
  detail: null,
  sources: [],
  memory: [],
  traces: [],
  reportBlocks: [],
  reportVersion: 0,
  plan: null,

  ...uiPrefs,
  models: [],
  modelsLoaded: false,
  drawerOpen: false,
  toasts: [],

  async checkBackend() {
    set({ backendStatus: 'checking', backendError: null })
    try {
      await api.health()
      set({ backendStatus: 'online' })
      return true
    } catch (error) {
      set({
        backendStatus: 'offline',
        backendError: error instanceof Error ? error.message : '后端连接失败',
      })
      return false
    }
  },

  async loadRuns() {
    set({ loadingRuns: true })
    try {
      const runs = await api.listRuns()
      set({ runs, loadingRuns: false, backendStatus: 'online', backendError: null })
      return runs
    } catch (error) {
      // 网络失败不能伪装成「没有会话」，已有列表也要保留。
      if (!(error instanceof ApiError)) {
        set({
          backendStatus: 'offline',
          backendError: error instanceof Error ? error.message : '后端连接失败',
        })
      }
      set({ loadingRuns: false })
      return get().runs
    }
  },

  async selectRun(id) {
    set({ activeRunId: id, live: emptyRunState() })
    // 切会话先清空右栏，避免上一个会话的产物在新会话加载完成前"闪一下"
    set({
      detail: null,
      sources: [],
      memory: [],
      traces: [],
      reportBlocks: [],
      reportVersion: 0,
      plan: null,
    })
    try {
      const [detail, sources, memory] = await Promise.all([
        api.getRun(id),
        api.listSources(id),
        api.listMemory(id),
      ])
      // 竞态保护：等待期间用户可能又切走了
      if (get().activeRunId !== id) return
      set({
        detail,
        sources: sources.sources,
        memory: memory.items,
        plan: detail.plan,
        live: {
          ...emptyRunState(),
          status: detail.status,
          sources: sources.sources,
          plan: detail.plan,
          verification: detail.verification,
          memoryCount: memory.items.length,
        },
      })
      await get().loadArtifacts(id)
    } catch (error) {
      if (!(error instanceof ApiError)) {
        set({
          backendStatus: 'offline',
          backendError: error instanceof Error ? error.message : '后端连接失败',
        })
      }
      get().showToast(error instanceof Error ? error.message : '会话加载失败', 'error')
    }
  },

  startNewRun() {
    // 新建会话 = 完全重置。
    // 反例：只把 activeRunId 置空，detail/sources/memory/plan/reportBlocks 全部残留，
    // 表现为「点新建后还能看到上一个会话的 Plan / Report / 记忆」。
    set({
      activeRunId: null,
      live: emptyRunState(),
      detail: null,
      sources: [],
      memory: [],
      traces: [],
      reportBlocks: [],
      reportVersion: 0,
      plan: null,
    })
  },

  applyEvent(e) {
    // 会话隔离：只接受当前会话的事件。
    // 切换会话的瞬间，旧 SSE 连接可能还有在途事件（或补发），
    // 不校验 run_id 就会把上一个会话的证据/计划写进新会话。
    const active = get().activeRunId
    if (active && e.run_id && e.run_id !== active) return

    const prev = get().live
    const next = reduceEvent(prev, e)
    const patch: Partial<AppStore> = { live: next }

    // 从事件同步右栏所需的数据
    if (e.type === 'plan_created') {
      patch.plan = next.plan
    }
    if (e.type === 'evidence_added') {
      patch.sources = next.sources
    }
    if (e.type === 'run_finished') {
      const status = (e.payload as { status?: string }).status
      if (status) {
        set((s) => ({
          runs: s.runs.map((r) =>
            r.id === e.run_id ? { ...r, status: status as RunSummary['status'] } : r,
          ),
        }))
      }
      // 结束后刷新产物（报告、trace、memory）
      void get().loadArtifacts(e.run_id)
      void get().loadRuns()
    }
    if (e.type === 'artifact_updated' && next.plan) {
      patch.plan = next.plan
    }
    set(patch)
  },

  applyEvents(list) {
    let live = get().live
    for (const e of list) {
      live = reduceEvent(live, e)
    }
    set({ live })
  },

  resetLive() {
    set({ live: emptyRunState() })
  },

  setArtifactTab(tab) {
    set({ artifactTab: tab, artifactOpen: true })
    persistUiPrefs(get())
  },
  setArtifactOpen(open) {
    set({ artifactOpen: open })
    persistUiPrefs(get())
  },
  setArtifactWidth(w) {
    set({ artifactWidth: Math.min(760, Math.max(380, w)) })
    persistUiPrefs(get())
  },

  async loadArtifacts(runId) {
    const patch: Partial<AppStore> = {}
    try {
      const [sources, memory, traces] = await Promise.all([
        api.listSources(runId),
        api.listMemory(runId),
        api.listTraces(runId).catch(() => ({ traces: [] })),
      ])
      patch.sources = sources.sources
      patch.memory = memory.items
      patch.traces = traces.traces
    } catch {
      // 忽略
    }
    try {
      const report = await api.getReport(runId)
      patch.reportBlocks = report.blocks
      patch.reportVersion = report.version
    } catch {
      // 报告还没生成
    }
    try {
      const planArtifact = await api.getPlan(runId)
      patch.plan = planArtifact.content
    } catch {
      // 计划还没生成
    }
    // 竞态保护：请求期间用户可能已切到别的会话（或点了新建）。
    // 不校验的话，慢响应会把旧会话的产物写回当前界面 —— 表现为串台。
    if (get().activeRunId !== runId) return
    set(patch)
  },

  async loadModels() {
    try {
      const models = await api.listModels()
      set({ models, modelsLoaded: true })
    } catch {
      set({ modelsLoaded: true })
    }
  },

  setDrawerOpen(open) {
    set({ drawerOpen: open })
  },

  showToast(text, tone = 'info') {
    const id = Date.now() + Math.random()
    set((s) => ({ toasts: [...s.toasts.slice(-2), { id, text, tone }] }))
    // 错误需要手动关闭，避免后端原文还没来得及看就消失。
    if (tone !== 'error') {
      window.setTimeout(() => {
        set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) }))
      }, MAX_TOAST_MS)
    }
  },

  dismissToast(id) {
    set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) }))
  },
}))

export const useLive = () => useStore((s) => s.live)

// 开发模式下把 store 挂到 window，供无头浏览器验证脚本注入状态。
// 生产构建不会执行（import.meta.env.DEV 为 false 时整段被摇树掉）。
if (import.meta.env.DEV) {
  ;(window as unknown as { __dshStore?: typeof useStore }).__dshStore = useStore
}
