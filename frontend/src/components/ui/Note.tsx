/**
 * 状态条 / callout：ModelDrawer 的三条测试结果、报告里的 callout、
 * 对话流的错误卡、后端离线提示都是同一族组件，过去有 4 种尺寸写法。
 */

import type { ReactNode } from 'react'
import { TONE_BOX, TONE_TEXT, TONE_TITLE, type Tone } from '../../lib/tone'
import { Icon } from './Icon'
import type { IconComponent } from '../../lib/icons'

type Size = 'sm' | 'md' | 'lg'

const SIZE: Record<Size, string> = {
  sm: 'rounded-control p-2.5 text-meta',
  md: 'rounded-control p-3 text-meta',
  lg: 'rounded-card p-4',
}

interface Props {
  tone?: Tone
  icon?: IconComponent
  title?: ReactNode
  children?: ReactNode
  size?: Size
  className?: string
}

export function Note({
  tone = 'neutral',
  icon,
  title,
  children,
  size = 'sm',
  className = '',
}: Props) {
  return (
    <div className={`flex gap-2 border ${TONE_BOX[tone]} ${SIZE[size]} ${className}`}>
      {icon && <Icon as={icon} size="sm" className={`mt-0.5 shrink-0 ${TONE_TEXT[tone]}`} />}
      <div className="min-w-0">
        {title && <div className={`text-meta font-semibold ${TONE_TITLE[tone]}`}>{title}</div>}
        {children && <div className={title ? 'mt-0.5' : ''}>{children}</div>}
      </div>
    </div>
  )
}
