"""共享 HTTP 抓取层：UA、TLS、重定向、编码猜测、错误映射。

search_web / fetch_webpage / search_github 都走这里，保证：
- 统一的 TLS 上下文（见 app/services/tls.py）
- 统一的超时与可重试判定
- 统一的错误码（ToolErrorCode）
- **进程内 TTL 缓存**：同一 URL 在 TTL 内只真抓一次

为什么要缓存：一次研究里同一页会被多个子任务、多轮回环重复抓
（实测某题把 github.com/modelcontextprotocol 抓了 5 次），
评测时同一批题反复跑也会重复付网络成本。缓存键是 URL，
命中直接返回解码后的文本，不占带宽也不占超时预算。
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import socket
import time
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from app.services.tls import get_ssl_context
from app.tools.registry import ToolErrorCode, ToolFailure

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# 国内站点常见编码，Bing RSS 直接给 GBK 字节
_ENCODING_HINTS = ("utf-8", "gb18030", "gbk", "big5", "latin-1")

#: 连接阶段超时。实测 sqlite.org 这类站点在国内网络下 connect 会一直挂到超时，
#: 10s 太长——它决定的是「多久放弃一个根本连不上的域名」。
CONNECT_TIMEOUT = float(os.getenv("HTTP_CONNECT_TIMEOUT", "6"))

#: 成功响应的缓存 TTL（秒），0 = 关闭缓存。
CACHE_TTL = float(os.getenv("HTTP_CACHE_TTL", "600"))

#: 缓存条数上限：单条正文最多几千字，256 条 ≈ 几 MB，可接受。
CACHE_MAX_ENTRIES = int(os.getenv("HTTP_CACHE_MAX_ENTRIES", "256"))

_CACHE: dict[str, tuple[float, tuple[str, int, str]]] = {}


def cache_clear() -> None:
    """清空抓取缓存（测试与「强制刷新」用）。"""
    _CACHE.clear()


def cache_stats() -> dict[str, int]:
    return {"entries": len(_CACHE)}


def _cache_get(key: str) -> tuple[str, int, str] | None:
    item = _CACHE.get(key)
    if item is None:
        return None
    expires_at, value = item
    if expires_at < time.monotonic():
        _CACHE.pop(key, None)
        return None
    return value


def _cache_put(key: str, value: tuple[str, int, str]) -> None:
    if CACHE_TTL <= 0:
        return
    if len(_CACHE) >= CACHE_MAX_ENTRIES:
        # 简单的 FIFO 淘汰：先清掉过期项，再扔掉最早的一条
        now = time.monotonic()
        expired = [k for k, (exp, _) in _CACHE.items() if exp < now]
        for k in expired:
            _CACHE.pop(k, None)
        if len(_CACHE) >= CACHE_MAX_ENTRIES:
            _CACHE.pop(next(iter(_CACHE)), None)
    _CACHE[key] = (time.monotonic() + CACHE_TTL, value)


def _decode(resp: httpx.Response) -> str:
    """按 header → meta charset → utf-8/gb18030 的顺序猜编码。

    Bing 的 RSS 会返回 GBK 字节却不带 charset，直接 utf-8 解会得到乱码。
    """
    raw = resp.content
    declared = resp.encoding
    candidates: list[str] = []
    if declared and declared.lower() not in {"ascii", "iso-8859-1"}:
        candidates.append(declared)

    head = raw[:2048].decode("ascii", "ignore")
    m = re.search(r'charset=["\']?([\w-]+)', head, re.I)
    if m:
        candidates.append(m.group(1))

    candidates.extend(_ENCODING_HINTS)
    for enc in candidates:
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


# --------------------------------------------------------------------------
# SSRF 防护
#
# 这个产品的核心动作就是「按模型给的 URL 去抓」，而模型拿到的 URL 可能来自
# 任意网页。没有这层校验时，一个搜索结果里放个 http://169.254.169.254/ 或
# http://127.0.0.1:8000/ 就能把内网响应读进证据池、再写进报告。
#
# 校验点三个：初始 URL、每次重定向后的 Location、DNS 解析出来的每个 IP。
# （解析后再发请求仍有 DNS rebinding 的理论窗口，单机场景接受；企业环境应
# 加出站代理或固定解析结果。）
# --------------------------------------------------------------------------

#: 只允许这两个端口：技术资料几乎不会跑在奇怪端口上，而内网管理面经常在。
ALLOWED_PORTS = frozenset({80, 443})

#: 额外拒绝网段（ipaddress 的 is_private 已覆盖大部分，这里补元数据/保留段）
_EXTRA_BLOCKED = tuple(
    ipaddress.ip_network(n)
    for n in (
        "169.254.0.0/16",  # 链路本地（云元数据 169.254.169.254 在这里）
        "100.64.0.0/10",   # CGNAT
        "192.0.0.0/24",    # IETF 协议分配
        "198.18.0.0/15",   # 基准测试段
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
)


def ssrf_guard_enabled() -> bool:
    """默认开启；确需抓内网时用 ALLOW_PRIVATE_NETWORKS=1 显式关闭。"""
    from app.config import get_settings

    return not get_settings().allow_private_networks


def is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """这个 IP 是否属于「不该由研究代理去访问」的范围。"""
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return True
    return any(ip in net for net in _EXTRA_BLOCKED if ip.version == net.version)


def _literal_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


async def assert_safe_url(url: str) -> None:
    """URL 不安全时抛 ``ToolFailure(BLOCKED)``。"""
    if not ssrf_guard_enabled():
        return

    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ToolFailure(
            f"只允许 http/https 链接（收到 {parsed.scheme or '空'}）：{url}",
            code=ToolErrorCode.BLOCKED,
        )

    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ToolFailure(f"URL 缺少主机名：{url}", code=ToolErrorCode.BLOCKED)

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if port not in ALLOWED_PORTS:
        raise ToolFailure(
            f"只允许 80/443 端口（收到 {port}）：{url}", code=ToolErrorCode.BLOCKED
        )

    literal = _literal_ip(host)
    if literal is not None:
        if is_blocked_ip(literal):
            raise ToolFailure(
                f"拒绝访问内网/保留地址：{host}（SSRF 防护）", code=ToolErrorCode.BLOCKED
            )
        return

    # 域名 → 解析出全部 IP 再判断：解析到内网等价于直接访问内网
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, port, type=socket.SOCK_STREAM
        )
    except socket.gaierror as exc:
        raise ToolFailure(
            f"域名解析失败：{host}", code=ToolErrorCode.NETWORK, retryable=True
        ) from exc

    for info in infos:
        raw = str(info[4][0]).split("%", 1)[0]
        ip = _literal_ip(raw)
        if ip is not None and is_blocked_ip(ip):
            raise ToolFailure(
                f"拒绝访问内网地址：{host} → {raw}（SSRF 防护）",
                code=ToolErrorCode.BLOCKED,
            )


async def _get_safely(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str],
    max_redirects: int = 4,
) -> httpx.Response:
    """手动跟随重定向，每一跳都重做 SSRF 校验。

    不能直接用 ``follow_redirects=True``：公网站点 302 到 127.0.0.1 就能
    绕过「只校验首个 URL」的实现。
    """
    current = url
    for _ in range(max_redirects + 1):
        await assert_safe_url(current)
        resp = await client.get(current, headers=headers, follow_redirects=False)
        if resp.status_code in {301, 302, 303, 307, 308}:
            location = resp.headers.get("location")
            if location:
                current = urljoin(current, location)
                continue
        return resp
    raise ToolFailure(f"重定向次数过多：{url}", code=ToolErrorCode.NETWORK, retryable=False)


async def fetch(
    url: str,
    *,
    timeout: float = 20.0,
    headers: dict[str, str] | None = None,
    follow_redirects: bool = True,
    use_cache: bool = True,
) -> tuple[str, int, str]:
    """GET 一个 URL，返回 ``(text, status, final_url)``。

    失败抛 ``ToolFailure``，错误码已归类，调用方无需自己判断 httpx 异常类型。
    ``use_cache=False`` 用于确需强制刷新的场景。
    """
    hdrs = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if headers:
        hdrs.update(headers)

    cache_key = f"{url}|{hash(frozenset(hdrs.items())) & 0xFFFF}" if use_cache else ""
    if cache_key:
        hit = _cache_get(cache_key)
        if hit is not None:
            return hit

    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=CONNECT_TIMEOUT),
            verify=get_ssl_context(),
        ) as client:
            resp = await _get_safely(
                client, url, headers=hdrs, max_redirects=4 if follow_redirects else 0
            )
    except httpx.ConnectTimeout as exc:
        # 连接超时 = 这个域名根本连不上，重试只会再等一个 CONNECT_TIMEOUT。
        # （读取超时不同：对方在思考，重试有意义。）
        raise ToolFailure(f"连接超时：{url}", code=ToolErrorCode.TIMEOUT, retryable=False) from exc
    except httpx.ReadTimeout as exc:
        raise ToolFailure(f"读取超时：{url}", code=ToolErrorCode.TIMEOUT, retryable=True) from exc
    except httpx.HTTPError as exc:
        raise ToolFailure(
            f"网络请求失败：{type(exc).__name__}: {exc}", code=ToolErrorCode.NETWORK, retryable=True
        ) from exc

    if resp.status_code == 404:
        raise ToolFailure(f"页面不存在（404）：{url}", code=ToolErrorCode.NOT_FOUND)
    if resp.status_code == 429:
        raise ToolFailure(f"被限流（429）：{url}", code=ToolErrorCode.RATE_LIMITED, retryable=True)
    if resp.status_code >= 500:
        raise ToolFailure(
            f"目标站点错误（{resp.status_code}）：{url}", code=ToolErrorCode.UPSTREAM, retryable=True
        )
    if resp.status_code >= 400:
        raise ToolFailure(
            f"请求被拒绝（{resp.status_code}）：{url}", code=ToolErrorCode.UPSTREAM
        )

    text = _decode(resp)
    result = (text, resp.status_code, str(resp.url))
    if cache_key and resp.status_code == 200 and text:
        _cache_put(cache_key, result)
    return result


async def fetch_bytes(
    url: str, *, timeout: float = 40.0, headers: dict[str, str] | None = None
) -> tuple[bytes, int, str]:
    """GET 一个 URL，返回原始字节 ``(body, status, final_url)``。

    为什么不复用 ``fetch()``：它会把响应按文本解码，PDF 一进解码就毁了。
    二进制不进 TTL 缓存（一篇 PDF 动辄几 MB，缓存几十篇就把进程撑爆）。
    """
    hdrs = {
        "User-Agent": USER_AGENT,
        "Accept": "application/pdf,application/octet-stream,*/*;q=0.8",
    }
    if headers:
        hdrs.update(headers)

    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=CONNECT_TIMEOUT),
            verify=get_ssl_context(),
        ) as client:
            resp = await _get_safely(client, url, headers=hdrs)
    except httpx.ConnectTimeout as exc:
        raise ToolFailure(f"连接超时：{url}", code=ToolErrorCode.TIMEOUT, retryable=False) from exc
    except httpx.ReadTimeout as exc:
        raise ToolFailure(f"读取超时：{url}", code=ToolErrorCode.TIMEOUT, retryable=True) from exc
    except httpx.HTTPError as exc:
        raise ToolFailure(
            f"网络请求失败：{type(exc).__name__}: {exc}", code=ToolErrorCode.NETWORK, retryable=True
        ) from exc

    if resp.status_code == 404:
        raise ToolFailure(f"文件不存在（404）：{url}", code=ToolErrorCode.NOT_FOUND)
    if resp.status_code >= 400:
        raise ToolFailure(
            f"请求被拒绝（{resp.status_code}）：{url}", code=ToolErrorCode.UPSTREAM
        )
    return resp.content, resp.status_code, str(resp.url)


def domain_of(url: str) -> str:
    """取域名（去掉 www.），用于 sources.domain 与来源可信度判断。"""
    from urllib.parse import urlparse

    try:
        host = urlparse(url).netloc.lower()
    except ValueError:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


async def fetch_json(
    url: str,
    *,
    timeout: float = 20.0,
    headers: dict[str, str] | None = None,
) -> tuple[Any, int]:
    import json

    text, status, _ = await fetch(url, timeout=timeout, headers=headers)
    try:
        return json.loads(text), status
    except json.JSONDecodeError as exc:
        raise ToolFailure(
            f"响应不是合法 JSON：{text[:120]}", code=ToolErrorCode.UPSTREAM
        ) from exc
