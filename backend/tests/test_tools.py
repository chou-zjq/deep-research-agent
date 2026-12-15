"""L3 测试：注册表契约（不触网）。"""

from __future__ import annotations

import asyncio
import json

import pytest
from pydantic import BaseModel

from app.tools import registry
from app.tools.registry import (
    ToolErrorCode,
    ToolFailure,
    ToolRegistry,
    ToolSpec,
    truncate_text,
)


class EchoArgs(BaseModel):
    text: str
    times: int = 1


async def _echo(args: EchoArgs) -> dict:
    return {"echo": args.text * args.times}


def _make_registry(**spec_kwargs) -> ToolRegistry:
    reg = ToolRegistry()
    kwargs = {
        "name": "echo",
        "description": "回显",
        "args_model": EchoArgs,
        "executor": _echo,
    }
    kwargs.update(spec_kwargs)
    reg.register(ToolSpec(**kwargs))  # type: ignore[arg-type]
    return reg


class TestRegistryBasics:
    def test_real_tools_registered(self) -> None:
        assert set(registry.names()) == {
            "calculate",
            "extract_links",
            "fetch_pdf",
            "fetch_webpage",
            "github_file",
            "github_releases",
            "search_github",
            "search_web",
        }

    def test_duplicate_name_rejected(self) -> None:
        reg = _make_registry()
        with pytest.raises(ValueError, match="重名"):
            reg.register(
                ToolSpec(name="echo", description="x", args_model=EchoArgs, executor=_echo)
            )

    def test_export_schemas_is_json_serializable(self) -> None:
        data = registry.export_schemas()
        assert data["count"] == len(registry)
        json.dumps(data, ensure_ascii=False)
        names = {t["name"] for t in data["tools"]}
        assert names == set(registry.names())

    def test_openai_tools_shape(self) -> None:
        tools = registry.openai_tools()
        assert len(tools) == len(registry)
        for t in tools:
            assert t["type"] == "function"
            assert t["function"]["name"] in registry.names()
            assert t["function"]["parameters"]["type"] == "object"
            json.dumps(t)

    def test_openai_tools_subset(self) -> None:
        tools = registry.openai_tools(only=["calculate"])
        assert len(tools) == 1
        assert tools[0]["function"]["name"] == "calculate"

    def test_openai_tools_unknown_raises(self) -> None:
        with pytest.raises(KeyError):
            registry.openai_tools(only=["nope"])


