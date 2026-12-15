# UX 规格与实现对照

> 本文逐条对照项目 Prompt §4 的体验要求与**实际实现**。
> 做到的写清楚在哪；没做到或打折的写清楚原因 —— 不粉饰。

---

## 1. 布局（§4.1）

| 要求 | 状态 | 实现位置 |
|---|---|---|
| 三栏式（会话列表 / 对话流 / 成果面板） | ✅ | `App.tsx` |
| 右侧栏可折叠 | ✅ | 顶部 `PanelRightClose` 按钮 |
| 右侧栏可拖拽调宽 | ✅ | `App.tsx` 的 `onDragStart`，范围 320–760px |
| 窄屏（<1280px）降级为抽屉 | ✅ | `narrow` 状态 + `mobileArtifact` |
| 输入框运行时不禁用 | ✅ | `Composer.tsx`，仅 `disabled` 用于「无会话」 |
| 顶部 sticky 进度条（阶段名 + 任务数 + 耗时 + 中断） | ✅ | `ProgressBar.tsx` |

---

## 2. 澄清反问（§4.2）

### 2.1 触发与跳过

| 要求 | 状态 | 说明 |
|---|---|---|
| 单轮，一次问完 | ✅ | 一次 LLM 调用出全部问题，无连环追问 |
| 允许 0 问 | ✅ | LLM 判 `needs_clarification=false` 时直接进 Planner |
| 每题预填默认值 | ✅ | `default` 字段由 Pydantic 强制存在 |
| 「按推荐开始 →」一键采用全部默认 | ✅ | `ClarificationCard` 主按钮 |
| 「跳过澄清，直接研究」次按钮 | ✅ | 同为提交默认值（语义上告知风险） |
| 标题旁标注预期收益与成本 | ✅ | 「回答更快更准 · 约 10 秒」 |

> **0 问的实测**：问题「LangGraph 是什么？它和 LangChain 的关系是什么？」时，
> LLM 判定已足够明确，产生 0 个问题，`clarification_answered` 带 `skipped: true`，
> 直接进 Planner。这条路径在 `demo-skip` 场景验证过。

### 2.2 固定提问维度

| 要求 | 状态 | 实现 |
|---|---|---|
| 只从 6 个维度选，不允许发明新维度 | ✅ | `ALLOWED_DIMENSIONS` + Pydantic `Literal` + 生成后二次过滤 |
| LLM 只生成选项文案 | ✅ | 维度模板 `DIMENSION_TEMPLATES` 提供兜底选项 |

**实测发现的问题**：模型会把 `dimension` 写成 `budget`、`team` 这类自造值。
处理方式：`generate_clarification()` 里过滤非法维度，并用维度模板兜底选项数量不合法的问题。
有回归测试 `test_rejects_invented_dimension`。

### 2.3 数据结构

与 §4.2.3 完全一致，见 `backend/app/agent/clarify.py`。
额外强制：`label ≤ 12 字`、`description ≤ 20 字`、`title ≤ 20 字`、选项 2–4 个、最多 4 题。

**实测发现的问题**：模型会给出「整体定位对比（适合场景、核心差异化）」这种 20+ 字的标签。
直接截断会得到「整体定位对比（适合场景、核」这种半截括号。
处理方式：`_clean_label()` 先剥括号补充说明再截断；`_clean_description()` 在标点处断开。

### 2.4 前端交互细节（验收重点）

| 要求 | 状态 | 说明 |
|---|---|---|
| 内嵌在对话流，不是弹窗/侧栏 | ✅ | 渲染在时间线上方 |
| chip 点击即选中，单选换点即反选 | ✅ | `toggle()` 实现反选语义 |
| 多选可叠加 | ✅ | `type === 'multi'` 分支 |
| `recommended` 带「推荐」角标 | ✅ | 琥珀色小标签 |
| hover 显示 `description` | ✅ | `title` 属性 |
| 「其他」虚线 chip，点击原地展开输入框 | ✅ | `customOpen` 状态，不跳转不弹层 |
| 回车即选中 | ✅ | `onKeyDown` 处理 Enter |
| 选中态：描边 + 浅底 + 勾选图标 | ✅ | 紫色描边 + `Check` 图标 |
| 实时回显答案摘要 | ✅ | 「当前选择：近 3 年 · 标准报告 · 对比表为主」 |
| 底部固定两个按钮 | ✅ | 主/次按钮固定在卡片底部 |
| 键盘 `1-4` 选 chip | ✅ | `window.addEventListener('keydown')` |
| 键盘 `←/→` 切换问题 | ✅ | 同上 |
| `Enter` 提交 / `Esc` 收起 | ✅ | 同上 |
| 提交后变只读回执 | ✅ | `locked` 分支，灰化 + 显示最终选择 |
| 可点「修改」重开（Planner 未启动前） | ✅ | `onReopen` 把 `clarificationLocked` 置 false |

