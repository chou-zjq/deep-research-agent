"""模型盒子（§4.9）服务层。

三条铁律：
1. **api_key 只进不出**：读接口一律返回掩码；``api_key`` 传空 = 不修改
2. **运行时以 settings 表为准**，.env 只提供首次启动的默认值；冲突时记日志
3. 每次创建 run 时把配置快照进 runs.model_snapshot_json（评测可比性）
"""

from __future__ import annotations

import logging
from typing import Any

from app.config import get_settings
from app.database import dao
from app.services.llm import LLMClient, LLMConfig
from app.services.masking import mask_secret
from app.services.providers import PROVIDERS, get_preset

logger = logging.getLogger(__name__)

DEFAULT_MODEL_ID = "primary"


def _default_entry() -> dict[str, Any]:
    """从 .env 构造首次启动的默认模型配置。"""
    s = get_settings()
    preset = get_preset(s.default_provider)
    return {
        "id": DEFAULT_MODEL_ID,
        "provider": s.default_provider,
        "label": preset.label,
        "base_url": s.default_base_url or preset.base_url,
        "model": s.default_model or preset.default_model,
        "api_key": s.default_api_key,
        "temperature": s.default_temperature,
        "max_tokens": s.default_max_tokens,
        "flags": {
            "supports_tool_calling": preset.supports_tool_calling,
            "supports_json_schema": preset.supports_json_schema,
            "is_reasoning": preset.is_reasoning,
        },
        "is_default": True,
    }


def load_models() -> list[dict[str, Any]]:
    """读全部模型配置（含明文 key，仅供服务层内部使用）。"""
    stored = dao.get_settings_row(dao.MODEL_SETTINGS_KEY)
    if not stored:
        entry = _default_entry()
        entries = [entry]
        # FAST_MODEL 之前只是「写了但没人读」：配置项存在、CLI 有 --fast，
        # 而 Web 端与流水线都没接。这里在首次启动时把它落成一条辅助模型记录，
        # 后续由「模型设置 → 辅助模型」维护。
        fast_model = (get_settings().fast_model or "").strip()
        if fast_model:
            fast_entry = dict(entry)
            fast_entry.update(
                {
                    "id": "fast",
                    "model": fast_model,
                    "api_key": get_settings().fast_api_key or entry["api_key"],
                    "is_default": False,
                }
            )
            entries.append(fast_entry)
        dao.put_settings_row(dao.MODEL_SETTINGS_KEY, entries)
        logger.info(
            "模型配置初始化自 .env：provider=%s model=%s（辅助模型：%s）",
            entry["provider"],
            entry["model"],
            fast_model or "未配置",
        )
        return entries

    if not isinstance(stored, list) or not stored:
        return [_default_entry()]

    # 与 .env 冲突时以表为准，并在启动日志里说明（§4.9.3）
    env_entry = _default_entry()
    for item in stored:
        if item.get("id") == DEFAULT_MODEL_ID and item.get("model") != env_entry["model"]:
            logger.info(
                "settings 表与 .env 冲突：以表为准（model=%s，.env=%s）",
                item.get("model"),
                env_entry["model"],
            )
    return stored


def masked_models() -> list[dict[str, Any]]:
    """对外序列化：**api_key 只出现掩码**。"""
    out: list[dict[str, Any]] = []
    for item in load_models():
        entry = {k: v for k, v in item.items() if k != "api_key"}
        entry["api_key_mask"] = mask_secret(item.get("api_key", ""))
        entry["has_api_key"] = bool(item.get("api_key"))
        out.append(entry)
    return out


def get_primary() -> dict[str, Any]:
    for item in load_models():
        if item.get("is_default"):
            return item
    models = load_models()
    return models[0] if models else _default_entry()


def get_fast() -> dict[str, Any] | None:
    """辅助模型（验证 / 澄清等轻任务）。

    没配置或 model 留空 → 返回 None，调用方回落到主模型。
    """
    for item in load_models():
        if item.get("id") == "fast" and str(item.get("model") or "").strip():
            return item
    return None


def to_llm_config(entry: dict[str, Any]) -> LLMConfig:
    preset = get_preset(entry.get("provider", "custom"))
    flags = entry.get("flags") or {}
    return LLMConfig(
        provider=entry.get("provider", "custom"),
        base_url=entry.get("base_url") or preset.base_url,
        api_key=entry.get("api_key", ""),
        model=entry.get("model") or preset.default_model,
        temperature=float(entry.get("temperature", 0.3)),
        max_tokens=int(entry.get("max_tokens", 4096)),
        supports_tool_calling=bool(
            flags.get("supports_tool_calling", preset.supports_tool_calling)
        ),
        supports_json_schema=bool(
            flags.get("supports_json_schema", preset.supports_json_schema)
        ),
        is_reasoning=bool(flags.get("is_reasoning", preset.is_reasoning)),
    )


