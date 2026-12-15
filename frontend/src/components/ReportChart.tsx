import { useMemo } from 'react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import type { ReportBlock, SourceItem } from '../types'
import { Badge } from './ui/Badge'

const CHART_LIGHT = {
  grid: '#e2e8f0',
  axis: '#64748b',
  tooltipBg: '#ffffff',
  tooltipBorder: '#e6e9ef',
  series: ['#7c5cf0', '#0ea5b7', '#e0932a', '#e05252', '#16a06b', '#5b6ee8'],
}
const CHART_DARK = {
  grid: '#2c3543',
  axis: '#8c97a9',
  tooltipBg: '#161b24',
  tooltipBorder: '#272e3b',
  series: ['#a394ff', '#3fc6d6', '#f0b45c', '#f08585', '#4bd6a0', '#8b9bff'],
}

/** 主题色随 <html>.dark 切换；主题按钮引起的父级重渲染会重新读取 */
function chartTheme() {
  return document.documentElement.classList.contains('dark') ? CHART_DARK : CHART_LIGHT
}

interface Props {
  block: Extract<ReportBlock, { type: 'chart' }>
  sources: SourceItem[]
  onCite: (sourceId: string) => void
}

/** 图表单独成块：Recharts 体积较大，通过 lazy 加载避免拖累首屏。 */
export default function ReportChart({ block, sources, onCite }: Props) {
  // 多 series 时把数据按 label 合并成 recharts 需要的行式结构
  const data = useMemo(() => {
    const byLabel = new Map<string, Record<string, string | number>>()
    for (const s of block.series) {
      for (const point of s.data) {
        const row = byLabel.get(point.label) ?? { label: point.label }
        row[s.name] = point.value
        byLabel.set(point.label, row)
      }
    }
    return [...byLabel.values()]
  }, [block.series])

  const unitSuffix = block.unit ? ` ${block.unit}` : ''
  const ct = chartTheme()

  return (
    <div className="my-6 rounded-xl border border-slate-200 p-4 dark:border-slate-700">
      <div className="mb-2 flex items-baseline justify-between gap-2">
        <span className="text-sm font-medium text-slate-700 dark:text-slate-200">
          {block.title}
        </span>
        {block.unit && <span className="text-meta text-slate-500">单位：{block.unit}</span>}
      </div>
      <div style={{ width: '100%', height: 240 }}>
        <ResponsiveContainer>
          {block.chart_type === 'pie' ? (
            <PieChart>
              <Pie
                data={block.series[0]?.data ?? []}
                dataKey="value"
                nameKey="label"
                outerRadius={82}
                label={(entry: { label?: string; value?: number }) =>
                  `${entry.label ?? ''} ${entry.value ?? ''}${unitSuffix}`
                }
              >
                {(block.series[0]?.data ?? []).map((_, i) => (
                  <Cell key={i} fill={ct.series[i % ct.series.length]} />
                ))}
              </Pie>
              <Tooltip
                formatter={(v) => `${v ?? ''}${unitSuffix}`}
                contentStyle={{
                  fontSize: 13,
                  borderRadius: 8,
                  background: ct.tooltipBg,
                  border: `1px solid ${ct.tooltipBorder}`,
                }}
              />
            </PieChart>
          ) : block.chart_type === 'line' ? (
            <LineChart data={data} margin={{ top: 6, right: 12, bottom: 4, left: -12 }}>
              <CartesianGrid strokeDasharray="3 3" stroke={ct.grid} />
              <XAxis dataKey="label" tick={{ fontSize: 12, fill: ct.axis }} />
              <YAxis tick={{ fontSize: 12, fill: ct.axis }} />
              <Tooltip
                formatter={(v) => `${v ?? ''}${unitSuffix}`}
                contentStyle={{
                  fontSize: 13,
                  borderRadius: 8,
                  background: ct.tooltipBg,
                  border: `1px solid ${ct.tooltipBorder}`,
                }}
              />
              {block.series.length > 1 && <Legend wrapperStyle={{ fontSize: 12 }} />}
              {block.series.map((s, i) => (
                <Line
                  key={s.name}
                  type="monotone"
                  dataKey={s.name}
                  stroke={ct.series[i % ct.series.length]}
                  strokeWidth={2}
                  dot={{ r: 3 }}
                />
              ))}
            </LineChart>
          ) : (
            <BarChart data={data} margin={{ top: 6, right: 12, bottom: 4, left: -12 }}>
              <CartesianGrid strokeDasharray="3 3" stroke={ct.grid} />
              <XAxis dataKey="label" tick={{ fontSize: 12, fill: ct.axis }} />
              <YAxis tick={{ fontSize: 12, fill: ct.axis }} />
              <Tooltip
                formatter={(v) => `${v ?? ''}${unitSuffix}`}
                contentStyle={{
                  fontSize: 13,
                  borderRadius: 8,
                  background: ct.tooltipBg,
                  border: `1px solid ${ct.tooltipBorder}`,
                }}
              />
              {block.series.length > 1 && <Legend wrapperStyle={{ fontSize: 12 }} />}
              {block.series.map((s, i) => (
                <Bar
                  key={s.name}
                  dataKey={s.name}
                  fill={ct.series[i % ct.series.length]}
                  radius={[4, 4, 0, 0]}
                />
              ))}
            </BarChart>
          )}
        </ResponsiveContainer>
      </div>
      {block.note && <p className="mt-1.5 text-meta text-slate-500">图注：{block.note}</p>}
      {block.source_refs.length > 0 && (
        <div className="mt-1.5 flex flex-wrap items-center gap-1 text-meta text-slate-500">
          来源：
          {block.source_refs.map((id) => {
            const source = sources.find((s) => s.id === id)
            return (
              <Badge
                key={id}
                tone="accent"
                className="font-medium"
                onClick={() => onCite(id)}
                title={source ? `${source.title}\n${source.url}` : `来源 ${id}`}
              >
                {id}
              </Badge>
            )
          })}
        </div>
      )}
    </div>
  )
}
