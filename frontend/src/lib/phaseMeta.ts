/**
 * 阶段语义：运行状态 / 图节点 → 图标 + 颜色 + 文案。
 *
 * 同一个阶段过去在四处各说各话：左栏会话只有 6px 色点、顶部进度条没有图标、
 * 时间线按 card.kind 选图标、成果面板 Tab 只有文字。这里收成一份元数据，
 * 让这四处共用同一套图标与配色（配色来自 lib/tone，画风不变）。
 */

import {
  CheckCircle2,
  Circle,
  Clock,
  Cpu,
  FileText,
  ListChecks,
  PauseCircle,
  Search,
  ShieldCheck,
  Sparkles,
  XCircle,
} from 'lucide-react'
import type { IconComponent } from './icons'
import { TONE_CHIP, TONE_TEXT, type Tone } from './tone'
import type { RunStatus } from '../types'
import { nodeLabel } from '../store/eventReducer'

export interface PhaseMeta {
  icon: IconComponent
  label: string
  /** 紧凑标签：左栏会话列表用 */
  short: string
  /** 图标 / 状态点颜色 */
  text: string
  /** 徽章底色（浅底深字，深色模式反转） */
  chip: string
  /** 运行中：状态点加脉冲 */
  pulse: boolean
}

function meta(
  icon: IconComponent,
  label: string,
  short: string,
  tone: Tone,
  pulse = false,
): PhaseMeta {
  return { icon, label, short, text: TONE_TEXT[tone], chip: TONE_CHIP[tone], pulse }
}

export const STATUS_META: Record<RunStatus, PhaseMeta> = {
  queued: meta(Clock, '排队中', '排队', 'neutral'),
  clarifying: meta(Sparkles, '等待澄清', '待澄清', 'warn'),
  planning: meta(ListChecks, '规划中', '规划', 'info'),
  researching: meta(Search, '正在检索', '检索', 'info', true),
  verifying: meta(ShieldCheck, '验证证据', '验证', 'accent', true),
  writing: meta(FileText, '撰写报告', '写作', 'accent', true),
  completed: meta(CheckCircle2, '已完成', '完成', 'success'),
  paused: meta(PauseCircle, '已暂停', '已暂停', 'warn'),
  failed: meta(XCircle, '失败', '失败', 'danger'),
  cancelled: meta(Circle, '已取消', '已取消', 'neutral'),
}

export function statusMeta(status: RunStatus | null): PhaseMeta {
  return (status && STATUS_META[status]) || STATUS_META.queued
}

const NODE_META: Record<string, { icon: IconComponent; text: string }> = {
  clarify: { icon: Sparkles, text: TONE_TEXT.warn },
  planner: { icon: ListChecks, text: TONE_TEXT.info },
  researcher: { icon: Search, text: TONE_TEXT.info },
  verifier: { icon: ShieldCheck, text: TONE_TEXT.accent },
  reporter: { icon: FileText, text: TONE_TEXT.accent },
  runtime: { icon: Cpu, text: TONE_TEXT.neutral },
}

/** 时间线分组标题用：节点 → 图标 + 颜色 + 中文名 */
export function nodeMeta(node: string | null): { icon: IconComponent; text: string; label: string } {
  const found = NODE_META[node ?? 'runtime'] ?? NODE_META.runtime
  return { ...found, label: nodeLabel(node) }
}
