/**
 * 成果面板（§4.4）：Plan / Evidence / Report / Trace / Memory 统一进右栏。
 *
 * 交互要求：Tab 切换、版本下拉、单条导出、引用到对话、复制引用。
 */

import { useEffect, useMemo, useState } from 'react'
import {
  Activity,
  AlertTriangle,
  Brain,
  CheckCircle2,
  Copy,
  Download,
  ExternalLink,
  FileText,
  Filter,
  Globe,
  ListChecks,
  Maximize2,
  Minimize2,
  Pin,
  Search,
} from 'lucide-react'
import type {
  MemoryItem,
  Plan,
  ReportBlock,
  RunStatus,
  SourceItem,
} from '../types'
import { api } from '../api/client'
import { useStore, type ArtifactTab } from '../store/useStore'
import { ReportBlockView } from './ReportBlocks'
import { Icon } from './ui/Icon'
import { IconButton } from './ui/IconButton'
import { Badge } from './ui/Badge'
import type { IconComponent } from '../lib/icons'
import type { Tone } from '../lib/tone'
import type { TraceRow } from '../store/useStore'

const TABS: { key: ArtifactTab; label: string; icon: IconComponent }[] = [
  { key: 'plan', label: '计划', icon: ListChecks },
  { key: 'evidence', label: '来源', icon: Globe },
  { key: 'report', label: '报告', icon: FileText },
  { key: 'trace', label: '追踪', icon: Activity },
  { key: 'memory', label: '记忆', icon: Brain },
]

interface Props {
  runId: string | null
  status: RunStatus | null
  plan: Plan | null
  sources: SourceItem[]
  reportBlocks: ReportBlock[]
  reportVersion: number
  traces: TraceRow[]
  memory: MemoryItem[]
  highlightSourceId: string | null
  onCite: (id: string) => void
  onInsertToChat: (text: string) => void
  wide?: boolean
  onToggleWide?: () => void
}

const KIND_LABEL: Record<string, string> = {
  goal: '目标',
  constraint: '约束',
  decision: '决策',
  open_question: '待解决',
  glossary: '实体',
  finding: '结论',
}

const KIND_TONE: Record<string, Tone> = {
  goal: 'accent',
  constraint: 'warn',
  decision: 'info',
  open_question: 'danger',
  glossary: 'neutral',
  finding: 'success',
}

