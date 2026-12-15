/**
 * 时间线卡（§4.6）：每个节点一张，默认折叠为一行，
 * 展开看 input/output。
 */

import { memo, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Circle,
  FileText,
  ListChecks,
  Search,
  Sparkles,
  Square,
  Wrench,
} from 'lucide-react'
import type { TimelineCard } from '../types'
import { nodeLabel } from '../store/eventReducer'
import type { IconComponent } from '../lib/icons'
import { Icon } from './ui/Icon'
import { Badge } from './ui/Badge'
import { StatusDot } from './ui/StatusDot'

const ICONS: Record<string, IconComponent> = {
  run_started: Sparkles,
  clarification: Sparkles,
  plan: ListChecks,
  task: Search,
  tool: Wrench,
  verification: CheckCircle2,
  memory: FileText,
  report: FileText,
  interrupt: Square,
  steer: Sparkles,
  error: AlertTriangle,
  warning: AlertTriangle,
  finished: CheckCircle2,
}

export const TimelineCardView = memo(function TimelineCardView({ card }: { card: TimelineCard }) {
  const [open, setOpen] = useState(false)
  const KindIcon = ICONS[card.kind] ?? Circle
  const hasDetails = card.details && Object.keys(card.details).length > 0

  return (
    <div className="group relative pl-7">
      {/* 左侧竖线 + 图标 */}
      <div className="absolute left-0 top-0 flex h-full w-5 flex-col items-center">
        <div className="z-10 flex h-5 w-5 items-center justify-center rounded-full border border-slate-200 bg-white dark:border-slate-700 dark:bg-slate-900">
          <Icon as={KindIcon} size="xs" className="text-slate-500 dark:text-slate-400" />
        </div>
        <div className="w-px flex-1 bg-slate-200 dark:bg-slate-800" />
      </div>

      <div className="pb-3">
        <button
          onClick={() => hasDetails && setOpen((v) => !v)}
          className={`flex w-full items-start gap-2 rounded-lg px-2 py-1.5 text-left transition ${
            hasDetails ? 'hover:bg-slate-50 dark:hover:bg-slate-800/60' : ''
          }`}
        >
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <span className="text-sm font-medium text-slate-700 dark:text-slate-200">
                {card.title}
              </span>
              {card.node && <Badge tone="neutral">{nodeLabel(card.node)}</Badge>}
              <StatusDot status={card.status} />
              {card.durationMs != null && card.durationMs > 0 && (
                <span className="text-meta text-slate-500 dark:text-slate-400">{card.durationMs}ms</span>
              )}
            </div>
            {card.summary && (
              <p className="mt-0.5 line-clamp-2 text-xs leading-relaxed text-slate-500 dark:text-slate-400">
                {card.summary}
              </p>
            )}
          </div>
          {hasDetails && (
            <span className="mt-0.5 shrink-0 text-slate-300 group-hover:text-slate-400">
              <Icon as={open ? ChevronDown : ChevronRight} size="sm" />
            </span>
          )}
        </button>

        {open && hasDetails && (
          <div className="ml-2 mt-1 space-y-2 rounded-lg border border-slate-100 bg-slate-50/60 p-2.5 text-xs dark:border-slate-800 dark:bg-slate-950/50">
            {Object.entries(card.details!).map(([key, value]) => {
              if (value == null || (Array.isArray(value) && !value.length)) return null
              return (
                <div key={key}>
                  <div className="mb-0.5 text-meta font-medium uppercase tracking-wide text-slate-500 dark:text-slate-400">
                    {key}
                  </div>
                  {Array.isArray(value) ? (
                    <ul className="space-y-0.5 text-slate-600 dark:text-slate-300">
                      {value.map((v, i) => (
                        <li key={i} className="flex gap-1.5">
                          <span className="text-slate-300">·</span>
                          <span>{String(v)}</span>
                        </li>
                      ))}
                    </ul>
                  ) : typeof value === 'object' ? (
                    <pre className="overflow-x-auto whitespace-pre-wrap break-all font-mono text-meta text-slate-600 dark:text-slate-300">
                      {JSON.stringify(value, null, 2)}
                    </pre>
                  ) : (
                    <p className="text-slate-600 dark:text-slate-300">{String(value)}</p>
                  )}
                </div>
              )
            })}
          </div>
        )}
      </div>
    </div>
  )
})
