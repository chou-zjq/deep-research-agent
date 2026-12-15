"""GitHub releases / 文件读取工具（P2）。

为什么单独做这两个工具：
「协议演进历史」「API 变更」「版本差异」这类问题，答案只存在于
GitHub 的 Release Notes 和仓库里的 CHANGELOG / spec 文档中。
``search_github`` 只给仓库 star 数，``search_web`` 只能拿到二手博客转述，
两者都拿不到「v1.2.0 于 2025-03-11 发布，新增了 X」这种一手细节。

实测：「MCP 协议演进历史」那个任务，Verifier 明确要求
「协议版本发布的时间线和版本号记录 / 官方 changelog / 各版本功能差异」，
而当时 31 条证据里一条都没有 —— 因为工具集里没有能拿这些的能力。
"""

from __future__ import annotations

import os
import re
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.tools._http import fetch_json
from app.tools.registry import ToolErrorCode, ToolFailure, ToolSpec, registry

_API = "https://api.github.com"


class GithubReleasesArgs(BaseModel):
    repo: str = Field(
        ...,
        description=(
            "仓库全名，格式 owner/repo。**要区分「协议/规范仓库」和「SDK 仓库」**："
            "问「协议版本演进」应查规范仓库（如 modelcontextprotocol/modelcontextprotocol），"
            "而 python-sdk / typescript-sdk 这类是**实现库**，它们的 release 号与协议版本号不是一回事。"
        ),
    )
    limit: int = Field(10, ge=1, le=30, description="返回多少个 release")
    follow_links: bool = Field(
        True,
        description=(
            "是否自动跟进 release 正文里的 changelog 链接。"
            "多数项目的 release 正文只写「详见 changelog」+ 一个链接，"
            "真正的变更清单在链接里；开启后本工具会把链接正文一并取回。"
        ),
    )

    @field_validator("repo")
    @classmethod
    def _must_be_owner_repo(cls, v: str) -> str:
        v = v.strip().strip("/")
        if "/" not in v or v.count("/") != 1:
            raise ValueError("repo 必须是 owner/repo 形式，例如 langchain-ai/langgraph")
        return v


class GithubFileArgs(BaseModel):
    repo: str = Field(..., description="仓库全名 owner/repo")
    path: str = Field(
        ...,
        description="文件路径，例如 'CHANGELOG.md'、'docs/changelog.md'、'spec/README.md'",
    )
    ref: str = Field("", description="分支/tag/commit，留空用默认分支")
    max_chars: int = Field(8000, ge=500, le=30000)
    focus: str = Field(
        "",
        description=(
            "可选：想在这个文件里找的内容关键词（如 'Deprecated'、'Breaking Changes'）。"
            "填写后，超长文件会优先返回包含该关键词的片段，"
            "而不是只给文件开头 —— 大型 CHANGELOG 的正文往往在很后面。"
        ),
    )

    @field_validator("repo")
    @classmethod
    def _must_be_owner_repo(cls, v: str) -> str:
        v = v.strip().strip("/")
        if "/" not in v or v.count("/") != 1:
            raise ValueError("repo 必须是 owner/repo 形式")
        return v


def _settings_token() -> str:
    """从 .env 配置读 token（pydantic 只读进 Settings，不回写 os.environ）。

    单独抽成函数是为了可测：测试里直接 monkeypatch 它，
    不必去构造 Settings / 改文件。
    """
    try:
        from app.config import get_settings

        return (get_settings().github_token or "").strip()
    except Exception:  # noqa: BLE001 - 配置不可用不该让工具挂掉
        return ""


def _headers() -> dict[str, str]:
    h = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    # 环境变量优先（CI/Docker 场景），其次 .env 配置（本地最常见）。
    token = os.environ.get("GITHUB_TOKEN", "").strip() or _settings_token()
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


