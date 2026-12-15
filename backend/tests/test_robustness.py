"""回归测试：本轮实测暴露的三个缺陷。

1. 结构化输出被 max_tokens 截断 → 报「JSON 解析失败」→ 整条流水线降级
2. 删除不在内存里的 run → manager.interrupt 抛 KeyError → 500「删不掉」
3. 重试按钮在非 paused 状态直接调 resume → 409 报错

这三条都是用户实测反馈出来的，必须有测试守住。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.services.llm import (
    LLMClient,
    LLMConfig,
    LLMError,
    _TruncatedOutput,
)


# ---------------------------------------------------------------------------
# 1. 截断自动升预算
# ---------------------------------------------------------------------------


class _ScriptedChat:
    """按剧本返回 ChatResult：先 length（截断），后正常。"""

    def __init__(self, script: list[tuple[str, str]]) -> None:
        # script: [(finish_reason, content), ...]
        self._script = list(script)
        self.budgets: list[int | None] = []
        self.config = LLMConfig(max_tokens=4096, supports_json_schema=False)

    async def chat(self, messages, **kwargs):  # noqa: ANN001, ANN003
        from app.services.llm import ChatResult, Usage

        self.budgets.append(kwargs.get("max_tokens"))
        if not self._script:
            raise AssertionError("剧本用完")
        finish, content = self._script.pop(0)
        return ChatResult(
            content=content,
            finish_reason=finish,
            usage=Usage(1, 1, 0, 2),
        )


class TestTruncationEscalation:
    async def test_truncated_once_then_success(self) -> None:
        """第一次被截断（content 为空），第二次成功 → 应自动升预算而不是失败。"""
        client = LLMClient(LLMConfig(max_tokens=4096, supports_json_schema=False))
        fake = _ScriptedChat([("length", ""), ("stop", '{"a": 1}')])
        client.chat = fake.chat  # type: ignore[method-assign]

        out = await client.complete_structured(
            [{"role": "user", "content": "x"}],
            {"type": "object", "properties": {"a": {"type": "integer"}}},
            max_tokens=256,
        )
        assert out == {"a": 1}
        # 预算必须被放大
        assert fake.budgets[0] == 256
        assert fake.budgets[1] is not None and fake.budgets[1] > 256

    async def test_always_truncated_raises_readable_error(self) -> None:
        client = LLMClient(LLMConfig(max_tokens=4096, supports_json_schema=False))
        fake = _ScriptedChat([("length", "")] * 10)
        client.chat = fake.chat  # type: ignore[method-assign]

        with pytest.raises(LLMError) as exc:
            await client.complete_structured(
                [{"role": "user", "content": "x"}],
                {"type": "object", "properties": {}},
                max_tokens=256,
            )
        assert exc.value.code == "output_truncated"
        assert "截断" in exc.value.message

    async def test_escalation_is_capped(self) -> None:
        """不能无限放大预算：必须在上限处停下。"""
        client = LLMClient(LLMConfig(max_tokens=4096, supports_json_schema=False))
        fake = _ScriptedChat([("length", "")] * 10)
        client.chat = fake.chat  # type: ignore[method-assign]

        with pytest.raises(LLMError):
            await client.complete_structured(
                [{"role": "user", "content": "x"}],
                {"type": "object", "properties": {}},
                max_tokens=256,
            )
        assert max(b for b in fake.budgets if b) <= LLMClient.MAX_STRUCTURED_TOKENS

    async def test_non_truncated_invalid_json_still_repairs(self) -> None:
        """正常结束但 JSON 不合法 → 走修复重试，不应误判为截断。"""
        client = LLMClient(LLMConfig(max_tokens=4096, supports_json_schema=False))
        fake = _ScriptedChat([("stop", "这不是 JSON"), ("stop", '{"a": 2}')])
        client.chat = fake.chat  # type: ignore[method-assign]

        out = await client.complete_structured(
            [{"role": "user", "content": "x"}],
            {"type": "object", "properties": {"a": {"type": "integer"}}},
            max_tokens=512,
        )
        assert out == {"a": 2}


# ---------------------------------------------------------------------------
# 2. 删除不在内存里的 run 不能 500
# ---------------------------------------------------------------------------


class TestInterruptRobustness:
    async def test_interrupt_unknown_run_returns_not_interrupted(self) -> None:
        from app.agent.runtime_manager import RunManager

        m = RunManager()
        result = await m.interrupt("r_does_not_exist")
        assert result["interrupted"] is False
        assert result["status"] == "unknown"

    async def test_delete_route_tolerates_missing_record(self) -> None:
        """DELETE /runs/{id} 对「DB 有、内存无」的 run 必须能成功。"""
        from app.agent.runtime_manager import manager
        from app.database import dao

        run_id = "r_delete_probe"
        dao.delete_run(run_id)  # 清掉上次失败可能残留的记录
        dao.create_run(run_id=run_id, question="删除探针", status="queued")
        assert manager.get(run_id) is None  # 纯 DB 记录，内存里没有

        from app.api import runs as runs_module

        await runs_module.delete_run(run_id)
        assert dao.get_run(run_id) is None


# ---------------------------------------------------------------------------
# 3. 重试语义
# ---------------------------------------------------------------------------


class TestRetrySemantics:
    async def test_resume_rejects_non_paused(self) -> None:
        """后端约束：只有 paused 能 resume —— 前端必须据此分流，不能一律调 resume。"""
        from app.api.runs import resume_run, ResumeRequest
        from app.agent.runtime_manager import manager
        from app.database import dao
        from fastapi import HTTPException

        rec = manager.create("重试语义探针")
        rec.status = "researching"
        try:
            with pytest.raises(HTTPException) as exc:
                await resume_run(rec.run_id, ResumeRequest())
            assert exc.value.status_code == 409
        finally:
            dao.delete_run(rec.run_id)
            manager._runs.pop(rec.run_id, None)


class TestTruncationSignal:
    def test_internal_signal_is_not_llm_error(self) -> None:
        """_TruncatedOutput 是内部信号，不该被业务层当 LLMError 处理。"""
        assert not issubclass(_TruncatedOutput, LLMError)