class TestExecute:
    async def test_happy_path(self) -> None:
        reg = _make_registry()
        r = await reg.execute("echo", {"text": "ab", "times": 2})
        assert r.ok and r.data == {"echo": "abab"}

    async def test_accepts_json_string_args(self) -> None:
        reg = _make_registry()
        r = await reg.execute("echo", '{"text": "hi"}')
        assert r.ok and r.data == {"echo": "hi"}

    async def test_invalid_args_rejected(self) -> None:
        reg = _make_registry()
        r = await reg.execute("echo", {"times": 3})  # 缺 text
        assert not r.ok
        assert r.error_code == ToolErrorCode.INVALID_ARGS
        assert "text" in r.error

    async def test_bad_json_rejected(self) -> None:
        reg = _make_registry()
        r = await reg.execute("echo", "{oops")
        assert not r.ok and r.error_code == ToolErrorCode.INVALID_ARGS

    async def test_non_object_args_rejected(self) -> None:
        reg = _make_registry()
        r = await reg.execute("echo", "[1,2]")  # type: ignore[arg-type]
        assert not r.ok and r.error_code == ToolErrorCode.INVALID_ARGS

    async def test_unknown_tool(self) -> None:
        r = await registry.execute("nope", {})
        assert not r.ok and r.error_code == ToolErrorCode.INVALID_ARGS
        assert "未知工具" in r.error

    async def test_timeout(self) -> None:
        async def slow(_: EchoArgs) -> str:
            await asyncio.sleep(5)
            return "never"

        reg = ToolRegistry()
        reg.register(
            ToolSpec(
                name="slow",
                description="慢",
                args_model=EchoArgs,
                executor=slow,
                timeout_seconds=0.05,
            )
        )
        r = await reg.execute("slow", {"text": "x"})
        assert not r.ok
        assert r.error_code == ToolErrorCode.TIMEOUT

    async def test_timeout_not_retried(self) -> None:
        calls = 0

        async def slow(_: EchoArgs) -> str:
            nonlocal calls
            calls += 1
            await asyncio.sleep(5)
            return "never"

        reg = ToolRegistry()
        reg.register(
            ToolSpec(
                name="slow",
                description="慢",
                args_model=EchoArgs,
                executor=slow,
                timeout_seconds=0.05,
                max_retries=3,
            )
        )
        await reg.execute("slow", {"text": "x"})
        assert calls == 1  # 超时不重试，否则用户白等

    async def test_retry_on_retryable_failure(self) -> None:
        calls = 0

        async def flaky(_: EchoArgs) -> str:
            nonlocal calls
            calls += 1
            if calls < 3:
                raise ToolFailure("暂时失败", code=ToolErrorCode.NETWORK, retryable=True)
            return "ok"

        reg = ToolRegistry()
        reg.register(
            ToolSpec(
                name="flaky",
                description="不稳",
                args_model=EchoArgs,
                executor=flaky,
                max_retries=2,
            )
        )
        r = await reg.execute("flaky", {"text": "x"})
        assert r.ok and r.data == "ok"
        assert r.attempts == 3

    async def test_non_retryable_failure_stops_immediately(self) -> None:
        calls = 0

        async def broken(_: EchoArgs) -> str:
            nonlocal calls
            calls += 1
            raise ToolFailure("永久失败", code=ToolErrorCode.NOT_FOUND, retryable=False)

        reg = ToolRegistry()
        reg.register(
            ToolSpec(
                name="broken",
                description="坏",
                args_model=EchoArgs,
                executor=broken,
                max_retries=3,
            )
        )
        r = await reg.execute("broken", {"text": "x"})
        assert not r.ok and calls == 1

    async def test_unexpected_exception_becomes_result(self) -> None:
        async def boom(_: EchoArgs) -> str:
            raise RuntimeError("炸了")

        reg = ToolRegistry()
        reg.register(
            ToolSpec(name="boom", description="炸", args_model=EchoArgs, executor=boom)
        )
        r = await reg.execute("boom", {"text": "x"})
        assert not r.ok
        assert r.error_code == ToolErrorCode.INTERNAL
        assert "RuntimeError" in r.error

    async def test_result_truncation(self) -> None:
        async def big(_: EchoArgs) -> str:
            return "x" * 500

        reg = ToolRegistry()
        reg.register(
            ToolSpec(
                name="big",
                description="大",
                args_model=EchoArgs,
                executor=big,
                max_result_chars=100,
            )
        )
        r = await reg.execute("big", {"text": "x"})
        assert r.ok and r.truncated
        assert len(r.data) < 500


class TestToolResultRendering:
    def test_to_text_failure_includes_code(self) -> None:
        from app.tools.registry import ToolResult

        r = ToolResult(ok=False, error="boom", error_code=ToolErrorCode.TIMEOUT)
        text = r.to_text()
        assert "timeout" in text and "boom" in text

    def test_to_text_success_renders_json(self) -> None:
        from app.tools.registry import ToolResult

        r = ToolResult(ok=True, data={"a": 1})
        assert '"a": 1' in r.to_text()

    def test_truncate_keeps_head_and_tail(self) -> None:
        text = "HEAD" + "x" * 1000 + "TAIL"
        out, truncated = truncate_text(text, max_chars=100)
        assert truncated
        assert out.startswith("HEAD")
        assert out.endswith("TAIL")
        assert "已截断" in out


