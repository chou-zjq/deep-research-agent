# Deep Research Agent

> 输入一个复杂研究问题，系统自主完成「澄清 → 规划 → 检索 → 验证 → 回环 → 生成带引用报告」，
> 全过程在三栏工作台里实时可视化。

单进程 · 单用户 · 本地 Windows 单机。不依赖 Redis / Celery / PostgreSQL / 微服务。

---

## 这个项目解决什么问题

普通搜索给你 10 条链接；RAG 问答给你基于**已知知识库**的答案。
Deep Research Agent 面对的是**开放式复杂问题**：

> 「比较 LangGraph、CrewAI、AutoGen 在功能、生态、学习成本与适用场景上的差异」

这类问题没有现成答案，必须：拆解子问题 → 逐个检索 → 交叉验证 → 发现冲突 → 补搜 → 才能写出可信报告。
系统要能自己判断「证据够不够」，不够就回环重研，最后给出**每条结论都能溯源**的结构化报告。

与项目一（RAG Agent）的能力互补关系：

| | 项目一 RAG Agent | 项目二 Deep Research Agent |
|---|---|---|
| 知识来源 | 已有知识库（静态） | 公网实时检索（动态） |
| 核心能力 | 检索 + 重排 + 生成 | Agent Loop + Planning + 多阶段 Workflow |
| 状态 | 无状态问答 | State / Checkpoint / 可中断恢复 |
| 质量保障 | Ragas 离线评测 | Verifier 回环 + 在线 Trace + 评测集 |

---

## 界面

三栏工作台：左侧会话列表、中间对话流 + 时间线、右侧成果面板（计划 / 证据 / 报告 / Trace / 记忆）。

<table>
<tr>
<td width="50%">

**研究计划（Plan）**
![研究计划](docs/screenshots/readme-1-plan.png)

</td>
<td width="50%">

**结构化报告（Report）**
![结构化报告](docs/screenshots/readme-2-report.png)

</td>
</tr>
<tr>
<td width="50%">

**证据来源（Sources）**
![证据来源](docs/screenshots/readme-3-sources.png)

</td>
<td width="50%">

**模型盒子（掩码密钥 + 连通测试）**
![模型盒子](docs/screenshots/drawer.png)

</td>
</tr>
</table>

> 截图取自同一次真实运行（「MCP 协议版本演进」）：39 条证据、5 个版本逐条变更、
> 置信度 0.95、报告含 5 行对比表。

---

## 快速开始

### 前置条件

- Windows 10/11（也在 Linux/macOS 上可跑）
- Python 3.11+（开发验证于 3.13.9）
- Node.js 20+ / npm（验证于 Node 24.22.1 / npm 11.19.1）
- Git

### 1. 后端

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

配置密钥：

```powershell
cd ..
Copy-Item .env.example .env
# 编辑 .env，填入 DEFAULT_API_KEY
```

验证模型连通：

```powershell
cd backend
python -m app.services.llm --check
```

预期输出：

```
provider   : agnes
base_url   : https://apihub.agnes-ai.com/v1
model      : agnes-2.5-flash
api_key    : sk-••••••TvF3
capability : tool_calling=True json_schema=True reasoning=True
--------------------------------------------------------------
[OK]   连通 | 首 token 1444 ms | 服务端模型 agnes-2.5-flash
```

启动服务：

```powershell
uvicorn app.main:app --reload --port 8000
```

### 2. 前端

```powershell
cd frontend
npm install
npm run dev
```

打开 <http://127.0.0.1:5173>。

> 若 `npm` 不在 PATH，用完整路径，例如 `D:\下载\Apps\NodeJS\npm.cmd run dev`。

### 3. 跑一个研究

在输入框输入：

```
比较 LangGraph、CrewAI、AutoGen 在功能、生态、学习成本与适用场景上的差异
```

系统会先弹澄清卡（3 个问题，全部有推荐默认值）→ 点「按推荐开始 →」→ 全程零打字开始研究。

---

## 架构

