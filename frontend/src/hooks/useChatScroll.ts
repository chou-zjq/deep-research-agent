import { useCallback, useEffect, useRef, useState } from 'react'

/**
 * 对话流跟随滚动：贴底时跟随新事件，用户上翻后不再打断阅读。
 * signal 只需是能代表内容变化的数字（卡片数、流式文本长度等）。
 */
export function useChatScroll(runId: string | null, signal: number) {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const endRef = useRef<HTMLDivElement | null>(null)
  const followRef = useRef(true)
  const [showJump, setShowJump] = useState(false)

  const scrollToBottom = useCallback((smooth = true) => {
    followRef.current = true
    setShowJump(false)
    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    endRef.current?.scrollIntoView({
      block: 'end',
      behavior: smooth && !reduceMotion ? 'smooth' : 'auto',
    })
  }, [])

  const notifyContent = useCallback(() => {
    if (!followRef.current) {
      setShowJump(true)
      return
    }
    window.requestAnimationFrame(() => scrollToBottom(false))
  }, [scrollToBottom])

  const onScroll = useCallback(() => {
    const el = containerRef.current
    if (!el) return
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 96
    followRef.current = nearBottom
    if (nearBottom) setShowJump(false)
  }, [])

  useEffect(() => {
    followRef.current = true
    const frame = window.requestAnimationFrame(() => scrollToBottom(false))
    return () => window.cancelAnimationFrame(frame)
  }, [runId, scrollToBottom])

  useEffect(() => {
    if (!followRef.current) {
      setShowJump(true)
      return
    }
    const frame = window.requestAnimationFrame(() => scrollToBottom(false))
    return () => window.cancelAnimationFrame(frame)
  }, [signal, scrollToBottom])

  return { containerRef, endRef, onScroll, showJump, scrollToBottom, notifyContent }
}
