"""Provider 预设表（§4.9.1）。

选中 provider 即自动填好 base_url 与默认 model 名；`custom` 允许任意
OpenAI 兼容端点。能力标记直接决定运行时行为，必须显式声明：

  - supports_tool_calling: False 时 Agent 模式几乎不可用 → UI 警告
  - supports_json_schema:  False 时结构化输出降级为 prompt 约束 + 解析重试
  - is_reasoning:          推理模型，max_tokens 默认给到 >= 1024
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class ProviderPreset:
    key: str
    label: str
    base_url: str
    default_model: str
    models: tuple[str, ...] = field(default_factory=tuple)
    supports_tool_calling: bool = True
    supports_json_schema: bool = True
    is_reasoning: bool = False
    default_max_tokens: int = 4096
    docs_url: str = ""

    def as_dict(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "base_url": self.base_url,
            "default_model": self.default_model,
            "models": list(self.models),
            "flags": {
                "supports_tool_calling": self.supports_tool_calling,
                "supports_json_schema": self.supports_json_schema,
                "is_reasoning": self.is_reasoning,
            },
            "default_max_tokens": self.default_max_tokens,
            "docs_url": self.docs_url,
        }


PROVIDERS: dict[str, ProviderPreset] = {
    "agnes": ProviderPreset(
        key="agnes",
        label="Agnes AI",
        base_url="https://apihub.agnes-ai.com/v1",
        default_model="agnes-2.5-flash",
        models=(
            "agnes-2.5-flash",
            "agnes-3.0-flash",
            "agnes-2.5-pro-alpha",
            "agnes-2.5-pro-beta",
        ),
        # 已实测：tool_calls 与 response_format=json_schema 均可用，
        # 且返回 reasoning_content → is_reasoning=True。
        supports_tool_calling=True,
        supports_json_schema=True,
        is_reasoning=True,
        default_max_tokens=4096,
        docs_url="https://wiki.agnes-ai.com/zh-Hans/docs/quickstart",
    ),
    "deepseek": ProviderPreset(
        key="deepseek",
        label="DeepSeek",
        base_url="https://api.deepseek.com/v1",
        default_model="deepseek-chat",
        models=("deepseek-chat", "deepseek-reasoner"),
        supports_tool_calling=True,
        supports_json_schema=True,
        is_reasoning=False,
        default_max_tokens=4096,
        docs_url="https://api-docs.deepseek.com/",
    ),
    "openai": ProviderPreset(
        key="openai",
        label="OpenAI",
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        models=("gpt-4o-mini", "gpt-4o", "gpt-4.1-mini", "gpt-4.1"),
        supports_tool_calling=True,
        supports_json_schema=True,
        is_reasoning=False,
        default_max_tokens=4096,
        docs_url="https://platform.openai.com/docs",
    ),
    "qwen": ProviderPreset(
        key="qwen",
        label="通义千问（DashScope 兼容模式）",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen-plus",
        models=("qwen-plus", "qwen-max", "qwen-turbo", "qwen3-max"),
        supports_tool_calling=True,
        supports_json_schema=True,
        is_reasoning=False,
        default_max_tokens=4096,
        docs_url="https://help.aliyun.com/zh/model-studio/",
    ),
    "glm": ProviderPreset(
        key="glm",
        label="智谱 GLM",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        default_model="glm-4-plus",
        models=("glm-4-plus", "glm-4-air", "glm-4-flash"),
        supports_tool_calling=True,
        supports_json_schema=False,
        is_reasoning=False,
        default_max_tokens=4096,
        docs_url="https://open.bigmodel.cn/dev/api",
    ),
    "kimi": ProviderPreset(
        key="kimi",
        label="Moonshot Kimi",
        base_url="https://api.moonshot.cn/v1",
        default_model="moonshot-v1-8k",
        models=("moonshot-v1-8k", "moonshot-v1-32k", "kimi-k2-0905-preview"),
        supports_tool_calling=True,
        supports_json_schema=False,
        is_reasoning=False,
        default_max_tokens=4096,
        docs_url="https://platform.moonshot.cn/docs",
    ),
    "doubao": ProviderPreset(
        key="doubao",
        label="豆包（火山方舟）",
        base_url="https://ark.cn-beijing.volces.com/api/v3",
        default_model="doubao-pro-32k",
        models=("doubao-pro-32k", "doubao-pro-128k", "doubao-lite-32k"),
        supports_tool_calling=True,
        supports_json_schema=False,
        is_reasoning=False,
        default_max_tokens=4096,
        docs_url="https://www.volcengine.com/docs/82379",
    ),
    "custom": ProviderPreset(
        key="custom",
        label="自定义（任意 OpenAI 兼容端点）",
        base_url="",
        default_model="",
        models=(),
        supports_tool_calling=True,
        supports_json_schema=True,
        is_reasoning=False,
        default_max_tokens=4096,
        docs_url="",
    ),
}

DEFAULT_PROVIDER = "agnes"


def get_preset(provider: str) -> ProviderPreset:
    """取预设；未知 provider 回退到 custom，绝不抛异常（避免一个错配置让服务起不来）。"""
    return PROVIDERS.get(provider, PROVIDERS["custom"])


def list_providers() -> list[dict]:
    return [p.as_dict() for p in PROVIDERS.values()]
