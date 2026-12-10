"""YouTube 1080p60+ 下载器 —— 命令行入口。

示例：

    python main.py https://www.youtube.com/watch?v=xxxx
    python main.py https://youtu.be/xxxx -p 2160 --h264
    python main.py "https://www.youtube.com/playlist?list=xxxx" --playlist --items 1-5
    python main.py https://youtu.be/xxxx --info          # 只看会下载什么规格
    python main.py https://youtu.be/xxxx --list-formats  # 列出全部格式
"""

from __future__ import annotations

import argparse
import concurrent.futures
import sys
import time
import traceback

from downloader import (
    DownloadCancelled,
    DownloadJob,
    UserFacingError,
    YouTubeDownloader,
    default_download_dir,
    environment_problems,
    is_playlist_url,
)
from format_picker import (
    CODEC_COMPAT,
    CODEC_MODERN,
    CODEC_SMALLEST,
    PRESETS,
    describe_formats,
    get_preset,
    human_size,
)
from runtime_util import find_node

BANNER = "YouTube 1080p60+ 下载器（yt-dlp 内核）"

# Windows 控制台默认不是 UTF-8，输出 emoji/中文前先切一下
if sys.platform == "win32":
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="yt1080",
        description=BANNER,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "画质预设：" + "  ".join(f"{k}={v.label}" for k, v in PRESETS.items()) + "\n"
            "默认行为：优先 1080p 60fps，源视频没有就自动回退并把实际规格打印出来。"
        ),
    )
    parser.add_argument("urls", nargs="+", help="YouTube 视频/播放列表链接（可多个）")
    parser.add_argument("-p", "--preset", default="1080", choices=sorted(PRESETS), help="画质预设，默认 1080")
    parser.add_argument("-o", "--outdir", default=None, help="保存目录，默认 下载/YouTube1080p")
    parser.add_argument("--h264", action="store_true", help="兼容模式：只取 H.264（任何设备都能播）")
    parser.add_argument("--small", action="store_true", help="体积优先：优先 AV1")
    parser.add_argument("--proxy", default=None, help="代理，如 http://127.0.0.1:7897；none=强制直连")
    parser.add_argument("--no-auto-proxy", action="store_true", help="不自动探测系统代理")
    parser.add_argument("--cookies-from-browser", default=None, choices=["chrome", "edge", "firefox", "brave", "opera", "vivaldi", "safari", "chromium"],
                        help="用浏览器已登录的 Cookies（遇到人机验证/年龄限制时用）")
    parser.add_argument("--cookies", default=None, metavar="FILE", help="cookies.txt 路径")
    parser.add_argument("--playlist", action="store_true", help="整列下载（URL 为播放列表时）")
    parser.add_argument("--items", default=None, metavar="如 1-5", help="播放列表范围")
    parser.add_argument("--subs", action="store_true", help="下载并内嵌字幕")
    parser.add_argument("--thumbnail", action="store_true", help="下载并内嵌封面")
    parser.add_argument("--no-metadata", action="store_true", help="不写入元数据")
    parser.add_argument("--workers", type=int, default=4, help="分片并发数，默认 4")
    parser.add_argument("--rate-limit", default=None, metavar="如 8M", help="限速")
    parser.add_argument("--jobs", type=int, default=1, help="同时下载几个链接，默认 1")
    parser.add_argument("--info", action="store_true", help="只探测：显示会选中的规格，不下载")
    parser.add_argument("--list-formats", action="store_true", help="列出全部可用格式后退出")
    parser.add_argument("--simulate", action="store_true",
                        help="走完整的选流/合并流程但不下载媒体字节（验证用，不耗流量）")
    parser.add_argument("--players", default=None, metavar="CLIENT",
                        help="强制 yt-dlp 的 player client（android_vr/ios/tv/web…），排查 403 用")
    parser.add_argument("--attempts", type=int, default=3, help="网络类错误自动重试次数，默认 3")
    parser.add_argument("--js", action="store_true", help="启用 node JS 运行时（默认关闭，见 README 说明）")
    parser.add_argument("-v", "--verbose", action="store_true", help="输出调试信息")
    return parser


def codec_mode_from_args(args) -> str:
    if args.h264:
        return CODEC_COMPAT
    if args.small:
        return CODEC_SMALLEST
    return CODEC_MODERN


def make_job(args, url: str) -> DownloadJob:
    playlist = bool(args.playlist) or (is_playlist_url(url) and args.playlist)
    return DownloadJob(
        url=url,
        output_dir=args.outdir or default_download_dir(),
        preset=args.preset,
        codec_mode=codec_mode_from_args(args),
        proxy=args.proxy,
        auto_proxy=not args.no_auto_proxy,
        cookies_browser=args.cookies_from_browser,
        cookie_file=args.cookies,
        playlist=playlist,
        playlist_items=args.items,
        embed_subs=args.subs,
        embed_thumbnail=args.thumbnail,
        embed_metadata=not args.no_metadata,
        max_workers=max(1, args.workers),
        rate_limit=args.rate_limit,
        verbose=args.verbose,
        js_runtime=bool(args.js),
        player_client=args.players,
        max_attempts=max(1, args.attempts),
        simulate=bool(args.simulate),
    )


