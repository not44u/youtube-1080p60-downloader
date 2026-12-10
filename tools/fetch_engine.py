"""拉取官方 yt-dlp.exe 到 bin/yt-dlp/，供 external_engine 使用。

为什么需要它：YouTube 给旧版 yt-dlp 发 android_vr 客户端，那条线的媒体直链
经常在下载途中 403；新版默认的 tv / visionos 客户端没有这个问题。
仓库里不放 39MB 的二进制，克隆后用本脚本拉一次即可。

用法：
    python tools/fetch_engine.py
    python tools/fetch_engine.py --version 2026.10.26
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN_DIR = ROOT / "bin" / "yt-dlp"
TARGET = BIN_DIR / "yt-dlp.exe"

RELEASE_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
VERSION_URL = "https://github.com/yt-dlp/yt-dlp/releases/download/{version}/yt-dlp.exe"


def _proxy() -> str | None:
    sys.path.insert(0, str(ROOT))
    try:
        from proxy_util import detect_proxy

        return detect_proxy(None)
    except Exception:
        return None


def download(url: str, dest: Path, proxy: str | None) -> None:
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    opener.addheaders = [("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64)")]
    print(f"下载 {url}")
    if proxy:
        print(f"代理 {proxy}")
    with opener.open(url, timeout=120) as resp, dest.open("wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r  {done / 1048576:5.1f} / {total / 1048576:5.1f} MB", end="", flush=True)
    print()


def main() -> int:
    parser = argparse.ArgumentParser(description="拉取官方 yt-dlp.exe 到 bin/yt-dlp/")
    parser.add_argument("--version", default=None, help="指定版本，如 2026.10.26；默认最新")
    args = parser.parse_args()

    BIN_DIR.mkdir(parents=True, exist_ok=True)
    url = VERSION_URL.format(version=args.version) if args.version else RELEASE_URL
    proxy = _proxy()

    tmp = Path(tempfile.mkdtemp(prefix="ytdlp-")) / "yt-dlp.exe"
    try:
        download(url, tmp, proxy)
    except Exception as exc:  # noqa: BLE001
        print(f"✘ 下载失败：{exc}")
        print("  可以手动下载 https://github.com/yt-dlp/yt-dlp/releases/latest 里的 yt-dlp.exe，")
        print(f"  放进 {TARGET} 即可。")
        return 1

    if tmp.stat().st_size < 5 * 1024 * 1024:
        print("✘ 下载到的文件太小，可能被代理/网络拦截了")
        return 1

    tmp.replace(TARGET)
    # 清理旧版 onedir 结构残留（official build 是单文件）
    internal = BIN_DIR / "_internal"
    if internal.is_dir():
        import shutil

        shutil.rmtree(internal, ignore_errors=True)

    print(f"✔ 已安装：{TARGET}（{TARGET.stat().st_size / 1048576:.1f} MB）")
    return 0


if __name__ == "__main__":
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    sys.exit(main())
