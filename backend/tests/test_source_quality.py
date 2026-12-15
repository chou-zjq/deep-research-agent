"""P0/P1/P2 优化的回归测试。

覆盖：
- 来源可信度分级（域名分档、垃圾站过滤）
- 相关度计算（域名权重 + 词命中 + 是否读正文）
- 证据质量门槛（垃圾站/低相关度不进证据池）
- Verifier 按「实质证据」计数（不被摘要噪音污染）
- 新增 GitHub releases / file 工具的参数校验
"""

from __future__ import annotations

import pytest

from app.agent.source_quality import (
    TIER_BASE_RELEVANCE,
    classify_domain,
    compute_relevance,
    is_acceptable,
    query_terms_of,
    tier_label,
)


class TestDomainClassification:
    @pytest.mark.parametrize(
        "domain",
        [
            "modelcontextprotocol.io",
            "github.com",
            "docs.python.org",
            "arxiv.org",
            "langchain.com",
            "pypi.org",
        ],
    )
    def test_high_trust(self, domain: str) -> None:
        assert classify_domain(domain) == "high"

    @pytest.mark.parametrize(
        "domain",
        ["zhihu.com", "blog.csdn.net", "stackoverflow.com", "juejin.cn", "runoob.com"],
    )
    def test_medium_trust(self, domain: str) -> None:
        assert classify_domain(domain) == "medium"

    @pytest.mark.parametrize(
        "domain", ["baike.baidu.com", "wikipedia.org", "mcpworld.com"]
    )
    def test_low_trust(self, domain: str) -> None:
        assert classify_domain(domain) == "low"

    @pytest.mark.parametrize(
        "domain",
        ["iciba.com", "tesla.cn", "bilibili.com", "taobao.com", "weibo.com"],
    )
    def test_junk_rejected(self, domain: str) -> None:
        assert classify_domain(domain) == "junk"
        assert not is_acceptable("junk")

    def test_csdn_download_is_junk_not_medium(self) -> None:
        """csdn.net 是 medium，但 /download 是下载站 → 必须判 junk。

        顺序错了会被 medium 抢走（junk 必须先判）。
        """
        assert classify_domain("blog.csdn.net", "https://blog.csdn.net/download/x") == "junk"

    def test_unknown_domain_defaults_medium(self) -> None:
        assert classify_domain("some-unknown-blog.example") == "medium"

    def test_tier_labels(self) -> None:
        assert tier_label("high") == "高可信"
        assert tier_label("junk") == "无关"


class TestRelevance:
    def test_high_domain_beats_low_domain(self) -> None:
        hi = compute_relevance(
            domain="docs.python.org", url="", title="x", snippet="y",
            query_terms={"x"}, read_content=False,
        )
        lo = compute_relevance(
            domain="baike.baidu.com", url="", title="x", snippet="y",
            query_terms={"x"}, read_content=False,
        )
        assert hi > lo

    def test_reading_content_raises_score(self) -> None:
        kwargs = dict(
            domain="zhihu.com", url="", title="关于 LangGraph", snippet="LangGraph 介绍",
            query_terms={"langgraph"},
        )
        without = compute_relevance(**kwargs, read_content=False)
        with_read = compute_relevance(**kwargs, read_content=True)
        assert with_read > without

    def test_term_hits_raise_score(self) -> None:
        base = dict(domain="zhihu.com", url="", read_content=False, query_terms={"langgraph"})
        hit = compute_relevance(title="LangGraph 详解", snippet="", **base)
        miss = compute_relevance(title="完全无关的内容", snippet="", **base)
        assert hit > miss

    def test_score_bounded(self) -> None:
        score = compute_relevance(
            domain="github.com", url="", title="x", snippet="x",
            query_terms={"x"}, read_content=True,
        )
        assert 0.0 <= score <= 1.0

    def test_junk_has_zero_base(self) -> None:
        assert TIER_BASE_RELEVANCE["junk"] == 0.0


class TestQueryTerms:
    def test_english_words(self) -> None:
        terms = query_terms_of("LangGraph vs CrewAI comparison")
        assert "langgraph" in terms and "crewai" in terms
        assert "vs" not in terms  # 停用词被剔除

    def test_chinese_sliding_window(self) -> None:
        terms = query_terms_of("协议演进历史")
        assert "协议" in terms and "演进" in terms

    def test_empty_query(self) -> None:
        assert query_terms_of("") == set()