def _fmt_speed(speed) -> str:
    return f"{human_size(speed)}/s" if speed else "--"


def _fmt_eta(eta) -> str:
    if not eta:
        return "--:--"
    eta = int(eta)
    return f"{eta // 60:02d}:{eta % 60:02d}"


class ConsoleReporter:
    """把下载进度画成一行滚动的进度条。"""

    def __init__(self, quiet: bool = False) -> None:
        self.quiet = quiet
        self._last_line = 0.0

    def log(self, message: str) -> None:
        if self.quiet:
            return
        print(f"  {message}", flush=True)

    def progress(self, payload: dict) -> None:
        if self.quiet:
            return
        stage = payload.get("stage")
        if stage == "downloading":
            now = time.time()
            if now - self._last_line < 0.4:
                return
            self._last_line = now
            percent = payload.get("percent") or 0
            bar_len = 28
            filled = int(bar_len * percent / 100)
            bar = "█" * filled + "░" * (bar_len - filled)
            total = payload.get("total") or 0
            line = (
                f"  [{bar}] {percent:5.1f}%  {human_size(payload.get('downloaded'))}"
                f"/{human_size(total)}  {_fmt_speed(payload.get('speed'))}  剩余 {_fmt_eta(payload.get('eta'))}"
            )
            sys.stdout.write("\r" + line[:180].ljust(120))
            sys.stdout.flush()
        elif stage in {"merging", "postprocess", "done"}:
            sys.stdout.write("\r" + " " * 120 + "\r")
            sys.stdout.flush()
        elif stage == "retrying":
            sys.stdout.write("\r" + " " * 120 + "\r")
            sys.stdout.write(
                f"  … 第 {payload.get('attempt')}/{payload.get('total')} 次尝试中断，"
                f"{payload.get('delay', 0):.0f}s 后重试\n"
            )
            sys.stdout.flush()


def run_one(args, url: str, reporter: ConsoleReporter) -> tuple[bool, str]:
    job = make_job(args, url)
    downloader = YouTubeDownloader(job, on_progress=reporter.progress, on_log=reporter.log)

    try:
        downloader.prepare()
        if args.list_formats:
            info = downloader.fetch_info(url)
            entries = info.get("entries") if info else None
            print(f"\n{info.get('title')}（{info.get('id')}）")
            print(describe_formats(entries[0] if entries else info))
            return True, ""

        if args.info:
            probe = downloader.probe(url)
            pick = probe["pick"]
            print(f"\n标题：{probe.get('title')}")
            if probe.get("kind") == "playlist":
                print(f"播放列表：{probe.get('count')} 个视频")
            print(f"将下载：{pick.summary()}")
            print(f"格式：  {pick.format_selector()}")
            if pick.note:
                print(f"说明：  {pick.note}")
            for warn in pick.warnings:
                print(f"提示：  {warn}")
            return True, ""

        print(f"\n▶ 下载：{url}")
        result = downloader.download()
        sys.stdout.write("\r" + " " * 120 + "\r")
        label = result.title or url
        print(f"✔ 完成：{label}（{len(result.files)} 个文件，用时 {result.elapsed:.1f}s）")
        for path in result.files:
            print(f"  → {path}")
        for warn in result.warnings:
            print(f"  ⚠ {warn}")
        return True, ""
    except DownloadCancelled:
        return False, "已取消"
    except UserFacingError as exc:
        return False, str(exc)
    except KeyboardInterrupt:
        return False, "已中断"
    except Exception as exc:  # pragma: no cover
        if args.verbose:
            traceback.print_exc()
        return False, f"未预期错误：{exc}"


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    problems = environment_problems()
    if problems:
        for problem in problems:
            print(f"⚠ {problem}", file=sys.stderr)
        print("", file=sys.stderr)

    if args.js:
        node = find_node()
        if not node:
            print("⚠ 未找到 node>=22，--js 不会生效", file=sys.stderr)
        else:
            print(f"JS 运行时：{node}")

    print(BANNER)
    print(f"画质预设：{get_preset(args.preset).label} · {get_preset(args.preset).detail}")
    if not args.outdir:
        print(f"保存目录：{default_download_dir()}（用 -o 可改）")

    reporter = ConsoleReporter()
    results: list[tuple[str, bool, str]] = []
    errors: list[str] = []

    if args.jobs > 1 and len(args.urls) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
            futures = {pool.submit(run_one, args, url, reporter): url for url in args.urls}
            for future in concurrent.futures.as_completed(futures):
                url = futures[future]
                ok, message = future.result()
                results.append((url, ok, message))
    else:
        for url in args.urls:
            ok, message = run_one(args, url, reporter)
            results.append((url, ok, message))

    failed = [(url, msg) for url, ok, msg in results if not ok]
    if failed:
        print("\n失败：")
        for url, message in failed:
            print(f"  ✘ {url}\n    {message}")
        return 1
    print("\n全部完成。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
