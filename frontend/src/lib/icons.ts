/**
 * 图标尺寸阶梯与图标组件契约。
 *
 * 项目里原本有 size={8|9|10|11|12|13|14|15|16|17|20} 共 11 档，
 * 同一个角色（关闭按钮 X）分别是 16 / 15 / 15，画风因此显得零碎。
 * 这里把尺寸收敛成 4 档常量；图标本身仍是 lucide 线性图标、默认描边，
 * 画风不变，只统一尺寸。
 *
 * 单独成文件：Icon.tsx 只导出组件，避免 react(only-export-components) 告警。
 */

import type { ComponentType } from 'react'

export const ICON_SIZE = {
  /** 行内小图标：徽章、角标、状态点 */
  xs: 12,
  /** 按钮内图标、标题前缀（默认档） */
  sm: 14,
  /** 面板标题、抽屉关闭按钮 */
  md: 16,
  /** 空状态、对话框主图标 */
  lg: 20,
} as const

export type IconSize = keyof typeof ICON_SIZE

/** lucide 图标组件的最小契约，避免依赖具体版本的类型导出名 */
export type IconComponent = ComponentType<{
  size?: number
  strokeWidth?: number
  className?: string
}>
