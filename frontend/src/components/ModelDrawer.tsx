/**
 * 模型盒子抽屉（§4.9.2）—— 从右侧滑出，不用 modal。
 *
 * 逐条实现：
 * - provider 下拉（预置 + 自定义）→ 自动填 base_url 与默认 model
 * - api_key type=password + 小眼睛
 * - model 下拉可手填
 * - 温度滑杆
 * - 「测试连通性」→ 返回是否连通/首 token 延迟/服务端模型名/错误原文
 * - 「保存并设为默认」
 * - 已保存 key 只显示掩码，光标进入才可编辑，未改动不覆盖
 * - 保存后 toast：已切换，下一次研究生效
 * - supports_tool_calling=false 且研究模式 → 黄色警示条
 */

import { useEffect, useMemo, useRef, useState } from 'react'
import { AlertTriangle, Check, Eye, EyeOff, Loader2, Plug } from 'lucide-react'
import type { ModelEntry, ProviderPreset } from '../types'
import { api } from '../api/client'
import { useStore } from '../store/useStore'
import { Badge } from './ui/Badge'
import { Button } from './ui/Button'
import { Icon } from './ui/Icon'
import { Note } from './ui/Note'
import { PanelHeader } from './ui/PanelHeader'
import { useFocusTrap } from '../hooks/useFocusTrap'

/** 表单控件基类：6 处输入原本各写一遍，字号还不一致（select 是 text-sm，其余 font-mono text-xs） */
const CONTROL =
  'w-full rounded-control border border-slate-200 bg-white px-2.5 py-1.5 text-sm focus:border-violet-400 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100'
const CONTROL_MONO = `${CONTROL} font-mono`

interface Props {
  open: boolean
  onClose: () => void
  models: ModelEntry[]
}

