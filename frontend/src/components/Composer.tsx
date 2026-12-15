/**
 * 输入框（§4.8 输入阶段）。
 *
 * - 运行中**不禁用**，发送按钮变「插话」语义，并显示当前阶段名
 * - Ctrl/Cmd+Enter 发送，Shift+Enter 换行，Esc 中断
 * - `/` 唤起命令面板：/interrupt、/export、/new
 * - 左侧模型 chip：`DeepSeek · v3.2`，点击开抽屉
 */

import { useEffect, useRef, useState } from 'react'
import { ArrowUp, Cpu, Loader2, Square, Zap } from 'lucide-react'
import type { RunStatus } from '../types'
import { Button } from './ui/Button'
import { Icon } from './ui/Icon'

interface Props {
  running: boolean
  status: RunStatus | null
  phaseLabel: string
  modelLabel: string
  disabled?: boolean
  /** 有请求在途时忽略重复提交；输入框本身仍保持可编辑。 */
  busy?: boolean
  /** 返回是否已接受；只有被接受后才清空草稿。 */
  onSend: (text: string) => Promise<boolean>
  onInterrupt: () => void
  onOpenModel: () => void
  onCommand: (cmd: string) => void
  prefill: string
  /** 每个会话一份草稿；新研究使用 new。 */
  draftKey: string
  onPrefillConsumed: () => void
}

const COMMANDS = [
  { key: '/interrupt', label: '中断当前研究', hint: '立即停止，保留已收集证据' },
  { key: '/export', label: '导出当前报告', hint: 'Markdown / JSON' },
  { key: '/new', label: '开始新研究', hint: '清空当前会话视图' },
]

function draftStorageKey(key: string) {
  return `dra.draft.v1:${key}`
}

function readDraft(key: string) {
  try {
    return window.localStorage.getItem(draftStorageKey(key)) ?? ''
  } catch {
    return ''
  }
}

