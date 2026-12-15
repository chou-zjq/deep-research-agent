/**
 * 语义色板。
 *
 * 过去同一个语义在各处各写一遍：emerald 徽章组合出现 4 次、amber 同时表示
 * 「推荐 / 警告 / 危险」、violet 强调色散落 400/500/600/700 四个色阶。
 * 这里收敛成 6 个 tone × 3 种用途，取值全部沿用现有 Tailwind 色阶，画风不变。
 */

export type Tone = 'neutral' | 'accent' | 'info' | 'success' | 'warn' | 'danger'

/** 徽章：浅底深字，深色模式反转 */
export const TONE_CHIP: Record<Tone, string> = {
  neutral: 'bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400',
  accent: 'bg-violet-50 text-violet-600 dark:bg-violet-950/50 dark:text-violet-300',
  info: 'bg-sky-100 text-sky-700 dark:bg-sky-900/40 dark:text-sky-300',
  success: 'bg-emerald-100 text-emerald-700 dark:bg-emerald-900/40 dark:text-emerald-300',
  warn: 'bg-amber-100 text-amber-700 dark:bg-amber-900/40 dark:text-amber-300',
  danger: 'bg-rose-100 text-rose-700 dark:bg-rose-900/40 dark:text-rose-300',
}

/** 状态条 / callout：描边 + 浅底 + 同色系正文 */
export const TONE_BOX: Record<Tone, string> = {
  neutral: 'border-slate-200 bg-slate-50 text-slate-600 dark:border-slate-800 dark:bg-slate-950/50 dark:text-slate-300',
  accent:
    'border-violet-200 bg-violet-50 text-violet-700 dark:border-violet-900 dark:bg-violet-950/30 dark:text-violet-300',
  info: 'border-sky-200 bg-sky-50 text-sky-700 dark:border-sky-900 dark:bg-sky-950/30 dark:text-sky-300',
  success:
    'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-900 dark:bg-emerald-950/30 dark:text-emerald-300',
  warn: 'border-amber-200 bg-amber-50 text-amber-700 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-300',
  danger:
    'border-rose-200 bg-rose-50 text-rose-700 dark:border-rose-900 dark:bg-rose-950/30 dark:text-rose-300',
}

/** 图标 / 状态点颜色 */
export const TONE_TEXT: Record<Tone, string> = {
  neutral: 'text-slate-400 dark:text-slate-500',
  accent: 'text-violet-500',
  info: 'text-sky-500',
  success: 'text-emerald-500',
  warn: 'text-amber-500',
  danger: 'text-rose-500',
}

/** callout 标题：比正文再深一档 */
export const TONE_TITLE: Record<Tone, string> = {
  neutral: 'text-slate-700 dark:text-slate-200',
  accent: 'text-violet-600 dark:text-violet-400',
  info: 'text-sky-600 dark:text-sky-400',
  success: 'text-emerald-600 dark:text-emerald-400',
  warn: 'text-amber-600 dark:text-amber-400',
  danger: 'text-rose-600 dark:text-rose-400',
}