```
React 19 + TS + Vite
  Sessions │ Conversation + Timeline │ Artifact Panel
                ↕ Zustand（事件归约单 store）
        │ REST                    │ SSE (Last-Event-ID)
FastAPI
  /runs /messages /clarifications /interrupt /resume
  /events /artifacts /report /sources /settings
  RunManager：asyncio.Task 注册表 + EventBus
        │
LangGraph Runtime
  Clarify → Planner → Researcher → Verifier ─┬─→ Reporter → END
                          ↑                  │
                          └── insufficient ──┘
  Memory · SteerQueue · Guard
        │ MCP Client（stdio / http）或直调
Tool Layer
  直调 registry + 8 工具 ／ MCP server（同样 8 个）／ 外部 MCP server（可选，配置即接入）
        │
SQLite
  runs · messages · clarifications · events · memory_items
  sources · artifacts · traces · settings
```

详细说明见 [docs/architecture.md](docs/architecture.md)。

---

## 核心设计取舍

### 为什么是单进程

单用户本地应用，`{run_id: asyncio.Task}` + `{run_id: asyncio.Queue}` 就是全部运行态。
引入消息队列要付出部署、调试、心智三份成本，换不来任何这个规模下的收益。
进程重启时把残留 running 标为 paused，用户点「继续」从 checkpoint 恢复。

### 为什么事件流是前后端唯一契约

前端要画进度条、时间线、工具卡、报告、Trace。如果每个视图各调一个接口，
迟早出现「进度条说 3/5、时间线显示 4 个任务」这种自相矛盾。
一套事件流 + 一个纯函数 reducer，天然一致。

### 为什么 Reporter 输出块数组而不是 Markdown

表格要能排序和导出 CSV，图表要能点回来源，引用要能结构化校验。
Markdown 字符串这些都做不到。导出 Markdown 是**降级路径**，不是主路径。

**但等待体验需要一个折中**：块数组无法按 token 流式渲染（半个 JSON 不是半份报告）。
所以写报告阶段先用一次很小的 `stream_text` 调用流式产出「摘要草稿」推到前端
（`report_delta` 事件，约 1-2k token），正式报告仍然是同一份、只生成一次。
用户在前 20 秒就有内容可读，而不是对着「撰写报告」干等到一分钟。

### 为什么工具实现只有一份

MCP 路径和直调路径共用 `app/tools/` 的执行器。MCP server 只是「另一条发现通道」。
各写一份的话，两条路径的结果迟早漂移。

### 为什么子任务是并发的

Planner 拆出的子任务之间没有真实依赖（`depends_on` 只用于排序提示），串行是历史实现。
并发后墙钟时间近似砍半，代价是两个必须处理的副作用：证据 id 会撞车（每个任务发独立
id 空间，全部跑完后统一重编号）、`evidence_added` 事件不能边跑边发（否则前端会先看到
一批马上被改掉的 id）。同一轮内的多个工具调用同样并发执行，工具消息仍按原顺序回填。

并发度由 `RESEARCH_TASK_CONCURRENCY` 控制（默认 3，设 1 回到串行便于复现）。

### 外部 MCP 怎么接

`MCP_SERVERS` 是一个 JSON 数组，支持 stdio 与 HTTP 两种 transport：

```bash
MCP_SERVERS=[{"name":"arxiv","command":"npx","args":["-y","arxiv-mcp-server"]}]
MCP_SERVERS=[{"name":"docs","url":"http://127.0.0.1:8765/mcp"}]
```

启动时连接、列工具、把 inputSchema 动态映射成 Pydantic 模型并注册进同一个 registry，
工具名加 `server__` 前缀避免冲突；某个 server 起不来只跳过它，不影响本地 8 个工具。

对外暴露则走另一条命令：`python -m mcp_server.server --transport http --port 8765`
（端点 `/mcp`），把本项目的 8 个工具给 Claude Desktop / IDE 这类客户端用。

### 为什么有这么多降级路径

实测中真实出现过这些问题（都不是假设）：

