/**
 * 报告块渲染器（§4.7）。
 *
 * - Table 用 GFM 语义渲染 + 列排序 + 导出 CSV
 * - Chart 用 Recharts（bar / pie / line），点数据点可跳回来源
 * - [S3] 引用角标：hover 出预览卡，点击跳右栏并高亮
 */

import { lazy, Suspense, useMemo, useState } from 'react'
import { AlertTriangle, CheckCircle2, Download, Info, Zap } from 'lucide-react'
import type { ReportBlock, SourceItem } from '../types'
import { Badge } from './ui/Badge'
import { Button } from './ui/Button'
import { Icon } from './ui/Icon'
import { Note } from './ui/Note'
import type { Tone } from '../lib/tone'
import type { IconComponent } from '../lib/icons'

export interface Ctx {
  sources: SourceItem[]
  onCite: (sourceId: string) => void
}

const ChartBlockView = lazy(() => import('./ReportChart'))

/** 把文本里的 [S1] 变成可点角标 */
function RichText({ text, ctx }: { text: string; ctx: Ctx }) {
  const parts = useMemo(() => text.split(/(\[S\d+\])/g), [text])
  return (
    <>
      {parts.map((part, i) => {
        const m = /^\[(S\d+)\]$/.exec(part)
        if (!m) return <span key={i}>{part}</span>
        const sid = m[1]
        const src = ctx.sources.find((s) => s.id === sid)
        return (
          <Badge
            key={i}
            tone="accent"
            className="mx-0.5 font-medium"
            onClick={() => ctx.onCite(sid)}
            title={src ? `${src.title}\n${src.url}` : `来源 ${sid}`}
          >
            {sid}
          </Badge>
        )
      })}
    </>
  )
}

