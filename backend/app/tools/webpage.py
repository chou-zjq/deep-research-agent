"""fetch_webpage 工具：抓取正文并转成适合 LLM 的纯文本。

要点：
- 用标准库 HTMLParser 抽取，不引入 readability/trafilatura 这类重依赖
  （单机优先，且我们只需要「能读的正文」而非完美排版）
- 剔除 script/style/nav/footer/aside/form 等噪声块
- 保留段落结构（换行），否则长文会被压成一行没法引用
- 结果由 registry 统一截断（max_result_chars）
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.tools._http import domain_of, fetch
from app.tools.registry import ToolErrorCode, ToolFailure, ToolSpec, registry


class FetchWebpageArgs(BaseModel):
    url: str = Field(..., description="要抓取的完整 URL，必须以 http:// 或 https:// 开头")
    max_chars: int = Field(
        6000, ge=500, le=20000, description="返回正文的最大字符数，默认 6000"
    )

    @field_validator("url")
    @classmethod
    def _must_be_url(cls, v: str) -> str:
        v = v.strip()
        if not v.startswith(("http://", "https://")):
            raise ValueError("url 必须以 http:// 或 https:// 开头")
        return v


_NOISE_TAGS = {
    "script",
    "style",
    "noscript",
    "nav",
    "footer",
    "aside",
    "form",
    "svg",
    "iframe",
    "header",
    "button",
    "select",
    "textarea",
}
_BLOCK_TAGS = {
    "p",
    "div",
    "br",
    "li",
    "tr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "section",
    "article",
    "blockquote",
    "pre",
}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._chunks: list[str] = []
        self.title = ""
        self._in_title = False
        self.meta_description = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in _NOISE_TAGS:
            self._skip_depth += 1
            return
        if tag == "title":
            self._in_title = True
        if tag == "meta":
            d = dict(attrs)
            name = (d.get("name") or d.get("property") or "").lower()
            if name in {"description", "og:description"} and d.get("content"):
                self.meta_description = self.meta_description or (d["content"] or "")
        if tag in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _NOISE_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if tag == "title":
            self._in_title = False
        if tag in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
            return
        if self._skip_depth > 0:
            return
        if data.strip():
            self._chunks.append(data)

    @property
    def text(self) -> str:
        raw = "".join(self._chunks)
        raw = re.sub(r"[ \t\u00a0]+", " ", raw)
        raw = re.sub(r"\n\s*\n\s*\n+", "\n\n", raw)
        lines = [ln.strip() for ln in raw.split("\n")]
        return "\n".join(ln for ln in lines if ln).strip()


def html_to_text(html: str) -> tuple[str, str]:
    """把 HTML 转成 ``(正文, 标题)``。

    抽成公共函数是因为 ``github_ext`` 抓 release 里的 changelog 链接时
    也要做同样的事 —— 两处各写一份 HTML 清洗逻辑必然走偏。
    """
    if "html" not in html[:500].lower() and "<" not in html[:200]:
        # 可能是纯文本/markdown 直出
        return html.strip(), ""

    parser = _TextExtractor()
    try:
        parser.feed(html)
        parser.close()
    except Exception as exc:  # noqa: BLE001 - 脏 HTML 不该让工具挂掉
        raise ToolFailure(
            f"HTML 解析失败：{type(exc).__name__}", code=ToolErrorCode.UPSTREAM
        ) from exc
    return parser.text, re.sub(r"\s+", " ", parser.title).strip()


async def _run(args: FetchWebpageArgs) -> dict[str, Any]:
    # GitHub 页面在国内网络下经常 >20s，给足时间；重试由 registry 负责
    html, status, final_url = await fetch(args.url, timeout=40.0)
    body, title = html_to_text(html)

    if not body:
        raise ToolFailure("页面正文为空（可能是纯 JS 渲染或需要登录）", code=ToolErrorCode.BLOCKED)

    # 去掉开头重复的标题行
    if title and body.startswith(title):
        body = body[len(title) :].lstrip()

    if len(body) > args.max_chars:
        body = body[: args.max_chars] + "…"

    return {
        "url": final_url,
        "requested_url": args.url,
        "title": title or domain_of(final_url),
        "domain": domain_of(final_url),
        "status": status,
        "chars": len(body),
        "content": body,
    }


registry.register(
    ToolSpec(
        name="fetch_webpage",
        description=(
            "抓取一个网页并返回其纯文本正文（已剔除导航/脚本等噪声）。"
            "用于深入阅读搜索结果中的具体页面。"
        ),
        args_model=FetchWebpageArgs,
        executor=_run,
        timeout_seconds=55.0,
        max_retries=1,
        max_result_chars=9000,
        tags=("web", "fetch"),
    )
)
