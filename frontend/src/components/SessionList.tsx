/**
 * 左栏会话列表（§4.1）。
 *
 * 每个 run 显示状态点 + 耗时 + token 汇总角标。
 * 超过阈值后按固定行高做窗口化渲染，避免上百条会话拖慢首屏。
 */

import { useEffect, useRef, useState } from 'react'
import { Plus, Trash2 } from 'lucide-react'
import type { RunSummary } from '../types'
import { statusMeta } from '../lib/phaseMeta'
import { Button } from './ui/Button'
import { ConfirmDialog } from './ConfirmDialog'
import { Icon } from './ui/Icon'
import { IconButton } from './ui/IconButton'
import { Skeleton } from './ui/Skeleton'

const ROW_HEIGHT = 76
const CARD_HEIGHT = 72
const VIRTUAL_THRESHOLD = 40
const OVERSCAN = 4

interface Props {
  runs: RunSummary[]
  activeId: string | null
  loading: boolean
  onSelect: (id: string) => void
  onNew: () => void
  onDelete: (id: string) => void
}

function fmtDuration(ms: number): string {
  if (!ms) return '—'
  const s = Math.round(ms / 1000)
  if (s < 60) return `${s}s`
  return `${Math.floor(s / 60)}m${s % 60}s`
}

export function SessionList({ runs, activeId, loading, onSelect, onNew, onDelete }: Props) {
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const [scrollTop, setScrollTop] = useState(0)
  const [viewportHeight, setViewportHeight] = useState(600)
  // 二次确认：删除是破坏性操作，误点代价高（用项目自绘的确认框，不再用 window.confirm）
  const [pendingDelete, setPendingDelete] = useState<RunSummary | null>(null)
  const virtual = runs.length > VIRTUAL_THRESHOLD

  useEffect(() => {
    const el = scrollRef.current
    if (!el) return
    const observer = new ResizeObserver(() => setViewportHeight(el.clientHeight))
    observer.observe(el)
    setViewportHeight(el.clientHeight)
    return () => observer.disconnect()
  }, [])

  // 通过 URL 恢复的会话可能不在首屏窗口内，主动滚到可见位置。
  useEffect(() => {
    if (!virtual || !activeId) return
    const index = runs.findIndex((run) => run.id === activeId)
    const el = scrollRef.current
    if (index < 0 || !el) return
    const top = index * ROW_HEIGHT
    if (top < el.scrollTop || top + ROW_HEIGHT > el.scrollTop + el.clientHeight) {
      el.scrollTop = Math.max(0, top - ROW_HEIGHT)
    }
  }, [activeId, runs, virtual])

  // 删除会话后列表变短，先把滚动位置收回到有效范围，避免窗口落在列表之外。
  useEffect(() => {
    const el = scrollRef.current
    if (!el) return
    const max = Math.max(0, runs.length * ROW_HEIGHT - el.clientHeight)
    if (el.scrollTop > max) el.scrollTop = max
  }, [runs.length])

  const rawStart = virtual ? Math.max(0, Math.floor(scrollTop / ROW_HEIGHT) - OVERSCAN) : 0
  const start = Math.min(rawStart, Math.max(0, runs.length - 1))
  const end = virtual
    ? Math.min(runs.length, Math.ceil((scrollTop + viewportHeight) / ROW_HEIGHT) + OVERSCAN)
    : runs.length
  const visible = runs.slice(start, end)

  return (
    <div className="flex h-full flex-col bg-slate-50/70 dark:bg-slate-950/40">
      <div className="flex items-center justify-between border-b border-slate-200 px-3 py-3 dark:border-slate-800">
        <span className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400">
          研究会话
        </span>
        <Button onClick={onNew} variant="ghost" size="sm" title="新建研究">
          <Icon as={Plus} size="xs" />
          新建
        </Button>
      </div>

      <div
        ref={scrollRef}
        onScroll={(e) => setScrollTop(e.currentTarget.scrollTop)}
        className="min-h-0 flex-1 overflow-y-auto p-1.5"
      >
        {loading && runs.length === 0 && (
          <div className="space-y-1.5 p-1">
            {[0, 1, 2].map((i) => (
              <Skeleton key={i} className="h-14" />
            ))}
          </div>
        )}

        {!loading && runs.length === 0 && (
          <div className="px-3 py-8 text-center text-meta leading-relaxed text-slate-500 dark:text-slate-400">
            还没有研究会话
            <br />
            点「新建」或在右侧输入问题
          </div>
        )}

        {virtual && start > 0 && <div style={{ height: start * ROW_HEIGHT }} aria-hidden="true" />}

        <div role="list">
          {visible.map((r) => {
            const active = r.id === activeId
            const meta = statusMeta(r.status)
            return (
              <div
                key={r.id}
                role="listitem"
                style={{ height: ROW_HEIGHT }}
                className="mb-1 last:mb-0"
              >
                <div
                  className={`group relative rounded-lg border transition ${
                    active
                      ? 'border-slate-300 bg-white shadow-sm dark:border-slate-700 dark:bg-slate-900'
                      : 'border-transparent hover:border-slate-200 hover:bg-white/70 dark:hover:border-slate-800 dark:hover:bg-slate-900/60'
                  }`}
                  style={{ height: CARD_HEIGHT }}
                >
                  <button
                    onClick={() => onSelect(r.id)}
                    aria-current={active ? 'page' : undefined}
                    className="flex h-full w-full flex-col justify-center rounded-lg px-2.5 py-2 pr-7 text-left outline-none focus-visible:ring-2 focus-visible:ring-violet-400"
                  >
                    <span className="flex items-start gap-1.5">
                      <span
                        className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-current ${meta.text} ${
                          meta.pulse ? 'animate-pulse' : ''
                        }`}
                      />
                      <span className="line-clamp-2 min-h-8 flex-1 text-xs leading-snug text-slate-700 dark:text-slate-200">
                        {r.question}
                      </span>
                    </span>
                    <span className="mt-1 flex items-center gap-1 overflow-hidden pl-3 text-meta text-slate-500 dark:text-slate-400">
                      <span className="shrink-0">{meta.short}</span>
                      <span aria-hidden="true">·</span>
                      <span className="shrink-0">{fmtDuration(r.duration_ms)}</span>
                      {r.total_tokens > 0 && (
                        <>
                          <span aria-hidden="true">·</span>
                          <span className="shrink-0">{r.total_tokens.toLocaleString()} tok</span>
                        </>
                      )}
                      {r.model?.model && (
                        <>
                          <span aria-hidden="true">·</span>
                          <span className="min-w-0 truncate">{r.model.model}</span>
                        </>
                      )}
                    </span>
                  </button>
                  <IconButton
                    icon={Trash2}
                    size="xs"
                    label={`删除会话：${r.question}`}
                    onClick={() => setPendingDelete(r)}
                    className="absolute right-1 top-1 opacity-70 hover:bg-rose-50 hover:text-rose-500 focus-visible:opacity-100 dark:hover:bg-rose-950/40"
                  />
                </div>
              </div>
            )
          })}
        </div>

        {virtual && end < runs.length && (
          <div style={{ height: (runs.length - end) * ROW_HEIGHT }} aria-hidden="true" />
        )}
      </div>

      {pendingDelete && (
        <ConfirmDialog
          title="删除这个研究会话？"
          description={pendingDelete.question}
          confirmLabel="确认删除"
          onConfirm={() => {
            onDelete(pendingDelete.id)
            setPendingDelete(null)
          }}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </div>
  )
}