class TestGithubChangelogFollow:
    """github_releases 自动跟进 changelog 的纯逻辑部分（不触网）。

    真实问题：release body 只有一句「详见 changelog」+ 链接，
    变更清单全在链接里。工具必须自己跟进，否则证据永远停在版本号层面。
    """

    def test_picks_changelog_link_over_spec_homepage(self) -> None:
        from app.tools.github_ext import _pick_changelog_links

        links = [
            "https://modelcontextprotocol.io/specification/2026-07-28",
            "https://modelcontextprotocol.io/specification/2026-07-28/changelog",
        ]
        picked = _pick_changelog_links(links)
        assert picked == ["https://modelcontextprotocol.io/specification/2026-07-28/changelog"]

    def test_falls_back_to_first_link_when_none_looks_like_changelog(self) -> None:
        from app.tools.github_ext import _pick_changelog_links

        links = ["https://example.com/spec", "https://example.com/about"]
        assert _pick_changelog_links(links) == ["https://example.com/spec"]

    def test_prefers_release_notes_and_markdown(self) -> None:
        from app.tools.github_ext import _pick_changelog_links

        links = [
            "https://ex.com/spec",
            "https://ex.com/CHANGELOG.md",
            "https://ex.com/release-notes",
        ]
        picked = _pick_changelog_links(links)
        assert picked[0] == "https://ex.com/CHANGELOG.md"
        assert "https://ex.com/release-notes" in picked
        assert "https://ex.com/spec" not in picked

    def test_clean_strips_site_boilerplate(self) -> None:
        from app.tools.github_ext import _clean_changelog

        raw = (
            "Documentation Index Fetch the complete documentation index at:/llms.txt "
            "Use this file to discover all available pages before exploring further. "
            "Skip to main content Assistant Responses are generated using AI and may "
            "contain mistakes. Major changes: 新增了 X 能力。"
        )
        out = _clean_changelog(raw)
        assert out.startswith("Major changes"), out
        assert "Documentation Index" not in out
        assert "may contain mistakes" not in out

    def test_clean_strips_embedded_docs_config_json(self) -> None:
        from app.tools.github_ext import _clean_changelog

        raw = "真正的内容在这里。\n{\"docsConfig\":{\"theme\":\"mint\"}}"
        assert _clean_changelog(raw) == "真正的内容在这里。"

    def test_clean_strips_helpful_footer(self) -> None:
        from app.tools.github_ext import _clean_changelog

        raw = "变更清单正文。Was this page helpful? Yes No"
        assert _clean_changelog(raw) == "变更清单正文。"

    async def test_placeholder_draft_changelog_treated_as_empty(self) -> None:
        """draft changelog 只有一句占位文案时，必须返回空串而不是伪证据。"""
        from app.tools.github_ext import _follow_changelog

        cache: dict[str, str] = {
            "https://ex.com/draft/changelog": (
                "Changes since the most recent release will accumulate here."
            )
        }
        out = await _follow_changelog(
            ["https://ex.com/draft/changelog"], cache=cache
        )
        assert out == "", "占位页不该被当成变更清单沉淀"

    async def test_real_changelog_is_returned(self) -> None:
        from app.tools.github_ext import _follow_changelog

        body = "Major changes " + "新增了很长的变更条目。" * 60
        cache = {"https://ex.com/changelog": body}
        out = await _follow_changelog(["https://ex.com/changelog"], cache=cache)
        assert "Major changes" in out
        assert len(out) > 400

    def test_follow_links_default_on(self) -> None:
        """默认必须开启跟进 —— 关掉就等于回到「只有版本号」的旧行为。"""
        from app.tools.github_ext import GithubReleasesArgs

        assert GithubReleasesArgs(repo="a/b").follow_links is True


class TestGithubTokenPlumbing:
    """GITHUB_TOKEN 必须真的能传到请求头。

    真实 bug：.env 里的值只会被 pydantic 读进 Settings，
    **不会**写进 os.environ，而工具层只查 os.environ → 配了也等于没配。
    """

    def test_token_from_settings_is_used(self, monkeypatch) -> None:
        import app.tools.github_ext as ghe

        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.setattr(ghe, "_settings_token", lambda: "ghp_from_env_file")
        assert ghe._headers()["Authorization"] == "Bearer ghp_from_env_file"

    def test_env_var_wins_over_settings(self, monkeypatch) -> None:
        import app.tools.github_ext as ghe

        monkeypatch.setenv("GITHUB_TOKEN", "ghp_from_environ")
        monkeypatch.setattr(ghe, "_settings_token", lambda: "ghp_from_env_file")
        assert ghe._headers()["Authorization"] == "Bearer ghp_from_environ"

    def test_no_token_means_no_auth_header(self, monkeypatch) -> None:
        import app.tools.github_ext as ghe

        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.setattr(ghe, "_settings_token", lambda: "")
        assert "Authorization" not in ghe._headers()


