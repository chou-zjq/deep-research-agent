"""search_web 工具：Bing RSS 为主，DuckDuckGo HTML 兜底。

为什么不接商业搜索 API：本项目是本地单机作品项目，不引入额外账号与
计费依赖（§6）。Bing 的 `format=rss` 端点返回干净的结构化 XML，
无需解析 JS 渲染的页面，对「拿到 title/url/snippet」这个目标足够。

失败策略：主源失败自动切备源；两个都失败才报错（带两个源各自的原因）。
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote_plus, unquote, urlparse

from pydantic import BaseModel, Field, field_validator

from app.tools._http import domain_of, fetch
from app.tools.registry import ToolErrorCode, ToolFailure, ToolSpec, registry


class SearchWebArgs(BaseModel):
    query: str = Field(..., description="搜索关键词，用自然语言即可", max_length=300)
    max_results: int = Field(6, ge=1, le=15, description="返回结果条数，1-15")

    @field_validator("query")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("query 不能为空")
        return v.strip()


_ITEM_RE = re.compile(r"<item>(.*?)</item>", re.S | re.I)
_TITLE_RE = re.compile(r"<title>(.*?)</title>", re.S | re.I)
_LINK_RE = re.compile(r"<link>(.*?)</link>", re.S | re.I)
_DESC_RE = re.compile(r"<description>(.*?)</description>", re.S | re.I)
_CDATA_RE = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.S)


def _clean(text: str) -> str:
    text = _CDATA_RE.sub(r"\1", text or "")
    text = re.sub(r"<[^>]+>", "", text)
    text = (
        text.replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&#39;", "'")
        .replace("&nbsp;", " ")
    )
    return re.sub(r"\s+", " ", text).strip()


def _parse_bing_rss(xml: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for block in _ITEM_RE.findall(xml):
        title = _TITLE_RE.search(block)
        link = _LINK_RE.search(block)
        desc = _DESC_RE.search(block)
        if not (title and link):
            continue
        url = _clean(link.group(1))
        if not url.startswith("http"):
            continue
        out.append(
            {
                "title": _clean(title.group(1)),
                "url": url,
                "snippet": _clean(desc.group(1))[:400] if desc else "",
                "domain": domain_of(url),
            }
        )
    return out


_DDG_RESULT_RE = re.compile(
    r'<a[^>]+class="result__a"[^>]+href="(?P<href>[^"]+)"[^>]*>(?P<title>.*?)</a>'
    r'(?:.*?<a[^>]+class="result__snippet"[^>]*>(?P<snippet>.*?)</a>)?',
    re.S | re.I,
)


def _parse_ddg_html(html: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in _DDG_RESULT_RE.finditer(html):
        href = m.group("href") or ""
        # DDG 会包一层 /l/?uddg=<encoded>
        if "uddg=" in href:
            qs = urlparse(href).query
            for part in qs.split("&"):
                if part.startswith("uddg="):
                    href = unquote(part[5:])
                    break
        if not href.startswith("http"):
            continue
        out.append(
            {
                "title": _clean(m.group("title")),
                "url": href,
                "snippet": _clean(m.group("snippet") or "")[:400],
                "domain": domain_of(href),
            }
        )
    return out


async def _bing(query: str) -> list[dict[str, Any]]:
    url = f"https://cn.bing.com/search?q={quote_plus(query)}&format=rss&count=15"
    text, _, _ = await fetch(url, timeout=20.0)
    return _parse_bing_rss(text)


async def _ddg(query: str) -> list[dict[str, Any]]:
    url = f"https://html.duckduckgo.com/html/?q={quote_plus(query)}"
    text, _, _ = await fetch(url, timeout=20.0)
    return _parse_ddg_html(text)


# 与查询词完全无关的站点/结果特征 —— 搜索引擎在中文 query 上经常跑偏，
# 把「bilibili 首页」「学习通怎么签到」这类结果塞进来会严重污染证据池。
_NOISE_DOMAINS = (
    "bilibili.com",
    "douyin.com",
    "kuaishou.com",
    "taobao.com",
    "jd.com",
    "weibo.com",
    "xiaohongshu.com",
    "zhihu.com/question",  # 单条问答通常不是权威来源，但 zhihu 专栏保留
    "baidu.com/s?",
    "so.com",
    "sogou.com",
    "1688.com",
    "csdn.net/download",
)


def _is_noise(item: dict[str, Any], query_terms: set[str]) -> bool:
    """过滤明显无关的结果。

    判据（任一命中即丢弃）：
    1. 域名在噪声名单里
    2. 标题+摘要里一个查询词都没出现（说明搜索引擎完全跑偏）
    """
    url = (item.get("url") or "").lower()
    domain = (item.get("domain") or "").lower()

    for bad in _NOISE_DOMAINS:
        if bad in url or bad in domain:
            return True

    if not query_terms:
        return False

    haystack = f"{item.get('title', '')} {item.get('snippet', '')}".lower()
    return not any(term in haystack for term in query_terms)


def _query_terms(query: str) -> set[str]:
    """把查询切成有意义的关键词（英文按词、中文按 2-4 字片段）。

    只要结果命中任意一个词就认为相关 —— 判据要宽松，避免误杀。
    """
    import re

    terms: set[str] = set()
    for token in re.findall(r"[A-Za-z][A-Za-z0-9_\-\.]{1,}", query):
        t = token.lower()
        if len(t) >= 2 and t not in {"the", "and", "for", "with", "vs", "of", "in", "to"}:
            terms.add(t)
    # 中文：连续汉字串里取 2-3 字滑窗，覆盖「对比」「框架」这类
    for chunk in re.findall(r"[\u4e00-\u9fff]{2,}", query):
        for n in (2, 3):
            for i in range(len(chunk) - n + 1):
                terms.add(chunk[i : i + n])
    return terms


async def _run(args: SearchWebArgs) -> dict[str, Any]:
    errors: list[str] = []
    results: list[dict[str, Any]] = []
    used = ""

    for name, fn in (("bing", _bing), ("duckduckgo", _ddg)):
        try:
            results = await fn(args.query)
            if results:
                used = name
                break
            errors.append(f"{name}: 0 条结果")
        except ToolFailure as exc:
            errors.append(f"{name}: {exc.message}")

    if not results:
        raise ToolFailure(
            "所有搜索源均失败 → " + " | ".join(errors),
            code=ToolErrorCode.UPSTREAM,
            retryable=True,
        )

    # 去重（同 URL 只留第一条）+ 过滤无关结果
    terms = _query_terms(args.query)
    seen: set[str] = set()
    deduped: list[dict[str, Any]] = []
    filtered = 0
    for r in results:
        key = r["url"].split("#")[0].rstrip("/")
        if key in seen:
            continue
        seen.add(key)
        if _is_noise(r, terms):
            filtered += 1
            continue
        deduped.append(r)
        if len(deduped) >= args.max_results:
            break

    if not deduped and results:
        # 全被过滤掉说明判据过严或引擎彻底跑偏：宁可返回原文，也不要交白卷
        deduped = results[: args.max_results]
        filtered = 0

    return {
        "query": args.query,
        "engine": used,
        "count": len(deduped),
        "filtered_noise": filtered,
        "results": deduped,
    }


registry.register(
    ToolSpec(
        name="search_web",
        description=(
            "在公网搜索信息，返回若干条 {title, url, snippet, domain}。"
            "适合先广泛找来源，再用 fetch_webpage 读正文。"
        ),
        args_model=SearchWebArgs,
        executor=_run,
        timeout_seconds=35.0,
        max_retries=1,
        max_result_chars=8000,
        tags=("web", "search"),
    )
)
