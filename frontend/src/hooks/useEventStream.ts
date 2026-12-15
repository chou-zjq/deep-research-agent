/**
 * SSE 订阅 hook（§4.6 断线重连不丢事件）。
 *
 * 关键点：
 * - 用原生 EventSource，浏览器会自动带 `Last-Event-ID` 头重连
 * - 但我们自己管理重连：因为 EventSource 在服务端返回非 200 时会永久放弃，
 *   而进程重启后的短暂 404/502 应该重试
 * - 首屏先用 /events/history 补齐，再挂 SSE，避免重复与漏事件
 */

import { useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import type { AppEvent } from '../types'
import { useStore } from '../store/useStore'

type ConnState = 'idle' | 'connecting' | 'open' | 'retrying' | 'closed'

const MAX_BACKOFF_MS = 8000

export function useEventStream(runId: string | null, status?: string | null) {
  const applyEvent = useStore((s) => s.applyEvent)
  const [conn, setConn] = useState<ConnState>('idle')
  const lastSeqRef = useRef(0)
  const retryRef = useRef(0)
  const timerRef = useRef<number | null>(null)
  const esRef = useRef<EventSource | null>(null)

  // 已结束的 run 不需要长连接：只补历史，不挂 SSE。
  // 否则浏览器会一直挂着一个 SSE，页面永远不 idle（截图/无头浏览器也会被挂住）。
  const terminal = status === 'completed' || status === 'failed' || status === 'cancelled'

  useEffect(() => {
    if (!runId) {
      setConn('idle')
      return
    }

    let cancelled = false
    lastSeqRef.current = 0
    retryRef.current = 0

    const cleanup = () => {
      if (timerRef.current) {
        window.clearTimeout(timerRef.current)
        timerRef.current = null
      }
      esRef.current?.close()
      esRef.current = null
    }

    const connect = async () => {
      if (cancelled) return
      setConn('connecting')

      // 1) 补齐历史
      let sawFinish = false
      try {
        const hist = await api.eventHistory(runId, lastSeqRef.current)
        if (cancelled) return
        for (const e of hist.events) {
          applyEvent(e)
          lastSeqRef.current = Math.max(lastSeqRef.current, e.seq)
          if (e.type === 'run_finished') sawFinish = true
        }
      } catch {
        // 历史读取失败不阻塞实时流
      }

      // 2) 终态 run（或历史里已出现 run_finished）→ 不挂 SSE
      if (terminal || sawFinish) {
        setConn('closed')
        return
      }

      // 3) 挂 SSE
      const url = `/api/runs/${runId}/events?last_event_id=${lastSeqRef.current}`
      const es = new EventSource(url)
      esRef.current = es

      es.onopen = () => {
        if (cancelled) return
        retryRef.current = 0
        setConn('open')
      }

      const handle = (raw: MessageEvent) => {
        try {
          const event = JSON.parse(raw.data) as AppEvent
          if (typeof event.seq !== 'number') return
          if (event.seq <= lastSeqRef.current) return
          lastSeqRef.current = event.seq
          applyEvent(event)
          if (event.type === 'run_finished') {
            // 结束后主动关闭，避免服务端无限挂连接
            window.setTimeout(() => {
              es.close()
              if (!cancelled) setConn('closed')
            }, 300)
          }
        } catch {
          // 坏帧忽略
        }
      }

      // 命名事件 + 通用 message 都要监听（后端同时设置了 event 与 data）
      const knownTypes = [
        'run_started',
        'clarification_asked',
        'clarification_answered',
        'clarification_timeout',
        'plan_created',
        'plan_updated',
        'task_started',
        'task_finished',
        'tool_call',
        'tool_result',
        'evidence_added',
        'verification',
        'memory_updated',
        'artifact_updated',
        'interrupt_received',
        'steer_applied',
        'report_delta',
        'token_usage',
        'run_finished',
        'infra_error',
        'error',
      ]
      for (const t of knownTypes) es.addEventListener(t, handle as EventListener)
      es.onmessage = handle

      es.onerror = () => {
        es.close()
        if (cancelled) return
        setConn('retrying')
        const backoff = Math.min(
          MAX_BACKOFF_MS,
          500 * Math.pow(2, retryRef.current),
        )
        retryRef.current += 1
        timerRef.current = window.setTimeout(connect, backoff)
      }
    }

    void connect()

    return () => {
      cancelled = true
      cleanup()
      setConn('closed')
    }
  }, [runId, applyEvent, terminal])

  return conn
}
