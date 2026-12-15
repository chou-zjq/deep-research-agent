"""来源可信度分级（P1：证据质量门槛）。

实测问题：一次「MCP 协议演进历史」的研究收集了 31 条证据，其中
``iciba.com``（"releases 是什么意思"词典页）、``tesla.cn``、百度百科、
``git/git`` 的 releases 泛型页都被当成证据入库。真正有用的约 6 条。

后果有两层：
1. 报告引用了一堆无关来源，可信度受损
2. **Verifier 看到「31 条证据」就以为很充分**，判断被污染 ——
   它其实只有 6 条有效证据

分级依据（可解释、可测试，不依赖模型判断）：
- 官方文档 / 标准组织 / 代码托管 / 学术 → 高可信（0.9）
- 技术社区 / 技术媒体 → 中等（0.6）
- 聚合站 / 问答 / 百科 → 偏低（0.35）
- 词典 / 电商 / 视频 / 明显无关 → 直接丢弃
"""

from __future__ import annotations

import re
from typing import Literal

Tier = Literal["high", "medium", "low", "junk"]

# 域名后缀/片段 → 等级
_HIGH_PATTERNS: tuple[str, ...] = (
    "docs.", "documentation.", "readthedocs.io", "developer.",
    "github.com", "gitlab.com", "gitee.com",
    "arxiv.org", "acm.org", "ieee.org", "springer.com", "nature.com",
    "w3.org", "ietf.org", "rfc-editor.org", "iso.org",
    "python.org", "nodejs.org", "rust-lang.org", "golang.org",
    "microsoft.com", "google.com", "apple.com", "mozilla.org",
    "langchain.com", "langchain-ai.github.io",
    "modelcontextprotocol.io", "anthropic.com", "openai.com",
    "npmjs.com", "pypi.org",
    "kubernetes.io", "docker.com",
)

_MEDIUM_PATTERNS: tuple[str, ...] = (
    "stackoverflow.com", "stackexchange.com", "segmentfault.com",
    "infoq.cn", "infoq.com", "oschina.net", "51cto.com",
    "juejin.cn", "jianshu.com", "medium.com", "dev.to",
    "zhihu.com", "csdn.net", "cnblogs.com", "v2ex.com",
    "runoob.com", "liaoxuefeng.com", "realpython.com",
    "modelscope.cn", "huggingface.co",
    "techcrunch.com", "theverge.com",
)

_LOW_PATTERNS: tuple[str, ...] = (
    "baike.baidu.com", "wikipedia.org", "wikiwand.com",
    "so.com", "sogou.com", "bing.com", "baidu.com/s",
    "mcpworld.com", "toolify.ai", "theresanaiforthat.com",
    "gitee.com/explore", "github.com/topics", "github.com/trending",
)

# 直接丢弃：与「技术研究」无关的站点类型
_JUNK_PATTERNS: tuple[str, ...] = (
    "iciba.com", "youdao.com", "fanyi.", "dict.",
    "taobao.com", "tmall.com", "jd.com", "pinduoduo.com", "1688.com",
    "bilibili.com", "douyin.com", "kuaishou.com", "iqiyi.com", "youku.com",
    "weibo.com", "xiaohongshu.com",
    "tesla.cn", "autohome.com.cn", "dongchedi.com",
    "zhaopin.com", "51job.com", "lagou.com",
    "ctrip.com", "meituan.com", "dianping.com",
    "4399.com", "17173.com",
    "csdn.net/download",  # 下载站，通常要积分且无正文
    # 海外电商 / 泛社交：搜索引擎对中文技术问题偶尔会返回这类首页，
    # 它们的「未知域名 → 默认 medium」会让 base*0.6 刚好越过相关度阈值。
    # 实测漏网：SQLite WAL 那题的证据池里出现了
    # 「Walmart | Save Money. Live better.」。
    "walmart.com", "amazon.com", "ebay.com", "aliexpress.com", "etsy.com",
    "target.com", "bestbuy.com", "costco.com",
    "facebook.com", "instagram.com", "pinterest.com", "tiktok.com",
    "tripadvisor.com", "booking.com", "expedia.com",
)