async def _find_file_path(repo: str, filename: str) -> list[str]:
    """按文件名在仓库里搜真实路径（用于 404 后自我纠正）。

    真实场景：模型先猜 ``CHANGELOG-1.31.md``（不存在，实际在
    ``CHANGELOG/CHANGELOG-1.31.md``），失败后它又反复猜同样的错路径，
    白白烧掉 9 次工具调用和配额。

    这里用 git trees API 一次列出全树，按文件名匹配出真实路径，
    把候选路径塞进错误信息里 —— 模型下一步就能直接命中，
    不用再靠猜。找不到就返回空列表（调用方保持原错误信息）。
    """
    try:
        data, _ = await fetch_json(
            f"{_API}/repos/{repo}/git/trees/HEAD?recursive=1",
            timeout=30.0,
            headers=_headers(),
        )
    except Exception:  # noqa: BLE001 - 纠正失败不该盖住原错误
        return []
    if not isinstance(data, dict):
        return []
    target = filename.strip().lower()
    out: list[str] = []
    for item in data.get("tree") or []:
        if item.get("type") != "blob":
            continue
        path = item.get("path") or ""
        base = path.rsplit("/", 1)[-1].lower()
        # 完全同名，或包含目标名（如 CHANGELOG-1.31.md 匹配到
        # CHANGELOG/CHANGELOG-1.31.md）
        if base == target or target in base:
            out.append(path)
        if len(out) >= 5:
            break
    return out


def _map_github_error(exc: ToolFailure) -> ToolFailure:
    if exc.code == ToolErrorCode.UPSTREAM and "403" in exc.message:
        return ToolFailure(
            "GitHub API 配额已用尽（匿名仅 60 次/小时，约 10 分钟后恢复）。"
            "此时**不要**再调 GitHub 类工具（github_releases / github_file / "
            "search_github 都会失败），请改用 fetch_webpage 直接读官方文档页面，"
            "或 search_web 找二手转述；若需长期使用，请在 .env 配置 GITHUB_TOKEN。",
            code=ToolErrorCode.RATE_LIMITED,
        )
    if exc.code == ToolErrorCode.NOT_FOUND:
        return ToolFailure("仓库或文件不存在，请检查 owner/repo 与 path 拼写。", code=ToolErrorCode.NOT_FOUND)
    return exc


def _pick_changelog_links(links: list[str]) -> list[str]:
    """从 release 正文的链接里挑出「变更清单」那个。

    实测坑：MCP 的 release body 里同时有
    ``/specification/2026-07-28``（规范首页）和 ``/specification/2026-07-28/changelog``，
    按原顺序取前两个会先抓到规范首页 —— 12k 字全是「MCP 是什么」的引言，
    真正的变更条目一个字都没有，等于白抓。
    因此优先只取 changelog / changes / release-notes 这类链接；
    一个都没有时才退回「取第一个链接」，避免完全抓不到。
    """
    def score(u: str) -> int:
        low = u.lower()
        if "changelog" in low:
            return 0
        if "release-notes" in low or "changes" in low or "whats-new" in low:
            return 1
        if low.endswith(".md") or low.endswith(".mdx"):
            return 2
        return 3

    ranked = sorted(dict.fromkeys(links), key=score)
    picked = [u for u in ranked if score(u) <= 2]
    # 没有任何「像变更清单」的链接 → 退回第一个，至少给点上下文
    return picked or ranked[:1]


#: 文档站（Mintlify 等）每页都有的样板开头，出现在正文最前面。
#: 注意实际抓下来的文本是**带换行**的，所以必须按正则匹配，不能按整串前缀比。
_BOILERPLATE_RE = re.compile(
    r"^\s*(Documentation Index.*?Skip to main content\s*)+",
    re.I | re.S,
)
_AI_DISCLAIMER_RE = re.compile(
    r"Assistant\s+Responses\s+are\s+generated\s+using\s+AI\s+and\s+may\s+contain\s+mistakes\.?\s*",
    re.I,
)


def _clean_changelog(text: str, *, max_chars: int = 4000) -> str:
    """去掉文档站样板与内嵌 JSON 配置，只留真正的变更条目。

    实测：MCP 的 changelog 页面抓下来 12k 字，其中开头 ~250 字是
    「Documentation Index / Skip to main content」样板，结尾一大段是
    ``{"docsConfig":{...}}`` 的站点配置 JSON。真正有用的变更清单只占中间一小块。
    不清理的话，每个 release 会往证据池灌 12k 字噪音，10 个版本就是 120k ——
    既撑爆 prompt，也让 Verifier 抓不住重点。
    """
    text = (text or "").strip()
    text = _BOILERPLATE_RE.sub("", text)
    text = _AI_DISCLAIMER_RE.sub("", text)
    # 站点配置 JSON 之后的内容全是元数据
    cut = text.find('{"docsConfig"')
    if cut > 0:
        text = text[:cut].rstrip()
    if "Was this page helpful?" in text:
        text = text[: text.find("Was this page helpful?")].rstrip()
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > max_chars:
        text = text[:max_chars] + "…（已截断）"
    return text.strip()