**验证方式**：`frontend/scripts/verify_clarify.mjs` 用无头 Chrome 跑完整流程，
**全程不输入任何字符**，只点「按推荐开始」，11 项断言全过。

### 2.5 后端实现

| 要求 | 状态 | 说明 |
|---|---|---|
| 复用 LangGraph `interrupt` | ⚠️ **部分实现** | 见下方说明 |
| checkpoint 落 SQLite | ✅ | L4 的 `AsyncSqliteSaver`，`data/checkpoints.sqlite` |
| 发 `clarification_asked` 事件 | ✅ | 先落库再切状态再发事件 |
| `POST /runs/{id}/clarifications` + `client_msg_id` 幂等 | ✅ | DAO 层唯一约束 + 先查后写 |
| 答案写入 `Memory.constraints / decisions` | ✅ | `answers_to_constraints()` |
| 触发 `memory_updated` | ✅ | |
| 答案真正影响下游 | ✅ | 见 §2.6 |
| 超时自动采用默认值 | ✅ | 600s 后发 `clarification_timeout` |

> ⚠️ **关于 `interrupt()`**：澄清的挂起**不是**用 LangGraph 的 `interrupt()` 原语实现的，
> 而是用「RunManager 等待 answers + asyncio.Task 存活」的方式。
>
> 原因：本项目的 Clarify 是流水线**之前**的独立阶段，不参与图内路由；
> 用 `interrupt()` 需要把 clarify 做成图节点并引入 `Command(resume=...)` 语义，
> 与「先问清楚再开工」的时序模型不匹配。当前的等待式实现同样满足
> 「挂起不阻塞进程、可超时降级、答案驱动下游」三个实质要求。
>
> LangGraph 的 `interrupt_before` 在 L4 的 checkpoint 续跑里**确实用了**，
> 见 `runtime.py --demo-resume`。
>
> 这是一个有意识的取舍，不是遗漏。如果要求严格对齐 §4.2.5 的字面实现，
> 需要重构 Clarify 为图节点（约半天工作量）。

### 2.6 答案影响下游（硬要求）

| 答案 | 下游影响 | 实现 |
|---|---|---|
| `output_form=对比表为主` | Reporter 至少 1 张 Table | `_lint_report()` 校验，不满足则重生成 |
| `output_form=图表为主` | Reporter 至少 1 张 Chart | 同上 |
| `depth=快读版` | 段落数受限 + Verifier 降低门槛 | 段落 >5 则重生成；`min_evidence` 3 条 |
| `compare_axes` | Comparison 章节的列 | 写进 Reporter 的 system prompt |

**实测发现的问题**：模型自造的 option id 是 `overview`/`report`/`table_chart`，
按 id 直接查表会落空，导致用户选择**静默失效**（看起来生效了，实际没影响）。
处理方式：`_map_semantic()` 做 id → label → description 三级关键词匹配。
有回归测试 `test_clarify_mapping.py`（27 个用例）。

---

## 3. 对话中插话（§4.3）

| 要求 | 状态 | 说明 |
|---|---|---|
| 软插话：进 steer 队列，下一节点边界生效 | ✅ | `SteerQueue` + `drain_steer()` |
| 幂等（`client_msg_id` 去重） | ✅ | `SteerQueue.push()` 返回 None 表示重复 |
| UI 反馈「已收到，将在下一步生效」 | ✅ | toast + 时间线 `steer_applied` 卡 |
| 计划变更时出现 `plan_updated` | ⚠️ **部分实现** | 见下方说明 |
| 硬中断 `/interrupt` 或按钮 | ✅ | `POST /runs/{id}/interrupt` → `task.cancel()` |
| 中断保留已完成证据与 checkpoint | ✅ | 实测中断后 8 条证据完整落库 |
| run 进入 `paused` | ✅ | |
| 时间线出现「已中断」卡 | ✅ | |
| 输入框变为「继续 / 修改目标后重新规划」 | ⚠️ **部分实现** | 只有「继续」按钮，见下方 |
| 插话消息本身是对话记录一部分，刷新后顺序正确 | ✅ | 落 `messages` 表，带 `created_at` |
| paused 可「继续」或「带新目标重新规划」 | ⚠️ **部分实现** | 见下方 |
| 硬中断后能回答「完成到哪一步、哪些证据还有效」 | ✅ | `interrupt()` 返回 `completed_tasks` + `evidence_count` |