class TestEvidenceGating:
    """垃圾站与低相关度来源不得进入证据池。"""

    def _make(self, name: str, data: dict, query: str = "LangGraph 架构"):
        from app.agent.researcher import _evidence_from_tool_result

        return _evidence_from_tool_result(
            name=name,
            args={},
            data=data,
            task_id="T1",
            existing_ids=set(),
            seen_urls=set(),
            collected=[],
            query_terms=query_terms_of(query),
            dropped=[],
        )

    def test_junk_domain_dropped(self) -> None:
        ev = self._make(
            "search_web",
            {
                "results": [
                    {
                        "title": "releases 是什么意思",
                        "url": "https://www.iciba.com/word?w=releases",
                        "snippet": "releases 的中文翻译",
                        "domain": "iciba.com",
                    }
                ]
            },
        )
        assert ev == []

    def test_retail_domain_dropped(self) -> None:
        """回归：SQLite WAL 题的证据池里曾混进 walmart.com 首页。

        未知域名默认 medium，0.6*0.6=0.36 刚好越过 0.30 相关度阈值，
        于是一条「Shop Walmart.com today…」当了技术证据。
        """
        ev = self._make(
            "search_web",
            {
                "results": [
                    {
                        "title": "Walmart | Save Money. Live better.",
                        "url": "https://www.walmart.com/",
                        "snippet": "Shop Walmart.com today for Every Day Low Prices.",
                        "domain": "walmart.com",
                    }
                ]
            },
            query="SQLite WAL 模式",
        )
        assert ev == []

    def test_cloud_docs_not_mistaken_for_retail(self) -> None:
        """junk 例外表：aws.amazon.com 是官方文档，不能被 amazon.com 规则误杀。"""
        ev = self._make(
            "search_web",
            {
                "results": [
                    {
                        "title": "AWS 架构说明",
                        "url": "https://aws.amazon.com/cn/architecture/",
                        "snippet": "AWS 官方架构文档：LangGraph 架构部署参考",
                        "domain": "aws.amazon.com",
                    }
                ]
            },
        )
        assert len(ev) == 1

    def test_high_quality_kept(self) -> None:
        ev = self._make(
            "search_web",
            {
                "results": [
                    {
                        "title": "LangGraph 架构文档",
                        "url": "https://langchain.com/langgraph",
                        "snippet": "LangGraph 的架构说明与状态管理",
                        "domain": "langchain.com",
                    }
                ]
            },
        )
        assert len(ev) == 1
        assert ev[0].relevance > 0.5

    def test_webpage_gets_high_relevance(self) -> None:
        ev = self._make(
            "fetch_webpage",
            {
                "url": "https://langchain.com/langgraph",
                "title": "LangGraph",
                "domain": "langchain.com",
                "content": "LangGraph 架构正文" * 50,
            },
        )
        assert len(ev) == 1
        assert ev[0].source_type == "webpage"
        assert ev[0].relevance >= 0.8

    def test_github_releases_becomes_evidence(self) -> None:
        ev = self._make(
            "github_releases",
            {
                "repo": "modelcontextprotocol/modelcontextprotocol",
                "releases": [
                    {
                        "tag": "2025-03-26",
                        "published_at": "2025-03-26T00:00:00Z",
                        "url": "https://github.com/x/releases/tag/1",
                        "body": "新增 OAuth 2.1 支持",
                    }
                ],
            },
        )
        assert len(ev) == 1
        assert ev[0].source_type == "github"
        assert "2025-03-26" in ev[0].title
        assert ev[0].relevance >= 0.9

    def test_github_file_becomes_evidence(self) -> None:
        ev = self._make(
            "github_file",
            {
                "repo": "org/repo",
                "path": "CHANGELOG.md",
                "url": "https://github.com/org/repo/blob/HEAD/CHANGELOG.md",
                "content": "## v1.2.0\n- 新增功能",
            },
        )
        assert len(ev) == 1
        assert "CHANGELOG.md" in ev[0].title


