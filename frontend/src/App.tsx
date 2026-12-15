/**
 * 三栏 Agent 工作台（§4.1）。
 *
 * ┌──────────┬────────────────────────────┬─────────────────────────┐
 * │ 会话列表  │      对话流（主区）          │   成果面板 Artifacts     │
 * └──────────┴────────────────────────────┴─────────────────────────┘
 *
 * - 右栏可折叠、可拖拽调宽；<1280px 降级为抽屉
 * - 输入框运行中不禁用（§4.3 插话入口）
 * - 顶部 sticky 进度条
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useShallow } from 'zustand/react/shallow'
import { ArrowDown, Menu, Moon, PanelRightClose, PanelRightOpen, Sun, X } from 'lucide-react'
import { api } from './api/client'
import { useChatScroll } from './hooks/useChatScroll'
import { useEventStream } from './hooks/useEventStream'
import { useStore } from './store/useStore'
import { nodeLabel } from './store/eventReducer'
import { ArtifactPanel } from './components/ArtifactPanel'
import { ClarificationCard } from './components/ClarificationCard'
import { Composer } from './components/Composer'
import { ConfirmDialog } from './components/ConfirmDialog'
import { Drawer } from './components/Drawer'
import { EmptyState } from './components/EmptyState'
import { ModelDrawer } from './components/ModelDrawer'
import { ProgressBar } from './components/ProgressBar'
import { SessionList } from './components/SessionList'
import { StreamingDraft } from './components/StreamingDraft'
import { TimelineCardView } from './components/TimelineCard'
import { Badge } from './components/ui/Badge'
import { Button } from './components/ui/Button'
import { Icon } from './components/ui/Icon'
import { IconButton } from './components/ui/IconButton'
import { Note } from './components/ui/Note'
import { nodeMeta } from './lib/phaseMeta'
import type { TimelineCard } from './types'

const RUNNING_STATUSES = new Set([
  'queued',
  'clarifying',
  'planning',
  'researching',
  'verifying',
  'writing',
])

/** 连续同阶段的时间线卡归为一组：纯渲染分组，不改变事件顺序与 store 数据 */
function groupCards(
  cards: TimelineCard[],
): { label: string; node: string | null; cards: TimelineCard[] }[] {
  const groups: { label: string; node: string | null; cards: TimelineCard[] }[] = []
  for (const card of cards) {
    const label = nodeLabel(card.node)
    const last = groups[groups.length - 1]
    if (last && last.label === label) last.cards.push(card)
    else groups.push({ label, node: card.node, cards: [card] })
  }
  return groups
}