| 现象 | 后果 | 处理 |
|---|---|---|
| 模型不输出 block 的 `type` | 15 个块全报 `union_tag_not_found`，整篇报告作废 | `report_normalizer` 按字段形状反推类型 |
| 模型把约束拼进 `title` | 超 120 字 → 整个 run 变 `failed` | `_clean_title()` 清洗 + 截断 |
| 模型不给 `source_refs` | 引用准确率 0 | 从正文 `[S8]` 角标反推 + 零引用兜底 |
| 模型自造 option id（`overview`） | 用户选择静默失效 | 三级关键词语义映射 |
| 模型给的 `label` 超 12 字 | 截断出「整体定位对比（适合场景、核」 | 先剥括号再截断 |
| Verifier 判「不足」却照常交付坚持肯定语气 | 读者看不出结论没过验证；回环白跑到上限 | 代码强制在首屏插「证据不足 + 置信度」披露块；本轮无新增实质证据即停止回环 |
| 简单题因为注入工作记忆被当成复杂题 | 事实题白跑满 3 轮（12 万 token / 330s） | 原问题单独存 `question_core`，复杂度判据只看用户原话 |
| 同一页反复抓取 / 同域名反复超时 | 34 次工具调用里一半在重复读同一页 | 已读 URL、失败 URL、网络不可达域名三层短路，只回 tool 消息不发请求 |
| 模型端点连不上导致 0 证据 | 3 道题 150s 空跑，run 却记成 completed，用户看到「完成 + 空报告」 | 0 证据且存在端点失败 → 标记 failed 并给出可行动原因；端点失败单独计 `infra_error` 事件 |
| 模型只搜不读（实测 20/27 次搜索、0 篇正文） | 攒 52/94 条摘要、单题 724s，最后仍只能「证据不足」 | 提醒无效后，把下一次 `search_web` 直接替换为抓取最相关来源的正文（事件按实际执行工具上报） |

每一处都有回归测试。这不是「模型不听话」的道德问题，是必须在代码里兜住的工程问题。

---

## 目录结构

```
deep-research-agent/
├─ backend/
│  ├─ app/
│  │  ├─ api/          REST 路由
│  │  ├─ agent/        Agent 核心（图、澄清、记忆、事件、运行时）
│  │  ├─ tools/        工具注册表 + 8 个工具
│  │  ├─ database/     SQLAlchemy 模型 + DAO
│  │  ├─ services/     LLM Client / 模型配置 / 掩码
│  │  └─ main.py
│  ├─ mcp_server/      MCP server（stdio）
│  ├─ tests/           447 个测试 + 冒烟脚本
│  ├─ pyproject.toml
│  └─ data/            SQLite / checkpoint（不入库）
├─ frontend/
│  ├─ src/
│  │  ├─ components/   三栏布局的所有组件
│  │  ├─ store/        Zustand + 事件 reducer
│  │  ├─ hooks/        useEventStream（SSE）
│  │  ├─ api/          API client
│  │  └─ types/        与后端契约对齐的 TS 类型
│  └─ scripts/         无头 Chrome 验证脚本
├─ evaluation/         48 题数据集 + 执行器 + 指标
├─ docs/               架构 / 事件协议 / UX 对照
├─ scripts/            Dockerfile 静态检查
├─ Dockerfile
├─ docker-compose.yml
└─ .env.example
```

---

## 关键能力索引

| 能力 | 代码位置 | 验证方式 |
|---|---|---|
| Agent Loop（手写） | `agent/loop.py` | `python -m app.agent.loop "..."` |
| LangGraph 图 + checkpoint | `agent/graph.py`、`agent/runtime.py` | `--demo-resume` |
| 研究流水线 | `agent/research_graph.py` | `python -m app.agent.research_cli "..."` |
| 澄清反问 | `agent/clarify.py` | `verify_clarify.mjs`（11 项断言） |
| 工作记忆 | `agent/memory.py` | 单元测试 + 右栏「记忆」Tab |
| 事件协议 + SSE | `agent/events.py`、`api/events.py` | `smoke_sse.py` |
| 插话 / 中断 | `agent/steering.py`、`runtime_manager.py` | `verify_steer.mjs`、`verify_interrupt.mjs` |
| MCP | `mcp_server/server.py`、`agent/mcp_client.py` | `python -m app.agent.mcp_verify` |
| 模型盒子 | `services/settings.py` | `verify_ui.mjs`（抽屉 + 掩码） |
| 会话隔离 | `store/useStore.ts` | `verify_isolation.mjs`（15 项断言） |
| 证据质量门控 | `agent/source_quality.py` | `test_source_quality.py`（41 项） |
| 版本演进检索 | `tools/github_ext.py` | `python -m tests.probe_releases` |
| 评测 | `evaluation/` | `python -m evaluation.evaluate` |

### 证据质量：为什么「搜到了」不等于「查清了」

这是本项目投入最多的一块。早期版本能跑完流程，但报告结论虚 ——
Verifier 明明说「证据不足」，报告还是照常交付。排查后发现是三层问题叠加：

