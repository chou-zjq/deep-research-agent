"""fetch_pdf / extract_links 两个新工具的测试。

不真联网：只用纯函数 + monkeypatch 掉 fetch 层。
"""

from __future__ import annotations

import pytest

from app.tools import pdf as pdf_tool
from app.tools.links import parse_links
from app.tools.registry import ToolErrorCode, ToolFailure, registry


class TestPdfTextCleaning:
    def test_joins_hard_wrapped_lines(self) -> None:
        raw = "这是一段被硬换行\n切碎的中文句子。\n\n第二段。"
        assert pdf_tool._clean(raw) == "这是一段被硬换行 切碎的中文句子。\n\n第二段。"

    def test_dehyphenates_english(self) -> None:
        assert "information" in pdf_tool._clean("informa-\ntion is power")

    def test_collapses_blank_lines(self) -> None:
        assert pdf_tool._clean("a\n\n\n\n\nb") == "a\n\nb"


class TestPdfTool:
    async def test_rejects_non_pdf_payload(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def _fake_bytes(url, **_kw):  # noqa: ANN001
            return b"<html>not a pdf</html>", 200, url

        monkeypatch.setattr(pdf_tool, "fetch_bytes", _fake_bytes)
        result = await registry.execute("fetch_pdf", {"url": "https://x.com/a.pdf"})
        assert result.ok is False
        assert result.error_code == ToolErrorCode.BLOCKED
        assert "fetch_webpage" in (result.error or "")

    async def test_corrupt_pdf_gives_structured_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def _fake_bytes(url, **_kw):  # noqa: ANN001
            return b"%PDF-1.4 broken bytes", 200, url

        monkeypatch.setattr(pdf_tool, "fetch_bytes", _fake_bytes)
        result = await registry.execute("fetch_pdf", {"url": "https://x.com/b.pdf"})
        assert result.ok is False
        assert result.error_code in {ToolErrorCode.UPSTREAM, ToolErrorCode.BLOCKED}

    def test_extract_requires_pdf_dependency_gracefully(self) -> None:
        # 损坏字节 → 抛 ToolFailure（而不是裸异常），保证工具层永不炸 run
        with pytest.raises(ToolFailure):
            pdf_tool.extract_pdf_text(b"%PDF-1.4 garbage")


class TestParseLinks:
    HTML = """
    <html><body>
      <a href="/docs/changelog.md">Changelog</a>
      <a href="https://github.com/o/r/releases">Releases</a>
      <a href="#section">跳转锚点</a>
      <a href="javascript:void(0)">js</a>
      <a href="/docs/changelog.md">重复</a>
      <a href="https://other.com/spec">外部 Spec</a>
    </body></html>
    """

    def test_resolves_and_dedupes(self) -> None:
        links = parse_links(self.HTML, "https://example.com/guide", same_domain=False)
        urls = [x["url"] for x in links]
        assert urls == [
            "https://example.com/docs/changelog.md",
            "https://github.com/o/r/releases",
            "https://other.com/spec",
        ]
        assert len(urls) == len(set(urls)), "同一地址出现两次只能算一条"

    def test_same_domain_filter(self) -> None:
        links = parse_links(self.HTML, "https://example.com/guide", same_domain=True)
        assert {x["url"] for x in links} == {"https://example.com/docs/changelog.md"}

    def test_keyword_filter_and_order(self) -> None:
        links = parse_links(
            self.HTML,
            "https://example.com/guide",
            keyword="changelog",
            same_domain=False,
        )
        assert [x["url"] for x in links] == ["https://example.com/docs/changelog.md"]

    def test_anchor_and_js_links_skipped(self) -> None:
        links = parse_links(self.HTML, "https://example.com/", same_domain=False)
        assert all("#" not in x["url"] for x in links)
        assert all(not x["url"].startswith("javascript:") for x in links)

    def test_max_results_applied(self) -> None:
        links = parse_links(self.HTML, "https://example.com/", same_domain=False, max_results=1)
        assert len(links) == 1


class TestExtractLinksTool:
    async def test_no_anchor_page_reports_blocked(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def _fake_fetch(url, **_kw):  # noqa: ANN001
            return "<html><body>纯文本</body></html>", 200, url

        monkeypatch.setattr("app.tools.links.fetch", _fake_fetch)
        result = await registry.execute("extract_links", {"url": "https://x.com"})
        assert result.ok is False
        assert result.error_code == ToolErrorCode.BLOCKED

    async def test_returns_links(self, monkeypatch: pytest.MonkeyPatch) -> None:
        html = '<html><a href="/a.md">A 文档</a></html>'

        async def _fake_fetch(url, **_kw):  # noqa: ANN001
            return html, 200, url

        monkeypatch.setattr("app.tools.links.fetch", _fake_fetch)
        result = await registry.execute("extract_links", {"url": "https://x.com/base"})
        assert result.ok is True
        assert result.data["links"][0]["url"] == "https://x.com/a.md"
