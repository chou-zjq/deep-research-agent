"""search_github 工具：GitHub 公开 REST API（无需 token）。

用于回答「某框架的活跃度/生态」这类必须看 star、release、issue 的问题。
匿名访问有速率限制（60 req/h/IP），因此：
- 命中 403 时给出明确的「限流」提示，让模型改用 search_web
- 支持 GITHUB_TOKEN 环境变量（可选，填了就自动带上，配额升到 5000/h）
"""

from __future__ import annotations

import os
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.tools._http import fetch_json
from app.tools.registry import ToolErrorCode, ToolFailure, ToolSpec, registry

_API = "https://api.github.com"


class SearchGithubArgs(BaseModel):
    query: str = Field(..., description="仓库搜索关键词，例如 'langgraph' 或 'multi agent framework'")
    max_results: int = Field(5, ge=1, le=10, description="返回仓库条数，1-10")
    sort: str = Field(
        "stars", description="排序字段：stars | forks | updated | best-match"
    )

    @field_validator("query")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("query 不能为空")
        return v.strip()

    @field_validator("sort")
    @classmethod
    def _valid_sort(cls, v: str) -> str:
        allowed = {"stars", "forks", "updated", "best-match"}
        v = (v or "stars").strip()
        if v not in allowed:
            raise ValueError(f"sort 只能是 {sorted(allowed)}")
        return v


def _headers() -> dict[str, str]:
    h = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


async def _search_repos(args: SearchGithubArgs) -> dict[str, Any]:
    sort = "" if args.sort == "best-match" else f"&sort={args.sort}&order=desc"
    url = f"{_API}/search/repositories?q={args.query}&per_page={args.max_results}{sort}"
    try:
        data, _ = await fetch_json(url, timeout=25.0, headers=_headers())
    except ToolFailure as exc:
        if exc.code == ToolErrorCode.UPSTREAM and "403" in exc.message:
            raise ToolFailure(
                "GitHub API 限流（匿名 60 次/小时）。请改用 search_web 查询，"
                "或设置 GITHUB_TOKEN 环境变量提升配额。",
                code=ToolErrorCode.RATE_LIMITED,
            ) from exc
        raise

    items = data.get("items") or []
    repos = [
        {
            "full_name": it.get("full_name"),
            "url": it.get("html_url"),
            "description": (it.get("description") or "")[:300],
            "stars": it.get("stargazers_count"),
            "forks": it.get("forks_count"),
            "open_issues": it.get("open_issues_count"),
            "language": it.get("language"),
            "updated_at": it.get("updated_at"),
            "topics": (it.get("topics") or [])[:6],
        }
        for it in items
    ]
    return {"query": args.query, "total_count": data.get("total_count"), "repos": repos}


async def _repo_detail(full_name: str) -> dict[str, Any]:
    data, _ = await fetch_json(f"{_API}/repos/{full_name}", timeout=25.0, headers=_headers())
    return {
        "full_name": data.get("full_name"),
        "url": data.get("html_url"),
        "description": (data.get("description") or "")[:300],
        "stars": data.get("stargazers_count"),
        "forks": data.get("forks_count"),
        "open_issues": data.get("open_issues_count"),
        "language": data.get("language"),
        "license": (data.get("license") or {}).get("spdx_id"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "pushed_at": data.get("pushed_at"),
        "topics": (data.get("topics") or [])[:10],
        "homepage": data.get("homepage"),
    }


async def _run(args: SearchGithubArgs) -> dict[str, Any]:
    # 支持直接传 "owner/repo" 查单个仓库详情
    if "/" in args.query and " " not in args.query.strip():
        try:
            return {"query": args.query, "repo": await _repo_detail(args.query.strip())}
        except ToolFailure:
            pass  # 不是合法仓库名，退回普通搜索

    return await _search_repos(args)


registry.register(
    ToolSpec(
        name="search_github",
        description=(
            "搜索 GitHub 仓库，返回 star/fork/issue/language/最近更新等客观指标；"
            "也可传 'owner/repo' 查单个仓库详情。适合评估框架活跃度与生态。"
        ),
        args_model=SearchGithubArgs,
        executor=_run,
        timeout_seconds=35.0,
        max_retries=1,
        max_result_chars=8000,
        tags=("github", "search"),
    )
)
