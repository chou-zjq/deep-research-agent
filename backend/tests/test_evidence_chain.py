"""端到端回归：模拟 MCP 仓库的真实响应，验证「版本演进」类问题的证据链。

为什么需要这个测试：真实链路依赖 GitHub API（匿名 60 次/小时），
跑几次就把配额打光，无法在 CI 里反复验证。这里把 HTTP 层替换成
从真实响应裁剪下来的样本，覆盖已知的全部坑：

1. release body 只给 changelog 链接（2025-06-18）
2. release body 完全没链接（2025-03-26）→ 必须靠模板推导
3. 首个版本没有 changelog（2024-11-05）→ 必须标注为正常现象
4. draft changelog 只有占位文案 → 必须判为空而不是伪证据
5. changelog 页面有文档站样板与内嵌 JSON → 必须清洗

断言到「Verifier 能看到什么」这一层，而不只是「工具返回了什么」——
因为历史上真正出问题的一直是前者。
"""

from __future__ import annotations

import pytest

from app.agent.models import Plan, ResearchTask

# 真实响应裁剪：MCP 仓库的 release 列表（去掉无关字段）
_RELEASES = [
    {
        "tag_name": "2025-06-18",
        "name": "2025-06-18",
        "published_at": "2025-06-18T00:00:00Z",
        "prerelease": False,
        "html_url": "https://github.com/mcp/mcp/releases/tag/2025-06-18",
        "body": (
            "This release marks the initial 2025-06-18 revision.\n\n"
            "For a detailed overview of changes, see "
            "[2025-06-18 changelog](https://docs.example/spec/2025-06-18/changelog)."
        ),
    },
    {
        "tag_name": "2025-03-26",
        "name": "2025-03-26",
        "published_at": "2025-03-26T00:00:00Z",
        "prerelease": False,
        "html_url": "https://github.com/mcp/mcp/releases/tag/2025-03-26",
        # 关键：一个链接都没有
        "body": "This release marks the initial 2025-03-26 revision of the protocol.",
    },
    {
        "tag_name": "2024-11-05",
        "name": "2024-11-05",
        "published_at": "2024-11-05T00:00:00Z",
        "prerelease": False,
        "html_url": "https://github.com/mcp/mcp/releases/tag/2024-11-05",
        "body": "This release marks the initial 2024-11-05 revision.",
    },
]

_BOILERPLATE = (
    "Documentation Index Fetch the complete documentation index at:/llms.txt "
    "Use this file to discover all available pages before exploring further. "
    "Skip to main content Assistant Responses are generated using AI and may "
    "contain mistakes. "
)


def _changelog_page(version: str, body: str) -> str:
    return (
        f"<html><head><title>Changes {version}</title></head><body><main>"
        f"{_BOILERPLATE}"
        f"{body}"
        f'</main><script>var c={{"docsConfig":{{"theme":"mint"}}}};</script>'
        f"</body></html>"
    )


class _FakeFetch:
    """按 URL 路由的假抓取层。"""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.json_calls: list[str] = []

    async def fetch(self, url: str, *, timeout: float = 20.0, headers=None, **kw):
        from app.tools.registry import ToolErrorCode, ToolFailure

        self.calls.append(url)
        if "2025-06-18/changelog" in url:
            return (
                _changelog_page(
                    "2025-06-18",
                    "Major changes Remove support for JSON-RPC batching (PR #416). "
                    "Add support for structured tool output (PR #371). "
                    "Classify servers as OAuth Resource Servers. " * 6,
                ),
                200,
                url,
            )
        if "2025-03-26/changelog" in url:
            return (
                _changelog_page(
                    "2025-03-26",
                    "Major changes Added authorization framework based on OAuth 2.1 "
                    "(PR #133). Replaced HTTP+SSE transport with Streamable HTTP "
                    "(PR #206). Added JSON-RPC batching support (PR #228). " * 6,
                ),
                200,
                url,
            )
        if "draft/changelog" in url:
            # 占位页：只有一句话
            return (
                _changelog_page(
                    "draft", "Changes since the most recent release will accumulate here."
                ),
                200,
                url,
            )
        raise ToolFailure(f"页面不存在（404）：{url}", code=ToolErrorCode.NOT_FOUND)

    async def fetch_json(self, url: str, *, timeout: float = 20.0, headers=None):
        from app.tools.registry import ToolErrorCode, ToolFailure

        self.json_calls.append(url)
        if "/releases" in url:
            return _RELEASES, 200
        raise ToolFailure(f"页面不存在（404）：{url}", code=ToolErrorCode.NOT_FOUND)