class TestChangelogTemplateLearning:
    """从「带链接的 release」学 URL 模板，供「无链接的 release」使用。

    真实场景：MCP 的 2025-06-18 body 里有
    ``.../specification/2025-06-18/changelog``，
    但 2025-03-26 的 body **一个链接都没有**（只有一句 release 说明）。
    两者同一套路径规则，学模板就能补上 —— 而仓库里并没有 CHANGELOG.md。
    """

    def test_learns_template_from_sibling_release(self) -> None:
        from app.tools.github_ext import _apply_template, _learn_changelog_template

        rels = [
            {
                "tag_name": "2026-07-28",
                "body": "see [changelog](https://ex.io/specification/2026-07-28/changelog)",
            },
            {"tag_name": "2025-03-26", "body": "no links here"},
        ]
        tpl = _learn_changelog_template(rels)
        assert tpl == "https://ex.io/specification/{tag}/changelog"
        assert (
            _apply_template(tpl, "2025-03-26")
            == "https://ex.io/specification/2025-03-26/changelog"
        )

    def test_no_template_without_changelog_link(self) -> None:
        from app.tools.github_ext import _learn_changelog_template

        rels = [{"tag_name": "v1", "body": "see [site](https://ex.io/spec)"}]
        assert _learn_changelog_template(rels) == ""

    def test_no_template_when_tag_not_a_path_segment(self) -> None:
        """tag 必须作为独立路径段出现，否则替换会误伤别的 URL。"""
        from app.tools.github_ext import _learn_changelog_template

        rels = [
            {"tag_name": "v1", "body": "see [cl](https://ex.io/changelog-v1-old)"}
        ]
        assert _learn_changelog_template(rels) == ""

    def test_empty_inputs_are_safe(self) -> None:
        from app.tools.github_ext import _apply_template, _learn_changelog_template

        assert _learn_changelog_template([]) == ""
        assert _apply_template("", "v1") == ""
        assert _apply_template("https://x/{tag}/c", "") == ""


class TestBigFileHandling:
    """大文件必须能读到正文，而不是只拿到目录。

    真实事故：Kubernetes 的 CHANGELOG-1.31.md 有 46 万字，
    前 15k 是自动生成的目录（几千行锚点链接）。
    ``github_file`` 原本只保留前 N 字 → 读到的全是目录，
    「读了 CHANGELOG 却查不到任何废弃条目」，Verifier 只能判证据不足。
    """

    def test_strips_generated_toc(self) -> None:
        from app.tools.github_ext import _strip_generated_toc

        text = (
            "<!-- BEGIN MUNGE: GENERATED_TOC -->\n"
            "- [v1.31.14](#v13114)\n- [Downloads](#downloads)\n"
            "<!-- END MUNGE: GENERATED_TOC -->\n"
            "# v1.31.14\n\n## Deprecated\n- 移除了某 API\n"
        )
        out = _strip_generated_toc(text)
        assert "GENERATED_TOC" not in out
        assert "v1.31.14](#v13114)" not in out
        assert "## Deprecated" in out

    def test_keeps_body_markers_deep_in_file(self) -> None:
        """正文中段出现的目录标记不该被误删（只剥文件前部的目录）。"""
        from app.tools.github_ext import _strip_generated_toc

        filler = "正文内容\n" * 500
        text = filler + "<!-- BEGIN MUNGE: GENERATED_TOC -->x<!-- END MUNGE: GENERATED_TOC -->"
        assert _strip_generated_toc(text) == text

    def test_smart_truncate_keeps_head_and_tail(self) -> None:
        from app.tools.github_ext import _smart_truncate

        text = "HEAD\n" + "x" * 5000 + "\nTAIL"
        out = _smart_truncate(text, 500)
        assert out.startswith("HEAD")
        assert out.endswith("TAIL")
        assert "已省略" in out
        assert len(out) < 1000

    def test_smart_truncate_noop_when_short(self) -> None:
        from app.tools.github_ext import _smart_truncate

        assert _smart_truncate("短文本", 500) == "短文本"

    def test_focus_excerpts_finds_keyword(self) -> None:
        from app.tools.github_ext import _focus_excerpts

        text = "开头废话\n" * 100 + "## Deprecated\n- 移除了 v1beta1 API\n" + "尾部\n" * 100
        out = _focus_excerpts(text, "Deprecated", 3000)
        assert "Deprecated" in out
        assert "移除了 v1beta1 API" in out
        assert "命中" in out

    def test_focus_excerpts_returns_empty_when_missing(self) -> None:
        """找不到关键词时返回空串，让调用方回退到头尾截断。"""
        from app.tools.github_ext import _focus_excerpts

        assert _focus_excerpts("完全没有关键词的正文", "Deprecated", 3000) == ""

    def test_focus_excerpts_respects_budget(self) -> None:
        from app.tools.github_ext import _focus_excerpts

        text = "Deprecated 条目\n" * 5000
        out = _focus_excerpts(text, "Deprecated", 1000)
        assert len(out) < 1500, f"超出预算：{len(out)}"

    def test_focus_args_schema_accepts_focus(self) -> None:
        from app.tools.github_ext import GithubFileArgs

        a = GithubFileArgs(repo="a/b", path="CHANGELOG.md", focus="Deprecated")
        assert a.focus == "Deprecated"
        assert GithubFileArgs(repo="a/b", path="x.md").focus == ""


