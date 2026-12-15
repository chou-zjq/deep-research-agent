/**
 * 事件归约：把事件流折叠成前端渲染所需的全部状态。
 *
 * 这是 §5 要求的「Zustand（事件归约单 store）」的纯函数内核：
 * 所有 UI 状态都由 (state, event) → state 推导出来，不散落在各组件里。
 * 保持纯函数便于测试（同一事件序列必得同一 UI）。
 */

import type {
  AppEvent,
  Clarification,
  Plan,
  ReportBlock,
  RunStatus,
  SourceItem,
  TimelineCard,
  Verification,
} from '../types'

export interface RunLiveState {
  status: RunStatus
  phase: string
  currentTask: { id: string; index: number; total: number } | null
  /** 人话版的「现在在干什么」，例如「搜索「WAL 模式」」「读取 sqlite.org」 */
  currentActivity: string | null
  tasksDone: number
  tasksTotal: number

  plan: Plan | null
  clarification: Clarification | null
  clarificationAnswers: Record<string, string[]> | null
  clarificationSummary: string
  clarificationLocked: boolean

  sources: SourceItem[]
  verification: Verification | null
  reportBlocks: ReportBlock[]
  reportVersion: number
  reportStreaming: string
  memoryCount: number

  cards: TimelineCard[]
  tokens: number
  durationMs: number
  error: string | null
  interrupted: boolean
  seq: number
}

export function emptyRunState(): RunLiveState {
  return {
    status: 'queued',
    phase: '',
    currentTask: null,
    currentActivity: null,
    tasksDone: 0,
    tasksTotal: 0,
    plan: null,
    clarification: null,
    clarificationAnswers: null,
    clarificationSummary: '',
    clarificationLocked: false,
    sources: [],
    verification: null,
    reportBlocks: [],
    reportVersion: 0,
    reportStreaming: '',
    memoryCount: 0,
    cards: [],
    tokens: 0,
    durationMs: 0,
    error: null,
    interrupted: false,
    seq: 0,
  }
}

const NODE_LABELS: Record<string, string> = {
  clarify: '澄清',
  planner: '规划',
  researcher: '检索',
  verifier: '验证',
  reporter: '写作',
  runtime: '运行时',
}

export function nodeLabel(node: string | null): string {
  if (!node) return '运行时'
  return NODE_LABELS[node] ?? node
}

function pushCard(state: RunLiveState, card: TimelineCard): RunLiveState {
  // 幂等：同一 seq 的卡不重复插入（SSE 重连会补发）
  if (state.cards.some((c) => c.seq === card.seq && c.kind === card.kind)) {
    return state
  }
  return { ...state, cards: [...state.cards, card] }
}

function statusFromPhase(phase: string): RunStatus | null {
  switch (phase) {
    case 'planning':
      return 'planning'
    case 'researching':
      return 'researching'
    case 'verifying':
      return 'verifying'
    case 'writing':
      return 'writing'
    default:
      return null
  }
}

