"""一键体检：确认依赖、代理、下载引擎、YouTube 通道是否都正常。

用法：python health_check.py（或双击 health-check.bat）
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

if sys.platform == "win32":
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

OK = "✔"
BAD = "✘"
WARN = "⚠"

TEST_VIDEO = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
PROBE_MB = 8


def _probe_download(job, info, pick, mb: int) -> tuple[float, float]:
    """用真实下载引擎拉 mb 兆，返回 (MB, 秒)。被中断会抛异常。"""
    import external_engine

    state = {"bytes": 0, "start": None}

    def on_progress(payload: dict) -> None:
        if payload.get("stage") != "downloading":
            return
        if state["start"] is None:
            state["start"] = time.time()
        state["bytes"] = int(payload.get("downloaded") or 0)

    started = time.time()
    external_engine.download(
        job,
        info,
        pick.format_selector(with_audio=not pick.is_audio_only),
        on_log=lambda _m: None,
        on_progress=on_progress,
        cancel_event=None,
        summary="",
        limit_bytes=mb * 1024 * 1024,
    )
    seconds = max(0.1, time.time() - started)
    return state["bytes"] / 1048576, seconds


def main() -> int:
    problems = 0

    print("=" * 60)
    print(" YouTube 下载器 · 一键体检")
    print("=" * 60)

    # 1. 依赖
    try:
        import yt_dlp

        print(f"{OK} Python yt-dlp {yt_dlp.version.__version__}（仅作后备）")
    except ImportError:
        print(f"{WARN} 没装 Python 版 yt-dlp（后备引擎不可用，主引擎不受影响）")

    from downloader import environment_problems, ffmpeg_path

    ff = ffmpeg_path()
    if ff:
        print(f"{OK} ffmpeg {ff}")
    else:
        print(f"{BAD} 没找到 ffmpeg —— 1080p 音视频无法合并")
        problems += 1
    for p in environment_problems():
        if "ffmpeg" not in p:
            print(f"{WARN} {p}")

    try:
        import tkinter

        print(f"{OK} 图形界面可用（Tk {tkinter.TkVersion}）")
    except Exception:
        print(f"{WARN} 图形界面不可用，只能用命令行")

    # 2. 下载引擎
    import external_engine

    exe = external_engine.find_external_ytdlp()
    if exe:
        print(f"{OK} 下载引擎 {exe}")
    else:
        print(f"{BAD} 没找到新版 yt-dlp 引擎：双击 setup-engine.bat 拉取")
        problems += 1

    # 3. 代理
    from proxy_util import detect_proxy

    proxy = detect_proxy(None)
    if proxy:
        print(f"{OK} 代理 {proxy}")
    else:
        print(f"{WARN} 没检测到代理 —— 国内直连 YouTube 通常不通")

    if not exe:
        return 1

    # 4. 取视频信息
    print("\n正在测试 YouTube 连接（约 10 秒）…")
    from downloader import DownloadJob, YouTubeDownloader

    job = DownloadJob(
        url=TEST_VIDEO,
        output_dir=str(Path(__file__).parent / "tmp" / "healthcheck"),
        preset="1080",
        auto_proxy=True,
    )
    downloader = YouTubeDownloader(job, on_log=lambda _m: None)
    try:
        downloader.prepare()
        info = downloader.fetch_info()
        print(f"{OK} 取到视频信息：{info.get('title')}")
        print(f"  可用格式 {len(info.get('formats') or [])} 条")
    except Exception as exc:
        print(f"{BAD} 取视频信息失败：{str(exc).splitlines()[-1][:160]}")
        print("  → 检查代理节点是否可用 / 是否需要浏览器 Cookies")
        return 1

    # 5. 选流
    from format_picker import pick_formats

    pick = pick_formats(info, job.preset)
    print(f"{OK} 默认预设会选：{pick.summary()}")
    if pick.note:
        print(f"  说明：{pick.note}")

    # 6. 真拉一段数据
    print(f"\n正在试拉 {PROBE_MB}MB 视频数据（验证大流量不被掐断）…")
    job.use_external_engine = True
    try:
        mb, seconds = _probe_download(job, info, pick, PROBE_MB)
    except Exception as exc:  # noqa: BLE001
        print(f"{BAD} 下载被中断：{str(exc).splitlines()[-1][:160]}")
        print("  → 这个节点扛不住大流量，换节点再试（见 README「怎么知道哪个节点能扛住」）")
        return 1

    speed = mb / max(seconds, 0.01)
    if mb < PROBE_MB * 0.5:
        print(f"{BAD} 只拉到 {mb:.1f}MB 就停了")
        return 1

    print(f"{OK} {mb:.1f}MB / {seconds:.1f}s ≈ {speed:.1f} MB/s")
    print(f"  按这个速度：600MB 约 {600 / max(speed, 0.01) / 60:.1f} 分钟，"
          f"2GB 约 {2 * 1024 / max(speed, 0.01) / 60:.0f} 分钟")
    return 1 if problems else 0


if __name__ == "__main__":
    code = main()
    print("\n" + "=" * 60)
    if code == 0:
        print(" 体检通过，可以正常下载了。双击 start-gui.bat 开始用。")
    else:
        print(" 有项目没通过，按上面的提示处理；也可以把这段输出发给我。")
    print("=" * 60)
    try:
        if sys.stdin and sys.stdin.isatty():
            input("\n按回车退出…")
    except (EOFError, OSError):
        pass
    sys.exit(code)
