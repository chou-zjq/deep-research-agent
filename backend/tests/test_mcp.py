"""L7 测试：MCP 结果解包（不启动子进程，纯逻辑验证）。"""

from __future__ import annotations

import pytest

from app.agent.mcp_client import _result_from_mcp, _tool_schema, use_mcp


class _FakeContent:
    def __init__(self, text: str) -> None:
        self.text = text


class _FakeResult:
    def __init__(self, structured=None, content=None, is_error=False) -> None:
        self.structuredContent = structured
        self.content = content or []
        self.isError = is_error


class TestResultUnpacking:
    def test_success_with_structured_ok(self) -> None:
        r = _result_from_mcp(_FakeResult(structured={"ok": True, "data": {"x": 1}}))
        assert r.ok and r.data == {"x": 1}

    def test_failure_with_structured_error(self) -> None:
        r = _result_from_mcp(
            _FakeResult(structured={"ok": False, "error": "boom", "error_code": "timeout"})
        )
        assert not r.ok
        assert r.error == "boom"
        assert r.error_code == "timeout"

    def test_is_error_flag(self) -> None:
        r = _result_from_mcp(_FakeResult(structured={"error": "坏了"}, is_error=True))
        assert not r.ok
        assert "坏了" in r.error

    def test_text_content_parsed_as_json(self) -> None:
        r = _result_from_mcp(
            _FakeResult(content=[_FakeContent('{"ok": true, "data": [1,2]}')])
        )
        assert r.ok and r.data == [1, 2]

    def test_plain_text_content(self) -> None:
        r = _result_from_mcp(_FakeResult(content=[_FakeContent("纯文本结果")]))
        assert r.ok
        assert r.data == {"text": "纯文本结果"}

    def test_multiple_text_items_joined(self) -> None:
        r = _result_from_mcp(
            _FakeResult(content=[_FakeContent("a"), _FakeContent("b")])
        )
        assert r.ok
        assert r.data["text"] == "a\nb"

    def test_non_dict_structured_passed_through(self) -> None:
        r = _result_from_mcp(_FakeResult(structured=[1, 2, 3]))
        assert r.ok and r.data == [1, 2, 3]

    def test_empty_result(self) -> None:
        r = _result_from_mcp(_FakeResult())
        assert r.ok


class TestToolSchema:
    def test_v2_input_schema_field(self) -> None:
        class ToolV2:
            input_schema = {"type": "object", "properties": {"q": {"type": "string"}}}

        assert _tool_schema(ToolV2())["properties"] == {"q": {"type": "string"}}

    def test_v1_input_schema_camelcase_fallback(self) -> None:
        class ToolV1:
            inputSchema = {"type": "object", "properties": {"q": {"type": "string"}}}

        assert _tool_schema(ToolV1())["properties"] == {"q": {"type": "string"}}

    def test_missing_schema_returns_empty_object(self) -> None:
        class ToolNone:
            pass

        schema = _tool_schema(ToolNone())
        assert schema == {"type": "object", "properties": {}}


class TestUseMcpFlag:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [("1", True), ("true", True), ("yes", True), ("on", True), ("0", False), ("", False), ("no", False)],
    )
    def test_env_flag(self, monkeypatch, value: str, expected: bool) -> None:
        monkeypatch.setenv("USE_MCP", value)
        assert use_mcp() is expected