export function reduceEvent(state: RunLiveState, event: AppEvent): RunLiveState {
  if (event.seq <= state.seq && event.seq !== 0) {
    // 已处理过（重连补发）→ 幂等跳过
    return state
  }
  const base: RunLiveState = { ...state, seq: event.seq }
  const p = event.payload as Record<string, unknown>

  switch (event.type) {
    case 'run_started':
      return pushCard(
        { ...base, status: 'queued' },
        {
          id: `e${event.seq}`,
          kind: 'run_started',
          node: event.node,
          title: '开始研究',
          summary: String(p.question ?? ''),
          status: 'running',
          durationMs: null,
          ts: event.ts,
          seq: event.seq,
        },
      )

    case 'clarification_asked': {
      const clarification = p.clarification as Clarification
      return pushCard(
        {
          ...base,
          status: 'clarifying',
          clarification,
          clarificationLocked: false,
        },
        {
          id: `e${event.seq}`,
          kind: 'clarification',
          node: event.node,
          title: '需要确认几件事',
          summary: `${clarification.questions.length} 个问题 · 回答更快更准 · 约 10 秒`,
          status: 'waiting',
          durationMs: null,
          ts: event.ts,
          seq: event.seq,
        },
      )
    }

    case 'clarification_answered': {
      const skipped = Boolean(p.skipped)
      const summary = String(p.summary ?? (skipped ? '问题已足够明确，直接开始' : ''))
      return pushCard(
        {
          ...base,
          status: skipped ? base.status : 'planning',
          clarificationSummary: summary,
          clarificationLocked: !skipped,
        },
        {
          id: `e${event.seq}`,
          kind: 'clarification',
          node: event.node,
          title: skipped ? '无需澄清' : '澄清已完成',
          summary,
          status: 'done',
          durationMs: null,
          ts: event.ts,
          seq: event.seq,
        },
      )
    }

    case 'clarification_timeout':
      return pushCard(base, {
        id: `e${event.seq}`,
        kind: 'clarification',
        node: event.node,
        title: '澄清超时',
        summary: String(p.message ?? '已自动采用默认值继续'),
        status: 'timeout',
        durationMs: null,
        ts: event.ts,
        seq: event.seq,
      })

    case 'plan_created': {
      const plan = p.plan as Plan
      return pushCard(
        {
          ...base,
          plan,
          tasksTotal: plan.tasks.length,
          tasksDone: 0,
        },
        {
          id: `e${event.seq}`,
          kind: 'plan',
          node: event.node,
          title: '研究计划',
          summary: `${plan.tasks.length} 个任务 · ${plan.objective}`,
          status: 'done',
          durationMs: null,
          ts: event.ts,
          seq: event.seq,
        },
      )
    }

    case 'plan_updated': {
      const plan = p.plan as Plan | undefined
      return pushCard(
        plan ? { ...base, plan } : base,
        {
          id: `e${event.seq}`,
          kind: 'plan',
          node: event.node,
          title: '计划已更新',
          summary: String(p.note ?? '计划因插话或验证结果调整'),
          status: 'done',
          durationMs: null,
          ts: event.ts,
          seq: event.seq,
        },
      )
    }

    case 'task_started': {
      const id = String(p.task_id ?? '')
      return pushCard(
        {
          ...base,
          currentActivity: null,
          currentTask: {
            id,
            index: Number(p.index ?? 0),
            total: Number(p.total ?? 0),
          },
          tasksTotal: Number(p.total ?? base.tasksTotal),
        },
        {
          id: `e${event.seq}`,
          kind: 'task',
          node: event.node,
          title: `检索 ${id}`,
          summary: String(p.question ?? ''),
          status: 'running',
          durationMs: null,
          ts: event.ts,
          seq: event.seq,
        },
      )
    }

    case 'task_finished': {
      const ok = p.status === 'done'
      return pushCard(
        {
          ...base,
          currentTask: null,
          tasksDone: base.tasksDone + (ok ? 1 : 0),
        },
        {
          id: `e${event.seq}`,
          kind: 'task',
          node: event.node,
          title: `${ok ? '完成' : '失败'} ${String(p.task_id ?? '')}`,
          summary: `${Number(p.evidence_count ?? 0)} 条证据${
            p.error ? ` · ${String(p.error)}` : ''
          }`,
          status: ok ? 'done' : 'error',
          durationMs: null,
          ts: event.ts,
          seq: event.seq,
        },
      )
    }

    case 'tool_call':
      return pushCard(
        {
          ...base,
          currentActivity: describeToolCall(
            String(p.tool ?? 'tool'),
            (p.args ?? {}) as Record<string, unknown>,
          ),
        },
        {
          id: `e${event.seq}`,
          kind: 'tool',
          node: event.node,
          title: String(p.tool ?? 'tool'),
          summary: p.ok
            ? '调用成功'
            : `失败：${String(p.error ?? p.error_code ?? '未知')}`,
          status: p.ok ? 'ok' : 'error',
          durationMs: event.duration_ms,
          ts: event.ts,
          seq: event.seq,
          details: { args: p.args },
        },
      )

    case 'evidence_added': {
      const ev = p.evidence as SourceItem
      if (base.sources.some((s) => s.id === ev.id)) return base
      return { ...base, sources: [...base.sources, ev] }
    }

    case 'verification': {
      const verification = p as unknown as Verification
      return pushCard(
        { ...base, verification },
        {
          id: `e${event.seq}`,
          kind: 'verification',
          node: event.node,
          title: verification.sufficient ? '证据充分' : '证据不足',
          summary: `置信度 ${(verification.confidence * 100).toFixed(0)}%${
            verification.conflicts.length ? ` · ${verification.conflicts.length} 处冲突` : ''
          }`,
          status: verification.sufficient ? 'done' : 'warning',
          durationMs: null,
          ts: event.ts,
          seq: event.seq,
          details: {
            reason: verification.reason,
            missing: verification.missing,
            conflicts: verification.conflicts,
            followUp: verification.follow_up_questions,
          },
        },
      )
    }

    case 'memory_updated':
      return pushCard(
        { ...base, memoryCount: Number((p as { memory?: { items?: unknown[] } }).memory?.items?.length ?? base.memoryCount) },
        {
          id: `e${event.seq}`,
          kind: 'memory',
          node: event.node,
          title: '工作记忆更新',
          summary: String(p.summary ?? ''),
          status: 'done',
          durationMs: null,
          ts: event.ts,
          seq: event.seq,
        },
      )

    case 'artifact_updated': {
      // 这个事件承担三种语义（见 docs/event-protocol.md §5）：
      //   ① {kind}                     产物变更
      //   ② {status, from, note}       状态流转  ← 必须真的更新 status
      //   ③ {phase, note}              阶段提示
      // 之前漏了 ②：状态流转事件里的 status 被忽略，导致顶栏一直停在旧状态
      // （实测：后端已到 clarifying，前端顶栏还显示「排队中」）。
      const phase = p.phase as string | undefined
      const explicit = p.status as RunStatus | undefined
      const nextStatus = explicit ?? (phase ? statusFromPhase(phase) : null)
      return {
        ...base,
        phase: phase ?? base.phase,
        status: nextStatus ?? base.status,
        // 换阶段了，上一条「正在搜索 xxx」不再成立
        currentActivity: phase ? null : base.currentActivity,
      }
    }

    case 'interrupt_received':
      return pushCard(
        { ...base, status: 'paused', interrupted: true },
        {
          id: `e${event.seq}`,
          kind: 'interrupt',
          node: event.node,
          title: '已中断',
          summary: String(p.reason ?? '用户主动中断'),
          status: 'paused',
          durationMs: null,
          ts: event.ts,
          seq: event.seq,
        },
      )

    case 'steer_applied':
      return pushCard(base, {
        id: `e${event.seq}`,
        kind: 'steer',
        node: event.node,
        title: '收到补充要求',
        summary: String(
          (p.message as { content?: string } | undefined)?.content ??
            p.note ??
            '将在下一步生效',
        ),
        status: String(event.status ?? 'queued'),
        durationMs: null,
        ts: event.ts,
        seq: event.seq,
      })

    case 'report_delta':
      return {
        ...base,
        reportStreaming: base.reportStreaming + String(p.text ?? ''),
      }

    case 'token_usage':
      return { ...base, tokens: Number(p.total_tokens ?? base.tokens) }

    // 模型端点层失败（连不上/限流/5xx）：可能被重试吃掉，所以只提示不告警到底。
    // 如果最终一条证据都没有，run 会被标成 failed 并说明原因。
    case 'infra_error':
      return pushCard(base, {
        id: `e${event.seq}`,
        kind: 'warning',
        node: event.node,
        title: `模型服务异常（第 ${Number(p.count ?? 1)} 次）`,
        summary: String(p.message ?? ''),
        status: 'warning',
        durationMs: null,
        ts: event.ts,
        seq: event.seq,
      })

    case 'error':
      return pushCard(
        { ...base, error: String(p.message ?? '未知错误') },
        {
          id: `e${event.seq}`,
          kind: 'error',
          node: event.node,
          title: `错误（${String(p.code ?? 'error')}）`,
          summary: String(p.message ?? ''),
          status: 'error',
          durationMs: null,
          ts: event.ts,
          seq: event.seq,
        },
      )

    case 'run_finished': {
      const finalStatus = (p.status as RunStatus) ?? 'completed'
      return pushCard(
        {
          ...base,
          status: finalStatus,
          durationMs: Number(p.duration_ms ?? base.durationMs),
          currentTask: null,
          // 正式报告已到，草稿必须清掉，否则刷新视图会看到两份内容
          reportStreaming: '',
        },
        {
          id: `e${event.seq}`,
          kind: 'finished',
          title: finalStatus === 'completed' ? '研究完成' : `结束（${finalStatus}）`,
          node: event.node,
          summary: `${Number(p.evidence_count ?? 0)} 条证据 · ${Math.round(
            Number(p.duration_ms ?? 0) / 1000,
          )}s`,
          status: finalStatus,
          durationMs: Number(p.duration_ms ?? 0),
          ts: event.ts,
          seq: event.seq,
        },
      )
    }

    default:
      return base
  }
}