| 层次 | 症状 | 处理 |
|---|---|---|
| 工具层 | 只能搜网页，拿不到「v1.2.0 于某日发布、新增了什么」这类一手细节 | 新增 `github_releases` / `github_file`；`github_releases` 自动跟进 release 正文里的 changelog 链接（并清洗文档站样板、跳过 draft 占位页） |
| 证据层 | 30 条全是搜索摘要，`webpage` 为 0；词典/电商站也进证据池 | 域名分层 + 相关性打分，垃圾站与低相关直接丢弃；`verifier` 只把 `webpage`/`github` 计为实质证据 |
| 流程层 | Verifier 判「不足」却从不回环，补证机制被静默关闭 | `looks_simple()` 曾把「MCP 版本演进…是什么？」误判为简单题，把 `max_rounds` 压到 1。已改为双向保守判据（复杂信号优先 + 长度上限） |

另外几处容易踩的坑，也已在代码注释里留了记录：

- **验证基准错位**：Verifier 曾拿「计划任务清单」当验收标准。计划里有超出用户问题的
  探索性任务（如「各客户端支持情况」「star 趋势」）时，Verifier 会因「用户没问的东西
  没查到」反复判不足，白烧满 3 轮回环。现已改为以用户问题为基准，并明确「首个发布
  版本没有 changelog 属正常」。
- **展示配额被误读**：`evidence_brief` 给每条证据的展示长度有上限，硬截断会让
  Verifier 看到「Add sup…」这种半句，误判成「证据本身不完整」，连续要求「读取被截断
  部分」。现在截断会显式标注「…(本条另有 N 字未展示，证据本身是完整的)」。
- **窗口被同源噪音占满**：一次 run 可能产出 80+ 条证据，而 Verifier 只看得到 14 条。
  同一份 changelog 被多轮回环重复抓取、或模型先查错仓库（SDK 而非 spec）时，
  真正的证据会被挤出窗口。现在按 URL 去重（留最长）+ 单域最多占窗口一半。
- **大文件只读到目录**：Kubernetes 的 `CHANGELOG-1.31.md` 有 46 万字，前 15k 字全是
  自动生成的目录。现在会剥掉 `MUNGE:GENERATED_TOC` 块、按头 70%+尾 20% 截断，
  并支持 `focus` 参数按关键词取片段（`focus="Deprecated"` 实测取到 40 处真实条目）。
- **猜错文件路径后反复重试**：模型猜 `CHANGELOG-1.31.md`（实际在
  `CHANGELOG/CHANGELOG-1.31.md`）失败后会反复猜同一个路径，连烧 9 次调用。
  现在 404 时用 git trees API 搜同名文件，把真实路径写进错误信息。
- **有引用但点不了**：报告块填了 `source_refs`、正文却没写 `[Sx]` 角标时，
  界面上一个可点入口都没有。现在块尾统一补一排来源角标（实测某 run 从 0 → 33 个）。

### 实测效果

同一道「MCP 协议版本演进」问题，优化前后对比：

| | 优化前 | 优化后 |
|---|---|---|
| 证据构成 | 31 条（30 条摘要 + 1 条 GitHub） | 39 条（含 5 个版本 changelog 正文） |
| 验证轮数 | 1 轮（回环被误判关闭） | 1 轮即通过 |
| 结论 | `sufficient=false`，置信度 0.2 | `sufficient=true`，置信度 **0.95** |
| 报告 | 只有版本号，无变更内容 | 五个版本逐条列出具体变更 + 5 行对比表 |

### GitHub API 配额

`github_releases` / `github_file` / `search_github` 走 GitHub REST API。
**匿名配额只有 60 次/小时**，「版本演进」类问题一次研究就可能用掉 10–20 次。
建议在 `.env` 配置 `GITHUB_TOKEN`（只需 public 仓库只读权限）：

```dotenv
GITHUB_TOKEN=ghp_xxxxxxxx
```

不配置也能跑，但撞到 403 后工具会返回明确提示（「改用 fetch_webpage 直读官方文档」），
而不是静默失败。代码里对兜底查询做了预算上限（单次调用最多 3 次），
避免一次工具调用就把整小时配额烧光。

> **开发时注意**：反复跑真实问题会很快耗尽匿名配额（本项目开发过程中撞过多次，
> 每次要等约 1 小时重置）。因此核心逻辑都有不依赖网络的回归测试
> （`tests/test_evidence_chain.py` 用裁剪过的真实响应模拟整条链路）。