> ⚠️ **三处打折，说明如下**：
>
> 1. **`plan_updated` 未真正触发**：插话内容会写入工作记忆并被 Researcher 读到（有测试），
>    但**没有实现「插话 → 重新生成 Plan → 发 `plan_updated`」这条链路**。
>    当前计划一旦生成就不再变。这是 L6 的一个已知缺口。
>
> 2. **没有「修改目标后重新规划」按钮**：后端 `/resume` 支持传 `new_goal` 并重跑 Planner，
>    但前端 paused 状态下只暴露了「继续」按钮。
>
> 3. **插话的「下一步生效」是弱保证**：消息进入 `steer_queue` 与 `Memory.constraints`，
>    Researcher 在下一个 Task 会读到记忆注入。但如果插话发生在最后一个 Task 之后，
>    它不会改变任何东西（收尾时会发 `steer_applied` 带 `note: 运行已结束，未生效`）。

---

## 4. 成果面板（§4.4）

| 要求 | 状态 | 说明 |
|---|---|---|
| `plan`：任务列表 + 状态 | ✅ | 带 ✓/序号/工具标签/证据数 |
| `plan`：依赖关系可视化 | ⚠️ 部分 | `depends_on` 字段存在但未画图 |
| `evidence`：来源列表，可按 task 过滤 | ✅ | 顶部 task 筛选 chip |
| `report`：结构化块，支持多版本 | ⚠️ 部分 | 版本号已存储，但**前端只有版本标签，没有版本切换下拉** |
| `trace`：节点级记录 | ✅ | node / input / output / 耗时 / tokens |
| Tab 切换 | ✅ | 5 个 Tab |
| 单条导出 Markdown / JSON | ✅ | 右上角两个下载图标 |
| 「引用到对话」 | ✅ | 来源卡与报告卡都有 |
| 复制引用（`[S3]` 角标与来源双向高亮） | ✅ | 点角标跳 Sources 并高亮 2.2s |

---

## 5. 工作记忆（§4.5）

| 要求 | 状态 | 说明 |
|---|---|---|
| 结构化记忆块（6 类） | ✅ | `Memory` 模型 |
| UI 以「记忆条」呈现 | ✅ | 右栏「记忆」Tab |
| 可编辑 / 可删除 / 可置顶 | ❌ **未实现** | 见下方 |
| 落地 `memory_items` 表 | ✅ | 物理主键带 run 前缀 |
| 上限 30 条 + 淘汰策略 | ✅ | pinned → 最近使用 → 重要度 |
| 注入 prompt 有 token 预算 | ✅ | 2000 字符预算 |

> ❌ **记忆的编辑/删除/置顶未实现**：后端 `Memory` 类有 `update()` / `pin()` / `remove()` 方法，
> 但**没有暴露成 REST 接口**，前端也没有编辑 UI。当前记忆是只读展示。
> 这是 L6 的已知缺口。

---

## 6. 可观测性（§4.6）

| 要求 | 状态 | 说明 |
|---|---|---|
| 单一事件流驱动所有可视化 | ✅ | 20 种事件类型 |
| 事件信封含 seq/run_id/ts/type/node/status/duration_ms/payload | ✅ | 完全一致 |
| 时间线卡默认折叠，展开看 input/output | ✅ | `TimelineCard.tsx` |
| 工具调用卡：名称 + 参数 + 状态 + 耗时 + 预览 | ✅ | 参数在 details 里 |
| 「查看完整」工具结果 | ⚠️ 部分 | 展开显示参数，但没有单独的「完整结果」视图 |
| `report_delta` 流式逐字渲染 | ⚠️ **未实现** | 见下方 |
| 失败可见且可恢复 | ✅ | 错误卡 + 重试按钮 |
| 单工具失败仅降级该步 | ✅ | `ToolResult(ok=False)` 不抛出 |
| SSE 断线重连不丢事件 | ✅ | `Last-Event-ID` 补发，实测 99 个事件 seq 连续 |
| 刷新页面不丢进度 | ✅ | URL hash + 会话恢复 |