export function Composer({
  running,
  status,
  phaseLabel,
  modelLabel,
  disabled,
  busy = false,
  onSend,
  onInterrupt,
  onOpenModel,
  onCommand,
  prefill,
  draftKey,
  onPrefillConsumed,
}: Props) {
  const [text, setText] = useState(() => readDraft(draftKey))
  const [showCommands, setShowCommands] = useState(false)
  const taRef = useRef<HTMLTextAreaElement | null>(null)

  useEffect(() => {
    try {
      const key = draftStorageKey(draftKey)
      if (text) window.localStorage.setItem(key, text)
      else window.localStorage.removeItem(key)
    } catch {
      // 存储不可用时只失去草稿恢复，不影响输入。
    }
  }, [draftKey, text])

  useEffect(() => {
    if (prefill) {
      setText(prefill)
      onPrefillConsumed()
      taRef.current?.focus()
    }
  }, [prefill, onPrefillConsumed])

  // 自适应高度
  useEffect(() => {
    const el = taRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(180, el.scrollHeight)}px`
  }, [text])

  const send = async () => {
    const value = text.trim()
    if (!value || busy) return
    if (value.startsWith('/')) {
      const cmd = COMMANDS.find((c) => value.startsWith(c.key))
      if (cmd) {
        onCommand(cmd.key)
        setText('')
        setShowCommands(false)
        return
      }
    }
    const accepted = await onSend(value)
    if (accepted) setText('')
    setShowCommands(false)
  }

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    // 中文输入法用 Enter 上屏/选词，此时不能当成「发送」或「插话」。
    if (e.nativeEvent.isComposing || e.keyCode === 229) return
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
      e.preventDefault()
      void send()
      return
    }
    if (e.key === 'Enter' && !e.shiftKey && !showCommands) {
      e.preventDefault()
      void send()
      return
    }
    if (e.key === 'Escape') {
      if (showCommands) setShowCommands(false)
      else e.currentTarget.blur()
      return
    }
    if (e.key === 'Enter' && showCommands) {
      e.preventDefault()
      void send()
    }
  }

  return (
    <div className="relative border-t border-slate-200 bg-white px-4 py-3 dark:border-slate-800 dark:bg-slate-900">
      {/* 命令面板 */}
      {showCommands && (
        <div className="absolute bottom-full left-4 mb-1 w-72 overflow-hidden rounded-lg border border-slate-200 bg-white shadow-lg dark:border-slate-700 dark:bg-slate-900">
          {COMMANDS.map((c) => (
            <button
              key={c.key}
              onClick={() => {
                onCommand(c.key)
                setText('')
                setShowCommands(false)
              }}
              className="flex w-full items-start gap-2 px-3 py-2 text-left transition hover:bg-slate-50 dark:hover:bg-slate-800"
            >
              <span className="mt-0.5 font-mono text-meta text-violet-600 dark:text-violet-400">
                {c.key}
              </span>
              <span className="min-w-0">
                <span className="block text-xs text-slate-700 dark:text-slate-200">
                  {c.label}
                </span>
                <span className="block text-xs text-slate-400">{c.hint}</span>
              </span>
            </button>
          ))}
        </div>
      )}

      <div className="rounded-xl border border-slate-200 bg-white transition focus-within:border-slate-300 dark:border-slate-700 dark:bg-slate-950 dark:focus-within:border-slate-600">
        <textarea
          ref={taRef}
          value={text}
          disabled={disabled}
          onChange={(e) => {
            const v = e.target.value
            setText(v)
            setShowCommands(v === '/' || (v.startsWith('/') && !v.includes(' ')))
          }}
          onKeyDown={onKeyDown}
          rows={1}
          placeholder={
            disabled
              ? '先在左侧选择一个研究会话，或新建研究'
              : running
                ? `运行中 · ${phaseLabel} —— 输入即插话，将在下一步生效`
                : '描述你想研究的问题…  （/ 唤出命令）'
          }
          className="max-h-[180px] w-full resize-none bg-transparent px-3.5 py-3 text-sm leading-relaxed text-slate-800 outline-none placeholder:text-slate-400 disabled:cursor-not-allowed dark:text-slate-100"
        />

        <div className="flex items-center gap-2 px-2.5 pb-2.5">
          {/* 模型 chip */}
          <button
            onClick={onOpenModel}
            className="flex items-center gap-1 rounded-full border border-slate-200 px-2 py-1 text-meta text-slate-600 transition hover:border-slate-300 hover:bg-slate-50 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800"
          >
            <Icon as={Cpu} size="xs" className="text-violet-500" />
            <span className="max-w-[160px] truncate">{modelLabel}</span>
          </button>

          {running && (
            <span className="flex items-center gap-1 text-meta text-sky-600 dark:text-sky-400">
              <Icon as={Loader2} size="xs" className="animate-spin" />
              {phaseLabel}
            </span>
          )}

          <div className="ml-auto flex items-center gap-1.5">
            {running && (
              <Button
                onClick={onInterrupt}
                title="中断当前研究"
                variant="interrupt"
              >
                <Icon as={Square} size="xs" />
                中断
              </Button>
            )}
            <Button
              onClick={() => void send()}
              disabled={!text.trim() || disabled || busy}
              title={running ? '插话（Ctrl/Cmd+Enter）' : '发送（Ctrl/Cmd+Enter）'}
              variant="primary"
            >
              {busy ? (
                <Icon as={Loader2} size="xs" className="animate-spin" />
              ) : running ? (
                <Icon as={Zap} size="xs" />
              ) : (
                <Icon as={ArrowUp} size="xs" />
              )}
              {busy ? '提交中' : running ? '插话' : '发送'}
            </Button>
          </div>
        </div>
      </div>

      <p className="mt-1.5 px-1 text-meta text-slate-500 dark:text-slate-400">
        {running
          ? `状态：${status ?? '运行中'} · 输入框可用，消息将在下一个节点边界注入`
          : 'Ctrl/Cmd+Enter 发送 · Shift+Enter 换行 · Esc 关闭面板'}
      </p>
    </div>
  )
}