export function reduceAll(events: AppEvent[]): RunLiveState {
  return events.reduce(reduceEvent, emptyRunState())
}

/**
 * 把工具调用翻译成人话，显示在进度条上。
 *
 * 为什么要做：原来进度条只有「正在检索 · 2/4」，用户等 4 分钟看不到任何
 * 具体进展，体感就是卡死。工具调用的参数里本来就有「在搜什么、在读哪一页」，
 * 直接展示比再加一个 loading 动画有用得多。
 */
export function describeToolCall(tool: string, args: Record<string, unknown>): string {
  const str = (v: unknown) => (typeof v === 'string' ? v : '')
  const host = (url: string) => {
    try {
      return new URL(url).host
    } catch {
      return url
    }
  }
  switch (tool) {
    case 'search_web': {
      const q = str(args.query)
      return q ? `搜索「${q}」` : '搜索网页'
    }
    case 'fetch_webpage': {
      const url = str(args.url)
      return url ? `读取 ${host(url)}` : '读取网页'
    }
    case 'search_github': {
      const q = str(args.query)
      return q ? `查 GitHub 仓库「${q}」` : '查 GitHub 仓库'
    }
    case 'github_releases': {
      const repo = str(args.repo)
      return repo ? `取 ${repo} 的发布记录` : '取发布记录'
    }
    case 'github_file': {
      const repo = str(args.repo)
      const path = str(args.path)
      return repo ? `读 ${repo}/${path}` : '读仓库文件'
    }
    case 'calculate':
      return `计算 ${str(args.expression)}`
    default:
      return tool
  }
}