class TestVerifierSubstantiveThreshold:
    """Verifier 只按实质证据计数，不被摘要噪音污染。"""

    def _evidence(self, n_web: int, n_snippet: int):
        from app.agent.models import Evidence

        out = []
        for i in range(n_web):
            out.append(
                Evidence(
                    id=f"W{i}", title=f"正文{i}", url=f"https://a{i}.com",
                    content="c" * 100, source_type="webpage", relevance=0.9,
                )
            )
        for i in range(n_snippet):
            out.append(
                Evidence(
                    id=f"S{i}", title=f"摘要{i}", url=f"https://b{i}.com",
                    content="s" * 50, source_type="search_result", relevance=0.4,
                )
            )
        return out

    async def test_many_snippets_do_not_satisfy(self) -> None:
        from app.agent.models import Plan, ResearchTask
        from app.agent.verifier import verify

        plan = Plan(
            objective="o",
            tasks=[ResearchTask(id=f"T{i}", question=f"子问题{i}是什么") for i in range(1, 4)],
        )
        # 20 条摘要、0 条正文 → 必须判不足
        result = await verify(
            question="q", plan=plan, evidence=self._evidence(0, 20),
            client=None, depth="standard",  # type: ignore[arg-type]
        )
        assert result.sufficient is False
        assert "实质证据" in result.missing[0]

    async def test_one_web_per_task_is_enough(self) -> None:
        """3 个任务各 1 条正文 → 达到门槛，应放行给 LLM 判断（不再走规则短路）。"""
        from app.agent.models import Plan, ResearchTask
        from app.agent.verifier import verify

        plan = Plan(
            objective="o",
            tasks=[ResearchTask(id=f"T{i}", question=f"子问题{i}是什么") for i in range(1, 4)],
        )
        # 3 条正文 + 一些摘要：应进入 LLM 判定路径。
        # client=None 会在 LLM 调用处抛异常，但会被 verify 内部降级捕获，
        # 因此只要没在「规则短路」阶段返回 sufficient=False 且 missing 含「实质证据」即可。
        result = await verify(
            question="q", plan=plan, evidence=self._evidence(3, 10),
            client=None, depth="standard",  # type: ignore[arg-type]
        )
        # 降级路径：按实质证据量判断，3 >= min(5, 3) → True
        assert result.sufficient is True


class TestInitialRevisionNoChangelog:
    """首个发布版本没有 changelog 是正常现象，不该被当成缺口。

    真实事故：Verifier 连续 3 轮把「2024-11-05 没有 changelog」列为 missing，
    白烧回环 —— 而 changelog 记的是相对上一版的变化，首个版本根本没有上一版。
    """

    def _extract(self, releases):
        from app.agent.researcher import _evidence_from_tool_result

        return _evidence_from_tool_result(
            name="github_releases",
            args={"repo": "a/b"},
            data={"repo": "a/b", "releases": releases},
            task_id="T1",
            existing_ids=set(),
            seen_urls=set(),
            collected=[],
            query_terms={"mcp"},
            dropped=[],
        )

    def test_initial_revision_gets_explanatory_note(self) -> None:
        out = self._extract(
            [
                {
                    "tag": "2024-11-05",
                    "body": "This release marks the initial 2024-11-05 revision.",
                    "url": "https://github.com/a/b/releases/tag/2024-11-05",
                    "changelog": "",
                    "changelog_status": "absent_initial_revision",
                }
            ]
        )
        assert len(out) == 1
        content = out[0].content
        assert "首个发布版本" in content
        assert "不属于证据缺失" in content

    def test_found_changelog_is_appended(self) -> None:
        out = self._extract(
            [
                {
                    "tag": "2025-03-26",
                    "body": "initial 2025-03-26 revision",
                    "url": "https://github.com/a/b/releases/tag/2025-03-26",
                    "changelog": "Major changes: 新增了 OAuth 2.1 授权框架。",
                    "changelog_status": "found_via_template",
                }
            ]
        )
        assert "Major changes" in out[0].content
        assert "首个发布版本" not in out[0].content

    def test_no_note_when_status_is_not_initial(self) -> None:
        """抓取失败（非首版）时不要谎称「这是首个版本」。"""
        out = self._extract(
            [
                {
                    "tag": "2025-06-18",
                    "body": "some body",
                    "url": "https://github.com/a/b/releases/tag/2025-06-18",
                    "changelog": "",
                    "changelog_status": "absent_initial_revision_not",
                }
            ]
        )
        assert "首个发布版本" not in out[0].content
        assert out[0].content == "some body"


