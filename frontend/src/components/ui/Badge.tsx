/**
 * 徽章：来源角标、状态标签、置信度、记忆类型统一走这里。
 * 尺寸固定一档（text-xs + 小圆角），不再出现 px-1 / px-1.5 / py-px 混用。
 * 传了 onClick 就渲染成 button（引用角标需要可点）。
 */

import type { ReactNode } from 'react'
import { TONE_CHIP, type Tone } from '../../lib/tone'
import { Icon } from './Icon'
import type { IconComponent } from '../../lib/icons'

interface Props {
  tone?: Tone
  icon?: IconComponent
  children: ReactNode
  className?: string
  title?: string
  onClick?: () => void
}

const BASE = 'inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-xs'

export function Badge({ tone = 'neutral', icon, children, className = '', title, onClick }: Props) {
  const cls = `${BASE} ${TONE_CHIP[tone]} ${className}`
  const content = (
    <>
      {icon && <Icon as={icon} size="xs" />}
      {children}
    </>
  )
  if (onClick) {
    return (
      <button type="button" onClick={onClick} title={title} className={`${cls} transition-colors`}>
        {content}
      </button>
    )
  }
  return (
    <span title={title} className={cls}>
      {content}
    </span>
  )
}
