/**
 * 按钮：4 个 variant × 2 档尺寸。
 *
 * 过去主按钮在 Composer / ModelDrawer / ClarificationCard / ConfirmDialog 里
 * 各自写一遍，disabled 透明度有 30/40/50/60 四档、hover 底色也不统一。
 * 这里收成一份；需要额外样式（比如「中断」按钮 hover 变红）用 className 追加。
 */

import type { ButtonHTMLAttributes, ReactNode, Ref } from 'react'

type Variant = 'primary' | 'secondary' | 'ghost' | 'danger' | 'success' | 'interrupt'

type Size = 'sm' | 'md'

const VARIANT: Record<Variant, string> = {
  primary:
    'bg-slate-900 font-medium text-white hover:bg-slate-700 dark:bg-slate-100 dark:text-slate-900 dark:hover:bg-white',
  secondary:
    'border border-slate-200 text-slate-600 hover:bg-slate-50 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800',
  ghost:
    'text-slate-500 hover:bg-slate-100 hover:text-slate-700 dark:text-slate-400 dark:hover:bg-slate-800',
  danger: 'bg-rose-600 font-medium text-white hover:bg-rose-500',
  /** 从断点继续：emerald 描边按钮 */
  success:
    'border border-emerald-200 bg-emerald-50 text-emerald-700 hover:bg-emerald-100 dark:border-emerald-900 dark:bg-emerald-950/40 dark:text-emerald-300',
  /** 中断：平时中性，hover 才变红（进度条与输入框共用） */
  interrupt:
    'border border-slate-200 text-slate-500 hover:border-rose-300 hover:bg-rose-50 hover:text-rose-600 dark:border-slate-700 dark:hover:bg-rose-950/30',
}

const SIZE: Record<Size, string> = {
  sm: 'gap-1 rounded-md px-2 py-1 text-xs',
  md: 'gap-1.5 rounded-control px-3 py-1.5 text-meta',
}

interface Props extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant
  size?: Size
  children: ReactNode
  /** React 19 起函数组件可直接接收 ref（确认框需要把焦点移到确认按钮） */
  ref?: Ref<HTMLButtonElement>
}

export function Button({
  variant = 'secondary',
  size = 'md',
  className = '',
  children,
  type = 'button',
  ...rest
}: Props) {
  return (
    <button
      type={type}
      className={`inline-flex shrink-0 items-center justify-center transition-colors disabled:opacity-50 ${VARIANT[variant]} ${SIZE[size]} ${className}`}
      {...rest}
    >
      {children}
    </button>
  )
}
