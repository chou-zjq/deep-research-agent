import { useRef } from 'react'
import { useFocusTrap } from '../hooks/useFocusTrap'
import { PanelHeader } from './ui/PanelHeader'

interface Props {
  title: string
  side?: 'left' | 'right'
  onClose: () => void
  children: React.ReactNode
}

/** 移动导航/成果抽屉的基础行为：Esc、焦点约束、焦点恢复。 */
export function Drawer({ title, side = 'right', onClose, children }: Props) {
  const panelRef = useRef<HTMLDivElement | null>(null)
  const closeRef = useRef<HTMLButtonElement | null>(null)

  useFocusTrap({
    active: true,
    containerRef: panelRef,
    initialFocusRef: closeRef,
    onEscape: onClose,
  })

  return (
    <div className={`fixed inset-0 z-40 flex ${side === 'left' ? '' : 'justify-end'}`}>
      <div
        className="flex-1 animate-fade-in bg-slate-900/30 backdrop-blur-[1px]"
        onClick={onClose}
        aria-hidden="true"
      />
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className={`flex w-[92vw] max-w-md flex-col bg-white shadow-2xl dark:bg-slate-900 ${
          side === 'left'
            ? 'order-first animate-slide-in-left border-r border-slate-200 dark:border-slate-800'
            : 'animate-slide-in-right border-l border-slate-200 dark:border-slate-800'
        }`}
      >
        <PanelHeader
          title={title}
          onClose={onClose}
          closeLabel={`关闭${title}`}
          closeRef={closeRef}
        />
        <div className="min-h-0 flex-1">{children}</div>
      </div>
    </div>
  )
}