@pytest.fixture
def fake_http(monkeypatch):
    fake = _FakeFetch()
    import app.tools._http as http_mod
    import app.tools.github_ext as ghe

    monkeypatch.setattr(http_mod, "fetch", fake.fetch)
    monkeypatch.setattr(http_mod, "fetch_json", fake.fetch_json)
    monkeypatch.setattr(ghe, "fetch_json", fake.fetch_json)
    return fake


class TestVersionEvolutionChain:
    async def test_releases_tool_gets_all_changelogs(self, fake_http) -> None:
        from app.tools.github_ext import GithubReleasesArgs, _releases

        data = await _releases(GithubReleasesArgs(repo="mcp/mcp", limit=10))
        by_tag = {r["tag"]: r for r in data["releases"]}

        # 2025-06-18：body 里有链接，直接跟进
        assert by_tag["2025-06-18"]["changelog_status"] == "found_in_body_links"
        assert "JSON-RPC batching" in by_tag["2025-06-18"]["changelog"]

        # 2025-03-26：body 无链接 → 靠同批 release 学到的模板推导出来
        assert by_tag["2025-03-26"]["changelog_status"] == "found_via_template"
        assert "OAuth 2.1" in by_tag["2025-03-26"]["changelog"]

        # 2024-11-05：首个版本，确实没有 changelog → 明确标注
        assert by_tag["2024-11-05"]["changelog_status"] == "absent_initial_revision"
        assert by_tag["2024-11-05"]["changelog"] == ""

    async def test_changelog_is_cleaned(self, fake_http) -> None:
        from app.tools.github_ext import GithubReleasesArgs, _releases

        data = await _releases(GithubReleasesArgs(repo="mcp/mcp", limit=10))
        cl = {r["tag"]: r["changelog"] for r in data["releases"]}
        for tag in ("2025-06-18", "2025-03-26"):
            assert "Documentation Index" not in cl[tag], f"{tag} 样板未清理"
            assert "may contain mistakes" not in cl[tag], f"{tag} 免责声明未清理"
            assert "docsConfig" not in cl[tag], f"{tag} 内嵌 JSON 未清理"
            # 正文紧跟「【原文 URL】」标记之后
            body = cl[tag].split("\n", 1)[-1]
            assert body.startswith("Major changes"), f"{tag} 开头不是正文：{body[:40]}"

    async def test_evidence_includes_changelog_and_initial_note(self, fake_http) -> None:
        """证据正文里要能看出「哪个版本有变更清单、哪个是首版没有」。"""
        from app.agent.researcher import _evidence_from_tool_result
        from app.tools.github_ext import GithubReleasesArgs, _releases

        data = await _releases(GithubReleasesArgs(repo="mcp/mcp", limit=10))
        ev = _evidence_from_tool_result(
            name="github_releases",
            args={"repo": "mcp/mcp"},
            data=data,
            task_id="T1",
            existing_ids=set(),
            seen_urls=set(),
            collected=[],
            query_terms={"mcp", "协议", "版本"},
            dropped=[],
        )
        text = "\n".join(e.content for e in ev)
        assert "OAuth 2.1" in text, "2025-03-26 的 changelog 未进证据"
        assert "JSON-RPC batching" in text, "2025-06-18 的 changelog 未进证据"
        assert "首个发布版本" in text, "首版无 changelog 的说明缺失"

    async def test_verifier_sees_the_changelogs(self, fake_http) -> None:
        """最关键的一层：Verifier 的展示窗口里必须能看到两个 changelog。

        历史上出问题的正是这一层 —— 证据在库里，但被排序挤出了 max_items。
        """
        from app.agent.researcher import _evidence_from_tool_result
        from app.agent.verifier import evidence_brief
        from app.tools.github_ext import GithubReleasesArgs, _releases

        data = await _releases(GithubReleasesArgs(repo="mcp/mcp", limit=10))
        ev = _evidence_from_tool_result(
            name="github_releases",
            args={"repo": "mcp/mcp"},
            data=data,
            task_id="T1",
            existing_ids=set(),
            seen_urls=set(),
            collected=[],
            query_terms={"mcp", "协议", "版本"},
            dropped=[],
        )
        brief = evidence_brief(ev, max_items=5)
        assert "OAuth 2.1" in brief, "2025-03-26 changelog 未出现在 Verifier 视野"
        assert "JSON-RPC batching" in brief, "2025-06-18 changelog 未出现在 Verifier 视野"

    async def test_draft_placeholder_not_used(self, fake_http) -> None:
        """draft 占位页不能变成证据（否则 Verifier 以为读过了）。"""
        from app.tools.github_ext import _follow_changelog

        out = await _follow_changelog(
            ["https://docs.example/spec/draft/changelog"], cache={}
        )
        assert out == ""