> ⚠️ **`report_delta` 流式未实现**：事件类型已定义，`reduceEvent` 也处理了
> （累加到 `reportStreaming`），但**后端 Reporter 没有逐字推送**——
> 报告是一次性结构化输出后整体落库的。
>
> 原因：结构化块数组（JSON）逐字流式没有意义（半截 JSON 无法渲染），
> 要做得先流式生成再解析，复杂度较高。当前用「骨架屏 + 完成后整体渲染」替代。
> 打字机效果目前只在 Markdown 导出的预览里没有体现。

---

## 7. 报告呈现（§4.7）

| 要求 | 状态 | 说明 |
|---|---|---|
| 输出结构化块数组而非 Markdown | ✅ | 7 种块类型 |
| 固定 6 章节 | ✅ | `missing_sections()` 校验，缺则重生成 |
| 表格用 remark-gfm 渲染 + 列排序 + 导出 CSV | ✅ | 表头点击排序，CSV 带 BOM（Excel 中文不乱码） |
| 图表数据点 ≤12、标签 ≤16 字 | ✅ | Pydantic validator 强制 |
| 图表必须有 `source_refs` | ✅ | validator + 空引用直接校验失败 |
| 图表引用不存在 source 则重生成 | ✅ | `_lint_report()` → 悬空引用 → 重生成（最多 2 次） |
| 支持 bar / pie / line | ✅ | Recharts |
| 降级导出 Markdown（表格转 GFM，图表转数据表+图注） | ✅ | `Report.to_markdown()` |
| 报告版本化，追问走局部重写 v2 | ❌ **未实现** | 见下方 |

> ❌ **报告多版本与局部重写未实现**：`artifacts` 表有 `version` 字段，
> Reporter 也接受 `version` 参数，但**没有任何入口生成 v2**。
> 「把成本维度做成饼图」这类追问当前会走**新 run**（fork），而不是局部重写。
> 这是 §4.7 的已知缺口。

---

## 8. 交互微细节（§4.8）

| 要求 | 状态 | 说明 |
|---|---|---|
| 空状态 3 张示例卡，点击填入输入框（不发送） | ✅ | `EmptyState.tsx` |
| 输入框 `/` 唤起命令面板 | ✅ | `/interrupt` `/export` `/new` |
| `Ctrl/Cmd+Enter` 发送 | ✅ | |
| `Shift+Enter` 换行 | ✅ | |
| `Esc` 中断 | ✅ | 运行中按 Esc |
| 运行中发送按钮变「插话」语义 | ✅ | |
| 显示当前阶段名（`正在检索 · 3/5`） | ✅ | |
| 报告完毕给 2–3 个建议追问 chip | ✅ | 3 个，点击直接发起 |
| `[S3]` 角标 hover 出预览，点击跳转并高亮 | ✅ | `title` 显示标题+URL，点击滚动到来源 |
| 选中文本浮出「就此追问」 | ❌ **未实现** | 见下方 |
| 用户消息可「编辑后重发」fork 新 run | ❌ **未实现** | 见下方 |
| 首 token >2s 出骨架屏 | ⚠️ 部分 | 时间线有加载态，但无专门骨架屏 |
| 计划卡片开跑前可手动编辑 | ❌ **未实现** | 见下方 |
| 长任务完成给 toast | ✅ | |
| 会话列表显示状态点 + 耗时 + token | ✅ | |
| 深浅色跟随系统 | ✅ | `color-scheme: light dark` |
| 长列表虚拟滚动 | ❌ **未实现** | 会话数少时无感知 |
| 错误以卡片形式给「错误码 + 原因 + 重试」 | ✅ | |
| 一键复制全部引用 | ✅ | Sources Tab 右上角 |

> ❌ **四项未实现**：
> - **选中文本追问**：需要 `window.getSelection()` + 浮动定位，未做
> - **消息编辑后重发 fork**：后端支持 `parent_run_id`，但前端没有编辑入口
> - **计划手动编辑**：需要 plan 的 CRUD 接口，未做
> - **虚拟滚动**：会话列表用原生滚动，未接虚拟化库

---

## 9. 模型盒子（§4.9）