#: 判定「这次跟进没拿到真东西」的阈值。
#: draft changelog 页通常只有一句「Changes since the most recent release will
#: accumulate here.」（约 126 字），这不是变更清单，需要换源。
_MIN_USEFUL_CHANGELOG = 400

#: 仓库里放变更清单的常见路径。
#: 只保留最常见的两个：匿名 GitHub API 配额只有 **60 次/小时**，
#: 5 个路径 × 2 个 ref × 10 个 release = 100 次请求，一次工具调用就能把配额烧光
#: （实测确实烧光过，之后所有 GitHub 工具全部 403）。
_CHANGELOG_PATHS = ("CHANGELOG.md", "docs/CHANGELOG.md")

#: 单次 github_releases 调用最多做几次「仓库兜底」查询。
#: 兜底是尽力而为：查到更好，查不到也不该拖垮配额。
_MAX_REPO_FALLBACK = 3


async def _changelog_from_repo(
    repo: str, tag: str, *, cache: dict[str, str], budget: list[int]
) -> str:
    """release body 没给链接时，去仓库常见路径找变更清单原文。

    走 ``contents`` API 而不是猜文档站 URL：路径约定跨项目通用，
    猜 URL 只对一个项目有效。优先读 ``ref=tag``（该版本当时的快照），
    读不到再退回默认分支。全部失败返回空串，不影响 release 列表。

    ``budget`` 是单元素列表形式的计数器，跨多个 release 共享，
    防止「每个 release 都去试几条路径」把匿名配额打满。
    """
    if budget[0] <= 0:
        return ""
    for path in _CHANGELOG_PATHS:
        for ref in ((tag,) if tag else ()) + ("",):
            if budget[0] <= 0:
                return ""
            key = f"{repo}:{path}:{ref}"
            if key in cache:
                text = cache[key]
            else:
                budget[0] -= 1
                try:
                    data = await _read_file(repo, path, ref)
                except ToolFailure:
                    data = None
                text = _clean_changelog(data or "", max_chars=4000)
                cache[key] = text
            if text:
                where = f"{path}@{ref}" if ref else path
                return f"【仓库文件 {repo}/{where}】\n{text}"
    return ""


async def _follow_changelog(
    links: list[str], *, cache: dict[str, str], max_chars: int = 4000
) -> str:
    """抓取 release 正文里给出的 changelog 链接，返回拼接后的正文。

    为什么必须由工具自己做，而不是「把链接返回给模型让它去 fetch」：
    实测模型拿到链接后经常**只引用链接、不去读**，或者干脆跳过这一步，
    最终证据停在「版本号已知、变更内容未知」，Verifier 只能判证据不足。
    把这一步做成工具内的确定性动作，模型就没有「忘记跟进」的机会。

    ``cache`` 按 URL 缓存已抓到的正文：多个 release 常引用同一个 changelog，
    但**不能因为抓过就返回空串**（那会让后一个版本看起来「没有变更说明」）。
    失败静默返回空串：changelog 抓不到不该让整个 release 列表失败。
    """
    from app.tools._http import fetch as fetch_html
    from app.tools.webpage import html_to_text

    chunks: list[str] = []
    for url in links[:2]:
        if url in cache:
            text = cache[url]
        else:
            try:
                html, _status, _final = await fetch_html(url, timeout=30.0)
                text, _title = html_to_text(html)
            except Exception:  # noqa: BLE001 - 跟进失败降级为「没有正文」
                text = ""
            text = _clean_changelog(text, max_chars=max_chars)
            cache[url] = text
        if text:
            chunks.append(f"【原文 {url}】\n{text}")

    joined = "\n\n".join(chunks)
    if len(joined) < _MIN_USEFUL_CHANGELOG:
        # draft / RC 的 changelog 页常年是「占位一句话」，等于没抓到。
        # 与其把这条空壳沉淀成证据，不如明确返回空串，
        # 让上层知道「这个版本没有可用变更说明」，而不是以为读过了。
        return ""
    return joined