def save_models(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    """保存配置。

    - 单条（带 ``id``）→ 更新该条
    - ``api_key`` 为空字符串 / 缺省 → **保留原 key**
    - 传 ``is_default=True`` → 其余条目取消默认
    """
    current = load_models()
    by_id = {item["id"]: item for item in current}

    incoming = payload if isinstance(payload, list) else [payload]
    for item in incoming:
        mid = item.get("id") or DEFAULT_MODEL_ID
        is_new = mid not in by_id
        base = dict(by_id.get(mid) or _default_entry())
        base["id"] = mid
        if is_new and mid != DEFAULT_MODEL_ID:
            # _default_entry() 自带 is_default=True；新增的辅助模型条目
            # 不能继承这个标记，否则主/辅两个都是默认，get_primary 只能靠列表顺序蒙。
            base["is_default"] = False
            # 也不要继承 .env 里的 key：用户可能在 UI 里换过主模型 key，
            # 留空让构造客户端时回落到「当前主模型的 key」才是对的。
            base["api_key"] = ""

        for field in ("provider", "base_url", "model", "label"):
            if item.get(field) is not None:
                base[field] = item[field]

        for field in ("temperature", "max_tokens"):
            if item.get(field) is not None:
                base[field] = item[field]

        # api_key 传空 = 不修改
        new_key = item.get("api_key")
        if isinstance(new_key, str) and new_key.strip():
            base["api_key"] = new_key.strip()

        # provider 变了但没给 flags → 用新预设的能力标记
        if item.get("provider") and item.get("flags") is None:
            preset = get_preset(item["provider"])
            base["flags"] = {
                "supports_tool_calling": preset.supports_tool_calling,
                "supports_json_schema": preset.supports_json_schema,
                "is_reasoning": preset.is_reasoning,
            }
        elif item.get("flags") is not None:
            base["flags"] = {**(base.get("flags") or {}), **item["flags"]}

        # base_url 留空则回落到预设
        if not base.get("base_url"):
            base["base_url"] = get_preset(base.get("provider", "custom")).base_url

        by_id[mid] = base

    result = list(by_id.values())

    # 处理默认标记
    default_ids = [i["id"] for i in incoming if i.get("is_default")]
    if default_ids:
        target = default_ids[0]
        for entry in result:
            entry["is_default"] = entry["id"] == target
    elif not any(e.get("is_default") for e in result):
        result[0]["is_default"] = True

    dao.put_settings_row(dao.MODEL_SETTINGS_KEY, result)
    logger.info("模型配置已保存：%s", [(e["id"], e["provider"], e["model"]) for e in result])
    return result


async def test_model(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """连通性测试（§4.9.1）。

    允许传未保存的临时配置（前端「填完就测」），但**不落库**。
    """
    entry: dict[str, Any]
    if payload and (payload.get("base_url") or payload.get("model")):
        base = dict(get_primary())
        base.update({k: v for k, v in payload.items() if v is not None})
        if not payload.get("api_key"):
            # 没填新 key 就用已存的
            base["api_key"] = get_primary().get("api_key", "")
        entry = base
    else:
        entry = get_primary()

    if not entry.get("api_key"):
        return {
            "ok": False,
            "latency_ms": 0,
            "model_echo": None,
            "error": "未配置 API Key",
            "error_code": "missing_key",
        }

    client = LLMClient(to_llm_config(entry))
    return await client.test_connection()


def build_primary_client() -> LLMClient:
    return LLMClient(to_llm_config(get_primary()))


def build_fast_client() -> LLMClient:
    """辅助模型客户端；没配置就回落到主模型。

    只有一个模型时行为与以前完全一致 —— 这是「可选加速」而不是新依赖。
    """
    fast = get_fast()
    if fast is None:
        return build_primary_client()

    cfg = to_llm_config(fast)
    primary = to_llm_config(get_primary())
    # 常见的省事配置：只填模型名，key / base_url 沿用主模型
    if not cfg.api_key:
        cfg.api_key = primary.api_key
    if not fast.get("base_url"):
        cfg.base_url = primary.base_url
    return LLMClient(cfg)


def available_providers() -> list[dict[str, Any]]:
    return [p.as_dict() for p in PROVIDERS.values()]