export function ArtifactPanel({
  runId,
  status,
  plan,
  sources,
  reportBlocks,
  reportVersion,
  traces,
  memory,
  highlightSourceId,
  onCite,
  onInsertToChat,
  wide = false,
  onToggleWide,
}: Props) {
  const artifactTab = useStore((s) => s.artifactTab)
  const setArtifactTab = useStore((s) => s.setArtifactTab)
  const showToast = useStore((s) => s.showToast)
  const verification = useStore((s) => s.live.verification)
  const [filterTask, setFilterTask] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const [copyingReport, setCopyingReport] = useState(false)

  useEffect(() => {
    if (highlightSourceId) setArtifactTab('evidence')
  }, [highlightSourceId, setArtifactTab])

  const taskIds = useMemo(() => {
    const set = new Set<string>()
    for (const s of sources) if (s.task_id) set.add(s.task_id)
    return [...set]
  }, [sources])

  const shownSources = useMemo(
    () => (filterTask ? sources.filter((s) => s.task_id === filterTask) : sources),
    [sources, filterTask],
  )

  const headings = useMemo(
    () =>
      reportBlocks
        .map((block, index) => ({ block, index }))
        .filter((item): item is { block: Extract<ReportBlock, { type: 'heading' }>; index: number } => item.block.type === 'heading'),
    [reportBlocks],
  )

  const copyAllCitations = async () => {
    const text = sources
      .map((s) => `[${s.id}] ${s.title} — ${s.url}`)
      .join('\n')
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
      showToast('已复制全部引用', 'success')
      window.setTimeout(() => setCopied(false), 1500)
    } catch {
      showToast('复制失败，请检查浏览器权限', 'error')
    }
  }

  const copyReport = async () => {
    if (!runId || copyingReport) return
    setCopyingReport(true)
    try {
      const response = await fetch(api.exportUrl(runId, 'markdown'))
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      await navigator.clipboard.writeText(await response.text())
      showToast('已复制报告 Markdown', 'success')
    } catch (error) {
      showToast(error instanceof Error ? error.message : '复制报告失败', 'error')
    } finally {
      setCopyingReport(false)
    }
  }

  const ctx = { sources, onCite }

  return (
    <div
      role={wide ? 'region' : undefined}
      aria-label={wide ? '报告全宽阅读' : undefined}
      className={`flex flex-col bg-white dark:bg-slate-900 ${
        wide ? 'fixed inset-0 z-50' : 'h-full'
      }`}
    >
      {/* Tabs */}
      <div
        role="tablist"
        aria-label="成果面板"
        className="flex shrink-0 items-center gap-0.5 border-b border-slate-200 px-2 dark:border-slate-800"
      >
        {TABS.map((t) => (
          <button
            key={t.key}
            role="tab"
            aria-selected={artifactTab === t.key}
            onClick={() => setArtifactTab(t.key)}
            className={`relative flex items-center gap-1.5 px-2.5 py-2.5 text-xs font-medium transition ${
              artifactTab === t.key
                ? 'text-slate-900 dark:text-slate-100'
                : 'text-slate-400 hover:text-slate-600 dark:hover:text-slate-300'
            }`}
          >
            <Icon as={t.icon} size="sm" />
            {t.label}
            {t.key === 'evidence' && sources.length > 0 && (
              <span className="ml-1 text-xs text-slate-400">{sources.length}</span>
            )}
            {artifactTab === t.key && (
              <span className="absolute inset-x-2 -bottom-px h-0.5 animate-fade-in rounded-full bg-slate-800 dark:bg-slate-200" />
            )}
          </button>
        ))}
        <div className="ml-auto flex items-center gap-1 pr-1">
          {artifactTab === 'report' && reportBlocks.length > 0 && (
            <>
              <IconButton
                icon={Copy}
                label="复制报告 Markdown"
                disabled={copyingReport}
                onClick={() => void copyReport()}
              />
              {onToggleWide && (
                <IconButton
                  icon={wide ? Minimize2 : Maximize2}
                  label={wide ? '返回三栏' : '全宽阅读'}
                  onClick={onToggleWide}
                />
              )}
            </>
          )}
          {runId && (
            <>
              <a
                href={api.exportUrl(runId, 'markdown')}
                title="导出 Markdown"
                aria-label="导出 Markdown"
                className="rounded-md p-1 text-slate-400 transition-colors hover:bg-slate-100 hover:text-slate-600 dark:hover:bg-slate-800"
              >
                <Icon as={Download} size="sm" />
              </a>
              <a
                href={api.exportUrl(runId, 'json')}
                title="导出 JSON"
                aria-label="导出 JSON"
                className="rounded-md p-1 text-slate-400 transition-colors hover:bg-slate-100 hover:text-slate-600 dark:hover:bg-slate-800"
              >
                <Icon as={FileText} size="sm" />
              </a>
            </>
          )}
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto">
        {/* ---------------- Plan ---------------- */}
        {artifactTab === 'plan' && (
          <div className="p-3">
            {!plan ? (
              <Empty icon={<Icon as={ListChecks} size="lg" />} text="计划尚未生成" />
            ) : (
              <>
                <div className="mb-3 rounded-lg bg-slate-50 p-2.5 dark:bg-slate-950/50">
                  <div className="text-xs font-medium uppercase tracking-wide text-slate-400">
                    目标
                  </div>
                  <p className="mt-0.5 text-xs leading-relaxed text-slate-700 dark:text-slate-200">
                    {plan.objective}
                  </p>
                  {plan.rationale && (
                    <p className="mt-1 text-meta leading-relaxed text-slate-400">
                      {plan.rationale}
                    </p>
                  )}
                </div>
                <div className="space-y-1.5">
                  {plan.tasks.map((t, i) => (
                    <div
                      key={t.id}
                      className="rounded-lg border border-slate-200 p-2.5 dark:border-slate-800"
                    >
                      <div className="flex items-start gap-2">
                        <span
                          className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full text-xs font-medium ${
                            t.status === 'done'
                              ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-900/40 dark:text-emerald-300'
                              : t.status === 'running'
                                ? 'bg-sky-100 text-sky-700 dark:bg-sky-900/40 dark:text-sky-300'
                                : t.status === 'failed'
                                  ? 'bg-rose-100 text-rose-700 dark:bg-rose-900/40 dark:text-rose-300'
                                  : 'bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400'
                          }`}
                        >
                          {t.status === 'done' ? '✓' : i + 1}
                        </span>
                        <div className="min-w-0 flex-1">
                          <p className="text-xs leading-relaxed text-slate-700 dark:text-slate-200">
                            {t.question}
                          </p>
                          <div className="mt-1 flex flex-wrap items-center gap-1">
                            {t.suggested_tools.map((tool) => (
                              <span
                                key={tool}
                                className="rounded bg-slate-100 px-1 py-px text-xs text-slate-500 dark:bg-slate-800 dark:text-slate-400"
                              >
                                {tool}
                              </span>
                            ))}
                            {t.evidence_ids.length > 0 && (
                              <span className="text-xs text-emerald-600 dark:text-emerald-400">
                                +{t.evidence_ids.length} 证据
                              </span>
                            )}
                          </div>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </>
            )}
          </div>
        )}

        {/* ---------------- Evidence ---------------- */}
        {artifactTab === 'evidence' && (
          <div className="p-3">
            <div className="mb-2 flex items-center justify-between gap-2">
              <div className="flex items-center gap-1 overflow-x-auto">
                <button
                  onClick={() => setFilterTask(null)}
                  className={`shrink-0 rounded px-1.5 py-0.5 text-meta transition ${
                    !filterTask
                      ? 'bg-slate-800 text-white dark:bg-slate-200 dark:text-slate-900'
                      : 'text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800'
                  }`}
                >
                  全部 {sources.length}
                </button>
                {taskIds.map((id) => (
                  <button
                    key={id}
                    onClick={() => setFilterTask(id === filterTask ? null : id)}
                    className={`shrink-0 rounded px-1.5 py-0.5 text-meta transition ${
                      filterTask === id
                        ? 'bg-slate-800 text-white dark:bg-slate-200 dark:text-slate-900'
                        : 'text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800'
                    }`}
                  >
                    {id}
                  </button>
                ))}
              </div>
              <button
                onClick={copyAllCitations}
                title="复制全部引用"
                aria-label="复制全部引用"
                className="shrink-0 rounded-md p-1 text-slate-400 transition-colors hover:bg-slate-100 hover:text-slate-600 dark:hover:bg-slate-800"
              >
                <Icon as={Copy} size="xs" className={copied ? 'text-emerald-500' : ''} />
              </button>
            </div>

            {shownSources.length === 0 ? (
              <Empty icon={<Icon as={Search} size="lg" />} text="还没有收集到来源" />
            ) : (
              <div className="space-y-1.5">
                {shownSources.map((s) => (
                  <div
                    key={s.id}
                    id={`source-${s.id}`}
                    className={`rounded-lg border p-2.5 transition ${
                      highlightSourceId === s.id
                        ? 'border-violet-400 bg-violet-50/60 dark:border-violet-600 dark:bg-violet-950/30'
                        : 'border-slate-200 dark:border-slate-800'
                    }`}
                  >
                    <div className="flex items-start gap-1.5">
                      <Badge tone="accent" className="mt-px shrink-0 font-medium">
                        {s.id}
                      </Badge>
                      <div className="min-w-0 flex-1">
                        <p className="line-clamp-2 text-xs font-medium leading-relaxed text-slate-700 dark:text-slate-200">
                          {s.title}
                        </p>
                        <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-xs text-slate-400">
                          <span>{s.domain}</span>
                          <span>·</span>
                          <span>{s.source_type}</span>
                          {s.task_id && (
                            <>
                              <span>·</span>
                              <span>{s.task_id}</span>
                            </>
                          )}
                        </div>
                        {s.snippet && (
                          <p className="mt-1 line-clamp-2 text-meta leading-relaxed text-slate-500 dark:text-slate-400">
                            {s.snippet}
                          </p>
                        )}
                        <div className="mt-1 flex items-center gap-2">
                          <a
                            href={s.url}
                            target="_blank"
                            rel="noreferrer"
                            className="flex items-center gap-0.5 text-xs text-sky-600 hover:underline dark:text-sky-400"
                          >
                            <Icon as={ExternalLink} size="xs" />
                            打开
                          </a>
                          <button
                            onClick={() => onInsertToChat(`[${s.id}] ${s.title} — ${s.url}`)}
                            className="text-xs text-slate-400 hover:text-violet-600"
                          >
                            引用到对话
                          </button>
                        </div>
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {/* ---------------- Report ---------------- */}
        {artifactTab === 'report' && (
          <div className={`p-3 ${wide ? 'mx-auto w-full max-w-4xl' : ''}`}>
            {reportBlocks.length === 0 ? (
              <Empty
                icon={<Icon as={FileText} size="lg" />}
                text={
                  status === 'writing'
                    ? '报告生成中…'
                    : '报告尚未生成'
                }
              />
            ) : (
              <>
                <div className="mb-2 flex flex-wrap items-center gap-1.5">
                  <Badge tone="neutral">v{reportVersion}</Badge>

                  {/* 置信度徽章：结论可不可信，是这份报告最重要的一条元信息 */}
                  {verification && (
                    <Badge
                      tone={verification.sufficient ? 'success' : 'warn'}
                      icon={verification.sufficient ? CheckCircle2 : AlertTriangle}
                      title={
                        verification.sufficient
                          ? '验证器认为证据充分'
                          : `未查清：${verification.missing.slice(0, 3).join('；') || '—'}`
                      }
                    >
                      {verification.sufficient ? '证据充分' : '证据不足'} ·{' '}
                      {Math.round(verification.confidence * 100)}%
                    </Badge>
                  )}

                  <Badge tone="neutral">{sources.length} 来源</Badge>

                  <button
                    onClick={() =>
                      onInsertToChat(
                        `请基于这份报告继续：${reportBlocks.find((b) => b.type === 'heading')?.text ?? ''}`,
                      )
                    }
                    className="ml-auto text-xs text-slate-400 hover:text-violet-600"
                  >
                    引用到对话
                  </button>
                </div>
                {headings.length >= 3 && (
                  <nav aria-label="报告目录" className="mb-3 flex flex-wrap gap-1.5 rounded-lg bg-slate-50 p-2.5 dark:bg-slate-950/50">
                    <span className="mr-1 text-meta font-medium text-slate-500 dark:text-slate-400">目录</span>
                    {headings.map(({ block, index }) => (
                      <button
                        key={index}
                        onClick={() =>
                          document.getElementById(`report-heading-${index}`)?.scrollIntoView({
                            behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches
                              ? 'auto'
                              : 'smooth',
                            block: 'start',
                          })
                        }
                        className="rounded px-1.5 py-0.5 text-meta text-slate-500 hover:bg-white hover:text-violet-600 dark:text-slate-400 dark:hover:bg-slate-900"
                      >
                        {block.text}
                      </button>
                    ))}
                  </nav>
                )}
                <div className="rounded-lg border border-slate-100 p-3 dark:border-slate-800">
                  {reportBlocks.map((b, i) => (
                    <ReportBlockView
                      key={i}
                      block={b}
                      ctx={ctx}
                      id={b.type === 'heading' ? `report-heading-${i}` : undefined}
                    />
                  ))}
                </div>
              </>
            )}
          </div>
        )}

        {/* ---------------- Trace ---------------- */}
        {artifactTab === 'trace' && (
          <div className="p-3">
            {traces.length === 0 ? (
              <Empty icon={<Icon as={Filter} size="lg" />} text="还没有节点级记录" />
            ) : (
              <div className="space-y-1">
                {traces.map((t) => (
                  <div
                    key={t.id}
                    className="rounded-lg border border-slate-200 p-2 dark:border-slate-800"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-medium text-slate-700 dark:text-slate-200">
                        {t.node}
                      </span>
                      <span className="text-xs text-slate-400">
                        {t.latency_ms}ms{t.tokens ? ` · ${t.tokens} tok` : ''}
                      </span>
                    </div>
                    <p className="mt-1 line-clamp-1 text-meta text-slate-500 dark:text-slate-400">
                      ↓ {t.input_digest}
                    </p>
                    <p className="line-clamp-2 text-meta text-slate-500 dark:text-slate-400">
                      ↑ {t.output_digest}
                    </p>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {/* ---------------- Memory ---------------- */}
        {artifactTab === 'memory' && (
          <div className="p-3">
            {memory.length === 0 ? (
              <Empty icon={<Icon as={FileText} size="lg" />} text="工作记忆为空" />
            ) : (
              <div className="space-y-1">
                {memory.map((m) => (
                  <div
                    key={m.id}
                    className="flex items-start gap-1.5 rounded-lg border border-slate-200 p-2 dark:border-slate-800"
                  >
                    <Badge tone={KIND_TONE[m.kind] ?? 'neutral'} className="mt-px shrink-0 font-medium">
                      {KIND_LABEL[m.kind] ?? m.kind}
                    </Badge>
                    <span className="min-w-0 flex-1 text-meta leading-relaxed text-slate-600 dark:text-slate-300">
                      {m.pinned && (
                        <Icon
                          as={Pin}
                          size="xs"
                          className="mr-1 inline-block align-[-0.125em] text-amber-500"
                        />
                      )}
                      {m.content}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  )
}

function Empty({ icon, text }: { icon: React.ReactNode; text: string }) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 py-12 text-slate-300 dark:text-slate-600">
      {icon}
      <span className="text-xs">{text}</span>
    </div>
  )
}