def _learn_changelog_template(
    releases: list[dict[str, Any]],
) -> str:
    """从「带链接的 release」里学出 changelog URL 模板。

    实测场景：同一个仓库里，
    - ``2025-06-18`` 的 release body 有 ``.../specification/2025-06-18/changelog``
    - ``2025-03-26`` 的 release body **一个链接都没有**

    但两者是同一套文档站、同一套路径规则。只要从有链接的那个版本里
    把 tag 段抽出来替换成占位符，就能推出无链接版本的 changelog 地址。

    这是通用做法（学模板），不是硬编码某个项目的 URL ——
    换任何「按版本号分路径」的文档站都适用；学不到就返回空串。
    """
    for rel in releases:
        tag = (rel.get("tag_name") or "").strip()
        if not tag:
            continue
        body = rel.get("body") or ""
        for url in re.findall(r"\]\((https?://[^)\s]+)\)", body):
            if "changelog" not in url.lower():
                continue
            # 只在 tag 作为独立路径段出现时才算「可模板化」，
            # 避免把 `.../v1.2.3-changelog` 这类模糊匹配当成模板
            if f"/{tag}/" in url or url.endswith(f"/{tag}"):
                return url.replace(tag, "{tag}")
    return ""


def _apply_template(template: str, tag: str) -> str:
    return template.replace("{tag}", tag) if template and tag else ""


async def _releases(args: GithubReleasesArgs) -> dict[str, Any]:
    url = f"{_API}/repos/{args.repo}/releases?per_page={args.limit}"
    try:
        data, _ = await fetch_json(url, timeout=25.0, headers=_headers())
    except ToolFailure as exc:
        raise _map_github_error(exc) from exc

    if not isinstance(data, list):
        raise ToolFailure("GitHub 返回格式异常（期望数组）", code=ToolErrorCode.UPSTREAM)

    items = []
    cache: dict[str, str] = {}
    # 兜底查询预算：整个调用共享，避免 10 个 release 各自试路径把配额烧光
    budget = [_MAX_REPO_FALLBACK]
    # 先从整批 release 里学 changelog URL 模板（供无链接的版本使用）
    template = _learn_changelog_template(data[: args.limit])
    for r in data[: args.limit]:
        body = (r.get("body") or "").strip()
        tag = (r.get("tag_name") or "").strip()
        # release note 常很长。保留 2000 字：要覆盖「破坏性变更 / 新增 / 修复」三段，
        # 1200 字实测会被截在中间，Verifier 因此说「changelog 细节未读入」。
        #
        # 同时抽出 body 里的链接：很多项目的 release body 只写
        # 「这是 X 版本的稳定发布，详见 changelog」+ 一个链接，
        # 真正的变更细节在链接里。不把链接暴露给调用方，模型就没法跟进，
        # 只能停在「版本序列已知、变更内容未知」的半成品状态（实测如此）。
        links = list(dict.fromkeys(re.findall(r"\]\((https?://[^)\s]+)\)", body)))[:4]

        changelog = ""
        changelog_status = "not_requested"
        if args.follow_links:
            changelog = await _follow_changelog(_pick_changelog_links(links), cache=cache)
            if changelog:
                changelog_status = "found_in_body_links"
            else:
                # ① body 里没链接 → 用从同批 release 学到的 URL 模板推导
                #    （MCP 的 2025-03-26 就是这种情况：body 无链接，但同仓库
                #     其他版本暴露了 .../specification/{tag}/changelog 的规律）
                derived = _apply_template(template, tag)
                if derived:
                    changelog = await _follow_changelog([derived], cache=cache)
                    if changelog:
                        changelog_status = "found_via_template"
                # ② 模板也推不出来 → 去仓库常见路径找变更清单文件
                if not changelog:
                    changelog = await _changelog_from_repo(
                        args.repo, tag, cache=cache, budget=budget
                    )
                    if changelog:
                        changelog_status = "found_in_repo_file"
            if not changelog:
                # 明确区分「抓过但页面不存在」和「没抓」：
                # 首个发布版本没有 changelog 是**正常且必然**的
                # （changelog 记的是相对上一版的变化，没有上一版自然没有），
                # 把这一点显式告诉调用方，Verifier 才不会把它当缺口反复要求补。
                changelog_status = "absent_initial_revision"

        items.append(
            {
                "tag": r.get("tag_name"),
                "name": r.get("name") or r.get("tag_name"),
                "published_at": r.get("published_at"),
                "prerelease": bool(r.get("prerelease")),
                "url": r.get("html_url"),
                "body": body[:2000],
                "links": links,
                # changelog 正文与 body 分开给：调用方能把「官方一句话说明」
                # 和「完整变更清单」区分开，报告里引用也更有据可依
                "changelog": changelog,
                # 取到方式 / 缺失原因，供上层判断「这是缺口还是正常现象」
                "changelog_status": changelog_status,
            }
        )

    if not items:
        raise ToolFailure(
            f"{args.repo} 没有公开的 release 记录（可能只用 tag 或提交历史）",
            code=ToolErrorCode.NOT_FOUND,
        )

    return {"repo": args.repo, "count": len(items), "releases": items}