class TestNotFoundSelfCorrection:
    """404 时要主动找出真实路径，而不是让模型反复猜。

    真实事故：模型猜 ``CHANGELOG-1.31.md``（实际在
    ``CHANGELOG/CHANGELOG-1.31.md``），失败后反复猜同一个错路径，
    连烧 9 次工具调用和 GitHub 配额。
    """

    async def test_finds_same_name_file_in_subdir(self) -> None:
        import app.tools.github_ext as ghe

        async def fake_fetch_json(url, *, timeout=20.0, headers=None):
            assert "git/trees" in url
            return (
                {
                    "tree": [
                        {"type": "blob", "path": "CHANGELOG/CHANGELOG-1.31.md"},
                        {"type": "blob", "path": "CHANGELOG/CHANGELOG-1.32.md"},
                        {"type": "blob", "path": "README.md"},
                    ]
                },
                200,
            )

        orig = ghe.fetch_json
        ghe.fetch_json = fake_fetch_json  # type: ignore[assignment]
        try:
            out = await ghe._find_file_path("kubernetes/kubernetes", "CHANGELOG-1.31.md")
            assert out == ["CHANGELOG/CHANGELOG-1.31.md"]
        finally:
            ghe.fetch_json = orig  # type: ignore[assignment]

    async def test_returns_empty_when_no_match(self) -> None:
        import app.tools.github_ext as ghe

        async def fake_fetch_json(url, *, timeout=20.0, headers=None):
            return ({"tree": [{"type": "blob", "path": "README.md"}]}, 200)

        orig = ghe.fetch_json
        ghe.fetch_json = fake_fetch_json  # type: ignore[assignment]
        try:
            assert await ghe._find_file_path("a/b", "NOPE.md") == []
        finally:
            ghe.fetch_json = orig  # type: ignore[assignment]

    async def test_tree_api_failure_is_swallowed(self) -> None:
        """纠正失败不能盖住原始 404 错误。"""
        import app.tools.github_ext as ghe

        async def boom(url, *, timeout=20.0, headers=None):
            raise RuntimeError("网络挂了")

        orig = ghe.fetch_json
        ghe.fetch_json = boom  # type: ignore[assignment]
        try:
            assert await ghe._find_file_path("a/b", "x.md") == []
        finally:
            ghe.fetch_json = orig  # type: ignore[assignment]

    async def test_read_file_reports_candidates_on_404(self) -> None:
        """404 的错误信息里要带上候选路径。"""
        import app.tools.github_ext as ghe
        from app.tools.registry import ToolErrorCode, ToolFailure

        async def fake_fetch_json(url, *, timeout=20.0, headers=None):
            if "git/trees" in url:
                return ({"tree": [{"type": "blob", "path": "CHANGELOG/CHANGELOG-1.31.md"}]}, 200)
            raise ToolFailure("页面不存在（404）", code=ToolErrorCode.NOT_FOUND)

        orig = ghe.fetch_json
        ghe.fetch_json = fake_fetch_json  # type: ignore[assignment]
        try:
            with pytest.raises(ToolFailure) as ei:
                await ghe._read_file("kubernetes/kubernetes", "CHANGELOG-1.31.md")
            msg = ei.value.message
            assert "CHANGELOG/CHANGELOG-1.31.md" in msg
            assert "请改用" in msg
        finally:
            ghe.fetch_json = orig  # type: ignore[assignment]


