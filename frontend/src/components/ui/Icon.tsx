/**
 * 统一图标：尺寸只走 lib/icons.ts 的 4 档常量，不再写裸 size={n}。
 * 图标本身仍是 lucide 线性图标、默认描边，画风不变。
 */

import { ICON_SIZE, type IconComponent, type IconSize } from '../../lib/icons'

interface Props {
  as: IconComponent
  size?: IconSize
  className?: string
  strokeWidth?: number
}

export function Icon({ as: As, size = 'sm', className, strokeWidth }: Props) {
  return (
    <As
      size={ICON_SIZE[size]}
      strokeWidth={strokeWidth}
      className={className}
      aria-hidden="true"
    />
  )
}
