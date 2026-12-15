"""密钥脱敏工具（§4.9.3 硬性要求）。

规则：密钥永不出现在 SSE 事件 payload、trace 摘要、日志、异常堆栈。
本模块提供三个层次：
  - ``mask_secret``  用于 UI 回显（保留可辨识的前缀与后 4 位）
  - ``redact``       用于任意字符串的兜底清洗（日志、异常、payload）
  - ``SecretFilter`` 挂在 logging 上，防止手滑 logger.info(f"...{key}")
"""

from __future__ import annotations

import logging
import re

# OpenAI 兼容体系里最常见的密钥形态：sk-xxxx
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9_\-\.]{8,}"),
    re.compile(r"(?i)\b(api[_-]?key\"?\s*[:=]\s*\"?)([A-Za-z0-9_\-]{8,})"),
)

_MASK_CHAR = "\u2022"  # •


def mask_secret(secret: str | None) -> str:
    """把密钥变成 ``sk-••••••4f2a`` 形式；空值返回空串。

    长度不足 8 的密钥不透露任何尾部字符，避免短 key 被反推。
    """
    if not secret:
        return ""
    secret = secret.strip()
    if len(secret) < 8:
        return _MASK_CHAR * 4
    prefix = secret[:3] if secret[:3].lower().startswith("sk-") else ""
    return f"{prefix}{_MASK_CHAR * 6}{secret[-4:]}"


def redact(text: str | None, *, max_len: int | None = None) -> str:
    """把字符串里所有疑似密钥替换成 ``sk-***``。

    ``max_len`` 用于错误原文截断（§4.9.1 要求错误原文截断 200 字）。
    """
    if not text:
        return ""
    out = str(text)
    for pattern in _SECRET_PATTERNS:
        if pattern.groups >= 2:
            # 保留 "api_key=" 这类前缀，只替换值
            out = pattern.sub(lambda m: f"{m.group(1)}sk-***", out)
        else:
            out = pattern.sub("sk-***", out)
    if max_len is not None and len(out) > max_len:
        out = out[:max_len] + "…"
    return out


class SecretFilter(logging.Filter):
    """logging 兜底过滤器：任何日志记录都先过一遍 redact。"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.msg, str):
                record.msg = redact(record.msg)
            if record.args:
                if isinstance(record.args, tuple):
                    record.args = tuple(
                        redact(a) if isinstance(a, str) else a for a in record.args
                    )
                elif isinstance(record.args, dict):
                    record.args = {
                        k: (redact(v) if isinstance(v, str) else v)
                        for k, v in record.args.items()
                    }
        except Exception:  # noqa: BLE001 - 过滤器自身绝不能抛异常
            pass
        return True


def install_log_filter(logger: logging.Logger | None = None) -> None:
    """把 SecretFilter 挂到指定 logger（默认 root）的所有 handler 上。"""
    target = logger or logging.getLogger()
    for handler in target.handlers:
        if not any(isinstance(f, SecretFilter) for f in handler.filters):
            handler.addFilter(SecretFilter())
