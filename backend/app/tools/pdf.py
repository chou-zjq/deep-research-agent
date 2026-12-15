"""fetch_pdf 工具：读论文 / 白皮书 / 规范 PDF 的正文。

为什么值得单独做一个工具：
    搜索到的一手材料里有相当一部分只有 PDF（arXiv、规范草案、厂商白皮书），
    而 ``fetch_webpage`` 把它们当 HTML 解码，拿到的是乱码或空字符串 ——
    等于「一手证据」这一类来源在最关键的地方断掉。

设计取舍：
- 依赖 ``pypdf``（纯 Python，无系统依赖）。导入失败时**不崩**，只在调用时
  返回一条带建议的结构化错误，让模型改走 HTML 摘要页。
- 页面数上限 40：一本 300 页的手册塞进 prompt 只会挤掉别的证据。
- 正文按段落拼接并保留换行（PDF 抽出来的文本常被硬换行切碎，需要合并）。
"""

from __future__ import annotations

import io
import re
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.tools._http import domain_of, fetch_bytes
from app.tools.registry import ToolErrorCode, ToolFailure, ToolSpec, registry

#: 单次最多解析的页数（剩下的交给 max_chars 截断）
MAX_PAGES = 40


class FetchPdfArgs(BaseModel):
    url: str = Field(..., description="PDF 的完整 URL，必须以 http:// 或 https:// 开头")
    max_chars: int = Field(8000, ge=500, le=30000, description="返回正文字符上限")
    pages: int = Field(0, ge=0, le=MAX_PAGES, description="最多解析多少页，0 = 全部（上限 40）")

    @field_validator("url")
    @classmethod
    def _must_be_url(cls, v: str) -> str:
        v = v.strip()
        if not v.startswith(("http://", "https://")):
            raise ValueError("url 必须以 http:// 或 https:// 开头")
        return v


def _clean(text: str) -> str:
    """合并 PDF 的硬换行，压掉多余空白。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # 行尾连字符断词（"informa-\ntion" → "information"）
    text = re.sub(r"-\n(?=[a-z])", "", text)
    # 先把连续换行压成「段间两换行」，再判断哪些单换行是段内换行。
    # 顺序不能反：先合并会让 "a\n\n\n\nb" 里的中间换行也被当成段内换行，
    # 结果段落之间粘上一个空格。
    text = re.sub(r"\n{2,}", "\n\n", text)
    # 前后都得挡：只挡后面会把「段间两换行的第二个」也吃掉，段落就又粘一起了
    text = re.sub(r"(?<![\n。！？.!?:；;])\n(?!\n)", " ", text)
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    return text.strip()


def extract_pdf_text(raw: bytes, *, max_pages: int = 0) -> tuple[str, int, str]:
    """返回 ``(正文, 实际页数, 标题)``。抽不出文字时抛 ToolFailure。"""
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - 依赖缺失时的兜底
        raise ToolFailure(
            "服务端未安装 pypdf，无法解析 PDF；请改用 fetch_webpage 读该材料的 HTML 页面",
            code=ToolErrorCode.INTERNAL,
        ) from exc

    try:
        reader = PdfReader(io.BytesIO(raw))
    except Exception as exc:  # noqa: BLE001 - 损坏的 PDF 不该炸整个 run
        raise ToolFailure(
            f"PDF 解析失败：{type(exc).__name__}", code=ToolErrorCode.UPSTREAM
        ) from exc

    if getattr(reader, "is_encrypted", False):
        try:
            reader.decrypt("")  # 有些 PDF 只是「空密码加密」
        except Exception:  # noqa: BLE001
            raise ToolFailure("PDF 已加密，需要密码", code=ToolErrorCode.BLOCKED)

    total = len(reader.pages)
    limit = min(total, max_pages or MAX_PAGES)

    chunks: list[str] = []
    for i in range(limit):
        try:
            page_text = reader.pages[i].extract_text() or ""
        except Exception:  # noqa: BLE001 - 单页失败跳过，别拖垮整篇
            continue
        if page_text.strip():
            chunks.append(page_text)

    body = _clean("\n\n".join(chunks))
    if not body:
        raise ToolFailure(
            "PDF 里没有可提取的文字（可能是扫描件，需要 OCR）",
            code=ToolErrorCode.BLOCKED,
        )

    title = ""
    try:
        meta = reader.metadata or {}
        title = str(getattr(meta, "title", "") or meta.get("/Title") or "").strip()
    except Exception:  # noqa: BLE001
        title = ""
    return body, limit, title


async def _run(args: FetchPdfArgs) -> dict[str, Any]:
    raw, status, final_url = await fetch_bytes(args.url, timeout=50.0)

    # 有些站点会把 PDF 包一层 HTML 跳转页；先按魔数判断，避免 pypdf 报一堆怪错
    if b"%PDF" not in raw[:1024]:
        raise ToolFailure(
            f"该地址返回的不是 PDF（content-type/魔数不符）：{final_url}；"
            "如果这是论文摘要页，请用 fetch_webpage 读它",
            code=ToolErrorCode.BLOCKED,
        )

    body, pages, title = extract_pdf_text(raw, max_pages=args.pages)
    truncated = len(body) > args.max_chars
    if truncated:
        body = body[: args.max_chars] + "…"

    return {
        "url": final_url,
        "requested_url": args.url,
        "title": title or domain_of(final_url),
        "domain": domain_of(final_url),
        "status": status,
        "bytes": len(raw),
        "pages": pages,
        "chars": len(body),
        "truncated": truncated,
        "content": body,
    }


registry.register(
    ToolSpec(
        name="fetch_pdf",
        description=(
            "抓取并解析 PDF 正文（论文 / 白皮书 / 规范草案）。"
            "搜索结果里指向 .pdf 的一手材料用它读，不要用 fetch_webpage（会得到乱码）。"
        ),
        args_model=FetchPdfArgs,
        executor=_run,
        timeout_seconds=90.0,
        max_retries=1,
        max_result_chars=12000,
        tags=("web", "fetch", "pdf"),
    )
)
