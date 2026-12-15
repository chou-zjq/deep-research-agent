import { useRef } from 'react'
import { AlertTriangle, Loader2 } from 'lucide-react'
import { useFocusTrap } from '../hooks/useFocusTrap'
import { Button } from './ui/Button'
import { Icon } from './ui/Icon'

interface Props {
  title: string
  description: string
  confirmLabel: string
  busy?: boolean
  onConfirm: () => void
  onCancel: () => void
}

/** 破坏性操作的轻量确认框：支持 Esc、焦点约束与焦点恢复。 */
export function ConfirmDialog({
  title,
  description,
  confirmLabel,
  busy = false,
  onConfirm,
  onCancel,
}: Props) {
  const boxRef = useRef<HTMLDivElement | null>(null)
  const confirmRef = useRef<HTMLButtonElement | null>(null)

  useFocusTrap({
    active: true,
    containerRef: boxRef,
    initialFocusRef: confirmRef,
    onEscape: onCancel,
    escapeEnabled: !busy,
  })

  return (
    <div
      className="fixed inset-0 z-50 flex animate-fade-in items-center justify-center bg-slate-900/30 p-4 backdrop-blur-[1px]"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !busy) onCancel()
      }}
    >
      <div
        ref={boxRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="confirm-title"
        aria-describedby="confirm-description"
        className="w-full max-w-sm animate-pop-in rounded-card border border-slate-200 bg-white p-4 shadow-2xl dark:border-slate-700 dark:bg-slate-900"
      >
        <div className="flex items-start gap-2.5">
          <Icon as={AlertTriangle} size="lg" className="mt-0.5 shrink-0 text-amber-500" />
          <div>
            <h2 id="confirm-title" className="text-sm font-semibold text-slate-800 dark:text-slate-100">
              {title}
            </h2>
            <p id="confirm-description" className="mt-1.5 text-xs leading-relaxed text-slate-500 dark:text-slate-400">
              {description}
            </p>
          </div>
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="secondary" onClick={onCancel} disabled={busy}>
            取消
          </Button>
          <Button ref={confirmRef} variant="danger" onClick={onConfirm} disabled={busy}>
            {busy && <Icon as={Loader2} size="xs" className="animate-spin" />}
            {busy ? '处理中…' : confirmLabel}
          </Button>
        </div>
      </div>
    </div>
  )
}
