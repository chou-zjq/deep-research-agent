"""模型盒子：辅助模型（fast）的初始化与默认标记。

背景：``FAST_MODEL`` 这个环境变量一直存在、CLI 也有 ``--fast``，但 Web 端
与流水线从来没读过它 —— 等于「配了不生效」。这里锁住修复后的行为。
"""

from __future__ import annotations

import pytest

from app.config import get_settings
from app.database import dao
from app.services import settings as model_settings


@pytest.fixture(autouse=True)
def _clear_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_fast_model_from_env_creates_second_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAST_MODEL", "tiny-model")
    get_settings.cache_clear()

    monkeypatch.setattr(dao, "get_settings_row", lambda key: None)
    saved: dict[str, list[dict]] = {}

    def _put(key, value):  # noqa: ANN001
        saved[key] = value

    monkeypatch.setattr(dao, "put_settings_row", _put)

    entries = model_settings.load_models()

    assert [e["id"] for e in entries] == ["primary", "fast"]
    assert entries[1]["model"] == "tiny-model"
    # 辅助模型绝不能抢走「默认」标记，否则 get_primary 只能靠列表顺序蒙
    assert entries[1]["is_default"] is False
    assert entries[0]["is_default"] is True
    assert saved[dao.MODEL_SETTINGS_KEY] == entries


def test_saving_fast_entry_keeps_primary_default(monkeypatch: pytest.MonkeyPatch) -> None:
    primary = {
        "id": "primary",
        "provider": "custom",
        "label": "主模型",
        "base_url": "https://api.example.com/v1",
        "model": "main-model",
        "api_key": "sk-main",
        "temperature": 0.3,
        "max_tokens": 4096,
        "flags": {"supports_tool_calling": True, "supports_json_schema": True, "is_reasoning": False},
        "is_default": True,
    }
    monkeypatch.setattr(model_settings, "load_models", lambda: [dict(primary)])

    saved: dict[str, list[dict]] = {}
    monkeypatch.setattr(
        dao, "put_settings_row", lambda key, value: saved.update({key: value})
    )

    result = model_settings.save_models({"id": "fast", "model": "tiny-model"})
    by_id = {e["id"]: e for e in result}

    assert by_id["fast"]["is_default"] is False
    assert by_id["primary"]["is_default"] is True
    # key 留空 → 沿用主模型（构造客户端时才回落，落库保持空）
    assert by_id["fast"].get("api_key") == ""


def test_fast_llm_config_inherits_primary_key(monkeypatch: pytest.MonkeyPatch) -> None:
    primary = {
        "id": "primary",
        "provider": "custom",
        "label": "主模型",
        "base_url": "https://api.example.com/v1",
        "model": "main-model",
        "api_key": "sk-main",
        "temperature": 0.3,
        "max_tokens": 4096,
        "flags": {},
        "is_default": True,
    }
    fast = {
        "id": "fast",
        "provider": "custom",
        "label": "辅助",
        "base_url": "https://api.example.com/v1",
        "model": "tiny-model",
        "api_key": "",
        "temperature": 0.1,
        "max_tokens": 1024,
        "flags": {},
        "is_default": False,
    }
    monkeypatch.setattr(model_settings, "load_models", lambda: [primary, fast])
    monkeypatch.setattr(model_settings, "get_fast", lambda: fast)
    monkeypatch.setattr(model_settings, "get_primary", lambda: primary)

    client = model_settings.build_fast_client()
    assert client.config.model == "tiny-model"
    assert client.config.api_key == "sk-main", "没单独填 key 时应沿用主模型"