function TableBlockView({
  block,
  ctx,
}: {
  block: Extract<ReportBlock, { type: 'table' }>
  ctx: Ctx
}) {
  const [sort, setSort] = useState<{ col: number; dir: 1 | -1 } | null>(null)

  const rows = useMemo(() => {
    if (!sort) return block.rows
    const copy = [...block.rows]
    copy.sort((a, b) => {
      const av = a[sort.col] ?? ''
      const bv = b[sort.col] ?? ''
      const an = Number(av.replace(/[^\d.-]/g, ''))
      const bn = Number(bv.replace(/[^\d.-]/g, ''))
      if (!Number.isNaN(an) && !Number.isNaN(bn) && av.match(/\d/) && bv.match(/\d/)) {
        return (an - bn) * sort.dir
      }
      return av.localeCompare(bv, 'zh') * sort.dir
    })
    return copy
  }, [block.rows, sort])

  const exportCsv = () => {
    const esc = (v: string) => `"${v.replace(/"/g, '""')}"`
    const csv = [
      block.columns.map(esc).join(','),
      ...rows.map((r) => r.map(esc).join(',')),
    ].join('\n')
    const blob = new Blob(['\uFEFF' + csv], { type: 'text/csv;charset=utf-8' })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = `${block.caption || 'table'}.csv`
    a.click()
    URL.revokeObjectURL(a.href)
  }

  return (
    <div className="my-6">
      {block.caption && (
        <div className="mb-1.5 flex items-center justify-between">
          <span className="text-meta font-medium text-slate-500 dark:text-slate-400">
            {block.caption}
          </span>
          <Button onClick={exportCsv} variant="ghost" size="sm">
            <Icon as={Download} size="xs" />
            CSV
          </Button>
        </div>
      )}
      <div className="overflow-x-auto rounded-lg border border-slate-200 dark:border-slate-700">
        <table className="w-full border-collapse text-sm">
          <thead>
            <tr className="bg-slate-50 dark:bg-slate-800/60">
              {block.columns.map((c, i) => (
                <th
                  key={i}
                  aria-sort={sort?.col === i ? (sort.dir === 1 ? 'ascending' : 'descending') : 'none'}
                  className="select-none border-b border-slate-200 text-left text-xs font-semibold text-slate-600 transition hover:bg-slate-100 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800"
                >
                  <button
                    onClick={() =>
                      setSort((prev) =>
                        prev?.col === i ? { col: i, dir: prev.dir === 1 ? -1 : 1 } : { col: i, dir: 1 },
                      )
                    }
                    className="flex w-full items-center px-3 py-2 text-left outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-violet-400"
                  >
                    {c}
                    {sort?.col === i && (
                      <span className="ml-1 text-slate-400">{sort.dir === 1 ? '↑' : '↓'}</span>
                    )}
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, ri) => (
              <tr
                key={ri}
                className="border-b border-slate-100 last:border-0 hover:bg-slate-50/60 dark:border-slate-800 dark:hover:bg-slate-800/40"
              >
                {row.map((cell, ci) => (
                  <td
                    key={ci}
                    className="px-3 py-2 align-top text-slate-600 dark:text-slate-300"
                  >
                    <RichText text={cell} ctx={ctx} />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

const CALLOUT: Record<string, { tone: Tone; icon: IconComponent }> = {
  info: { tone: 'info', icon: Info },
  warning: { tone: 'warn', icon: AlertTriangle },
  success: { tone: 'success', icon: CheckCircle2 },
  conflict: { tone: 'danger', icon: Zap },
}

/**
 * 块底部的来源角标。
 *
 * 为什么需要它：协议里 `source_refs` 与正文里的 `[S1]` 角标是**两个独立字段**，
 * 模型经常只填 source_refs、正文里一个 [Sx] 都不写。
 * 那样报告在数据上可溯源，但界面上一个可点角标都没有 ——
 * 用户没法从结论跳到来源，等于「有引用但用不了」（实测出现过：
 * 12 个块都带 source_refs，DOM 里 0 个可点角标）。
 * 这里在块尾统一补一排，保证「有 refs 就一定有可点入口」。
 */
function SourceRefs({ refs, ctx }: { refs: string[]; ctx: Ctx }) {
  if (!refs || refs.length === 0) return null
  return (
    <div className="mt-1 flex flex-wrap items-center gap-1 text-meta text-slate-400">
      <span className="mr-0.5">来源</span>
      {refs.map((r) => (
        <RichText key={r} text={`[${r}]`} ctx={ctx} />
      ))}
    </div>
  )
}

/** 正文里是否已经写了 [Sx] 角标（写了就不重复渲染底部角标） */
function hasInlineCite(text: string): boolean {
  return /\[S\d+\]/.test(text || '')
}

/** 取块的可读正文（用于判断是否已有内联角标） */
function blockText(block: ReportBlock): string {
  switch (block.type) {
    case 'paragraph':
    case 'callout':
    case 'heading':
      return block.text || ''
    case 'bullet_list':
      return (block.items || []).join(' ')
    case 'table':
      return (block.rows || []).flat().join(' ')
    default:
      return ''
  }
}

export function ReportBlockView({
  block,
  ctx,
  id,
}: {
  block: ReportBlock
  ctx: Ctx
  id?: string
}) {
  const node = renderBlock(block, ctx, id)
  // 表格/图表/引用组自带来源展示，不重复补
  const selfContained = ['table', 'chart', 'citation_group'].includes(block.type)
  const refs = 'source_refs' in block ? ((block.source_refs as string[]) || []) : []
  if (selfContained || refs.length === 0 || hasInlineCite(blockText(block))) {
    return <>{node}</>
  }
  return (
    <div>
      {node}
      <SourceRefs refs={refs} ctx={ctx} />
    </div>
  )
}

function renderBlock(block: ReportBlock, ctx: Ctx, id?: string): React.ReactNode {
  switch (block.type) {
    case 'heading': {
      const size =
        block.level <= 1
          ? 'text-[22px]'
          : block.level === 2
            ? 'text-[17px]'
            : 'text-[15px]'
      // 按 level 输出语义化标签（h2/h3/h4），而不是一律 h3：
      // 一是便于读屏软件建立大纲，二是 .report-prose 的字距规则按标签生效。
      const HeadingTag = (block.level <= 1 ? 'h2' : block.level === 2 ? 'h3' : 'h4') as
        | 'h2'
        | 'h3'
        | 'h4'
      return (
        <HeadingTag
          id={id}
          className={`mb-3 mt-9 scroll-mt-16 font-semibold tracking-tight text-slate-800 first:mt-0 dark:text-slate-100 ${size} ${
            // 一级标题带一条细分隔线，长报告里更容易定位章节
            block.level <= 1 ? 'border-b border-slate-100 pb-2 dark:border-slate-800' : ''
          }`}
        >
          {block.text}
        </HeadingTag>
      )
    }
    case 'paragraph':
      return (
        <p className="my-3.5 text-sm leading-[1.85] text-slate-700 dark:text-slate-300">
          <RichText text={block.text} ctx={ctx} />
        </p>
      )
    case 'bullet_list':
      return (
        <ul className="my-3.5 space-y-2">
          {block.items.map((item, i) => (
            <li
              key={i}
              className="flex gap-2 text-sm leading-7 text-slate-700 dark:text-slate-300"
            >
              <span className="mt-2 h-1 w-1 shrink-0 rounded-full bg-slate-400" />
              <span>
                <RichText text={item} ctx={ctx} />
              </span>
            </li>
          ))}
        </ul>
      )
    case 'table':
      return <TableBlockView block={block} ctx={ctx} />
    case 'chart':
      return (
        <Suspense
          fallback={
            <div className="my-4 flex h-[240px] items-center justify-center rounded-lg border border-slate-200 text-xs text-slate-500 dark:border-slate-700">
              图表加载中…
            </div>
          }
        >
          <ChartBlockView block={block} sources={ctx.sources} onCite={ctx.onCite} />
        </Suspense>
      )
    case 'callout': {
      const style = CALLOUT[block.variant] ?? CALLOUT.info
      return (
        <Note
          tone={style.tone}
          icon={style.icon}
          title={block.title || undefined}
          size="lg"
          className="my-5"
        >
          <p className="text-sm leading-6 text-slate-700 dark:text-slate-300">
            <RichText text={block.text} ctx={ctx} />
          </p>
        </Note>
      )
    }
    case 'citation_group':
      return (
        <div className="my-3">
          <div className="mb-1.5 text-xs font-medium text-slate-500 dark:text-slate-400">
            {block.title}
          </div>
          <div className="flex flex-wrap gap-1.5">
            {block.source_ids.map((sid) => {
              const src = ctx.sources.find((s) => s.id === sid)
              return (
                <button
                  key={sid}
                  onClick={() => ctx.onCite(sid)}
                  title={src?.url}
                  className="rounded-md border border-slate-200 px-2 py-1 text-meta text-slate-600 transition hover:border-violet-300 hover:bg-violet-50 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-violet-950/40"
                >
                  <span className="font-medium text-violet-600 dark:text-violet-400">{sid}</span>
                  {src && <span className="ml-1 text-slate-400">{src.domain}</span>}
                </button>
              )
            })}
          </div>
        </div>
      )
    default:
      return null
  }
}