export function ModelDrawer({ open, onClose, models }: Props) {
  const showToast = useStore((s) => s.showToast)
  const loadModels = useStore((s) => s.loadModels)
  const [providers, setProviders] = useState<ProviderPreset[]>([])
  const [provider, setProvider] = useState('agnes')
  const [baseUrl, setBaseUrl] = useState('')
  const [model, setModel] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [keyDirty, setKeyDirty] = useState(false)
  const [showKey, setShowKey] = useState(false)
  const [temperature, setTemperature] = useState(0.3)
  const [maxTokens, setMaxTokens] = useState(4096)
  const [testing, setTesting] = useState(false)
  const [saving, setSaving] = useState(false)
  const [testResult, setTestResult] = useState<
    | null
    | {
        ok: boolean
        latency_ms: number
        model_echo: string | null
        error: string | null
      }
  >(null)

  const primary = useMemo(
    () => models.find((m) => m.is_default) ?? models[0],
    [models],
  )

  // 辅助模型：跑「验证 / 澄清」这类判定型轻任务。留空 = 沿用主模型。
  const fastEntry = useMemo(() => models.find((m) => m.id === 'fast'), [models])
  const [fastModel, setFastModel] = useState('')
  const [fastSaving, setFastSaving] = useState(false)

  useEffect(() => {
    setFastModel(fastEntry?.model ?? '')
  }, [fastEntry, open])

  useEffect(() => {
    if (!open) return
    void api.listProviders().then((r) => setProviders(r.providers))
  }, [open])

  // 用已保存的配置初始化表单（但 key 只显示掩码占位）
  useEffect(() => {
    if (!open || !primary) return
    setProvider(primary.provider)
    setBaseUrl(primary.base_url)
    setModel(primary.model)
    setTemperature(primary.temperature)
    setMaxTokens(primary.max_tokens)
    setApiKey('')
    setKeyDirty(false)
    setTestResult(null)
  }, [open, primary])

  const preset = providers.find((p) => p.key === provider)

  const onProviderChange = (key: string) => {
    setProvider(key)
    const p = providers.find((x) => x.key === key)
    if (p) {
      setBaseUrl(p.base_url)
      setModel(p.default_model)
      if (p.default_max_tokens) setMaxTokens(p.default_max_tokens)
    }
  }

  const onTest = async () => {
    setTesting(true)
    setTestResult(null)
    try {
      const r = await api.testModel({
        provider,
        base_url: baseUrl,
        model,
        // 没改 key 就传空，让后端用已保存的
        ...(keyDirty && apiKey ? { api_key: apiKey } : {}),
      })
      setTestResult({
        ok: r.ok,
        latency_ms: r.latency_ms,
        model_echo: r.model_echo,
        error: r.error,
      })
    } catch (e) {
      setTestResult({
        ok: false,
        latency_ms: 0,
        model_echo: null,
        error: e instanceof Error ? e.message : String(e),
      })
    } finally {
      setTesting(false)
    }
  }

  const onSave = async () => {
    if (!model.trim()) {
      showToast('model 不能为空', 'error')
      return
    }
    setSaving(true)
    try {
      await api.saveModel({
        id: primary?.id ?? 'primary',
        provider,
        base_url: baseUrl,
        model,
        temperature,
        max_tokens: maxTokens,
        // 空字符串 = 不修改已保存的 key
        api_key: keyDirty ? apiKey : '',
        is_default: true,
      })
      await loadModels()
      showToast('已切换，下一次研究生效', 'success')
      onClose()
    } catch (e) {
      showToast(e instanceof Error ? e.message : '保存失败', 'error')
    } finally {
      setSaving(false)
    }
  }

  const onSaveFast = async (value: string) => {
    setFastSaving(true)
    try {
      await api.saveModel({
        id: 'fast',
        // 端点/key 都沿用主模型时不必重复填：留空 api_key 会被后端忽略，
        // 构造客户端时自动回落到主模型的那一份。
        provider: primary?.provider,
        base_url: primary?.base_url,
        model: value.trim(),
        api_key: '',
        is_default: false,
      })
      await loadModels()
      showToast(
        value.trim() ? '辅助模型已启用，下一次研究生效' : '已停用辅助模型，改用主模型',
        'success',
      )
    } catch (e) {
      showToast(e instanceof Error ? e.message : '保存失败', 'error')
    } finally {
      setFastSaving(false)
    }
  }

  const toolCallWarning = preset && !preset.flags.supports_tool_calling
  const panelRef = useRef<HTMLElement | null>(null)
  const closeRef = useRef<HTMLButtonElement | null>(null)

  useFocusTrap({
    active: open,
    containerRef: panelRef,
    initialFocusRef: closeRef,
    onEscape: onClose,
  })

  if (!open) return null

  return (
    <>
      {/* 遮罩（点击关闭，但不阻挡阅读——比 modal 轻） */}
      <div
        className="fixed inset-0 z-30 animate-fade-in bg-slate-900/30 backdrop-blur-[1px]"
        onClick={onClose}
      />
      <aside
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="model-settings-title"
        className="fixed inset-y-0 right-0 z-40 flex w-[400px] max-w-[92vw] animate-slide-in-right flex-col border-l border-slate-200 bg-white shadow-2xl dark:border-slate-700 dark:bg-slate-900"
      >
        <PanelHeader
          title="模型设置"
          titleId="model-settings-title"
          subtitle="密钥仅存本地 SQLite，读接口只返回掩码"
          onClose={onClose}
          closeLabel="关闭模型设置"
          closeRef={closeRef}
        />

        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4">
          {/* 当前模型卡 */}
          {primary && (
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 dark:border-slate-700 dark:bg-slate-950/50">
              <div className="text-xs font-medium uppercase tracking-wide text-slate-400">
                当前默认
              </div>
              <div className="mt-1 flex items-center gap-2">
                <span className="text-sm font-medium text-slate-800 dark:text-slate-100">
                  {primary.label || primary.provider} · {primary.model}
                </span>
                <Badge tone="success">使用中</Badge>
              </div>
              <div className="mt-1 font-mono text-meta text-slate-400">
                {primary.api_key_mask || '(未配置 key)'}
              </div>
            </div>
          )}

          {/* provider */}
          <Field label="Provider">
            <select
              value={provider}
              onChange={(e) => onProviderChange(e.target.value)}
              className={CONTROL}
            >
              {providers.map((p) => (
                <option key={p.key} value={p.key}>
                  {p.label}
                </option>
              ))}
            </select>
          </Field>

          {/* base_url */}
          <Field label="Base URL">
            <input
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
              placeholder="https://.../v1"
              className={CONTROL_MONO}
            />
          </Field>

          {/* api key */}
          <Field
            label="API Key"
            hint={
              primary?.has_api_key && !keyDirty
                ? '已保存（未改动不覆盖）'
                : undefined
            }
          >
            <div className="relative">
              <input
                type={showKey ? 'text' : 'password'}
                value={keyDirty ? apiKey : (primary?.api_key_mask ?? '')}
                onFocus={() => {
                  if (!keyDirty) {
                    setKeyDirty(true)
                    setApiKey('')
                  }
                }}
                onChange={(e) => {
                  setKeyDirty(true)
                  setApiKey(e.target.value)
                }}
                placeholder="sk-..."
              className={`${CONTROL_MONO} pr-8`}
              />
              <button
                type="button"
                onClick={() => setShowKey((v) => !v)}
                className="absolute inset-y-0 right-0 px-2 text-slate-400 hover:text-slate-600"
              >
                {showKey ? <Icon as={EyeOff} size="sm" /> : <Icon as={Eye} size="sm" />}
              </button>
            </div>
          </Field>

          {/* model */}
          <Field label="Model">
            <input
              value={model}
              onChange={(e) => setModel(e.target.value)}
              list="model-options"
              className={CONTROL_MONO}
            />
            <datalist id="model-options">
              {preset?.models.map((m) => (
                <option key={m} value={m} />
              ))}
            </datalist>
          </Field>

          {/* 温度 */}
          <Field label={`温度 ${temperature.toFixed(2)}`}>
            <input
              type="range"
              min={0}
              max={2}
              step={0.05}
              value={temperature}
              onChange={(e) => setTemperature(Number(e.target.value))}
              className="w-full accent-violet-500"
            />
          </Field>

          {/* max_tokens */}
          <Field label="Max tokens">
            <input
              type="number"
              value={maxTokens}
              min={16}
              max={200000}
              onChange={(e) => setMaxTokens(Number(e.target.value))}
              className={CONTROL_MONO}
            />
          </Field>

          {/* 辅助模型 */}
          <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-700">
            <div className="flex items-center justify-between">
              <div className="text-meta font-medium text-slate-700 dark:text-slate-200">
                辅助模型（可选）
              </div>
              <span className="text-xs text-slate-400">
                {fastEntry?.model ? '已启用' : '未配置'}
              </span>
            </div>
            <p className="mt-1 text-xs leading-relaxed text-slate-400">
              用于「验证 / 澄清」这类判定任务，建议填一个小而快的模型。留空则全部走主模型。
            </p>
            <div className="mt-2 flex gap-2">
              <input
                value={fastModel}
                onChange={(e) => setFastModel(e.target.value)}
                placeholder="例如 qwen-flash / gpt-4o-mini"
                className={`${CONTROL_MONO} min-w-0 flex-1`}
              />
              <Button
                onClick={() => void onSaveFast(fastModel)}
                disabled={fastSaving}
                variant="secondary"
              >
                {fastSaving ? <Icon as={Loader2} size="xs" className="animate-spin" /> : '保存'}
              </Button>
              {fastEntry?.model && (
                <Button
                  onClick={() => {
                    setFastModel('')
                    void onSaveFast('')
                  }}
                  variant="ghost"
                  className="hover:text-rose-500"
                >
                  停用
                </Button>
              )}
            </div>
          </div>

          {/* 能力警示 */}
          {toolCallWarning && (
            <Note tone="warn" icon={AlertTriangle}>
              该模型不支持 tool calling，研究模式几乎不可用。建议换用支持工具调用的模型。
            </Note>
          )}

          {/* 测试结果 */}
          {testResult && (
            <Note tone={testResult.ok ? 'success' : 'danger'}>
              {testResult.ok ? (
                <div className="flex items-center gap-1.5">
                  <Icon as={Check} size="xs" />
                  连通 · 首 token {testResult.latency_ms}ms · {testResult.model_echo}
                </div>
              ) : (
                <div className="break-all">
                  <div className="flex items-center gap-1.5 font-medium">
                    <Icon as={AlertTriangle} size="xs" />
                    连接失败
                  </div>
                  <div className="mt-1 opacity-90">{testResult.error}</div>
                </div>
              )}
            </Note>
          )}
        </div>

        {/* 底部操作 */}
        <div className="flex items-center gap-2 border-t border-slate-200 p-3 dark:border-slate-800">
          <Button onClick={onTest} disabled={testing} variant="secondary">
            {testing ? (
              <Icon as={Loader2} size="xs" className="animate-spin" />
            ) : (
              <Icon as={Plug} size="xs" />
            )}
            测试连通性
          </Button>
          <Button
            onClick={onSave}
            disabled={saving || !model.trim()}
            variant="primary"
            className="ml-auto"
          >
            {saving && <Icon as={Loader2} size="xs" className="animate-spin" />}
            保存并设为默认
          </Button>
        </div>
      </aside>
    </>
  )
}

function Field({
  label,
  hint,
  children,
}: {
  label: string
  hint?: string
  children: React.ReactNode
}) {
  return (
    <label className="block">
      <div className="mb-1 flex items-center justify-between">
        <span className="text-meta font-medium text-slate-500 dark:text-slate-400">
          {label}
        </span>
        {hint && <span className="text-xs text-slate-400">{hint}</span>}
      </div>
      {children}
    </label>
  )
}
