"""模型盒子路由（§4.9.3）。

契约：
    GET  /settings/models        → 列表（api_key 只出掩码）
    PUT  /settings/models        → 保存（api_key 传空 = 不修改）
    POST /settings/models/test   → 连通性测试
    GET  /settings/providers     → 预置 provider 目录
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException

from app.api.schemas import (
    ModelEntryRequest,
    ModelEntryResponse,
    TestModelRequest,
    TestModelResponse,
)
from app.services import settings as model_settings

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("/models", response_model=list[ModelEntryResponse])
async def list_models() -> list[ModelEntryResponse]:
    return [ModelEntryResponse(**m) for m in model_settings.masked_models()]


@router.put("/models", response_model=list[ModelEntryResponse])
async def put_models(body: ModelEntryRequest) -> list[ModelEntryResponse]:
    """保存模型配置。

    前置校验（§4.9.2）：
    - model 为空 → 400
    - provider 未知 → 允许（按 custom 处理），但 base_url 必须给
    """
    if body.model is not None and not body.model.strip():
        raise HTTPException(400, "model 不能为空")

    if body.provider and body.provider not in model_settings.PROVIDERS:
        # 未知 provider 视为 custom，但要求自带 base_url
        if not body.base_url:
            raise HTTPException(
                400, f"未知 provider '{body.provider}'，请提供 base_url 或选择 custom"
            )

    payload = body.model_dump(exclude_none=True)
    # api_key 空串 = 不修改（服务层已处理，这里显式说明）
    model_settings.save_models(payload)
    return [ModelEntryResponse(**m) for m in model_settings.masked_models()]


@router.post("/models/test", response_model=TestModelResponse)
async def test_model(body: TestModelRequest | None = None) -> TestModelResponse:
    """连通性测试：返回是否连通 / 首 token 延迟 / 服务端模型名 / 错误原文（截断 200 字）。"""
    payload = body.model_dump(exclude_none=True) if body else None
    result = await model_settings.test_model(payload)
    return TestModelResponse(**result)


@router.get("/providers")
async def list_providers() -> dict:
    return {"providers": model_settings.available_providers()}
