"""Researcher：把单个 Task 变成一批 Evidence（§8 L5）。

每个 Task 内部跑一个**受限的**工具循环：
    LLM 决定调什么 → registry 执行 → 结果回填 → 直到给出该任务的结论

与 L2/L4 的 Agent Loop 的区别：
- 循环只服务一个子任务，工具调用上限很小（默认 4 次）
- 每次工具结果都会沉淀成 Evidence（这是 L5 的核心产物）
- 搜到的 URL 会按 URL 指纹去重，避免同一页被反复读

失败降级：单 Task 失败只标记该 Task failed，流水线继续（§4.6 要求）。
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any

from app.agent.models import Evidence, ResearchTask, domain_of, make_evidence_id, url_fingerprint
from app.agent.source_quality import (
    classify_domain,
    compute_relevance,
    is_acceptable,
    query_terms_of,
)
from app.services.llm import LLMClient, ToolCall
from app.tools import registry
from app.tools.registry import ToolErrorCode, ToolResult

logger = logging.getLogger(__name__)

MAX_TOOL_CALLS_PER_TASK = 5

#: 低于该相关度的证据直接丢弃（只有摘要 + 弱命中的噪音）
MIN_EVIDENCE_RELEVANCE = 0.30

SYSTEM = """你是研究员，负责把**一个**子问题查清楚。

严格按这个顺序工作（不要跳步）：
1. 用 search_web 搜一次，拿到候选来源列表。
2. **必须**从结果里挑 1-2 个最权威的链接，用 fetch_webpage 读正文。
   摘要（snippet）几乎从来不含细节，只有正文里才有版本号、changelog、API 说明、具体数据。
3. 按问题类型补充一手来源：
   - 「版本演进 / 历史 / 变更 / 何时发布」→ 用 github_releases 拿 release 列表；
     需要完整变更清单时用 github_file 读 CHANGELOG.md
     **务必查「规范/协议仓库」，不是 SDK 仓库**：
     SDK（python-sdk / typescript-sdk）的版本号是实现库的版本，
     与协议版本（如 2025-06-18）不是一回事，查错仓库会得到一堆无关证据。
     不确定仓库名时，先用 search_github 搜「<项目名> specification」定位。
   - 「活跃度 / 生态」→ 用 search_github 拿 star/fork/更新日期
   - 「规格 / 协议细节」→ 用 github_file 读仓库里的 spec 或 README
   **release 正文短、或只给了一个 changelog 链接时，不算拿到细节**：
   github_releases 默认会自动跟进 changelog 链接并返回 `changelog` 字段，
   你要读的是这个字段里的具体条目（条目名 + 一句话说明），而不是 body 里那句
   「详见 changelog」。若 changelog 字段为空，再用 fetch_webpage 直接抓链接。
   **读大文件时必须用 `focus` 参数**：CHANGELOG 动辄几十万字，
   只给前几千字往往全是目录。想找废弃/破坏性变更就传 `focus="Deprecated"`
   或 `focus="Breaking Changes"`，工具会返回包含该关键词的片段。
   若返回 `mode="head_tail"` 且你仍没看到目标内容，换个 focus 关键词重读一次。
4. 正文读到了足够信息后，停止调用工具，输出 2-4 条**带来源 URL 的事实要点**。

判断「可以停了」的标准：
- 至少读过 1 篇正文（不是只看摘要）
- 关键事实有具体细节（数字、版本号、日期、原文表述），而不是笼统概括

输出格式（最后一次回复必须是纯文本，不要 JSON）：
- 要点1（附来源 URL）
- 要点2（附来源 URL）

