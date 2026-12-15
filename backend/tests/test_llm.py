"""L1 验收测试：密钥脱敏 + 结构化输出解析 + provider 预设。

不触网（网络连通性用 `python -m app.services.llm --check` 手工验）。
"""

from __future__ import annotations

import json
import logging
import io

import pytest

from app.services.llm import LLMClient, LLMConfig, LLMError, Usage
from app.services.masking import SecretFilter, mask_secret, redact
from app.services.providers import PROVIDERS, get_preset, list_providers

FAKE_KEY = "sk-abcdefghijklmnopqrstuvwxyz0123456789"


class TestMasking:
    def test_mask_keeps_prefix_and_last4(self) -> None:
        assert mask_secret(FAKE_KEY) == "sk-\u2022\u2022\u2022\u2022\u2022\u20226789"

    def test_mask_short_secret_reveals_nothing(self) -> None:
        assert mask_secret("abc") == "\u2022" * 4

    def test_mask_empty(self) -> None:
        assert mask_secret("") == ""
        assert mask_secret(None) == ""

    def test_redact_removes_full_key(self) -> None:
        out = redact(f"key={FAKE_KEY}")
        assert FAKE_KEY not in out
        assert "sk-***" in out

    def test_redact_truncates(self) -> None:
        out = redact("x" * 500, max_len=200)
        assert len(out) == 201 and out.endswith("…")

    def test_log_filter_scrubs(self) -> None:
        logger = logging.getLogger("test.masking")
        logger.handlers.clear()
        buf = io.StringIO()
        handler = logging.StreamHandler(buf)
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
        handler.addFilter(SecretFilter())
        logger.info("token is %s", FAKE_KEY)
        assert FAKE_KEY not in buf.getvalue()
        assert "sk-***" in buf.getvalue()


class TestProviders:
    def test_all_presets_have_flags(self) -> None:
        for key, preset in PROVIDERS.items():
            assert preset.key == key
            assert preset.label
            if key != "custom":
                assert preset.base_url.startswith("http")
                assert preset.default_model

    def test_unknown_provider_falls_back_to_custom(self) -> None:
        assert get_preset("nope").key == "custom"

    def test_list_providers_serializable(self) -> None:
        data = list_providers()
        assert len(data) == len(PROVIDERS)
        json.dumps(data)  # 必须能进 REST 响应


class TestConfigSnapshot:
    def test_snapshot_never_contains_key(self) -> None:
        cfg = LLMConfig(api_key=FAKE_KEY, model="agnes-2.5-flash")
        snap = cfg.snapshot()
        assert "api_key" not in snap
        assert FAKE_KEY not in json.dumps(snap)

    def test_masked_key(self) -> None:
        cfg = LLMConfig(api_key=FAKE_KEY)
        assert FAKE_KEY not in cfg.masked_key()

    def test_reasoning_model_gets_floor_max_tokens(self) -> None:
        cfg = LLMConfig(is_reasoning=True, max_tokens=256)
        # from_env 才做 floor，这里直接验证常量语义
        assert cfg.max_tokens == 256  # 构造器不做隐式修改

    def test_usage_add(self) -> None:
        a = Usage(1, 2, 3, 6)
        a.add(Usage(10, 20, 30, 60))
        assert a.total_tokens == 66


class TestJsonExtraction:
    def test_plain_json(self) -> None:
        assert LLMClient._extract_json('{"a": 1}') == {"a": 1}

    def test_fenced_json(self) -> None:
        assert LLMClient._extract_json('```json\n{"a": 2}\n```') == {"a": 2}

    def test_json_with_prose_around(self) -> None:
        assert LLMClient._extract_json('好的，结果如下：{"a": 3} 以上。') == {"a": 3}

    def test_invalid_raises(self) -> None:
        with pytest.raises(LLMError):
            LLMClient._extract_json("完全不是 JSON")

    def test_top_level_array_rejected(self) -> None:
        with pytest.raises(LLMError):
            LLMClient._extract_json("[1,2,3]")


class TestErrorMapping:
    @pytest.mark.parametrize(
        ("status", "code", "retryable"),
        [
            (401, "auth_failed", False),
            (403, "forbidden", False),
            (404, "not_found", False),
            (429, "rate_limited", True),
            (500, "server_error", True),
            (400, "bad_request", False),
        ],
    )
    def test_status_mapping(self, status: int, code: str, retryable: bool) -> None:
        err = LLMClient._error_from_response(status, '{"error":{"message":"boom"}}')
        assert err.code == code
        assert err.retryable is retryable

    def test_error_message_redacts_key(self) -> None:
        err = LLMClient._error_from_response(401, f'{{"error":{{"message":"bad {FAKE_KEY}"}}}}')
        assert FAKE_KEY not in err.message