/** 各阶段结束后的固定开销（秒），用于估算剩余时间。 */
const PHASE_TAIL_SECONDS: Record<string, number> = {
  clarifying: 25 + 60, // 规划 + 首轮检索前的固定开销
  planning: 60,
  researching: 45, // 验证一轮
  verifying: 70, // 写报告
  writing: 0,
}

/**
 * 粗略估计「还要多久」。
 *
 * 只用「已用时 / 已完成任务数」推单个任务耗时，再加后续阶段的固定开销。
 * 刻意保持粗糙，并在 UI 上标「约」—— 假精确比没有估算更糟。
 */
export function estimateRemainingSeconds(params: {
  status: RunStatus
  tasksDone: number
  tasksTotal: number
  elapsedSeconds: number
}): number | null {
  const { status, tasksDone, tasksTotal, elapsedSeconds } = params
  if (!(status in PHASE_TAIL_SECONDS)) return 0

  const perTask =
    tasksDone > 0 ? elapsedSeconds / tasksDone : 90 // 没数据时按 90s/任务估

  const remainingTasks =
    status === 'researching' ? Math.max(0, tasksTotal - tasksDone) : 0

  const rest = Math.max(0, remainingTasks * perTask)
  return Math.round(rest + (PHASE_TAIL_SECONDS[status] ?? 0))
}
