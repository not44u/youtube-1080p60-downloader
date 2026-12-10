"""找一个可用的 JavaScript 运行时给 yt-dlp 用。

新版 yt-dlp 的 YouTube 提取器需要 JS 运行时（默认只认 deno）来做
签名/n-参数解密，没有的话会走降级客户端、缺部分格式。这里优先用
系统里的 node（>=22），找不到就让 yt-dlp 走降级方案，不影响基本下载。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from typing import Optional

NODE_MIN_VERSION = (22, 0, 0)


def _version_tuple(text: str) -> tuple[int, ...]:
    match = re.search(r"v?(\d+)\.(\d+)\.(\d+)", text or "")
    if not match:
        return (0,)
    return tuple(int(x) for x in match.groups())


def _node_candidates() -> list[str]:
    candidates: list[str] = []
    env = os.environ.get("YTDLP_NODE", "").strip()
    if env:
        candidates.append(env)
    with_path = shutil.which("node")
    if with_path:
        candidates.append(with_path)
    for extra in (
        r"F:\TOOL\node.js\node.exe",
        r"C:\Program Files\nodejs\node.exe",
        r"C:\Program Files (x86)\nodejs\node.exe",
    ):
        candidates.append(extra)
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA") or ""
        if local:
            candidates.extend(str(p) for p in Path(local).glob("Programs/nodejs/node.exe"))
        candidates.extend(str(p) for p in Path(r"C:\nvm4w\nodejs").glob("node.exe"))
    # 去重且保持顺序
    seen: set[str] = set()
    unique = []
    for path in candidates:
        key = os.path.normcase(path)
        if key in seen or not os.path.isfile(path):
            continue
        seen.add(key)
        unique.append(path)
    return unique


@lru_cache(maxsize=1)
def find_node() -> Optional[str]:
    """返回版本 >= 22 的 node.exe 路径，没有就 None。"""
    for path in _node_candidates():
        try:
            completed = subprocess.run(
                [path, "--version"],
                capture_output=True,
                text=True,
                timeout=8,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError):
            continue
        version = _version_tuple(completed.stdout)
        if version >= NODE_MIN_VERSION:
            return path
    return None


def js_runtimes_option() -> dict:
    """构造 yt-dlp 的 ``js_runtimes`` 参数；没有可用 node 时返回空 dict。"""
    node = find_node()
    if node:
        return {"node": {"path": node}}
    # 交给 yt-dlp 默认值（deno）
    return {}


def js_runtime_note() -> str:
    node = find_node()
    if node:
        return f"JS 运行时：node ({node})"
    return "未找到 node>=22，yt-dlp 将使用降级客户端（个别视频可能缺高帧率格式）"
