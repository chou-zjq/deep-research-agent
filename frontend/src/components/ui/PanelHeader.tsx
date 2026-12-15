/**
 * 面板头部：Drawer / ModelDrawer / 澄清卡头部统一用这一套。
 * 过去 Drawer 是 px-3 py-2 + text-xs 标题 + 无 transition 的关闭按钮，
 * ModelDrawer 是 px-4 py-3 + text-sm 标题，两者差三处。
 */

import type { ReactNode, Ref } from 'react'
import { X } from 'lucide-react'
import { Icon } from './Icon'

interface Props {
  title: ReactNode
  titleId?: string
  subtitle?: ReactNode
  actions?: ReactNode
  onClose?: () => void
  closeLabel?: string
  closeRef?: Ref<HTMLButtonElement>
  className?: string
}

export function PanelHeader({
  title,
  titleId,
  subtitle,
  actions,
  onClose,
  closeLabel,
  closeRef,
  className = '',
}: Props) {
  return (
    <div
      className={`flex shrink-0 items-center gap-2 border-b border-slate-200 px-4 py-3 dark:border-slate-800 ${className}`}
    >
      <div className="min-w-0 flex-1">
        <h2
          id={titleId}
          className="truncate text-sm font-semibold text-slate-800 dark:text-slate-100"
        >
          {title}
        </h2>
        {subtitle && (
          <p className="mt-0.5 text-meta text-slate-500 dark:text-slate-400">{subtitle}</p>
        )}
      </div>
      {actions}
      {onClose && (
        <button
          ref={closeRef}
          onClick={onClose}
          aria-label={closeLabel ?? '关闭'}
          className="rounded-md p-1 text-slate-400 transition-colors hover:bg-slate-100 hover:text-slate-600 dark:hover:bg-slate-800"
        >
          <Icon as={X} size="md" />
        </button>
      )}
    </div>
  )
}
