/**
 * 时间线状态点：原 TimelineCard 内部组件，提出来供其他位置复用。
 * 语义与取值不变：error / warning / running / done / paused 各一个图标。
 */

import { AlertTriangle, CheckCircle2, Circle, Clock, XCircle } from 'lucide-react'
import { Icon } from './Icon'

export function StatusDot({ status }: { status: string | null }) {
  if (status === 'error') return <Icon as={XCircle} size="xs" className="text-rose-500" />
  if (status === 'warning') return <Icon as={AlertTriangle} size="xs" className="text-amber-500" />
  if (status === 'running')
    return <Circle size={9} className="animate-pulse fill-sky-500 text-sky-500" />
  if (status === 'done' || status === 'ok' || status === 'completed')
    return <Icon as={CheckCircle2} size="xs" className="text-emerald-500" />
  if (status === 'paused' || status === 'waiting')
    return <Icon as={Clock} size="xs" className="text-amber-500" />
  return <Circle size={8} className="text-slate-300" />
}
