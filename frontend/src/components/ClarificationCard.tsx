/**
 * 澄清卡片（§4.2.4）—— 本项目交互体验的核心。
 *
 * 逐条实现验收要求：
 * - 内嵌在对话流里（不是弹窗、不是侧栏）
 * - chip 点选即选中，单选换点即反选，多选可叠加
 * - recommended 带「推荐」角标；hover 显示 description
 * - 「其他」是虚线 chip，点击原地展开为输入框，回车即选中
 * - 选中态：描边 + 浅底 + 勾选图标
 * - chip 区下方实时回显答案摘要
 * - 底部固定「按推荐开始 →」+「跳过澄清，直接研究」
 * - 键盘：1-4 选 chip，←/→ 切问题，Enter 提交，Esc 收起
 * - 提交后变只读回执，可点「修改」重开（Planner 未启动前）
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Check, ChevronLeft, ChevronRight, Loader2, Pencil, SkipForward, Sparkles, X } from 'lucide-react'
import type { AnswerMap, Clarification, ClarifyQuestion } from '../types'
import { Badge } from './ui/Badge'
import { Button } from './ui/Button'
import { Icon } from './ui/Icon'
import { IconButton } from './ui/IconButton'
import { Note } from './ui/Note'

interface Props {
  clarification: Clarification
  locked: boolean
  summary: string
  submitting?: boolean
  onSubmit: (answers: AnswerMap) => void
  onSkip: () => void
  onReopen: () => void
}

function defaultsOf(c: Clarification): AnswerMap {
  const out: AnswerMap = {}
  for (const q of c.questions) {
    if (q.default.length) out[q.id] = [...q.default]
  }
  return out
}

export function ClarificationCard({
  clarification,
  locked,
  summary,
  submitting = false,
  onSubmit,
  onSkip,
  onReopen,
}: Props) {
  const [answers, setAnswers] = useState<AnswerMap>(() => defaultsOf(clarification))
  const [activeIdx, setActiveIdx] = useState(0)
  const [customOpen, setCustomOpen] = useState<Record<string, boolean>>({})
  const [customText, setCustomText] = useState<Record<string, string>>({})
  const [collapsed, setCollapsed] = useState(false)
  const customInputRef = useRef<HTMLInputElement | null>(null)

  // 新卡片来了要重置（同一 run 重新打开时）
  useEffect(() => {
    setAnswers(defaultsOf(clarification))
    setActiveIdx(0)
    setCustomOpen({})
    setCustomText({})
  }, [clarification])

  const questions = clarification.questions
  const active: ClarifyQuestion | undefined = questions[activeIdx]

  const summaryLine = useMemo(() => {
    const parts: string[] = []
    for (const q of questions) {
      const picked = answers[q.id] ?? []
      if (!picked.length) continue
      const labels = picked.map(
        (id) => q.options.find((o) => o.id === id)?.label ?? id,
      )
      parts.push(labels.join('+'))
    }
    return parts.join(' · ')
  }, [answers, questions])

  const toggle = useCallback((q: ClarifyQuestion, optionId: string) => {
    if (locked || submitting) return
    setAnswers((prev) => {
      const current = prev[q.id] ?? []
      if (q.type === 'multi') {
        const next = current.includes(optionId)
          ? current.filter((x) => x !== optionId)
          : [...current, optionId]
        return { ...prev, [q.id]: next }
      }
      // single：换点即反选
      return { ...prev, [q.id]: current[0] === optionId ? [] : [optionId] }
    })
  }, [locked, submitting])

  const commitCustom = (q: ClarifyQuestion) => {
    const text = (customText[q.id] ?? '').trim()
    if (!text) return
    setAnswers((prev) => {
      const current = prev[q.id] ?? []
      if (q.type === 'multi') return { ...prev, [q.id]: [...current, text] }
      return { ...prev, [q.id]: [text] }
    })
    setCustomOpen((prev) => ({ ...prev, [q.id]: false }))
    setCustomText((prev) => ({ ...prev, [q.id]: '' }))
  }

  // 键盘：1-4 / ←→ / Enter / Esc
  useEffect(() => {
    if (locked || collapsed || submitting) return
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA') {
        if (e.key === 'Escape') (e.target as HTMLElement).blur()
        return
      }
      if (e.key >= '1' && e.key <= '4' && active) {
        const idx = Number(e.key) - 1
        const opt = active.options[idx]
        if (opt) {
          e.preventDefault()
          toggle(active, opt.id)
        }
        return
      }
      if (e.key === 'ArrowRight') {
        e.preventDefault()
        setActiveIdx((i) => Math.min(questions.length - 1, i + 1))
      } else if (e.key === 'ArrowLeft') {
        e.preventDefault()
        setActiveIdx((i) => Math.max(0, i - 1))
      } else if (e.key === 'Enter') {
        e.preventDefault()
        onSubmit(answers)
      } else if (e.key === 'Escape') {
        e.preventDefault()
        setCollapsed(true)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [active, answers, collapsed, locked, onSubmit, questions.length, submitting, toggle])

  // --- 只读回执 ---
  if (locked) {
    return (
      <div className="rounded-xl border border-slate-200 bg-slate-50/80 p-4 dark:border-slate-700 dark:bg-slate-900/60">
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-center gap-2 text-sm font-medium text-slate-600 dark:text-slate-300">
            <Icon as={Check} size="md" className="text-emerald-500" />
            已确认研究方向
          </div>
          <Button onClick={onReopen} variant="ghost" size="sm">
            <Icon as={Pencil} size="xs" />
            修改
          </Button>
        </div>
        <p className="mt-2 text-sm text-slate-700 dark:text-slate-300">
          {summary || summaryLine}
        </p>
      </div>
    )
  }

  if (collapsed) {
    return (
      <button
        onClick={() => setCollapsed(false)}
        className="w-full rounded-xl border border-dashed border-slate-300 px-4 py-3 text-left text-sm text-slate-500 transition hover:border-slate-400 hover:bg-slate-50 dark:border-slate-700 dark:hover:bg-slate-900"
      >
        澄清卡片已收起 · 点击展开（{questions.length} 个问题）
      </button>
    )
  }

  return (
    <div className="rounded-xl border border-slate-200 bg-white shadow-sm dark:border-slate-700 dark:bg-slate-900">
      {/* 头部 */}
      <div className="flex items-start justify-between gap-3 border-b border-slate-100 px-4 py-3 dark:border-slate-800">
        <div>
          <div className="flex items-center gap-2">
            <Icon as={Sparkles} size="sm" className="text-violet-500" />
            <h3 className="text-sm font-semibold text-slate-800 dark:text-slate-100">
              为了不猜错方向，先确认 {questions.length} 件事
            </h3>
          </div>
          <p className="mt-1 text-xs text-slate-400">回答更快更准 · 约 10 秒</p>
        </div>
        <IconButton icon={X} label="收起" onClick={() => setCollapsed(true)} />
      </div>

      {/* 问题导航（多题时） */}
      {questions.length > 1 && (
        <div className="flex items-center gap-1 px-4 pt-3">
          {questions.map((q, i) => {
            const done = (answers[q.id] ?? []).length > 0
            return (
              <button
                key={q.id}
                onClick={() => setActiveIdx(i)}
                className={`flex h-6 min-w-6 items-center justify-center rounded-full px-2 text-xs font-medium transition ${
                  i === activeIdx
                    ? 'bg-slate-800 text-white dark:bg-slate-200 dark:text-slate-900'
                    : done
                      ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-900/40 dark:text-emerald-300'
                      : 'bg-slate-100 text-slate-400 dark:bg-slate-800'
                }`}
              >
                {i + 1}
              </button>
            )
          })}
          <span className="ml-auto text-xs text-slate-400">
            {activeIdx + 1} / {questions.length}
          </span>
        </div>
      )}

      {/* 当前问题 */}
      {active && (
        <div className="px-4 py-3">
          <div className="mb-2 flex items-center gap-2">
            <span className="text-sm font-medium text-slate-800 dark:text-slate-100">
              {active.title}
            </span>
            {active.type === 'multi' && <Badge tone="neutral">可多选</Badge>}
          </div>

          <div className="flex flex-wrap gap-2">
            {active.options.map((opt, i) => {
              const picked = (answers[active.id] ?? []).includes(opt.id)
              return (
                <button
                  key={opt.id}
                  onClick={() => toggle(active, opt.id)}
                  title={opt.description ?? undefined}
                  className={`group relative flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-sm transition ${
                    picked
                      ? 'border-violet-400 bg-violet-50 text-violet-700 dark:border-violet-500 dark:bg-violet-950/40 dark:text-violet-200'
                      : 'border-slate-200 bg-white text-slate-600 hover:border-slate-300 hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-300 dark:hover:bg-slate-800'
                  }`}
                >
                  {picked && <Icon as={Check} size="xs" className="shrink-0" />}
                  <span>{opt.label}</span>
                  {opt.recommended && <Badge tone="warn">推荐</Badge>}
                  <kbd className="ml-0.5 hidden text-xs text-slate-300 group-hover:inline dark:text-slate-600">
                    {i + 1}
                  </kbd>
                </button>
              )
            })}

            {/* 自定义：虚线 chip，原地展开 */}
            {active.allow_custom &&
              (customOpen[active.id] ? (
                <span className="flex items-center gap-1 rounded-full border border-dashed border-violet-400 px-2 py-1">
                  <input
                    ref={customInputRef}
                    autoFocus
                    value={customText[active.id] ?? ''}
                    onChange={(e) =>
                      setCustomText((prev) => ({ ...prev, [active.id]: e.target.value }))
                    }
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault()
                        e.stopPropagation()
                        commitCustom(active)
                      }
                      if (e.key === 'Escape') {
                        setCustomOpen((prev) => ({ ...prev, [active.id]: false }))
                      }
                    }}
                    placeholder="输入后回车"
                    className="w-36 bg-transparent text-sm text-slate-700 outline-none placeholder:text-slate-400 dark:text-slate-200"
                  />
                </span>
              ) : (
                <button
                  onClick={() =>
                    setCustomOpen((prev) => ({ ...prev, [active.id]: true }))
                  }
                  className="rounded-full border border-dashed border-slate-300 px-3 py-1.5 text-sm text-slate-500 transition hover:border-violet-400 hover:text-violet-600 dark:border-slate-600 dark:text-slate-400"
                >
                  + 其他
                </button>
              ))}

            {/* 已选的自定义值（可移除） */}
            {(answers[active.id] ?? [])
              .filter((v) => !active.options.some((o) => o.id === v))
              .map((v) => (
                <span
                  key={v}
                  className="flex items-center gap-1 rounded-full border border-violet-400 bg-violet-50 px-3 py-1.5 text-sm text-violet-700 dark:bg-violet-950/40 dark:text-violet-200"
                >
                  {v}
                  <button
                    onClick={() =>
                      setAnswers((prev) => ({
                        ...prev,
                        [active.id]: (prev[active.id] ?? []).filter((x) => x !== v),
                      }))
                    }
                    aria-label="移除"
                  >
                    <Icon as={X} size="xs" />
                  </button>
                </span>
              ))}
          </div>
        </div>
      )}

      {/* 实时回显 */}
      <Note tone="neutral" size="sm" className="mx-4 mb-3 text-xs">
        {summaryLine ? (
          <>
            <span className="text-slate-400">当前选择：</span>
            <span className="text-slate-700 dark:text-slate-200">{summaryLine}</span>
          </>
        ) : (
          '请至少选择一项'
        )}
      </Note>

      {/* 底部按钮 */}
      <div className="flex items-center justify-between gap-2 border-t border-slate-100 px-4 py-3 dark:border-slate-800">
        <div className="flex items-center gap-1">
          {questions.length > 1 && (
            <>
              <IconButton
                icon={ChevronLeft}
                size="md"
                label="上一个"
                onClick={() => setActiveIdx((i) => Math.max(0, i - 1))}
                disabled={activeIdx === 0}
                className="disabled:opacity-30"
              />
              <IconButton
                icon={ChevronRight}
                size="md"
                label="下一个"
                onClick={() =>
                  setActiveIdx((i) => Math.min(questions.length - 1, i + 1))
                }
                disabled={activeIdx === questions.length - 1}
                className="disabled:opacity-30"
              />
            </>
          )}
        </div>
        <div className="flex items-center gap-2">
          <Button onClick={onSkip} disabled={submitting} variant="ghost">
            <Icon as={SkipForward} size="xs" />
            跳过澄清，直接研究
          </Button>
          <Button onClick={() => onSubmit(answers)} disabled={submitting} variant="primary">
            {submitting && <Icon as={Loader2} size="xs" className="animate-spin" />}
            {submitting ? '提交中…' : '按推荐开始 →'}
          </Button>
        </div>
      </div>
    </div>
  )
}
