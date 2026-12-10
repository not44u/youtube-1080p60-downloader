"""拉取官方 yt-dlp 到 bin/yt-dlp/，供 external_engine 使用。

为什么需要它：YouTube 给旧版 yt-dlp 发 android_vr 客户端，那条线的媒体直链
经常在下载途中 403；新版默认的 tv / visionos 客户端没有这个问题。
仓库里不放 39MB 的二进制，克隆后用本脚本拉一次即可。

默认拉 **onedir 版**（yt-dlp_win.zip：yt-dlp.exe + _internal/）。它启动时不解压，
比单文件版快，也不受临时目录限制（单文件版要往 %TEMP% 解压，临时目录受限时会失败）。

用法：
    python tools/fetch_engine.py
    python tools/fetch_engine.py --version 2026.10.26
    python tools/fetch_engine.py --onefile     # 只用单文件版
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN_DIR = ROOT / "bin" / "yt-dlp"
TARGET = BIN_DIR / "yt-dlp.exe"

ZIP_RELEASE = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp_win.zip"
ZIP_VERSION = "https://github.com/yt-dlp/yt-dlp/releases/download/{version}/yt-dlp_win.zip"
EXE_RELEASE = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
EXE_VERSION = "https://github.com/yt-dlp/yt-dlp/releases/download/{version}/yt-dlp.exe"


def _proxy() -> str | None:
    sys.path.insert(0, str(ROOT))
    try:
        from proxy_util import detect_proxy

        return detect_proxy(None)
    except Exception:
        return None


def _report(done: int, total: int) -> None:
    """每 10% 打一行，避免刷屏（PowerShell 窗口对超长 \\r 行不友好）。"""
    if not total:
        return
    step = max(1, total // 10)
    if done // step != (done - 1) // step or done >= total:
        print(f"  {done / 1048576:5.1f} / {total / 1048576:5.1f} MB", flush=True)


def _download_via_tunnel(url: str, dest: Path, proxy: str) -> None:
    """自己 CONNECT 到代理再 TLS，避免本地 DNS 被污染导致超时。会手动跟随 302。"""
    import http.client
    from urllib.parse import urlsplit

    proxy_host, _, proxy_port = proxy.split("://", 1)[-1].partition(":")
    proxy_port = int(proxy_port or 7897)
    current = url
    for _hop in range(6):
        parts = urlsplit(current)
        if parts.scheme != "https":
            raise RuntimeError(f"不支持跳转到 {current}")
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        conn = http.client.HTTPSConnection(proxy_host, proxy_port, timeout=120)
        conn.set_tunnel(parts.hostname, 443)
        try:
            conn.request("GET", path, headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*"})
            resp = conn.getresponse()
            if resp.status in (301, 302, 303, 307, 308):
                location = resp.getheader("Location")
                if not location:
                    raise RuntimeError("跳转缺少 Location")
                current = location if location.startswith("http") else "https://" + parts.netloc + location
                continue
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status} {resp.reason}")
            total = int(resp.getheader("Content-Length") or 0)
            done = 0
            with dest.open("wb") as out:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    done += len(chunk)
                    if total:
                        _report(done, total)
            print()
            return
        finally:
            conn.close()
    raise RuntimeError("跳转次数过多")


def download(url: str, dest: Path, proxy: str | None) -> None:
    print(f"下载 {url}")
    if proxy:
        print(f"代理 {proxy}")
    if proxy:
        _download_via_tunnel(url, dest, proxy)
        return

    opener = urllib.request.build_opener()
    opener.addheaders = [("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64)")]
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
                _report(done, total)
    print()


def install_zip(url: str, proxy: str | None) -> None:
    """下载 yt-dlp_win.zip 并解压到 bin/yt-dlp/（onedir：exe + _internal）。"""
    archive = BIN_DIR / "_yt-dlp.zip"
    try:
        download(url, archive, proxy)
    finally:
        pass
    if archive.stat().st_size < 5 * 1024 * 1024:
        archive.unlink(missing_ok=True)
        raise RuntimeError("下载到的压缩包太小，可能被代理/网络拦截了")

    # 清掉旧内容，避免残留旧版 dll
    for item in BIN_DIR.iterdir():
        if item.name == archive.name:
            continue
        if item.is_dir():
            shutil.rmtree(item, ignore_errors=True)
        else:
            item.unlink(missing_ok=True)

    with zipfile.ZipFile(archive) as zf:
        zf.extractall(BIN_DIR)
    archive.unlink(missing_ok=True)

    if not TARGET.is_file():
        # 有些包会多套一层目录
        nested = next(BIN_DIR.glob("*/yt-dlp.exe"), None)
        if nested:
            for item in nested.parent.iterdir():
                item.replace(BIN_DIR / item.name)
            nested.parent.rmdir()
    if not TARGET.is_file():
        raise RuntimeError("压缩包里没找到 yt-dlp.exe")


def main() -> int:
    parser = argparse.ArgumentParser(description="拉取官方 yt-dlp 到 bin/yt-dlp/")
    parser.add_argument("--version", default=None, help="指定版本，如 2026.10.26；默认最新")
    parser.add_argument("--onefile", action="store_true", help="用单文件版（启动时要解压到 %TEMP%）")
    args = parser.parse_args()

    BIN_DIR.mkdir(parents=True, exist_ok=True)
    proxy = _proxy()

    if args.onefile:
        url = EXE_VERSION.format(version=args.version) if args.version else EXE_RELEASE
        tmp = BIN_DIR / "_yt-dlp.download"
        try:
            download(url, tmp, proxy)
            if tmp.stat().st_size < 5 * 1024 * 1024:
                raise RuntimeError("下载到的文件太小，可能被代理/网络拦截了")
            tmp.replace(TARGET)
        except Exception as exc:  # noqa: BLE001
            print(f"✘ 下载失败：{exc}")
            tmp.unlink(missing_ok=True)
            return 1
    else:
        url = ZIP_VERSION.format(version=args.version) if args.version else ZIP_RELEASE
        try:
            install_zip(url, proxy)
        except Exception as exc:  # noqa: BLE001
            print(f"✘ 下载/解压失败：{exc}")
            print("  可以手动下载 https://github.com/yt-dlp/yt-dlp/releases/latest 里的")
            print(f"  yt-dlp_win.zip，解压到 {BIN_DIR} 即可。")
            return 1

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
