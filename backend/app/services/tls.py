"""TLS 校验上下文。

背景：本机（以及不少 Windows 开发机）存在企业级 TLS 解密代理，Python 自带的
``certifi`` 根证书库不包含被注入的本地根 CA，于是 httpx 报
``CERTIFICATE_VERIFY_FAILED: self-signed certificate in certificate chain``。
``curl.exe`` 之所以正常，是因为它走 Windows Schannel（系统证书库）。

解决：优先用 ``truststore`` 让 SSLContext 直接读 Windows 证书库；
没装 truststore 时回退到默认校验（不静默关闭校验 —— 关掉 verify 会让
密钥暴露在中间人面前，绝不可取）。
"""

from __future__ import annotations

import logging
import ssl

logger = logging.getLogger(__name__)

_ctx: ssl.SSLContext | bool | None = None


def get_ssl_context() -> ssl.SSLContext | bool:
    """返回可直接传给 httpx ``verify=`` 的对象（进程内缓存）。"""
    global _ctx
    if _ctx is not None:
        return _ctx

    try:
        import truststore

        _ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        logger.debug("TLS: 使用操作系统证书库（truststore）")
    except Exception as exc:  # noqa: BLE001
        logger.debug("TLS: truststore 不可用（%s），回退 certifi 默认校验", exc)
        _ctx = True
    return _ctx
