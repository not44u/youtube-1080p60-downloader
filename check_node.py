"""诊断当前代理节点：出口 IP + 实际拉一段视频，判断能不能扛住大文件下载。

用法：python check_node.py（或双击 check-node.bat）
换一个 Clash 节点后再跑一次即可。
"""

from __future__ import annotations

import ipaddress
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

TEST_VIDEO = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
PROBE_MB = 20


def main() -> int:
    from downloader import DownloadJob, YouTubeDownloader
    from external_engine import find_external_ytdlp
    from format_picker import pick_formats
    from proxy_util import detect_proxy

    exe = find_external_ytdlp()
    if exe is None:
        print("✘ 没找到下载引擎：先双击 setup-engine.bat 拉取")
        return 1

    proxy = detect_proxy(None)
    print(f"代理：{proxy or '未检测到'}")
    if not proxy:
        print("✘ 没检测到代理，请先打开 Clash Verge。")
        return 1

    # 出口 IP
    try:
        import node_tester as nt

        exit_ip = nt.get_exit_ip(nt._proxy_opener(7897))
    except Exception:
        exit_ip = ""
    if exit_ip:
        print(f"出口 IP：{exit_ip}")
        try:
            version = ipaddress.ip_address(exit_ip).version
            print(f"IP 版本：IPv{version}")
            if version == 6:
                print("  ⚠ IPv6 出口可能让 YouTube 给出 IPv6-only 直链，")
                print("    本机没有 IPv6 时下载会被 403 卡住 → 换 IPv4 出口的节点。")
        except ValueError:
            pass
    else:
        print("出口 IP：(取不到，不影响后面的下载测试)")

    # 取信息
    print("\n正在取视频信息…")
    job = DownloadJob(
        url=TEST_VIDEO,
        output_dir=str(Path(__file__).parent / "tmp" / "checknode"),
        preset="1080",
        auto_proxy=True,
    )
    downloader = YouTubeDownloader(job, on_log=lambda _m: None)
    downloader.prepare()

    info = None
    for attempt in range(1, 6):
        try:
            info = downloader.fetch_info()
            break
        except Exception as exc:  # noqa: BLE001
            print(f"  第 {attempt}/5 次：{str(exc).splitlines()[-1][:100]}")
            time.sleep(6)
    if not info:
        print("\n✘ 连视频信息都取不到（YouTube 弹了人机验证，或节点被拦）。")
        print("  → 换一个节点再跑本脚本；仍不行就用下载器的「使用浏览器 Cookies」。")
        return 1

    pick = pick_formats(info, "1080")
    print(f"选用格式：{pick.format_selector()}")
    print(f"规格：    {pick.summary()}")

    # 实拉
    print(f"\n试拉 {PROBE_MB}MB 视频数据…（判断能不能扛大文件）")
    import external_engine

    state = {"bytes": 0, "start": None}

    def on_progress(payload: dict) -> None:
        if payload.get("stage") != "downloading":
            return
        if state["start"] is None:
            state["start"] = time.time()
        state["bytes"] = int(payload.get("downloaded") or 0)

    started = time.time()
    try:
        external_engine.download(
            job, info,
            pick.format_selector(with_audio=not pick.is_audio_only),
            on_log=lambda _m: None,
            on_progress=on_progress,
            cancel_event=None,
            limit_bytes=PROBE_MB * 1024 * 1024,
        )
    except Exception as exc:  # noqa: BLE001
        mb = state["bytes"] / 1048576
        print(f"✘ 拉到 {mb:.1f}MB 就断了：{str(exc).splitlines()[-1][:120]}")
        print("  → 换节点再测；或降低画质（720p60 体积约 1/3）")
        return 1

    seconds = max(0.1, time.time() - started)
    mb = state["bytes"] / 1048576
    speed = mb / seconds
    print(f"✔ {mb:.1f}MB / {seconds:.1f}s ≈ {speed:.2f} MB/s")
    print(f"  600MB 约 {600 / max(speed, 0.01) / 60:.1f} 分钟，"
          f"2GB 约 {2 * 1024 / max(speed, 0.01) / 60:.0f} 分钟")
    print("\n结论：这个节点扛得住，直接双击 start-gui.bat 下载即可。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
