"""Artifacts / report / sources / memory 路由（右栏数据源）。"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.agent.runtime_manager import manager
from app.api.schemas import ArtifactSummary, ReportResponse
from app.database import dao

router = APIRouter(prefix="/runs", tags=["artifacts"])


@router.get("/{run_id}/artifacts", response_model=list[ArtifactSummary])
async def list_artifacts(
    run_id: str, kind: str | None = Query(None)
) -> list[ArtifactSummary]:
    if dao.get_run(run_id) is None:
        raise HTTPException(404, f"run 不存在：{run_id}")
    rows = dao.list_artifacts(run_id, kind=kind)
    return [
        ArtifactSummary(
            id=r["id"],
            run_id=r["run_id"],
            kind=r["kind"],
            version=r["version"],
            created_at=r["created_at"],
        )
        for r in rows
    ]


@router.get("/{run_id}/artifacts/{kind}")
async def get_artifact(
    run_id: str, kind: str, version: int | None = Query(None)
) -> dict[str, Any]:
    """取单个 artifact（plan / evidence / report / trace）。"""
    if dao.get_run(run_id) is None:
        raise HTTPException(404, f"run 不存在：{run_id}")

    if kind == "trace":
        return {"kind": "trace", "traces": dao.list_traces(run_id)}

    row = dao.get_artifact(run_id, kind, version=version)
    if row is None:
        raise HTTPException(404, f"artifact 不存在：{kind} v{version}")
    return row


@router.get("/{run_id}/report", response_model=ReportResponse)
async def get_report(run_id: str, version: int | None = Query(None)) -> ReportResponse:
    """取报告（默认最新版本），附带 Markdown 降级文本。"""
    if dao.get_run(run_id) is None:
        raise HTTPException(404, f"run 不存在：{run_id}")

    row = dao.get_artifact(run_id, "report", version=version)
    if row is None:
        raise HTTPException(404, "报告尚未生成")

    content = row["content"]
    return ReportResponse(
        run_id=run_id,
        version=row["version"],
        title=content.get("title", ""),
        blocks=content.get("blocks", []),
        markdown=content.get("markdown", ""),
        verification=content.get("verification"),
        stats=content.get("stats"),
    )


@router.get("/{run_id}/sources")
async def list_sources(run_id: str, task_id: str | None = Query(None)) -> dict[str, Any]:
    if dao.get_run(run_id) is None:
        raise HTTPException(404, f"run 不存在：{run_id}")
    rows = dao.list_sources(run_id, task_id=task_id)
    return {"count": len(rows), "sources": rows}


@router.get("/{run_id}/memory")
async def list_memory(run_id: str) -> dict[str, Any]:
    if dao.get_run(run_id) is None:
        raise HTTPException(404, f"run 不存在：{run_id}")
    rows = dao.list_memory(run_id)
    return {"count": len(rows), "items": rows}


@router.get("/{run_id}/export")
async def export_run(run_id: str, fmt: str = Query("markdown", pattern="^(markdown|json)$")):
    """单条导出（§4.4「单条导出 Markdown / JSON」）。"""
    run = dao.get_run(run_id)
    if run is None:
        raise HTTPException(404, f"run 不存在：{run_id}")

    if fmt == "json":
        payload = {
            "run": run,
            "sources": dao.list_sources(run_id),
            "artifacts": dao.list_artifacts(run_id),
            "memory": dao.list_memory(run_id),
            "traces": dao.list_traces(run_id),
        }
        from fastapi.responses import Response

        return Response(
            content=json.dumps(payload, ensure_ascii=False, indent=2),
            media_type="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="run-{run_id}.json"'
            },
        )

    report = dao.get_artifact(run_id, "report")
    markdown = (report or {}).get("content", {}).get("markdown") or f"# {run['question']}\n\n（报告尚未生成）\n"
    from fastapi.responses import Response

    return Response(
        content=markdown,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="run-{run_id}.md"'},
    )