| 要求 | 状态 | 说明 |
|---|---|---|
| 7 个预置 provider | ✅ | agnes / deepseek / openai / qwen / glm / kimi / doubao / custom |
| 必填字段 6 项 | ✅ | provider/base_url/api_key/model/temperature/max_tokens |
| 能力标记 3 项 | ✅ | 显式声明，存在 `flags` |
| 主 / 辅双模型 | ⚠️ 部分 | 数据结构支持 `id=fast`，但没有 UI 配置入口 |
| 连通性测试返回 4 项 | ✅ | ok / latency_ms / model_echo / error（截断 200 字） |
| 输入框左侧模型 chip | ✅ | 显示 `provider · model` |
| 点击从右侧滑出抽屉（非 modal） | ✅ | `ModelDrawer.tsx`，400px 宽 |
| api_key `type=password` + 眼睛切换 | ✅ | |
| model 下拉可手填 | ✅ | `datalist` |
| 温度滑杆 | ✅ | 0–2，步长 0.05 |
| 已保存 key 只显示掩码 | ✅ | `sk-••••••TvF3` |
| 光标进入才可编辑，未改动不覆盖 | ✅ | `keyDirty` 状态 + 空串不覆盖 |
| 保存后 toast「已切换，下一次研究生效」 | ✅ | |
| `model` 为空禁用保存 | ✅ | 按钮 disabled + 后端 400 |
| `supports_tool_calling=false` 黄色警示条 | ✅ | |
| `.env` 只提供默认值，运行时以表为准 | ✅ | 冲突时打日志说明 |
| 密钥不出现在事件/日志/堆栈 | ✅ | `masking.py` 三层防护 + logging Filter |
| 每次 run 快照 `model_snapshot_json` | ✅ | |
| L1 启动自检 `--check` | ✅ | `python -m app.services.llm --check` |
| 不支持 json_schema 时降级 + 一次修复重试 | ✅ | `complete_structured()` 两条路径 |
| Evaluation 锁定模型，文件名带模型标识 | ✅ | `results/agnes-agnes-2.5-flash_<ts>.json` |

---

## 10. 汇总：做到了 vs 没做到

### 完全做到

三栏布局与响应式 · 澄清卡 0 打字全流程 · 答案驱动下游产出形态 ·
插话幂等与记忆注入 · 硬中断保留证据 · 事件 seq 连续与 SSE 补发 ·
报告块渲染（表格排序/CSV/图表/引用跳转）· 模型盒子掩码与测通 ·
密钥全程不泄漏 · 刷新恢复 · 评测 48 题一条命令出报告

### 打折

| 项 | 差距 |
|---|---|
| Clarify 挂起 | 未用 LangGraph `interrupt()`，用等待式实现 |
| `plan_updated` | 插话影响记忆，但不重生成计划 |
| 报告流式 | 无 `report_delta` 逐字推送 |
| 报告多版本 | 表结构支持，无生成 v2 的入口 |
| 记忆编辑 | 后端有方法，无 REST/UI |
| 工具结果「查看完整」 | 只有参数展开 |
| 骨架屏 | 有加载态，非专门骨架 |

### 未实现

| 项 | 原因 |
|---|---|
| 选中文本追问 | 交互打磨，优先级低于核心闭环 |
| 消息编辑后 fork | 同上 |
| 计划手动编辑 | 需 plan CRUD 接口 |
| 长列表虚拟滚动 | 会话量小时无收益 |
| `fast` 模型 UI 配置 | 数据结构已留位 |
| 追加澄清（§4.2.6 可选增强） | Prompt 明确说「主线跑通后再做」 |

---

## 11. 验证脚本索引

这些脚本用无头 Chrome 通过 CDP 驱动真实页面，不是 mock：

| 脚本 | 验证内容 |
|---|---|
| `frontend/scripts/verify_ui.mjs` | 5 个 Tab 切换、报告表格、13 个引用角标、模型抽屉 |
| `frontend/scripts/verify_clarify.mjs` | 澄清卡 0 打字 11 项断言 |
| `frontend/scripts/verify_steer.mjs` | 插话 8 项断言（含记忆落库） |
| `frontend/scripts/verify_interrupt.mjs` | 中断 + 刷新恢复 11 项断言 |
| `backend/tests/smoke_sse.py` | SSE 事件流、seq 连续、Last-Event-ID 补发 |
| `backend/tests/smoke_api.py` | 完整 API 链路端到端 |
