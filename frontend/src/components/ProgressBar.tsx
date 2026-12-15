/**
 * 顶部 sticky 进度条（§4.1）：当前阶段名 + 已完成 Task 数/总数 + 已用时 + 中断按钮。
 */

import { useEffect, useState } from 'react'
import { Clock, Loader2, Play, Square } from 'lucide-react'
import type { RunStatus } from '../types'
import { estimateRemainingSeconds } from '../store/eventReducer'
import { statusMeta } from '../lib/phaseMeta'
import { Button } from './ui/Button'
import { Icon } from './ui/Icon'

const PHASE_ORDER: RunStatus[] = [
  'clarifying',
  'planning',
  'researching',
  'verifying',
  'writing',
  'completed',
]

interface Props {
  status: RunStatus
  tasksDone: number
  tasksTotal: number
  startedAt: number | null
  running: boolean
  onInterrupt: () => void
  /** 覆盖阶段名（例如「正在理解你的问题」比「排队中」更诚实） */
  label?: string
  /** 当前任务的问题（比「2/4」有用得多） */
  taskTitle?: string | null
  /** 当前正在做什么，例如「搜索「WAL 模式」」 */
  activity?: string | null
  /** paused 状态可以从 checkpoint 继续 */
  canResume?: boolean
  resuming?: boolean
  onResume?: () => void
}

export function ProgressBar({
  status,
  tasksDone,
  tasksTotal,
  startedAt,
  running,
  onInterrupt,
  label,
  taskTitle,
  activity,
  canResume,
  resuming,
  onResume,
}: Props) {
  const [elapsed, setElapsed] = useState(0)

  useEffect(() => {
    if (!running || !startedAt) return
    const tick = () => setElapsed(Math.floor((Date.now() - startedAt) / 1000))
    tick()
    const id = window.setInterval(tick, 1000)
    return () => window.clearInterval(id)
  }, [running, startedAt])

  const idx = PHASE_ORDER.indexOf(status)
  const progress =
    status === 'completed'
      ? 100
      : idx >= 0
        ? Math.round(((idx + (tasksTotal ? tasksDone / tasksTotal : 0)) / PHASE_ORDER.length) * 100)
        : 5

  const fmt = (s: number) =>
    `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`

  const etaSeconds = running
    ? estimateRemainingSeconds({
        status,
        tasksDone,
        tasksTotal,
        elapsedSeconds: elapsed,
      })
    : null

  const meta = statusMeta(status)

  return (
    <div className="sticky top-0 z-20 border-b border-slate-200 bg-white/90 backdrop-blur dark:border-slate-800 dark:bg-slate-900/90">
      <div className="flex items-center gap-3 px-4 py-2">
        <div className="flex items-center gap-1.5">
          {running ? (
            <Icon as={Loader2} size="xs" className="animate-spin text-sky-500" />
          ) : (
            <Icon as={meta.icon} size="xs" className={meta.text} />
          )}
          <span className="text-xs font-medium text-slate-700 dark:text-slate-200">
            {label || meta.label}
          </span>
        </div>

        {tasksTotal > 0 && (
          <span className="rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-500 dark:bg-slate-800 dark:text-slate-400">
            {tasksDone}/{tasksTotal} 任务
          </span>
        )}

        <span className="flex items-center gap-1 text-meta text-slate-500 dark:text-slate-400">
          <Icon as={Clock} size="xs" />
          {fmt(elapsed)}
        </span>

        {running && etaSeconds != null && etaSeconds > 0 && (
          <span className="text-meta text-slate-500 dark:text-slate-400" title="按当前进度粗估">
            约剩 {fmt(etaSeconds)}
          </span>
        )}

        <div className="ml-2 h-1 flex-1 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800">
          <div
            className="h-full rounded-full bg-brand-x transition-all duration-500"
            style={{ width: `${Math.max(3, Math.min(100, progress))}%` }}
          />
        </div>

        {running && (
          <Button onClick={onInterrupt} variant="interrupt" size="sm">
            <Icon as={Square} size="xs" />
            中断
          </Button>
        )}

        {!running && canResume && onResume && (
          <Button onClick={onResume} disabled={resuming} variant="success" size="sm">
            <Icon as={resuming ? Loader2 : Play} size="xs" className={resuming ? 'animate-spin' : ''} />
            {resuming ? '恢复中…' : '从断点继续'}
          </Button>
        )}
      </div>

      {/* 第二行：在做什么 + 为什么值得等 —— 没有它，「正在检索 2/4」等于没说 */}
      {running && (taskTitle || activity) && (
        <div className="flex items-center gap-1.5 px-4 pb-1.5 text-meta text-slate-500 dark:text-slate-400">
          {taskTitle && <span className="max-w-[45%] shrink-0 truncate">{taskTitle}</span>}
          {taskTitle && activity && <span className="shrink-0 text-slate-400">·</span>}
          {activity && (
            <span className="min-w-0 flex-1 truncate font-mono text-slate-500 dark:text-slate-400">
              {activity}
            </span>
          )}
        </div>
      )}
    </div>
  )
}
