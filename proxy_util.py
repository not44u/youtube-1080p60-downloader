"""代理探测工具。

国内网络直连 YouTube 基本不通，需要走本地代理（Clash / v2ray / Shadowsocks 等）。
这个模块尽量自动找出一个可用代理，找不到就返回 None（直连）。
"""

from __future__ import annotations

import os
import socket
from typing import Optional

# 常见的本地代理端口：Clash(7890/7897)、v2rayN(10808/10809)、SSR(1080)、
# 某些客户端的 7891(混合端口)、20171(ExpressVPN) 等
COMMON_PORTS = (7897, 7890, 7891, 10808, 10809, 1080, 20171, 2080, 2334)


def _port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _from_env() -> Optional[str]:
    for name in ("YTDLP_PROXY", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        value = os.environ.get(name, "").strip()
        if value:
            return _normalize(value)
    return None


def _from_windows_registry() -> Optional[str]:
    """读取 IE/系统代理设置（Clash 等客户端会写这里）。"""
    if os.name != "nt":
        return None
    try:
        import winreg
    except ImportError:  # pragma: no cover
        return None

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if not enabled:
                return None
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
    except OSError:
        return None

    server = str(server or "").strip()
    if not server:
        return None
    # ProxyServer 可能是 "127.0.0.1:7897"，也可能是
    # "http=127.0.0.1:7897;https=127.0.0.1:7897"
    if "=" in server:
        mapping = dict(
            item.split("=", 1) for item in server.split(";") if "=" in item
        )
        server = mapping.get("https") or mapping.get("http") or ""
        if not server:
            return None
    return _normalize(server)


def _from_local_ports() -> Optional[str]:
    for port in COMMON_PORTS:
        if _port_open("127.0.0.1", port):
            return f"http://127.0.0.1:{port}"
    return None


def _normalize(value: str) -> str:
    value = value.strip()
    if value.startswith("socks5h://") or value.startswith("socks5://") or value.startswith("http://") or value.startswith("https://"):
        return value
    if "://" not in value:
        return f"http://{value}"
    return value


def detect_proxy(explicit: Optional[str] = None) -> Optional[str]:
    """按优先级找代理：显式参数 > 环境变量 > 系统中代理设置 > 扫描本地端口。"""
    if explicit:
        explicit = explicit.strip()
        if explicit.lower() in {"none", "off", "direct", "直连"}:
            return None
        explicit = _normalize(explicit)
        hostport = explicit.split("://", 1)[-1]
        if "@" in hostport:  # 带认证的代理不做端口探测
            return explicit
        host, _, port = hostport.rpartition(":")
        if host and port.isdigit() and _port_open(host.strip("[]"), int(port)):
            return explicit
        return explicit  # 端口没开也先返回，让 yt-dlp 报明确的错

    for probe in (_from_env, _from_windows_registry, _from_local_ports):
        found = probe()
        if found:
            return found
    return None


def apply_proxy_env(proxy_url: Optional[str]) -> None:
    """把代理写进当前进程的环境变量，方便 yt-dlp / ffmpeg 使用。"""
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        if proxy_url:
            os.environ[name] = proxy_url
        else:
            os.environ.pop(name, None)


def describe(proxy_url: Optional[str]) -> str:
    return f"代理 {proxy_url}" if proxy_url else "直连"