纪律：
- 不要重复搜索同一个关键词。
- 读不到正文就换来源，不要死磕。
- 只写来源里明确写了的内容，不要推测。
"""


@dataclass(slots=True)
class ResearchOutput:
    """一个 Task 的研究产出。"""

    task_id: str
    summary: str
    evidence: list[Evidence] = field(default_factory=list)
    tool_calls: int = 0
    tokens: int = 0
    error: str | None = None


def _evidence_from_tool_result(
    *,
    name: str,
    args: dict[str, Any],
    data: Any,
    task_id: str,
    existing_ids: set[str],
    seen_urls: set[str],
    collected: list[Evidence],
    query_terms: set[str] | None = None,
    dropped: list[str] | None = None,
) -> list[Evidence]:
    """把一次工具调用的结果转成 Evidence（可能 0 条或多条）。

    ``collected`` 是本任务已收集的证据，用于「fetch_webpage 读到正文后，
    把之前只有摘要的 search_result 原地升级为正文证据」——
    否则同一页面会以「摘要版 + 正文版」两条重复出现在 Sources 里。

    ``dropped`` 用于记录被质量门槛挡掉的来源（诊断用，不影响流程）。
    """
    out: list[Evidence] = []
    terms = query_terms or set()

    def _reject(url: str, domain: str, reason: str) -> None:
        if dropped is not None:
            dropped.append(f"{domain or url} ({reason})")

    if name == "search_web" and isinstance(data, dict):
        for item in data.get("results") or []:
            url = item.get("url") or ""
            if not url:
                continue
            domain = item.get("domain") or domain_of(url)

            # P1 门槛一：站点等级。词典/电商/视频等直接丢，不进证据池
            tier = classify_domain(domain, url)
            if not is_acceptable(tier):
                _reject(url, domain, "无关站点")
                continue

            fp = url_fingerprint(url)
            if fp in seen_urls:
                continue

            # P1 门槛二：相关度。弱命中的摘要不值得占一个证据位
            relevance = compute_relevance(
                domain=domain,
                url=url,
                title=item.get("title") or "",
                snippet=item.get("snippet") or "",
                query_terms=terms,
                read_content=False,
            )
            if relevance < MIN_EVIDENCE_RELEVANCE:
                _reject(url, domain, f"相关度 {relevance:.2f}")
                continue

            seen_urls.add(fp)
            eid = make_evidence_id(existing_ids)
            existing_ids.add(eid)
            out.append(
                Evidence(
                    id=eid,
                    title=item.get("title") or url,
                    url=url,
                    domain=domain,
                    content=item.get("snippet") or "",
                    snippet=item.get("snippet") or "",
                    source_type="search_result",
                    task_id=task_id,
                    relevance=relevance,
                )
            )

    elif name in {"fetch_webpage", "fetch_pdf"} and isinstance(data, dict):
        # PDF 与网页同样算「读过正文」：source_type 统一用 webpage，
        # 这样「实质证据」的判定（webpage/github）不用为 PDF 再开一个分支。
        url = data.get("url") or args.get("url") or ""
        content = data.get("content") or ""
        if not (url and content):
            return out
        fp = url_fingerprint(url)
        domain = data.get("domain") or domain_of(url)

        # 读过正文 → 相关度显著提升（正文包含摘要没有的细节）
        relevance = compute_relevance(
            domain=domain,
            url=url,
            title=data.get("title") or "",
            snippet=content[:500],
            query_terms=terms,
            read_content=True,
        )

        # 已读过同一 URL：升级那条证据（正文 > 摘要）
        for e in collected:
            if url_fingerprint(e.url) == fp and len(content) > len(e.content):
                e.content = content
                e.title = data.get("title") or e.title
                e.source_type = "webpage"
                e.relevance = max(e.relevance, relevance, 0.8)
                return out

        if fp in seen_urls:
            return out
        seen_urls.add(fp)
        eid = make_evidence_id(existing_ids)
        existing_ids.add(eid)
        out.append(
            Evidence(
                id=eid,
                title=data.get("title") or url,
                url=url,
                domain=domain,
                content=content,
                snippet=content[:300],
                source_type="webpage",
                task_id=task_id,
                relevance=max(relevance, 0.8),  # 读过正文，最高
            )
        )

    elif name == "search_github" and isinstance(data, dict):
        repos = data.get("repos") or ([data["repo"]] if data.get("repo") else [])
        if repos:
            eid = make_evidence_id(existing_ids)
            existing_ids.add(eid)
            lines = [
                f"{r.get('full_name')}: ★{r.get('stars')} fork {r.get('forks')} "
                f"issues {r.get('open_issues')} lang {r.get('language')} "
                f"updated {r.get('updated_at')}"
                for r in repos[:5]
            ]
            out.append(
                Evidence(
                    id=eid,
                    title=f"GitHub 指标：{args.get('query', '')}",
                    url=repos[0].get("url") or "https://github.com",
                    domain="github.com",
                    content="\n".join(lines),
                    snippet="\n".join(lines),
                    source_type="github",
                    task_id=task_id,
                    # 0.75 而不是 0.9：star/fork 是「活跃度」指标，不是内容证据。
                    # 实测给 0.9 会挤掉真正的 changelog（rel 0.85）——
                    # 它靠「同分比长度」的排序规则赢不了短文本，
                    # 结果 20k 字的官方变更清单排到第 15 位、被 max_items 截掉，
                    # Verifier 因此说「2025-03-26 的 changelog 缺失」（其实就在库里）。
                    relevance=0.75,
                )
            )

    elif name == "github_releases" and isinstance(data, dict):
        # release 列表是「版本演进」类问题的一手证据，按版本逐条沉淀，
        # 这样报告里可以精确引用「v1.2.0 于某日发布」而不是笼统概括。
        releases = data.get("releases") or []
        repo = data.get("repo") or args.get("repo") or ""
        for rel in releases[:10]:
            tag = rel.get("tag") or "?"
            body = (rel.get("body") or "").strip()
            # changelog 正文（工具已自动跟进链接）比 body 信息量大得多：
            # body 通常只有「详见 changelog」一句，changelog 才是真正的变更清单。
            # 把两者拼在一起沉淀，报告才能写出「该版本新增了什么」。
            changelog = (rel.get("changelog") or "").strip()
            status = rel.get("changelog_status") or ""
            if changelog:
                content = f"{body}\n\n{changelog}" if body else changelog
            elif status == "absent_initial_revision":
                # 首个发布版本本来就没有 changelog（相对上一版的变化，没有上一版）。
                # 显式写进证据正文，Verifier 才不会把它当成「没查到」的缺口，
                # 反复要求补一份根本不存在的东西（实测连烧 3 轮回环）。
                content = (
                    f"{body}\n\n"
                    "【说明】该版本是协议的首个发布版本，因此没有 changelog —— "
                    "changelog 记录的是相对上一版的变更，首个版本没有上一版可比。"
                    "这不属于证据缺失。"
                )
            else:
                content = body or f"{tag} 发布，无详细说明"
            eid = make_evidence_id(existing_ids)
            existing_ids.add(eid)
            out.append(
                Evidence(
                    id=eid,
                    title=f"{repo} release {tag}（{rel.get('published_at') or '日期未知'}）",
                    url=rel.get("url") or f"https://github.com/{repo}/releases",
                    domain="github.com",
                    content=content,
                    snippet=body[:300],
                    source_type="github",
                    task_id=task_id,
                    relevance=0.95,  # 官方 release note，最高
                )
            )

    elif name == "github_file" and isinstance(data, dict):
        content = data.get("content") or ""
        if content:
            repo = data.get("repo") or args.get("repo") or ""
            path = data.get("path") or args.get("path") or ""
            eid = make_evidence_id(existing_ids)
            existing_ids.add(eid)
            out.append(
                Evidence(
                    id=eid,
                    title=f"{repo}/{path}",
                    url=data.get("url") or f"https://github.com/{repo}/blob/HEAD/{path}",
                    domain="github.com",
                    content=content,
                    snippet=content[:300],
                    source_type="github",
                    task_id=task_id,
                    relevance=0.95,  # 一手文档，最高
                )
            )

    return out


async def research_task(
    task: ResearchTask,
    client: LLMClient,
    *,
    known_ids: set[str],
    seen_urls: set[str],
    memory_context: str = "",
    max_tool_calls: int = MAX_TOOL_CALLS_PER_TASK,
    on_evidence: Any = None,
    on_tool_call: Any = None,
) -> ResearchOutput:
    """执行一个子任务，返回沉淀的证据与结论文本。

    ``on_evidence(evidence)`` / ``on_tool_call(name, args, result)`` 是给 L6 事件
    流用的回调钩子；L5 阶段可以不传。
    """
    evidence: list[Evidence] = []
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM},
        {
            "role": "user",
            "content": (
                f"子问题：{task.question}\n"
                f"目的：{task.purpose}\n"
                + (f"\n已知背景：\n{memory_context}\n" if memory_context else "")
                + "\n请开始检索。"
            ),
        },
    ]
    tool_calls_used = 0
    tokens = 0
    dropped: list[str] = []
    terms = query_terms_of(task.question)
    read_pages = 0          # 读过正文的次数
    nudged_read = False     # 是否已经提醒过「去读正文」
    searches_after_nudge = 0  # 提醒「去读正文」之后又搜了几次
    read_urls: set[str] = set()          # 本轮已成功抓过正文的 URL
    failed_fetch: dict[str, str] = {}    # URL -> 失败原因（避免对同一地址反复重试）
    failed_domains: dict[str, str] = {}  # 域名 -> 失败原因（网络层不可达）

    try:
        while tool_calls_used < max_tool_calls:
            result = await client.chat(messages, tools=registry.openai_tools())
            tokens += result.usage.total_tokens

            if not result.has_tool_calls:
                return ResearchOutput(
                    task_id=task.id,
                    summary=(result.content or "").strip(),
                    evidence=evidence,
                    tool_calls=tool_calls_used,
                    tokens=tokens,
                )

            messages.append(
                {
                    "role": "assistant",
                    "content": result.content or "",
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": tc.name, "arguments": tc.arguments},
                        }
                        for tc in result.tool_calls
                    ],
                }
            )

            # 同一轮里的多个工具调用并发执行。
            # 模型经常一次发 2-3 个 search_web / fetch_webpage，串行 await
            # 会把这一步的耗时叠成 2-3 倍（单次 5-20s）。
            #
            # 分两段做，是为了不破坏三件必须有序的事：
            # ① 工具消息要按 tool_calls 原顺序回填（协议要求一一对应）；
            # ② 证据入库会改 known_ids / seen_urls（共用状态，不能并发改）；
            # ③ 短路判断（已读 / 失败 / 域名拉黑）依赖前一次的结论。
            batch: list[dict[str, Any]] = []
            batch_keys: set[str] = set()

            for tc in result.tool_calls:
                if tool_calls_used >= max_tool_calls:
                    break
                tool_calls_used += 1
                args = tc.parsed_args()

                # 抓取短路：同一个 URL 不重复消耗网络预算。
                #
                # 实测两种浪费（真实 run）：
                # 1) 失败重试：sqlite.org/wal.html 连续两次超时（各 40s+），
                #    模型把同一地址又发了一遍，白等 80s 还是一条正文都没拿到。
                # 2) 成功后重抓：某题把 github.com/modelcontextprotocol 抓了 5 次，
                #    34 次工具调用里有一半在重复读同一页。
                # 这里仍给模型一条 tool 消息（OpenAI 协议要求每个 tool_call 都有响应），
                # 但不再发网络请求。
                if tc.name == "fetch_webpage":
                    target = str(args.get("url") or "").strip()
                    if target and target in read_urls:
                        batch.append(
                            {
                                "tc": tc,
                                "args": args,
                                "skip": (
                                    "[已读] 该 URL 本轮已经抓取过，正文已在证据池里。"
                                    "不要重复抓同一页，请换一个来源，或直接基于已有证据给出要点。"
                                ),
                            }
                        )
                        continue
                    if target and target in failed_fetch:
                        batch.append(
                            {
                                "tc": tc,
                                "args": args,
                                "skip": (
                                    f"[跳过] 该 URL 上次抓取失败（{failed_fetch[target][:80]}）。"
                                    "同一地址重试不会成功，请改用其他来源"
                                    "（官方文档 / GitHub 仓库 / 其他站点）。"
                                ),
                            }
                        )
                        continue
                    # 整个域名连不上（超时/网络错误）→ 同域其他页面也别试了。
                    #
                    # 实测：sqlite.org 在本次环境里根本连不上，
                    # 模型换了同域的另一个路径又等了一次 55s 超时。
                    # 只对「网络层失败」生效：404 说明站点可达，换路径仍可能成功。
                    dom = domain_of(target) if target else ""
                    if dom and dom in failed_domains:
                        batch.append(
                            {
                                "tc": tc,
                                "args": args,
                                "skip": (
                                    f"[跳过] 域名 {dom} 本次运行里已连续抓取失败"
                                    f"（{failed_domains[dom][:60]}），换同域其他页面大概率也不会成功。"
                                    "请改用别的站点，或试试 GitHub 仓库 / 官方镜像。"
                                ),
                            }
                        )
                        continue

                # 同一批里完全相同的调用只发一次（模型偶尔会把同一个 query 发两遍）
                key = f"{tc.name}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
                if key in batch_keys:
                    batch.append(
                        {
                            "tc": tc,
                            "args": args,
                            "skip": "[跳过] 本轮已提交过完全相同的调用，结果见上一条；请换个角度再查。",
                        }
                    )
                    continue
                batch_keys.add(key)

                # 预算转向：提醒过一次还在只搜不读 → 直接把这次搜索换成「读正文」。
                #
                # 实测（10 题端到端）：ins_01 搜了 20 次、ua_01 搜了 27 次，
                # 一次正文都没读，攒下 52 / 94 条摘要，最后只能交付「证据不足」，
                # 单题耗时 724s / 567s。提醒（system 消息）对这类模型无效，
                # 必须由代码兑现「要么读，要么别搜」。
                if (
                    tc.name == "search_web"
                    and nudged_read
                    and read_pages == 0
                    and searches_after_nudge >= 2
                ):
                    forced_url = _pick_forced_fetch_url(
                        evidence, read_urls, failed_fetch, failed_domains
                    )
                    if forced_url:
                        batch.append(
                            {
                                "tc": tc,
                                "args": {"url": forced_url},
                                "force": {"name": "fetch_webpage", "url": forced_url},
                            }
                        )
                        continue

                if tc.name == "search_web":
                    searches_after_nudge += 1
                batch.append({"tc": tc, "args": args})

            runnable = [item for item in batch if "skip" not in item]
            if runnable:
                outcomes = await asyncio.gather(
                    *(
                        registry.execute(
                            (item.get("force") or {}).get("name", item["tc"].name),
                            item["args"],
                        )
                        for item in runnable
                    ),
                    return_exceptions=True,
                )
                for item, outcome in zip(runnable, outcomes):
                    item["result"] = outcome

            for item in batch:
                tc = item["tc"]
                args = item["args"]

                if "skip" in item:
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "content": item["skip"],
                        }
                    )
                    continue

                tool_result = item["result"]
                if isinstance(tool_result, BaseException):
                    logger.warning("工具 %s 并发执行异常：%s", tc.name, tool_result)
                    tool_result = ToolResult(
                        ok=False,
                        error=f"{type(tool_result).__name__}: {tool_result}",
                        error_code=ToolErrorCode.INTERNAL,
                    )

                # 预算转向的条目：真正执行的是 fetch_webpage，调用名要跟着换，
                # 否则证据入库/计数会走错分支。
                exec_name = (item.get("force") or {}).get("name", tc.name)

                if exec_name == "fetch_webpage":
                    target_url = str(args.get("url") or "").strip()
                    if tool_result.ok:
                        read_pages += 1
                        if target_url:
                            read_urls.add(target_url)
                            failed_fetch.pop(target_url, None)
                    elif target_url:
                        reason = str(
                            tool_result.error or tool_result.error_code or "抓取失败"
                        )
                        failed_fetch[target_url] = reason
                        # 网络层失败（超时/连不上）才拉黑整个域名；
                        # 404 说明站点是通的，换路径还有救。
                        if tool_result.error_code in {"timeout", "network"}:
                            dom = domain_of(target_url)
                            if dom:
                                failed_domains[dom] = reason

                if tool_result.ok:
                    new_ev = _evidence_from_tool_result(
                        name=exec_name,
                        args=args,
                        data=tool_result.data,
                        task_id=task.id,
                        existing_ids=known_ids,
                        seen_urls=seen_urls,
                        collected=evidence,
                        query_terms=terms,
                        dropped=dropped,
                    )
                    for e in new_ev:
                        evidence.append(e)
                        if on_evidence is not None:
                            await _maybe_await(on_evidence(e))

                if on_tool_call is not None:
                    await _maybe_await(
                        on_tool_call(
                            {
                                # 事件里要报「真正执行的工具」：预算转向时模型发的是
                                # search_web、实际跑的是 fetch_webpage，按 tc.name 报会让
                                # 时间线显示成 20 次搜索、看不到任何读正文的痕迹。
                                "name": exec_name,
                                "args": args,
                                "ok": tool_result.ok,
                                "error": tool_result.error,
                                "error_code": tool_result.error_code,
                                "latency_ms": tool_result.latency_ms,
                                "forced": bool(item.get("force")),
                            }
                        )
                    )

                content = tool_result.to_text(
                    max_chars=14000 if exec_name == "github_releases" else 3500
                )
                if item.get("force"):
                    content = (
                        "[预算转向] 你连续多次只搜摘要、没读任何正文。"
                        f"这次搜索已被替换为抓取最相关来源的正文（{args.get('url')}）：\n"
                        + content
                    )

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        # release/changelog 的返回体比普通工具大得多（含变更清单原文），
                        # 统一按 3500 字截断会把正文砍掉，模型看不到细节。
                        "content": content,
                    }
                )

            # P0：搜了却没读正文 → 主动提醒一次。
            # 实测模型会连搜 7 次 search_web 却一次 fetch_webpage 都不调，
            # 结果全是摘要级证据，Verifier 判「证据不足」。
            if (
                read_pages == 0
                and not nudged_read
                and evidence
                and tool_calls_used < max_tool_calls
            ):
                nudged_read = True
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "你目前只看了搜索摘要，还没读过任何正文。"
                            "摘要通常不含版本号、changelog、具体数据等细节。"
                            "请从上面的结果里挑 1-2 个最权威的链接，用 fetch_webpage 读正文后再下结论。"
                            "如果你接下来仍然只做搜索，系统会把那次搜索直接替换为抓取最相关来源的正文。"
                        ),
                    }
                )
                logger.info("Task %s: 触发「必须读正文」提醒", task.id)

        # 工具预算用尽：让模型基于已有信息收尾（不额外调工具）
        messages.append(
            {
                "role": "user",
                "content": "工具调用预算已用尽。请基于已获得的信息，输出 2-4 条带来源的事实要点。",
            }
        )
        final = await client.chat(messages)
        tokens += final.usage.total_tokens
        return ResearchOutput(
            task_id=task.id,
            summary=(final.content or "").strip(),
            evidence=evidence,
            tool_calls=tool_calls_used,
            tokens=tokens,
        )

    except Exception as exc:  # noqa: BLE001 - 单任务失败不炸整条流水线
        logger.exception("Task %s 研究失败", task.id)
        return ResearchOutput(
            task_id=task.id,
            summary="",
            evidence=evidence,
            tool_calls=tool_calls_used,
            tokens=tokens,
            error=f"{type(exc).__name__}: {exc}",
        )
    finally:
        if dropped:
            logger.info(
                "Task %s 质量门槛挡掉 %d 条来源：%s",
                task.id,
                len(dropped),
                "; ".join(dropped[:8]),
            )


def _pick_forced_fetch_url(
    evidence: list[Evidence],
    read_urls: set[str],
    failed_fetch: dict[str, str],
    failed_domains: dict[str, str],
) -> str:
    """挑一个「最值得读、还没读过」的 URL，用于预算转向时强制读正文。

    只从已经入池的证据里挑（都是模型自己搜到的结果），因此不会引入无关来源；
    github 类来源加权：仓库页往往直接带 README / 规格原文。
    """
    best: tuple[float, str] | None = None
    for e in evidence:
        url = (e.url or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        if url in read_urls or url in failed_fetch:
            continue
        if domain_of(url) in failed_domains:
            continue
        score = float(getattr(e, "relevance", 0) or 0)
        if getattr(e, "source_type", "") == "github":
            score += 0.2
        if best is None or score > best[0]:
            best = (score, url)
    return best[1] if best else ""


async def _maybe_await(value: Any) -> None:
    import inspect

    if inspect.isawaitable(value):
        await value