class TestEvidenceBrief:
    """``evidence_brief`` 的取样与截断语义（直接影响 Verifier 判断）。"""

    def _ev(self, **kw):
        from app.agent.models import Evidence

        # URL 必须按 id 区分：evidence_brief 会按 URL 去重，
        # 全用同一个 URL 会被合并成一条（去重是有意的，见实现注释）。
        eid = kw.get("id", "S1")
        base = dict(
            id=eid, title="t", url=f"https://{eid.lower()}.com", content="c" * 100,
            source_type="webpage", relevance=0.9,
        )
        base.update(kw)
        return Evidence(**base)

    def test_primary_sources_get_more_quota_than_snippets(self) -> None:
        from app.agent.verifier import evidence_brief

        long_body = "变更清单" * 500
        ev = [
            self._ev(id="W1", source_type="github", content=long_body, relevance=0.95),
            self._ev(id="S1", source_type="search_result", content=long_body, relevance=0.5),
        ]
        out = evidence_brief(ev, max_items=5, max_chars=200)
        w = next(line for line in out.split("\n\n") if line.startswith("[W1]"))
        s = next(line for line in out.split("\n\n") if line.startswith("[S1]"))
        assert len(w) > len(s) * 2, "一手来源应获得明显更大的展示配额"

    def test_truncation_is_explicitly_labelled(self) -> None:
        """截断必须写明「另有 N 字未展示」，否则 Verifier 会误判成数据缺失。"""
        from app.agent.verifier import evidence_brief

        ev = [self._ev(content="x" * 5000)]
        out = evidence_brief(ev, max_items=5, max_chars=100)
        assert "未展示" in out
        assert "证据本身是完整的" in out

    def test_short_content_has_no_truncation_note(self) -> None:
        from app.agent.verifier import evidence_brief

        ev = [self._ev(content="短内容")]
        out = evidence_brief(ev, max_items=5, max_chars=400)
        assert "未展示" not in out

    def test_higher_relevance_comes_first(self) -> None:
        from app.agent.verifier import evidence_brief

        ev = [
            self._ev(id="LOW", relevance=0.2, content="low"),
            self._ev(id="HIGH", relevance=0.95, content="high"),
        ]
        out = evidence_brief(ev, max_items=5)
        assert out.index("[HIGH]") < out.index("[LOW]")

    def test_long_changelog_beats_short_metrics_in_same_bucket(self) -> None:
        """同相关度档内，长正文必须赢过短指标行。

        真实事故：4 条 star/fork 指标（rel 0.90，几十字）挤掉了
        20k 字的 2025-03-26 changelog（rel 0.85），
        Verifier 因此说「该版本 changelog 缺失」—— 而它就在库里第 15 条。
        """
        from app.agent.verifier import evidence_brief

        ev = [
            self._ev(id="M1", relevance=0.90, content="x" * 60, source_type="github"),
            self._ev(id="M2", relevance=0.90, content="x" * 60, source_type="github"),
            self._ev(id="CL", relevance=0.85, content="c" * 20000, source_type="webpage"),
        ]
        out = evidence_brief(ev, max_items=2)
        # max_items=2 时，长 changelog 必须出现在前两条里
        assert "[CL]" in out, "长 changelog 被短指标挤出了展示列表"

    def test_relevance_bucketing_tolerates_small_gaps(self) -> None:
        """0.90 与 0.85 属同一档：不应因 0.05 的微小差距就压倒内容量。"""
        from app.agent.verifier import evidence_brief

        ev = [
            self._ev(id="SHORT", relevance=0.90, content="x" * 50, source_type="github"),
            self._ev(id="LONG", relevance=0.85, content="y" * 3000, source_type="webpage"),
        ]
        out = evidence_brief(ev, max_items=1)
        assert "[LONG]" in out

    def test_low_relevance_long_text_still_ranked_last(self) -> None:
        """分档不能让「低相关度的长垃圾文」排到前面。"""
        from app.agent.verifier import evidence_brief

        ev = [
            self._ev(id="JUNK", relevance=0.20, content="j" * 9000),
            self._ev(id="GOOD", relevance=0.90, content="g" * 100),
        ]
        out = evidence_brief(ev, max_items=1)
        assert "[GOOD]" in out and "[JUNK]" not in out

    def test_same_url_is_deduped_keeping_longest(self) -> None:
        """同一 URL 的多个副本只留信息量最大的一条。

        真实事故：一次 run 里同一份 changelog 被多个 task / 多轮回环重复抓取，
        82 条证据里大量同 URL 副本，直接把展示窗口占满。
        """
        from app.agent.verifier import evidence_brief

        ev = [
            self._ev(id="A", url="https://x.com/doc", content="短"),
            self._ev(id="B", url="https://x.com/doc/", content="长" * 3000),
            self._ev(id="C", url="https://X.com/doc", content="中" * 50),
        ]
        out = evidence_brief(ev, max_items=5)
        assert "[B]" in out, "应保留内容最长的那条"
        assert "[A]" not in out and "[C]" not in out

    def test_single_domain_cannot_monopolize_window(self) -> None:
        """单域最多占窗口一半，避免错仓库的噪音淹没一手来源。

        真实事故：模型先查 SDK 仓库（而非 spec 仓库），产出几十条同域噪音，
        把 3 条真正的 changelog 挤出 max_items 窗口。
        """
        from app.agent.verifier import evidence_brief

        # 12 条同域短指标 + 3 条异域长正文
        ev = [
            self._ev(
                id=f"GH{i}", url=f"https://github.com/r{i}", domain="github.com",
                relevance=0.90, content="x" * 60, source_type="github",
            )
            for i in range(12)
        ]
        ev += [
            self._ev(
                id=f"CL{i}", url=f"https://docs{i}.io/changelog", domain=f"docs{i}.io",
                relevance=0.80, content="c" * 3000, source_type="webpage",
            )
            for i in range(3)
        ]
        out = evidence_brief(ev, max_items=6)
        for i in range(3):
            assert f"[CL{i}]" in out, f"异域 changelog CL{i} 被同域噪音挤出了窗口"

    def test_overflow_fills_window_when_domains_are_few(self) -> None:
        """来源不足时，溢出的高相关度证据要能补满窗口（别浪费名额）。"""
        from app.agent.verifier import evidence_brief

        ev = [
            self._ev(
                id=f"S{i}", url=f"https://a.com/{i}", domain="a.com",
                relevance=0.90 - i * 0.01, content="x" * 100,
            )
            for i in range(10)
        ]
        out = evidence_brief(ev, max_items=6)
        # 全部同域，max_per_domain=3，但窗口应被补满到 6 条
        shown = out.count("[S")
        assert shown == 6, f"窗口未填满：只展示了 {shown} 条"