class TestRepoFallbackBudget:
    """仓库兜底查询必须有预算上限（匿名配额 60 次/小时）。

    真实事故：兜底逻辑 5 路径 × 2 ref × 10 release = 100 次请求，
    一次工具调用就把配额烧光，之后所有 GitHub 工具全部 403。
    """

    async def test_budget_exhaustion_stops_queries(self) -> None:
        from app.tools.github_ext import _changelog_from_repo
        from app.tools.registry import ToolErrorCode, ToolFailure

        calls = 0

        async def fake_read(repo: str, path: str, ref: str = "") -> str:
            nonlocal calls
            calls += 1
            raise ToolFailure("404", code=ToolErrorCode.NOT_FOUND)

        import app.tools.github_ext as ghe

        orig = ghe._read_file
        ghe._read_file = fake_read  # type: ignore[assignment]
        try:
            budget = [2]
            out = await _changelog_from_repo("a/b", "v1", cache={}, budget=budget)
            assert out == ""
            assert calls <= 2, f"超出预算：发了 {calls} 次请求"
            assert budget[0] == 0
        finally:
            ghe._read_file = orig  # type: ignore[assignment]

    async def test_zero_budget_does_nothing(self) -> None:
        from app.tools.github_ext import _changelog_from_repo

        calls = 0

        async def fake_read(repo: str, path: str, ref: str = "") -> str:
            nonlocal calls
            calls += 1
            return "x"

        import app.tools.github_ext as ghe

        orig = ghe._read_file
        ghe._read_file = fake_read  # type: ignore[assignment]
        try:
            out = await _changelog_from_repo("a/b", "v1", cache={}, budget=[0])
            assert out == "" and calls == 0
        finally:
            ghe._read_file = orig  # type: ignore[assignment]


class TestHttpCacheAndFastFail:
    """抓取层：同 URL 只真抓一次；连不上的域名不做无意义重试。"""

    @pytest.fixture(autouse=True)
    def _clean_cache(self):
        import app.tools._http as http_mod

        http_mod.cache_clear()
        yield
        http_mod.cache_clear()

    def _patch_client(self, monkeypatch: pytest.MonkeyPatch, *, exc: Exception | None = None):
        import app.tools._http as http_mod

        calls = {"n": 0}

        class _Resp:
            status_code = 200
            url = "https://example.com/x"
            content = b"<html><body>hello world</body></html>"
            encoding = "utf-8"

        class _Client:
            def __init__(self, **kwargs):  # noqa: ANN003
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, headers=None, follow_redirects=False):  # noqa: ANN001
                calls["n"] += 1
                if exc is not None:
                    raise exc
                return _Resp()

        monkeypatch.setattr(http_mod.httpx, "AsyncClient", _Client)
        return calls

    async def test_same_url_hits_network_once(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.tools._http import fetch

        calls = self._patch_client(monkeypatch)
        first = await fetch("https://example.com/x")
        second = await fetch("https://example.com/x")

        assert calls["n"] == 1, "同 URL 第二次应命中缓存"
        assert first == second
        assert "hello world" in first[0]

    async def test_cache_can_be_bypassed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.tools._http import fetch

        calls = self._patch_client(monkeypatch)
        await fetch("https://example.com/x")
        await fetch("https://example.com/x", use_cache=False)
        assert calls["n"] == 2

    async def test_connect_timeout_is_not_retried(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """连接超时说明域名不可达，重试只是再等一个超时。

        注意：URL 必须用可解析的域名。用 ``unreachable.example`` 这类
        不存在的域名会在 ``assert_safe_url`` 的 DNS 校验阶段就失败，
        抛出 NETWORK 而不是我们想测的 TIMEOUT（SSRF 防护先拦住了）。
        """
        import httpx

        from app.tools._http import fetch
        from app.tools.registry import ToolFailure

        self._patch_client(monkeypatch, exc=httpx.ConnectTimeout("boom"))
        with pytest.raises(ToolFailure) as ei:
            await fetch("https://example.com/x")
        assert ei.value.code == "timeout"
        assert ei.value.retryable is False

    async def test_read_timeout_still_retryable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import httpx

        from app.tools._http import fetch
        from app.tools.registry import ToolFailure

        self._patch_client(monkeypatch, exc=httpx.ReadTimeout("slow"))
        with pytest.raises(ToolFailure) as ei:
            await fetch("https://example.com/x")
        assert ei.value.retryable is True
