/**
 * 空状态（§4.8）：3 张示例问题卡，点一下即填入输入框（不直接发送）。
 */

import { ArrowRight, Sparkles } from 'lucide-react'
import { Icon } from './ui/Icon'

const EXAMPLES = [
  {
    title: '框架横评',
    text: '比较 LangGraph、CrewAI、AutoGen 在功能、生态、学习成本与适用场景上的差异',
    tag: '多来源交叉验证',
  },
  {
    title: '技术选型',
    text: '本地单机部署 RAG 系统时，向量数据库该选 Chroma 还是 Qdrant？给出对比与推荐',
    tag: '需要对比表',
  },
  {
    title: '事实核查',
    text: 'MCP（Model Context Protocol）的协议演进历史是什么？2025 年有哪些关键变化？',
    tag: '需要时间线',
  },
]

export function EmptyState({
  onPick,
  needModel = false,
  onConfigure,
}: {
  onPick: (text: string) => void
  needModel?: boolean
  onConfigure?: () => void
}) {
  return (
    <div className="flex h-full flex-col items-center justify-center px-6 py-10">
      <div className="mb-2 flex h-11 w-11 items-center justify-center rounded-2xl bg-brand text-white shadow-lg shadow-violet-500/20">
        <Icon as={Sparkles} size="lg" />
      </div>
      <h1 className="mt-3 text-lg font-semibold tracking-tight text-slate-800 dark:text-slate-100">
        Deep Research Agent
      </h1>
      <p className="mt-1.5 max-w-md text-center text-xs leading-relaxed text-slate-500 dark:text-slate-400">
        输入一个复杂研究问题，系统会自主澄清、规划、检索、交叉验证并产出带引用的报告。
      </p>

      {needModel && onConfigure && (
        <div className="mt-5 flex items-center gap-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-left dark:border-amber-900 dark:bg-amber-950/30">
          <div>
            <div className="text-xs font-medium text-amber-800 dark:text-amber-300">
              还没有配置模型
            </div>
            <p className="mt-0.5 text-meta text-amber-700/80 dark:text-amber-300/80">
              先设置模型端点与密钥，再开始第一次研究。
            </p>
          </div>
          <button
            onClick={onConfigure}
            className="shrink-0 rounded-lg bg-amber-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-500"
          >
            去配置
          </button>
        </div>
      )}

      <div className="mt-7 grid w-full max-w-2xl gap-2.5 sm:grid-cols-3">
        {EXAMPLES.map((ex) => (
          <button
            key={ex.title}
            onClick={() => onPick(ex.text)}
            className="group rounded-card border border-slate-200 bg-white p-3 text-left transition-all hover:-translate-y-0.5 hover:border-violet-300 hover:shadow-md dark:border-slate-800 dark:bg-slate-900 dark:hover:border-violet-700"
          >
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium text-slate-700 dark:text-slate-200">
                {ex.title}
              </span>
              <Icon
                as={ArrowRight}
                size="xs"
                className="text-slate-300 transition group-hover:translate-x-0.5 group-hover:text-violet-500"
              />
            </div>
            <p className="mt-1.5 line-clamp-3 text-meta leading-relaxed text-slate-500 dark:text-slate-400">
              {ex.text}
            </p>
            <span className="mt-2 inline-block rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-400 dark:bg-slate-800">
              {ex.tag}
            </span>
          </button>
        ))}
      </div>

      <p className="mt-6 text-meta text-slate-500 dark:text-slate-400">
        点击示例会填入输入框（不会直接发送），你可以先修改再发送
      </p>
    </div>
  )
}