#: 命中 _JUNK_PATTERNS 但仍属技术文档的例外（先于 junk 判断）。
#: 例：aws.amazon.com 是 AWS 官方文档，不能被 "amazon.com" 这条 junk 规则误杀。
_JUNK_EXCEPTIONS: tuple[str, ...] = (
    "aws.amazon.com", "amazonaws.com", "developer.amazon.com",
    "docs.aws.amazon.com", "console.aws.amazon.com",
)


#: 各等级的基础相关度（作为 evidence.relevance 的起点）
TIER_BASE_RELEVANCE: dict[str, float] = {
    "high": 0.90,
    "medium": 0.60,
    "low": 0.35,
    "junk": 0.0,
}

#: 低于该等级的证据不入库、不计入 Verifier 的证据数
MIN_ACCEPTABLE_TIER: Tier = "low"


def classify_domain(domain: str, url: str = "") -> Tier:
    """判断来源等级。域名优先，其次看 URL 片段。

    顺序很重要：junk 先判（避免 ``csdn.net/download`` 被 medium 的
    ``csdn.net`` 抢走），然后 high → medium → low，最后默认 medium。
    """
    target = f"{domain or ''} {url or ''}".lower()

    if not any(exc in target for exc in _JUNK_EXCEPTIONS):
        for pat in _JUNK_PATTERNS:
            if pat in target:
                return "junk"
    for pat in _HIGH_PATTERNS:
        if pat in target:
            return "high"
    for pat in _LOW_PATTERNS:
        if pat in target:
            return "low"
    for pat in _MEDIUM_PATTERNS:
        if pat in target:
            return "medium"

    # 未知域名：不轻易判 junk（可能是小众但专业的站点），给中等
    return "medium"


def is_acceptable(tier: Tier) -> bool:
    return tier != "junk"


def compute_relevance(
    *,
    domain: str,
    url: str,
    title: str,
    snippet: str,
    query_terms: set[str],
    read_content: bool,
) -> float:
    """综合相关度：域名等级 + 查询词命中率 + 是否读过正文。

    取值范围 0–1，用于：
    1. 证据排序（Verifier / Reporter 取 top-N）
    2. 低于阈值的证据直接丢弃
    """
    tier = classify_domain(domain, url)
    base = TIER_BASE_RELEVANCE[tier]

    haystack = f"{title or ''} {snippet or ''}".lower()
    if query_terms:
        hits = sum(1 for t in query_terms if t in haystack)
        hit_ratio = hits / len(query_terms)
    else:
        hit_ratio = 0.5

    # 读过正文的证据，可信度显著高于只有摘要的
    content_bonus = 0.10 if read_content else 0.0

    score = base * 0.6 + hit_ratio * 0.3 + content_bonus
    return round(min(1.0, max(0.0, score)), 3)


def query_terms_of(query: str) -> set[str]:
    """把查询切成关键词（英文按词、中文按 2-3 字滑窗），用于命中率计算。

    与 ``app/tools/search.py`` 的过滤逻辑保持一致的口径。
    """
    terms: set[str] = set()
    for token in re.findall(r"[A-Za-z][A-Za-z0-9_\-\.]{1,}", query or ""):
        t = token.lower()
        if len(t) >= 2 and t not in {"the", "and", "for", "with", "vs", "of", "in", "to"}:
            terms.add(t)
    for chunk in re.findall(r"[\u4e00-\u9fff]{2,}", query or ""):
        for n in (2, 3):
            for i in range(len(chunk) - n + 1):
                terms.add(chunk[i : i + n])
    return terms


def tier_label(tier: Tier) -> str:
    return {
        "high": "高可信",
        "medium": "中等",
        "low": "偏低",
        "junk": "无关",
    }[tier]
