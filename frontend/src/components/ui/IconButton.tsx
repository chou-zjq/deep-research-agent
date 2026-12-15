/**
 * 纯图标按钮：工具栏、顶栏、面板头部的方形小按钮统一走这里。
 * 过去这类按钮有 rounded / rounded-md 两种、有的漏 transition、有的只有 title 没有 aria-label。
 */

import type { ButtonHTMLAttributes, Ref } from 'react'
import { Icon } from './Icon'
import type { IconComponent, IconSize } from '../../lib/icons'

interface Props extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'title'> {
  icon: IconComponent
  /** 同时用作 title 与 aria-label */
  label: string
  size?: IconSize
  ref?: Ref<HTMLButtonElement>
}

export function IconButton({ icon, label, size = 'sm', className = '', ...rest }: Props) {
  return (
    <button
      type="button"
      title={label}
      aria-label={label}
      className={`rounded-md p-1 text-slate-400 transition-colors hover:bg-slate-100 hover:text-slate-600 disabled:opacity-50 dark:hover:bg-slate-800 ${className}`}
      {...rest}
    >
      <Icon as={icon} size={size} />
    </button>
  )
}
