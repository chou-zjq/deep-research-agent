import { useEffect, useState } from 'react'
import { useStore } from '../store/useStore'

/** 独立订阅流式摘要，并按动画帧合并 DOM 更新。 */
export function StreamingDraft({ onContent }: { onContent: () => void }) {
  const status = useStore((s) => s.live.status)
  const source = useStore((s) => s.live.reportStreaming)
  const [text, setText] = useState(source)

  useEffect(() => {
    const frame = window.requestAnimationFrame(() => setText(source))
    return () => window.cancelAnimationFrame(frame)
  }, [source])

  useEffect(() => {
    if (text) onContent()
  }, [text, onContent])

  if (status !== 'writing' || !text) return null
  return (
    <div
      data-streaming="true"
      className="mb-2 ml-7 rounded-lg border border-violet-100 bg-violet-50/40 p-3 dark:border-violet-900/50 dark:bg-violet-950/20"
    >
      <div className="mb-1.5 flex items-center gap-1.5 text-xs text-violet-600 dark:text-violet-300">
        <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-violet-500" />
        摘要草稿 · 完整报告生成中
      </div>
      <p className="whitespace-pre-wrap text-xs leading-relaxed text-slate-700 dark:text-slate-200">
        {text}
        <span className="ml-0.5 inline-block h-3 w-px animate-pulse bg-violet-400 align-middle" />
      </p>
    </div>
  )
}