class TestVerifierBaseline:
    """Verifier 必须以用户问题为基准，不能被超范围计划任务带偏。"""

    def test_prompt_states_question_is_the_baseline(self) -> None:
        import inspect

        from app.agent import verifier

        src = inspect.getsource(verifier.verify)
        assert "判断基准" in src
        assert "可能包含超出问题范围" in src

    def test_system_prompt_explains_initial_revision(self) -> None:
        from app.agent.verifier import SYSTEM

        assert "首个发布版本本来就没有 changelog" in SYSTEM

    def test_system_prompt_explains_truncation_note(self) -> None:
        from app.agent.verifier import SYSTEM

        assert "展示配额" in SYSTEM
        assert "不是数据缺失" in SYSTEM


class TestLooksSimpleGuardsLoop:
    """``looks_simple`` 判错会静默关掉整个回环，必须锁死行为。"""

    @pytest.mark.parametrize(
        "question",
        [
            "MCP（Model Context Protocol）从发布至今经历了哪些协议版本演进？每个版本的关键变更分别是什么？",
            "对比 LangGraph 与 CrewAI 在状态管理上的差异",
            "为什么 RAG 系统会产生幻觉？如何缓解？",
        ],
    )
    def test_complex_question_allows_loop(self, question: str) -> None:
        from app.agent.models import VerificationResult
        from app.agent.planner import looks_simple
        from app.agent.research_graph import effective_rounds
        from app.agent.verifier import should_loop

        assert looks_simple(question) is False
        rounds = effective_rounds(question, requested=3)
        assert rounds >= 2
        v = VerificationResult(
            sufficient=False, confidence=0.9, follow_up_questions=["补一手来源"]
        )
        assert should_loop(v, round_index=0, max_rounds=rounds) is True

    def test_simple_fact_question_skips_loop(self) -> None:
        from app.agent.planner import looks_simple
        from app.agent.research_graph import effective_rounds

        assert looks_simple("什么是 MCP") is True
        assert effective_rounds("什么是 MCP", requested=3) == 1

    def test_loop_appends_tasks_with_primary_source_tools(self) -> None:
        """回环补证任务必须带 github 工具，否则缺口补不上。"""
        import inspect

        from app.agent import research_graph

        src = inspect.getsource(research_graph.build_research_graph)
        assert "github_releases" in src and "github_file" in src


class TestPlanScopeDiscipline:
    def test_planner_prompt_forbids_scope_creep(self) -> None:
        from app.agent.planner import SYSTEM

        assert "范围纪律" in SYSTEM
        assert "不要自行扩大研究范围" in SYSTEM


class TestVerifierEvidenceThreshold:
    async def test_snippets_only_is_insufficient(self) -> None:
        from app.agent.models import Evidence
        from app.agent.verifier import verify

        plan = Plan(
            objective="o",
            tasks=[ResearchTask(id="T1", question="问题一是什么")],
        )
        ev = [
            Evidence(
                id=f"S{i}", title="t", url=f"https://x{i}.com",
                content="摘要", source_type="search_result", relevance=0.5,
            )
            for i in range(30)
        ]
        result = await verify(
            question="q", plan=plan, evidence=ev, client=None  # type: ignore[arg-type]
        )
        assert result.sufficient is False
        assert "实质证据" in result.missing[0]


