/**
 * 焦点陷阱：Esc 关闭 + Tab 循环 + 关闭后恢复焦点。
 *
 * 原本 Drawer / ModelDrawer / ConfirmDialog 各写了一遍，
 * 其中 ModelDrawer 的选择器漏了 a[href] 与 textarea（可达性缺口），
 * ConfirmDialog 只收 button。这里合并成一份，统一用最全的选择器。
 */

import { useEffect, useRef, type RefObject } from 'react'

const FOCUSABLE =
  'button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex="0"]'

interface Options {
  /** 只有打开时才接管键盘 */
  active: boolean
  containerRef: RefObject<HTMLElement | null>
  /** 打开时先把焦点给谁（一般是关闭按钮或确认按钮） */
  initialFocusRef?: RefObject<HTMLElement | null>
  onEscape?: () => void
  /** false 时忽略 Esc（确认框处理中不允许关闭） */
  escapeEnabled?: boolean
}

export function useFocusTrap({
  active,
  containerRef,
  initialFocusRef,
  onEscape,
  escapeEnabled = true,
}: Options) {
  const onEscapeRef = useRef(onEscape)
  useEffect(() => {
    onEscapeRef.current = onEscape
  }, [onEscape])

  useEffect(() => {
    if (!active) return
    const previous = document.activeElement as HTMLElement | null
    initialFocusRef?.current?.focus()

    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (!escapeEnabled) return
        e.preventDefault()
        onEscapeRef.current?.()
        return
      }
      if (e.key !== 'Tab') return
      const items = containerRef.current?.querySelectorAll<HTMLElement>(FOCUSABLE)
      if (!items?.length) return
      const first = items[0]
      const last = items[items.length - 1]
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault()
        last.focus()
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault()
        first.focus()
      }
    }

    window.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener('keydown', onKey)
      previous?.focus()
    }
  }, [active, containerRef, initialFocusRef, escapeEnabled])
}
