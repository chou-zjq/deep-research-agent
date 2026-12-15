/** 骨架屏：会话列表加载、图表懒加载兜底共用。 */

interface Props {
  className?: string
}

export function Skeleton({ className = '' }: Props) {
  return (
    <div
      aria-hidden="true"
      className={`animate-pulse rounded-control bg-slate-200/60 dark:bg-slate-800/60 ${className}`}
    />
  )
}