class TestSimpleQuestionDetection:
    """``looks_simple`` 会同时关掉任务裁剪与验证回环，判错代价极高。

    真实事故：「MCP 从发布至今经历了哪些协议版本演进？每个版本的关键变更
    分别是什么？」因为含「是什么」被判成简单题 → max_rounds 压到 1 →
    Verifier 说「要补 changelog」也永远不执行 → 交付半成品报告。
    """

    @pytest.mark.parametrize(
        "question",
        [
            # 命中「是什么」但明显是多面/演进题
            "MCP 从发布至今经历了哪些协议版本演进？每个版本的关键变更分别是什么？",
            "React Server Components 的演进历史和每个版本的变化是什么？",
            "LangGraph 与 CrewAI 的差异是什么？",
            "为什么 RAG 会出现幻觉？机制是什么？",
            "Python GIL 的实现原理是什么？对并发有什么影响？",
        ],
    )
    def test_complex_questions_not_simple(self, question: str) -> None:
        from app.agent.planner import looks_simple

        assert looks_simple(question) is False, f"被误判为简单题：{question}"

    @pytest.mark.parametrize(
        "question",
        [
            "什么是 MCP",
            "LangGraph 是什么",
            "Python 谁提出的",
            "RAG 的全称是什么",
        ],
    )
    def test_short_fact_questions_stay_simple(self, question: str) -> None:
        from app.agent.planner import looks_simple

        assert looks_simple(question) is True, f"短事实题被判复杂：{question}"

    def test_long_question_never_simple(self) -> None:
        """长度本身就是复杂度信号：长题几乎总是多子问题。"""
        from app.agent.planner import SIMPLE_MAX_CHARS, looks_simple

        q = "什么是向量数据库" + "，它在推荐系统里怎么用" * 5
        assert len(q) > SIMPLE_MAX_CHARS
        assert looks_simple(q) is False

    def test_simple_question_disables_loop(self) -> None:
        """确认这条判据真的会影响回环（防止判据与实际行为脱钩）。"""
        from app.agent.models import VerificationResult
        from app.agent.planner import looks_simple
        from app.agent.research_graph import effective_rounds
        from app.agent.verifier import should_loop

        q = "MCP 从发布至今经历了哪些协议版本演进？每个版本的关键变更分别是什么？"
        assert looks_simple(q) is False
        rounds = effective_rounds(q, requested=3)
        assert rounds > 1, "复杂题必须允许回环，否则补证机制被静默关闭"
        v = VerificationResult(
            sufficient=False, confidence=0.9, follow_up_questions=["补 changelog 原文"]
        )
        assert should_loop(v, round_index=0, max_rounds=rounds) is True