---

## 评测

```powershell
# 需先启动后端
python -m evaluation.evaluate --limit 5    # 冒烟
python -m evaluation.evaluate              # 全量 48 题
python -m evaluation.evaluate --category comparison
```

数据集 48 题，覆盖 8 类：简单事实 / 多跳 / 比较 / 需多工具 / 需多来源 / 来源冲突 / 证据不足 / 无法回答。

指标（全部可自动计算）：

| 指标 | 口径 |
|---|---|
| Task Success Rate | 完成 + 6 章节齐全 + 有来源（冲突题还需报告冲突，不足题还需诚实说明） |
| Citation Accuracy | 有效引用 / 总引用（引用真实存在于 sources） |
| Answer Correctness | `expected_keywords` 命中率 |
| Tool Selection Accuracy | 必需工具是否都用上 |
| P95 Latency | nearest-rank（样本少时不插值） |
| Token Usage | 累计 |

产物文件名带模型标识（`results/agnes-agnes-2.5-flash_<ts>.json`），保证换模型后指标可比。

实测结果见 [docs/evaluation-report.md](docs/evaluation-report.md)。

---

## Docker

```powershell
docker build -t deep-research-agent .
docker run -d --name dra -p 8000:8000 `
  -e DEFAULT_API_KEY=sk-xxx `
  -v dra-data:/data `
  deep-research-agent
```

或 `docker compose up -d`。

- 多阶段构建，非 root 用户（uid 10001）
- SQLite 落在 `/data` 命名卷，容器重建数据仍在
- 内置 HEALTHCHECK

> ⚠️ **本机未安装 Docker**，镜像**未经实际构建验证**。
> 已通过 `python scripts/check_docker.py` 做静态检查（路径存在性、依赖对齐、
> 非 root、volume、healthcheck、.dockerignore 覆盖），27 项全部通过。
> 在装有 Docker Desktop 的机器上执行 `docker build` 前，建议先跑一次该脚本。

---

## 测试

```powershell
cd backend
python -m pytest -q          # 480 passed
```

包括：LLM 客户端契约、工具注册表、Agent Loop 终止路径、LangGraph 路由与 checkpoint、
报告 schema 与归一化、澄清语义映射、事件总线、状态机、API 契约、MCP 解包、评测指标。

前端验证（需先启动前后端）：

```powershell
cd frontend
node scripts/verify_ui.mjs "http://127.0.0.1:5173" "../docs/screenshots"
node scripts/verify_clarify.mjs "../docs/screenshots"
node scripts/verify_steer.mjs
node scripts/verify_interrupt.mjs
```

---

## 已知限制

诚实清单，详见 [docs/ux-spec.md](docs/ux-spec.md) 第 10 节。

**打折实现**：
- 澄清挂起用「等待式」而非 LangGraph `interrupt()`（时序模型不匹配，见 UX 文档说明）
- 插话影响记忆但不重生成计划（无 `plan_updated`）
- 报告无逐字流式（结构化块逐字流式无意义）
- 报告多版本表结构已备，无生成 v2 的入口
- 记忆后端有编辑方法，未暴露 REST/UI

**未实现**：
- 选中文本追问、消息编辑后 fork、计划手动编辑、长列表虚拟滚动

**环境相关**：
- Docker 镜像未经真实构建
- 搜索依赖 Bing RSS / DuckDuckGo HTML 兜底，非商业搜索 API（不引入额外账号与计费）

---

## 技术栈

**后端**：Python 3.13 · FastAPI · Pydantic v2 · LangGraph · `sse-starlette` · `langgraph-checkpoint-sqlite` · SQLAlchemy 2.0 (SQLite) · pytest

**Agent**：LangGraph StateGraph / Conditional Edge / Checkpoint · Tool Calling · MCP（Client + 自建 Server）· Structured Output

**前端**：React 19 + TypeScript + Vite + Tailwind CSS v4 · Zustand · Recharts · lucide-react

**通信**：HTTP (REST) + SSE

**工程**：Git · Docker（仅 backend）

---

## 选型理由（一句话版）

单进程单用户 → 进程内 asyncio 编排足够；
事件流驱动 UI → 一套 SSE 覆盖进度、工具、报告流式；
SQLite + 文件即可承载作品项目的全部数据。