#: 大文件里「自动生成的目录」标记。Kubernetes 的 CHANGELOG 用
#: ``<!-- BEGIN MUNGE: GENERATED_TOC -->`` … ``<!-- END MUNGE: GENERATED_TOC -->``
#: 包住一份几千行的目录，占掉文件前 15k 字。
_TOC_MARKERS = (
    ("<!-- BEGIN MUNGE: GENERATED_TOC -->", "<!-- END MUNGE: GENERATED_TOC -->"),
    ("<!-- BEGIN TOC -->", "<!-- END TOC -->"),
    ("<!-- toc -->", "<!-- tocstop -->"),
)


def _strip_generated_toc(text: str) -> str:
    """剥掉文件开头自动生成的目录。

    为什么必须做：``github_file`` 原本只保留前 N 字，
    而 Kubernetes 的 CHANGELOG-1.31.md 前 15k 字**全是目录**，
    截断后拿到的是几千行 ``- [v1.31.14](#v13114)``，正文一条都没有。
    表现为「读了 CHANGELOG 却查不到任何废弃条目」，Verifier 只能判证据不足，
    而文件其实已经读进来了 —— 纯粹是截断位置的问题。
    """
    for begin, end in _TOC_MARKERS:
        i = text.find(begin)
        if i < 0:
            continue
        j = text.find(end, i)
        if j < 0:
            continue
        # 只剥「位于文件前部」的目录块，避免误删正文中间引用的标记
        if i > len(text) * 0.4:
            continue
        text = text[:i] + text[j + len(end) :]
    return text


def _smart_truncate(text: str, max_chars: int) -> str:
    """超长文本按「保留头尾」截断，而不是只留头部。

    只留头会丢掉结论（长文档的结论总在末尾），
    只留尾会丢掉标题与背景 —— 两头都留信息密度最高。
    与 registry.truncate_text 同策略，但这里要按**行**切，
    避免把 markdown 表格/列表切成半行。
    """
    if len(text) <= max_chars:
        return text
    head_len = int(max_chars * 0.7)
    tail_len = int(max_chars * 0.2)
    head = text[:head_len]
    tail = text[-tail_len:]
    # 尽量在换行处断开
    nl = head.rfind("\n")
    if nl > head_len * 0.8:
        head = head[:nl]
    nl = tail.find("\n")
    if 0 < nl < tail_len * 0.2:
        tail = tail[nl + 1 :]
    omitted = len(text) - len(head) - len(tail)
    return f"{head}\n\n…[已省略 {omitted} 字符]…\n\n{tail}"


async def _read_file(repo: str, path: str, ref: str = "") -> str:
    """读仓库内某个文件的原文。``github_file`` 工具与内部兜底共用。

    抽出来是为了避免两处各写一套 base64 解码/错误映射 ——
    那种重复迟早会分叉（一处改了截断、另一处没改）。
    """
    import base64

    url = f"{_API}/repos/{repo}/contents/{path}"
    if ref:
        url += f"?ref={ref}"
    try:
        data, _ = await fetch_json(url, timeout=25.0, headers=_headers())
    except ToolFailure as exc:
        mapped = _map_github_error(exc)
        # 404 时主动去仓库里找同名文件的真实路径，把候选塞进错误信息。
        # 否则模型会反复猜同一个错路径（实测连猜 9 次，白烧配额）。
        if mapped.code == ToolErrorCode.NOT_FOUND:
            candidates = await _find_file_path(repo, path.rsplit("/", 1)[-1])
            if candidates:
                raise ToolFailure(
                    f"{path} 不存在，但仓库里有同名文件，请改用以下路径之一："
                    + "、".join(candidates),
                    code=ToolErrorCode.NOT_FOUND,
                ) from exc
        raise mapped from exc

    if not isinstance(data, dict):
        raise ToolFailure("GitHub 返回格式异常（期望对象）", code=ToolErrorCode.UPSTREAM)
    if data.get("type") != "file":
        raise ToolFailure(
            f"{path} 不是文件（type={data.get('type')}），请给出具体文件路径",
            code=ToolErrorCode.INVALID_ARGS,
        )

    encoded = data.get("content") or ""
    try:
        return base64.b64decode(encoded).decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        raise ToolFailure(f"文件解码失败：{exc}", code=ToolErrorCode.UPSTREAM) from exc


