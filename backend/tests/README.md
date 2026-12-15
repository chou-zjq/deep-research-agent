# 诊断脚本（手工排查用，不进 CI）

这些脚本不是自动化测试，而是「跑完一次真实 run 之后，人工判断检索质量」的工具。
它们直接读 `data/app.db`，不依赖后端进程，也不需要网络。

为什么需要它们：证据质量问题的表现往往是「报告看起来正常但结论虚」，
只看 HTTP 响应和 token 数看不出问题，必须能下钻到「每条证据到底存了什么」。

| 脚本 | 用途 |
| --- | --- |
| `inspect_run.py <run_id>` | 总览：问题、状态、token、证据类型分布、平均相关度、逐条 URL、验证结论、工具调用统计 |
| `dump_events.py <run_id>` | 事件时间线骨架（seq / type / node / status + 关键 payload），定位「卡在哪一步」 |
| `dump_sources.py <run_id> [--type github] [--max 700]` | 打印证据正文，确认「读到了但内容为空/过短/被样板污染」 |
| `dump_verification.py <run_id>` | 打印每一轮 Verifier 的完整 payload（missing / follow_up_questions / reason） |

## 典型排查路径

1. `inspect_run` 看 `types` 分布。若 `search_result` 占绝大多数、`webpage` 为 0，
   说明 Researcher 只搜不读 → 检查 `researcher.py` 的读正文提醒与 SYSTEM 提示。
2. `dump_verification` 看 Verifier 反复要求什么。
   若它要求的东西 `dump_sources` 里其实存在，问题在 `evidence_brief` 的取样或截断。
3. `dump_events` 看 `verification` 出现几次。
   只出现 1 次但 `sufficient=false`，说明回环被关掉了 → 检查 `looks_simple()` 是否误判。

## 两个联网探测脚本

| 脚本 | 用途 |
| --- | --- |
| `probe_releases.py [owner/repo]` | 验证 `github_releases` 的 changelog 跟进是否真取到变更清单（看 `changelog` 字数） |
| `probe_repo_tree.py` | 列仓库目录，确认 CHANGELOG/spec 文件的实际路径，避免 `github_file` 猜错路径 |

用法统一为在 `backend/` 目录下 `python -m tests.<脚本名>`。