export default function App() {
  const {
    runs,
    activeRunId,
    loadingRuns,
    backendStatus,
    backendError,
    detail,
    sources,
    memory,
    traces,
    reportBlocks,
    reportVersion,
    plan,
    artifactOpen,
    artifactWidth,
    models,
    modelsLoaded,
    drawerOpen,
    toasts,
    checkBackend,
    loadRuns,
    selectRun,
    startNewRun,
    loadModels,
    setArtifactOpen,
    setArtifactWidth,
    setDrawerOpen,
    showToast,
    dismissToast,
  } = useStore(
    useShallow((s) => ({
      runs: s.runs,
      activeRunId: s.activeRunId,
      loadingRuns: s.loadingRuns,
      backendStatus: s.backendStatus,
      backendError: s.backendError,
      detail: s.detail,
      sources: s.sources,
      memory: s.memory,
      traces: s.traces,
      reportBlocks: s.reportBlocks,
      reportVersion: s.reportVersion,
      plan: s.plan,
      artifactOpen: s.artifactOpen,
      artifactWidth: s.artifactWidth,
      models: s.models,
      modelsLoaded: s.modelsLoaded,
      drawerOpen: s.drawerOpen,
      toasts: s.toasts,
      checkBackend: s.checkBackend,
      loadRuns: s.loadRuns,
      selectRun: s.selectRun,
      startNewRun: s.startNewRun,
      loadModels: s.loadModels,
      setArtifactOpen: s.setArtifactOpen,
      setArtifactWidth: s.setArtifactWidth,
      setDrawerOpen: s.setDrawerOpen,
      showToast: s.showToast,
      dismissToast: s.dismissToast,
    })),
  )
  // 流式草稿由 StreamingDraft 独立订阅，避免每个增量都重渲染三栏。
  const live = useStore(
    useShallow((s) => ({
      status: s.live.status,
      phase: s.live.phase,
      currentTask: s.live.currentTask,
      currentActivity: s.live.currentActivity,
      tasksDone: s.live.tasksDone,
      tasksTotal: s.live.tasksTotal,
      cards: s.live.cards,
      clarification: s.live.clarification,
      clarificationLocked: s.live.clarificationLocked,
      clarificationSummary: s.live.clarificationSummary,
      verification: s.live.verification,
      error: s.live.error,
    })),
  )

  const [prefill, setPrefill] = useState('')
  const [highlightSource, setHighlightSource] = useState<string | null>(null)
  const [startedAt, setStartedAt] = useState<number | null>(null)
  const [resuming, setResuming] = useState(false)
  const [sending, setSending] = useState(false)
  const [clarSubmitting, setClarSubmitting] = useState(false)
  const [interruptConfirm, setInterruptConfirm] = useState(false)
  const [interrupting, setInterrupting] = useState(false)
  const [mobileArtifact, setMobileArtifact] = useState(false)
  const [mobileSessions, setMobileSessions] = useState(false)
  const [reportWideRunId, setReportWideRunId] = useState<string | null>(null)
  const [narrow, setNarrow] = useState(false)
  // 主题：首屏已由 index.html 的内联脚本初始化，这里只接管后续切换
  const [theme, setTheme] = useState<'light' | 'dark'>(() =>
    document.documentElement.classList.contains('dark') ? 'dark' : 'light',
  )
  const dragRef = useRef<{ startX: number; startW: number } | null>(null)
  const sendInFlightRef = useRef(false)
  const clarInFlightRef = useRef(false)

  const reportWide = activeRunId !== null && reportWideRunId === activeRunId
  const conn = useEventStream(activeRunId, live.status)
  const scrollSignal =
    live.cards.length + (live.clarification ? 1 : 0) + (live.error ? 1 : 0)
  const { containerRef, endRef, onScroll, showJump, scrollToBottom, notifyContent } =
    useChatScroll(activeRunId, scrollSignal)

  const restoreRuns = useCallback(async () => {
    if (!(await checkBackend())) return
    const runs = await loadRuns()
    // 优先恢复 URL hash 里的 run，否则选最近一个
    const hashId = window.location.hash.replace(/^#\/?run\//, '')
    const hashedRun = runs.find((r) => r.id === hashId)
    if (hashId && !hashedRun) showToast('链接中的会话不存在或已删除', 'error')
    const target = hashedRun ?? (runs.length ? runs[0] : null)
    if (target) await selectRun(target.id)
  }, [checkBackend, loadRuns, selectRun, showToast])

  // 初始化：恢复上次会话（刷新页面不丢进度，§4.6 / §13）
  useEffect(() => {
    void restoreRuns()
    void loadModels()
  }, [restoreRuns, loadModels])

  useEffect(() => {
    if (!reportWide) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setReportWideRunId(null)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [reportWide])

  // 记录当前 run 到 URL：pushState 让浏览器前进/后退能在会话间切换。
  // hash 已经一致时不重复入栈，避免后退触发 selectRun 后产生冗余历史。
  useEffect(() => {
    if (!activeRunId) return
    const target = `#/run/${activeRunId}`
    if (window.location.hash !== target) {
      window.history.pushState(null, '', target)
    }
  }, [activeRunId])

  // 窄屏检测
  useEffect(() => {
    const check = () => setNarrow(window.innerWidth < 1280)
    check()
    window.addEventListener('resize', check)
    return () => window.removeEventListener('resize', check)
  }, [])

  // 运行开始计时：没有活跃会话时不能沿用上一个 run 的起点。
  useEffect(() => {
    if (!activeRunId) {
      setStartedAt(null)
      return
    }
    if (RUNNING_STATUSES.has(live.status) && !startedAt) {
      setStartedAt(Date.now())
    }
    if (live.status === 'completed' || live.status === 'failed') {
      setStartedAt(null)
    }
  }, [activeRunId, live.status, startedAt])

  const running = activeRunId !== null && RUNNING_STATUSES.has(live.status)

  const toggleTheme = useCallback(() => {
    const next = theme === 'dark' ? 'light' : 'dark'
    document.documentElement.classList.toggle('dark', next === 'dark')
    try {
      localStorage.setItem('dra-theme', next)
    } catch {
      // 隐私模式下 localStorage 不可用，主题仍可临时切换
    }
    setTheme(next)
  }, [theme])

  const phaseLabel = useMemo(() => {
    if (live.status === 'researching' && live.currentTask) {
      return `正在检索 · ${live.currentTask.index}/${live.currentTask.total}`
    }
    if (live.status === 'researching') return '正在检索'
    if (live.status === 'verifying') return '正在验证证据'
    // 澄清尚未出卡片时，实际在做「理解问题」，显示「排队中」会让人以为卡死了
    if (live.status === 'clarifying' && !live.clarification) {
      return '正在理解你的问题'
    }
    if (live.status === 'planning') return '正在制定研究计划'
    if (live.status === 'writing') return '正在撰写报告'
    return nodeLabel(live.phase || null) || '运行中'
  }, [live.status, live.currentTask, live.phase, live.clarification])

  // 当前任务的完整问题：「2/4」看不出在查什么，问题本身能
  const currentTaskTitle = useMemo(() => {
    if (!live.currentTask) return null
    const task = plan?.tasks.find((t) => t.id === live.currentTask?.id)
    return task?.question ?? null
  }, [live.currentTask, plan])

  const modelLabel = useMemo(() => {
    if (backendStatus === 'offline') return '后端未连接 · 模型状态未知'
    if (backendStatus === 'checking') return '正在连接后端…'
    const m = models.find((x) => x.is_default) ?? models[0]
    if (!m) return '未配置模型'
    const preset = m.label || m.provider
    return `${preset} · ${m.model}`
  }, [backendStatus, models])

  const followups = useMemo(() => {
    const suggestions: string[] = []
    const missing = live.verification?.missing.find((item) => item.trim())
    if (missing) suggestions.push(`继续查清：${missing}`)
    if (reportBlocks.some((b) => b.type === 'table')) {
      suggestions.push('把报告中的对比表改成图表')
    }
    if (reportBlocks.some((b) => b.type === 'chart')) {
      suggestions.push('解释图表中最值得关注的差异')
    }
    suggestions.push('补充一个反方观点', '压缩成一屏摘要')
    return [...new Set(suggestions)].slice(0, 3)
  }, [live.verification, reportBlocks])

  // --- 动作 ---
  const createRun = useCallback(
    async (question: string, skipClarify = false): Promise<boolean> => {
      try {
        const run = await api.createRun({ question, skip_clarify: skipClarify })
        await loadRuns()
        await selectRun(run.id)
        showToast('研究已启动', 'success')
        return true
      } catch (e) {
        showToast(e instanceof Error ? e.message : '创建失败', 'error')
        return false
      }
    },
    [loadRuns, selectRun, showToast],
  )

  const onSend = useCallback(
    async (text: string): Promise<boolean> => {
      // ref 守卫比 disabled 更早生效：同一帧内连续回车也只提交一次。
      if (sendInFlightRef.current) return false
      sendInFlightRef.current = true
      setSending(true)
      try {
        if (!activeRunId) return await createRun(text)
        if (running) {
          try {
            const r = await api.postMessage(
              activeRunId,
              text,
              `c_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`,
            )
            if (r.kind === 'duplicate') {
              showToast('重复消息，已忽略', 'info')
            } else if (r.kind === 'interrupt') {
              showToast('已中断', 'info')
            } else {
              showToast('已收到，将在下一步生效', 'success')
            }
            return true
          } catch (e) {
            showToast(e instanceof Error ? e.message : '插话失败', 'error')
            return false
          }
        }
        // 已结束的 run：把消息作为新研究（fork），保留旧 run 便于对比
        return await createRun(text)
      } finally {
        sendInFlightRef.current = false
        setSending(false)
      }
    },
    [activeRunId, running, createRun, showToast],
  )

  const requestInterrupt = useCallback(() => {
    if (activeRunId && running) setInterruptConfirm(true)
  }, [activeRunId, running])

  const onInterrupt = useCallback(async () => {
    if (!activeRunId || interrupting) return
    setInterrupting(true)
    try {
      const r = await api.interrupt(activeRunId)
      showToast(r.interrupted ? '已中断，可从检查点继续' : '当前没有运行中的任务', 'info')
      setInterruptConfirm(false)
      await loadRuns()
    } catch (e) {
      showToast(e instanceof Error ? e.message : '中断失败', 'error')
    } finally {
      setInterrupting(false)
    }
  }, [activeRunId, interrupting, loadRuns, showToast])

  const onResume = useCallback(async () => {
    if (!activeRunId) return
    setResuming(true)
    try {
      await api.resume(activeRunId)
      await selectRun(activeRunId)
      showToast('已从检查点继续', 'success')
    } catch (e) {
      showToast(e instanceof Error ? e.message : '恢复失败', 'error')
    } finally {
      setResuming(false)
    }
  }, [activeRunId, selectRun, showToast])

  /**
   * 「重试」按钮的统一入口。
   *
   * 之前它直接调 resume，而 resume 只接受 paused 状态，
   * 所以运行中/失败态点重试只会弹一句「只有 paused 状态可恢复，当前 researching」。
   * 正确语义分两种：
   *   - paused：从检查点继续（保留已完成证据）
   *   - 其他状态（failed / completed 后出错 / running 出错）：以同一问题开新 run，
   *     并把旧 run 记为 parent，保留对比
   */
  const onRetry = useCallback(async () => {
    if (!activeRunId) return
    if (live.status === 'paused') {
      await onResume()
      return
    }
    const question = detail?.question
    if (!question) {
      showToast('找不到原问题，无法重试', 'error')
      return
    }
    try {
      const run = await api.createRun({
        question,
        skip_clarify: true,
        parent_run_id: activeRunId,
      })
      await loadRuns()
      await selectRun(run.id)
      showToast('已用同一问题重新开始', 'success')
    } catch (e) {
      showToast(e instanceof Error ? e.message : '重试失败', 'error')
    }
  }, [activeRunId, live.status, detail?.question, onResume, loadRuns, selectRun, showToast])

  const onSubmitClarification = useCallback(
    async (answers: Record<string, string[]>) => {
      if (!activeRunId || clarInFlightRef.current) return
      clarInFlightRef.current = true
      setClarSubmitting(true)
      try {
        const r = await api.submitClarification(
          activeRunId,
          answers,
          `clar_${Date.now()}`,
        )
        showToast(r.summary ? `已确认：${r.summary}` : '已提交', 'success')
      } catch (e) {
        showToast(e instanceof Error ? e.message : '提交失败', 'error')
      } finally {
        clarInFlightRef.current = false
        setClarSubmitting(false)
      }
    },
    [activeRunId, showToast],
  )

  const onSkipClarify = useCallback(async () => {
    if (!activeRunId) return
    const c = live.clarification
    if (!c) return
    const defaults: Record<string, string[]> = {}
    for (const q of c.questions) if (q.default.length) defaults[q.id] = q.default
    await onSubmitClarification(defaults)
  }, [activeRunId, live.clarification, onSubmitClarification])

  const newRun = useCallback(() => {
    window.history.replaceState(null, '', `${window.location.pathname}${window.location.search}`)
    setMobileArtifact(false)
    setMobileSessions(false)
    startNewRun()
  }, [startNewRun])

  // 浏览器前进/后退与手动修改 hash 都应恢复对应会话。
  useEffect(() => {
    const onHashChange = () => {
      const id = window.location.hash.replace(/^#\/?run\//, '')
      if (!id) {
        if (useStore.getState().activeRunId) newRun()
        return
      }
      if (id === useStore.getState().activeRunId) return
      if (useStore.getState().runs.some((r) => r.id === id)) {
        void selectRun(id)
      } else {
        showToast('会话不存在或已删除', 'error')
        newRun()
      }
    }
    window.addEventListener('hashchange', onHashChange)
    return () => window.removeEventListener('hashchange', onHashChange)
  }, [newRun, selectRun, showToast])

  const onCommand = useCallback(
    async (cmd: string) => {
      if (cmd === '/interrupt') {
        requestInterrupt()
      } else if (cmd === '/export') {
        if (activeRunId) window.open(api.exportUrl(activeRunId, 'markdown'), '_blank')
        else showToast('没有可导出的会话', 'info')
      } else if (cmd === '/new') {
        newRun()
        showToast('已清空当前视图，输入新问题即可开始', 'info')
      }
    },
    [activeRunId, requestInterrupt, showToast, newRun],
  )

  const onCite = useCallback((sid: string) => {
    setHighlightSource(sid)
    useStore.getState().setArtifactTab('evidence')
    if (window.innerWidth < 1280) setMobileArtifact(true)
    window.setTimeout(() => {
      document.getElementById(`source-${sid}`)?.scrollIntoView({
        behavior: 'smooth',
        block: 'center',
      })
    }, 60)
    window.setTimeout(() => setHighlightSource(null), 2200)
  }, [])

  const onDelete = useCallback(
    async (id: string) => {
      try {
        await api.deleteRun(id)
        if (id === activeRunId) newRun()
        await loadRuns()
        showToast('已删除', 'info')
      } catch {
        showToast('删除失败', 'error')
      }
    },
    [activeRunId, loadRuns, showToast, newRun],
  )

  // 拖拽调宽
  const onDragStart = (e: React.MouseEvent) => {
    dragRef.current = { startX: e.clientX, startW: artifactWidth }
    const move = (ev: MouseEvent) => {
      if (!dragRef.current) return
      const delta = dragRef.current.startX - ev.clientX
      setArtifactWidth(dragRef.current.startW + delta)
    }
    const up = () => {
      dragRef.current = null
      window.removeEventListener('mousemove', move)
      window.removeEventListener('mouseup', up)
    }
    window.addEventListener('mousemove', move)
    window.addEventListener('mouseup', up)
  }

  const showArtifact = artifactOpen && !narrow && activeRunId !== null

  return (
    <div className="flex h-full flex-col bg-slate-50 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
      {backendStatus === 'offline' && (
        <div
          role="alert"
          className="flex shrink-0 items-center justify-center gap-2 border-b border-rose-200 bg-rose-50 px-4 py-2 text-xs text-rose-700 dark:border-rose-900 dark:bg-rose-950/40 dark:text-rose-300"
        >
          <span className="truncate">
            后端未连接{backendError ? `：${backendError}` : '，请确认服务已启动'}
          </span>
          <button
            onClick={() => void restoreRuns()}
            className="shrink-0 rounded-md border border-rose-300 px-2 py-0.5 font-medium hover:bg-rose-100 dark:border-rose-800 dark:hover:bg-rose-900/40"
          >
            重试连接
          </button>
        </div>
      )}
      <div className="flex min-h-0 flex-1">
        {/* 左栏 */}
        <aside className="hidden w-[248px] shrink-0 border-r border-slate-200 md:block dark:border-slate-800">
          <SessionList
            runs={runs}
            activeId={activeRunId}
            loading={loadingRuns}
            onSelect={(id) => void selectRun(id)}
            onNew={() => newRun()}
            onDelete={(id) => void onDelete(id)}
          />
        </aside>

        {/* 中栏 */}
        <main className="flex min-w-0 flex-1 flex-col bg-white dark:bg-slate-900">
          {activeRunId && (
            <ProgressBar
              status={live.status}
              tasksDone={live.tasksDone}
              tasksTotal={live.tasksTotal}
              startedAt={startedAt}
              running={running}
              onInterrupt={requestInterrupt}
              label={phaseLabel}
              taskTitle={currentTaskTitle}
              activity={live.currentActivity}
              canResume={live.status === 'paused'}
              resuming={resuming}
              onResume={() => void onResume()}
            />
          )}

          {/* 顶栏 */}
          <div className="flex items-center gap-2 border-b border-slate-100 px-4 py-1.5 dark:border-slate-800">
            <IconButton
              icon={Menu}
              label="打开会话列表"
              onClick={() => setMobileSessions(true)}
              className="text-slate-500 md:hidden"
            />
            <span className="truncate text-meta text-slate-500 dark:text-slate-400">
              {activeRunId ? `会话 ${activeRunId}` : '新研究'}
            </span>
            {conn === 'retrying' && <Badge tone="warn">连接重试中…</Badge>}
            <div className="ml-auto flex items-center gap-1">
              <IconButton
                icon={theme === 'dark' ? Sun : Moon}
                label={theme === 'dark' ? '切换到浅色主题' : '切换到深色主题'}
                onClick={toggleTheme}
                className="dark:text-slate-300"
              />
              {live.status === 'paused' && (
                <Button onClick={() => void onResume()} variant="primary" size="sm">
                  继续
                </Button>
              )}
              {narrow && activeRunId && (
                <Button
                  onClick={() => setMobileArtifact(true)}
                  variant="ghost"
                  size="sm"
                >
                  <Icon as={PanelRightOpen} size="xs" />
                  成果
                </Button>
              )}
              {!narrow && (
                <IconButton
                  icon={artifactOpen ? PanelRightClose : PanelRightOpen}
                  label={artifactOpen ? '收起成果栏' : '展开成果栏'}
                  onClick={() => setArtifactOpen(!artifactOpen)}
                />
              )}
            </div>
          </div>

          {/* 对话流 */}
          <div className="relative min-h-0 flex-1">
            <div
              ref={containerRef}
              onScroll={onScroll}
              className="h-full overflow-y-auto"
            >
            {!activeRunId ? (
              <EmptyState
                onPick={(t) => setPrefill(t)}
                needModel={backendStatus === 'online' && modelsLoaded && models.length === 0}
                onConfigure={() => setDrawerOpen(true)}
              />
            ) : (
              <div className="mx-auto max-w-[840px] px-6 py-7">
                {/* 用户问题 */}
                {detail && (
                  <div className="mb-4 flex justify-end">
                    <div className="max-w-[85%] rounded-2xl rounded-br-sm bg-slate-900 px-3.5 py-2.5 text-sm leading-relaxed text-white dark:bg-slate-100 dark:text-slate-900">
                      {detail.question}
                    </div>
                  </div>
                )}

                {/* 澄清卡内嵌在对话流 */}
                {live.clarification && (
                  <div className="mb-4">
                    <ClarificationCard
                      clarification={live.clarification}
                      locked={live.clarificationLocked}
                      summary={live.clarificationSummary}
                      submitting={clarSubmitting}
                      onSubmit={(a) => void onSubmitClarification(a)}
                      onSkip={() => void onSkipClarify()}
                      onReopen={() =>
                        useStore.setState((s) => ({
                          live: { ...s.live, clarificationLocked: false },
                        }))
                      }
                    />
                  </div>
                )}

                {/* 时间线 */}
                {live.cards.length > 0 && (
                  <div className="mb-2">
                    {groupCards(live.cards).map((group, gi) => (
                      <div key={`${group.label}-${gi}`}>
                        <div className="mb-2 mt-6 flex items-center gap-2 first:mt-0">
                          <Icon as={nodeMeta(group.node).icon} size="sm" className={nodeMeta(group.node).text} />
                          <span className="text-meta font-medium uppercase tracking-wider text-slate-400 dark:text-slate-500">
                            {group.label === '运行时' ? '运行时' : `${group.label}阶段`}
                          </span>
                          <span className="h-px flex-1 bg-slate-200 dark:bg-slate-800" />
                          <span className="text-meta text-slate-400 dark:text-slate-500">
                            {group.cards.length} 步
                          </span>
                        </div>
                        {group.cards.map((card) => (
                          <TimelineCardView key={`${card.seq}-${card.kind}`} card={card} />
                        ))}
                      </div>
                    ))}
                  </div>
                )}

                {/* 摘要草稿独立订阅，避免流式增量重渲染整个工作台。 */}
                <StreamingDraft onContent={notifyContent} />

                {/* 思考中骨架屏：首 token / 首个事件到达前必须有反馈，
                    否则等待期看起来就是「卡死」（用户实测反馈过这一点） */}
                {running && live.cards.length <= 1 && !live.clarification && (
                  <div className="flex items-start gap-2.5 pl-7 pt-1">
                    <span className="mt-1.5 flex h-2 w-2 shrink-0 animate-pulse rounded-full bg-violet-500" />
                    <div className="min-w-0 flex-1">
                      <div className="text-xs text-slate-500 dark:text-slate-400">
                        {live.status === 'queued' || live.status === 'clarifying'
                          ? '正在理解你的问题…'
                          : `${phaseLabel}…`}
                        <span className="ml-1 text-slate-400">（首次响应约 10–60 秒）</span>
                      </div>
                      <div className="mt-2 space-y-1.5">
                        <div className="h-2 w-3/4 animate-pulse rounded bg-slate-200/80 dark:bg-slate-800" />
                        <div className="h-2 w-1/2 animate-pulse rounded bg-slate-200/60 dark:bg-slate-800/70" />
                      </div>
                    </div>
                  </div>
                )}

                {/* 完成后的建议追问 */}
                {live.status === 'completed' && (
                  <div className="mt-3 flex flex-wrap gap-1.5 pl-7">
                    {followups.map((s) => (
                      <button
                        key={s}
                        onClick={() => void onSend(s)}
                        disabled={sending}
                        className="rounded-full border border-slate-200 px-2.5 py-1 text-meta text-slate-600 transition hover:border-violet-300 hover:bg-violet-50 disabled:opacity-50 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-violet-950/30"
                      >
                        {s}
                      </button>
                    ))}
                  </div>
                )}

                {/* 错误卡 */}
                {live.error && (
                  <Note tone="danger" title="运行出错" size="md" className="mt-3">
                    <p className="break-all text-rose-600 dark:text-rose-400">{live.error}</p>
                    <button
                      onClick={() => void onRetry()}
                      className="mt-2 rounded-control border border-rose-300 px-2 py-1 text-xs text-rose-700 transition-colors hover:bg-rose-100 dark:border-rose-800 dark:text-rose-300"
                    >
                      重试
                    </button>
                  </Note>
                )}
              </div>
            )}
              <div ref={endRef} />
            </div>
            {showJump && activeRunId && (
              <button
              onClick={() => scrollToBottom()}
              className="absolute bottom-3 left-1/2 flex -translate-x-1/2 items-center gap-1.5 rounded-full border border-slate-200 bg-white px-3 py-1.5 text-meta text-slate-600 shadow-lg transition-colors hover:border-violet-300 hover:text-violet-600 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-300"
            >
              <Icon as={ArrowDown} size="xs" />
              有新进展 · 回到底部
            </button>
            )}
          </div>

          <Composer
            key={activeRunId ?? 'new'}
            running={running}
            status={live.status}
            phaseLabel={phaseLabel}
            modelLabel={modelLabel}
            busy={sending}
            onSend={onSend}
            onInterrupt={requestInterrupt}
            onOpenModel={() => setDrawerOpen(true)}
            onCommand={(c) => void onCommand(c)}
            prefill={prefill}
            draftKey={activeRunId ?? 'new'}
            onPrefillConsumed={() => setPrefill('')}
          />
        </main>

        {/* 右栏 */}
        {showArtifact && (
          <>
            <div
              onMouseDown={onDragStart}
              className="w-1 shrink-0 cursor-col-resize bg-transparent transition hover:bg-violet-200 dark:hover:bg-violet-900"
            />
            <aside
              style={{ width: artifactWidth }}
              className="shrink-0 border-l border-slate-200 dark:border-slate-800"
            >
              <ArtifactPanel
                runId={activeRunId}
                status={live.status}
                plan={plan}
                sources={sources}
                reportBlocks={reportBlocks}
                reportVersion={reportVersion}
                traces={traces}
                memory={memory}
                highlightSourceId={highlightSource}
                onCite={onCite}
                onInsertToChat={(t) => setPrefill(t)}
                wide={reportWide}
                onToggleWide={() => setReportWideRunId(reportWide ? null : activeRunId)}
              />
            </aside>
          </>
        )}
      </div>

      {/* 手机会话导航 */}
      {mobileSessions && (
        <Drawer title="研究会话" side="left" onClose={() => setMobileSessions(false)}>
          <SessionList
            runs={runs}
            activeId={activeRunId}
            loading={loadingRuns}
            onSelect={(id) => {
              setMobileSessions(false)
              void selectRun(id)
            }}
            onNew={() => {
              setMobileSessions(false)
              newRun()
            }}
            onDelete={(id) => void onDelete(id)}
          />
        </Drawer>
      )}

      {/* 窄屏抽屉 */}
      {narrow && mobileArtifact && activeRunId && (
        <Drawer title="成果面板" onClose={() => setMobileArtifact(false)}>
          <ArtifactPanel
            runId={activeRunId}
            status={live.status}
            plan={plan}
            sources={sources}
            reportBlocks={reportBlocks}
            reportVersion={reportVersion}
            traces={traces}
            memory={memory}
            highlightSourceId={highlightSource}
            onCite={onCite}
            onInsertToChat={(t) => setPrefill(t)}
            wide={reportWide}
            onToggleWide={() => setReportWideRunId(reportWide ? null : activeRunId)}
          />
        </Drawer>
      )}

      {interruptConfirm && (
        <ConfirmDialog
          title="中断当前研究？"
          description="将停止后续检索与生成，保留已收集的证据和报告进度；之后可以从断点继续。"
          confirmLabel="确认中断"
          busy={interrupting}
          onConfirm={() => void onInterrupt()}
          onCancel={() => setInterruptConfirm(false)}
        />
      )}

      <ModelDrawer open={drawerOpen} onClose={() => setDrawerOpen(false)} models={models} />

      {/* Toast：普通反馈自动消失，错误保留到用户确认。 */}
      <div
        aria-live="polite"
        aria-atomic="false"
        className="pointer-events-none fixed bottom-5 left-1/2 z-50 flex w-[min(92vw,560px)] -translate-x-1/2 flex-col gap-2"
      >
        {toasts.map((item) => (
          <div
            key={item.id}
            role={item.tone === 'error' ? 'alert' : 'status'}
            className={`pointer-events-auto flex items-start gap-3 rounded-lg px-3.5 py-2 text-xs shadow-lg ${
              item.tone === 'success'
                ? 'bg-emerald-600 text-white'
                : item.tone === 'error'
                  ? 'bg-rose-600 text-white'
                  : 'bg-slate-800 text-white'
            }`}
          >
            <span className="min-w-0 flex-1 break-words leading-relaxed">{item.text}</span>
            <button
              onClick={() => dismissToast(item.id)}
              aria-label="关闭提示"
              className="shrink-0 rounded p-0.5 text-white/80 transition-colors hover:bg-white/15 hover:text-white"
            >
              <Icon as={X} size="xs" />
            </button>
          </div>
        ))}
      </div>
    </div>
  )
}