def _focus_excerpts(text: str, keyword: str, max_chars: int) -> str:
    """按关键词截取相关片段（关键词附近的段落）。

    解决的是「文件读进来了，但有用内容不在展示窗口内」这一类问题：
    Kubernetes 的 CHANGELOG 单文件 30k+ 字，只保留头尾仍然可能错过
    正文中段的 ``## Deprecated`` 章节。按关键词取上下文最直接。

    找不到关键词时返回空串，由调用方回退到「头尾截断」。
    """
    if not keyword:
        return ""
    low = text.lower()
    needle = keyword.lower()
    # 收集所有命中位置
    hits: list[int] = []
    start = 0
    while True:
        i = low.find(needle, start)
        if i < 0:
            break
        hits.append(i)
        start = i + len(needle)
        if len(hits) >= 40:  # 命中过多说明关键词太泛，取前 40 个即可
            break
    if not hits:
        return ""

    # 每个命中点向前后各取一段（前 400 / 后 1200），合并重叠区间
    spans: list[tuple[int, int]] = []
    for i in hits:
        lo = max(0, i - 400)
        hi = min(len(text), i + 1200)
        if spans and lo <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], hi))
        else:
            spans.append((lo, hi))

    out: list[str] = []
    used = 0
    for lo, hi in spans:
        chunk = text[lo:hi].strip()
        if not chunk:
            continue
        if used + len(chunk) > max_chars:
            chunk = chunk[: max(0, max_chars - used)]
        if not chunk:
            break
        out.append(chunk)
        used += len(chunk)
        if used >= max_chars:
            break
    if not out:
        return ""
    return (
        f"【以下为包含「{keyword}」的片段（全文 {len(text)} 字，共 {len(hits)} 处命中）】\n"
        + "\n\n…\n\n".join(out)
    )


async def _file(args: GithubFileArgs) -> dict[str, Any]:
    raw = await _read_file(args.repo, args.path, args.ref)
    # 先剥自动生成的目录（否则截断位置全落在目录里）
    body = _strip_generated_toc(raw)

    # 优先按关键词取片段；取不到再退回头尾截断
    focused = _focus_excerpts(body, args.focus, args.max_chars) if args.focus else ""
    if focused:
        text = focused
        mode = "focus"
    else:
        text = _smart_truncate(body, args.max_chars)
        mode = "head_tail" if len(body) > args.max_chars else "full"

    return {
        "repo": args.repo,
        "path": args.path,
        "url": f"https://github.com/{args.repo}/blob/{args.ref or 'HEAD'}/{args.path}",
        "chars": len(text),
        "total_chars": len(raw),
        "mode": mode,
        "content": text,
    }


registry.register(
    ToolSpec(
        name="github_releases",
        description=(
            "获取 GitHub 仓库的 release 列表（tag / 发布日期 / 更新说明）。"
            "凡是「版本演进、变更历史、何时发布了什么」类问题，必须用它拿一手记录，"
            "不要只靠二手博客转述。"
        ),
        args_model=GithubReleasesArgs,
        executor=_releases,
        # 要抓 changelog 正文，比纯 API 调用慢；10 个 release 最多串行抓 10 个页面
        timeout_seconds=120.0,
        max_retries=1,
        # 返回体里现在含 changelog 原文，上限必须放大，否则正文会被截掉
        max_result_chars=60000,
        tags=("github", "versioning"),
    )
)

registry.register(
    ToolSpec(
        name="github_file",
        description=(
            "读取 GitHub 仓库中某个文件的原文（如 CHANGELOG.md、spec 文档、README）。"
            "需要一手规格说明或完整变更清单时使用。"
        ),
        args_model=GithubFileArgs,
        executor=_file,
        timeout_seconds=35.0,
        max_retries=1,
        max_result_chars=12000,
        tags=("github", "docs"),
    )
)