class TestReportLanguage:
    """报告语言必须跟随**用户提问**的语言，不是证据的语言。

    真实事故（评测 sf_03）：中文提问「SQLite 的 WAL 模式是什么，解决什么问题？」，
    证据全是英文官方文档，报告就整篇写成英文（中文占比仅 3.4%）。
    用户拿到的是一份不是自己语言的报告，中文关键词评测指标也随之失真
    （corr 0.33，其实内容全对）。
    """

    def test_detects_chinese_question(self) -> None:
        from app.agent.reporter import detect_language

        assert detect_language("SQLite 的 WAL 模式是什么，解决什么问题？") == "zh"

    def test_detects_english_question(self) -> None:
        from app.agent.reporter import detect_language

        assert detect_language("What is the WAL mode in SQLite?") == "en"

    def test_short_chinese_question_with_english_product_names(self) -> None:
        """短中文问句里英文产品名会稀释中文占比，不能因此误判成英文。"""
        from app.agent.reporter import detect_language

        assert detect_language("比较 LangGraph 和 CrewAI") == "zh"
        assert detect_language("LangGraph vs CrewAI benchmark") == "en"

    def test_empty_defaults_to_chinese(self) -> None:
        from app.agent.reporter import detect_language

        assert detect_language("") == "zh"

    def test_zh_prompt_mandates_chinese_output(self) -> None:
        from app.agent.reporter import _system_prompt

        sp = _system_prompt(output_form="table", depth="standard", compare_axes=[], language="zh")
        assert "全文必须用中文撰写" in sp
        assert "即使证据原文是英文，也要翻译成中文再写" in sp

    def test_en_prompt_mandates_english_output(self) -> None:
        from app.agent.reporter import _system_prompt

        sp = _system_prompt(output_form="table", depth="standard", compare_axes=[], language="en")
        assert "全文用英文撰写" in sp

    async def test_write_report_passes_question_language(self) -> None:
        """端到端：中文问题 → system prompt 里带中文要求。"""
        captured: list[str] = []

        class _Client:
            async def complete_structured(self, messages, schema, **kw):
                captured.append(messages[0]["content"])
                return {
                    "title": "测试",
                    "blocks": [
                        {"type": "heading", "level": 1, "text": "结论"},
                        {"type": "paragraph", "text": "内容。", "source_refs": ["S1"]},
                    ],
                }

        from app.agent.models import Evidence, VerificationResult
        from app.agent.reporter import write_report

        ev = [
            Evidence(
                id="S1", title="t", url="https://a.com",
                content="英文原文 " * 100, source_type="webpage", relevance=0.9,
            )
        ]
        await write_report(
            question="SQLite 的 WAL 模式是什么？",
            plan=Plan(objective="o", tasks=[ResearchTask(id="T1", question="这是一个子问题")]),
            evidence=ev,
            verification=VerificationResult(sufficient=True, confidence=0.9),
            client=_Client(),  # type: ignore[arg-type]
        )
        assert "全文必须用中文撰写" in captured[0]


class TestReportHonesty:
    """证据不足时，报告必须如实交代缺口，不能假装已回答。"""

    async def test_missing_items_are_passed_to_reporter(self) -> None:
        """Verifier 的 missing 列表必须进入 Reporter 的 prompt。

        否则模型会照「写完整报告」的惯性输出，
        读者看不出哪些是硬结论、哪些其实没查到。
        """
        captured: list[str] = []

        class _Client:
            async def complete_structured(self, messages, schema, **kw):
                captured.append(messages[-1]["content"])
                # 返回一份最小合法报告，避免走兜底路径
                return {
                    "title": "测试报告",
                    "blocks": [
                        {"type": "heading", "level": 1, "text": "结论"},
                        {
                            "type": "paragraph",
                            "text": "已知结论。",
                            "source_refs": ["S1"],
                        },
                    ],
                }

        from app.agent.models import Evidence, VerificationResult
        from app.agent.reporter import write_report

        ev = [
            Evidence(
                id="S1", title="来源一", url="https://a.com",
                content="内容" * 100, source_type="webpage", relevance=0.9,
            )
        ]
        verification = VerificationResult(
            sufficient=False,
            confidence=0.4,
            missing=["2024-11-05 版本的变更清单", "各客户端支持情况"],
            reason="两个版本缺少一手记录",
        )
        await write_report(
            question="q",
            plan=Plan(objective="o", tasks=[ResearchTask(id="T1", question="这是一个子问题")]),
            evidence=ev,
            verification=verification,
            client=_Client(),  # type: ignore[arg-type]
        )
        prompt = captured[0]
        assert "未覆盖的方面" in prompt
        assert "2024-11-05 版本的变更清单" in prompt
        assert "各客户端支持情况" in prompt
        assert "不要假装已回答" in prompt

    async def test_sufficient_verification_has_no_gap_section(self) -> None:
        captured: list[str] = []

        class _Client:
            async def complete_structured(self, messages, schema, **kw):
                captured.append(messages[-1]["content"])
                return {
                    "title": "测试报告",
                    "blocks": [
                        {"type": "heading", "level": 1, "text": "结论"},
                        {"type": "paragraph", "text": "结论。", "source_refs": ["S1"]},
                    ],
                }

        from app.agent.models import Evidence, VerificationResult
        from app.agent.reporter import write_report

        ev = [
            Evidence(
                id="S1", title="t", url="https://a.com",
                content="内容" * 100, source_type="webpage", relevance=0.9,
            )
        ]
        await write_report(
            question="q",
            plan=Plan(objective="o", tasks=[ResearchTask(id="T1", question="这是一个子问题")]),
            evidence=ev,
            verification=VerificationResult(sufficient=True, confidence=0.9, missing=[]),
            client=_Client(),  # type: ignore[arg-type]
        )
        assert "未覆盖的方面" not in captured[0]
