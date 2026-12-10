"""逐节点压测：哪个 Clash 节点能扛住 YouTube 大文件（600MB~几 GB）下载。

做法和"手动一个节点一个节点试"完全一样，只是自动化了：

1. 通过 Clash 的 external-controller API 把"国外流量"组切到某个节点
2. 用 **yt-dlp 走真实代理** 拉一段 1080p60+ 视频数据（30 秒 / 20MB）
3. 记录：能不能拉到数据、速度多少、有没有在几 MB 处被 403 掐断
4. 下一个节点……最后把原来的节点切回去

> 关键在于：它用的是你**当前 Clash 实例**、**同一条真实链路**，
> 所以结果和真正下载时完全一致（这点和"另起临时内核"的测法不同）。

前置条件（只需做一次）：
    打开 Clash Verge → 设置 → 外部控制器（External Controller）→ 打开
    · 地址默认 127.0.0.1:9097
    · 记下 secret（也可以留空）

用法：
    python node_switcher.py --secret 你的secret
    python node_switcher.py --secret xxx --group "国外流量" --mb 20 --limit 8
    python node_switcher.py --secret xxx --only 香港 --restore-first

测完终端里给出排名，并自动把原来选中的节点切回去。
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

DEFAULT_CONTROLLER = "http://127.0.0.1:9097"
PROXY_HINT = "http://127.0.0.1:7897"     # 下载器默认用的本地混合端口
TEST_VIDEO = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)


# ---------------------------------------------------------------- Clash API


class ClashAPI:
    def __init__(self, controller: str, secret: str = "") -> None:
        self.controller = controller.rstrip("/")
        self.secret = secret

    def _request(self, path: str, *, method: str = "GET", body: Optional[dict] = None, timeout: float = 8.0) -> Any:
        data = None
        headers = {"Authorization": f"Bearer {self.secret}"} if self.secret else {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.controller + path, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
        return json.loads(raw) if raw else None

    def version(self) -> dict:
        return self._request("/version") or {}

    def proxies(self) -> dict:
        return (self._request("/proxies") or {}).get("proxies") or {}

    def rules(self) -> list[dict]:
        return (self._request("/rules") or {}).get("rules") or []

    def select(self, group: str, node: str) -> None:
        self._request(f"/proxies/{urllib.parse.quote(group)}", method="PUT", body={"name": node})


def find_manual_group(api: ClashAPI, group_hint: str = "") -> tuple[str, list[str]]:
    """找到"承载 YouTube 流量"的 select 组，返回 (组名, 组内候选节点)。"""
    proxies = api.proxies()

    def nodes_of(name: str) -> list[str]:
        info = proxies.get(name) or {}
        return list(info.get("all") or [])

    if group_hint:
        if group_hint in proxies:
            return group_hint, nodes_of(group_hint)
        raise SystemExit(f"找不到代理组：{group_hint}。现有组：{', '.join(sorted(proxies))[:400]}")

    # 1) 先看规则里有没有 youtube/google 流量指向的组
    for rule in api.rules():
        payload = str(rule.get("payload") or "").lower()
        target = rule.get("proxy")
        if target and target in proxies and (
            "youtube" in payload or "google" in payload or "googlevideo" in payload
        ):
            return target, nodes_of(target)

    # 2) 退而求其次：找名字里带"国外/海外/Proxy"的 select 组
    for name, info in proxies.items():
        if info.get("type") != "select":
            continue
        if any(key in name for key in ("国外", "海外", "全球", "Proxy", "PROXY", "节点")):
            return name, nodes_of(name)

    # 3) 最后：取节点最多的 select 组
    candidates = [(name, info) for name, info in proxies.items() if info.get("type") == "select"]
    if not candidates:
        raise SystemExit("这个 Clash 里没有 select 类型的代理组，无法逐个切换测试。")
    candidates.sort(key=lambda item: len(item[1].get("all") or []), reverse=True)
    return candidates[0][0], nodes_of(candidates[0][0])


# ---------------------------------------------------------------- 下载压测


@dataclass
class NodeScore:
    name: str
    ok: bool = False
    mb: float = 0.0
    seconds: float = 0.0
    speed_mbps: float = 0.0
    status: str = "未测"
    note: str = ""

    @property
    def rank(self) -> tuple:
        return (1 if self.ok else 0, self.speed_mbps)

    @property
    def minutes_per_600mb(self) -> Optional[float]:
        if self.speed_mbps <= 0:
            return None
        return 600 / self.speed_mbps / 60


class _Stop(Exception):
    pass


def pick_media_url(proxy: str) -> dict:
    """用当前代理取一条 1080p60+ 的视频直链。"""
    import yt_dlp

    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "socket_timeout": 25,
        "retries": 2,
        "proxy": proxy,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(TEST_VIDEO, download=False)
    formats = [
        f for f in (info.get("formats") or [])
        if f.get("url")
        and f.get("vcodec") not in (None, "none")
        and f.get("acodec") in (None, "none")
        and (f.get("height") or 0) >= 1080
    ]
    if not formats:
        raise RuntimeError("没有找到 1080p 以上的视频流")
    formats.sort(key=lambda f: ((f.get("height") or 0), (f.get("fps") or 0), (f.get("tbr") or 0)), reverse=True)
    fmt = formats[0]
    return {
        "format_id": fmt["format_id"],
        "height": fmt.get("height"),
        "fps": fmt.get("fps"),
        "size": fmt.get("filesize") or fmt.get("filesize_approx") or 0,
        "url": fmt["url"],
        "headers": fmt.get("http_headers") or {},
    }


def probe_download(media: dict, proxy: str, *, max_mb: float, timeout: float) -> NodeScore:
    """走当前代理拉 max_mb 数据；成功返回 ok=True。"""
    import yt_dlp

    target = int(max_mb * 1024 * 1024)
    state = {"bytes": 0, "start": None}

    def hook(d: dict) -> None:
        if d.get("status") != "downloading":
            return
        if state["start"] is None:
            state["start"] = time.time()
        state["bytes"] = int(d.get("downloaded_bytes") or 0)
        if state["bytes"] >= target:
            raise _Stop()
        if time.time() - (state["start"] or time.time()) > timeout:
            raise _Stop()

    fmt = {
        "format_id": str(media["format_id"]),
        "ext": "mp4",
        "url": media["url"],
        "protocol": "https",
        "http_headers": media.get("headers") or {},
        "vcodec": "avc1",
        "acodec": "none",
        "height": media.get("height"),
        "fps": media.get("fps"),
    }
    info = {
        "id": "probe", "title": "probe", "extractor": "youtube", "ext": "mp4",
        "format_id": fmt["format_id"], "formats": [fmt], **fmt,
    }
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "proxy": proxy,
        "outtmpl": os.path.join(os.environ.get("TEMP", "."), "yt-node-probe.%(ext)s"),
        "overwrites": True,
        "socket_timeout": max(10.0, timeout),
        "progress_hooks": [hook],
        "logger": _NullLogger(),
    }
    started = time.time()
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.process_ie_result(info, download=True)
        seconds = max(0.01, time.time() - started)
        mb = state["bytes"] / 1048576
        return NodeScore(
            "", ok=True, mb=mb, seconds=seconds,
            status="拉满（扛得住）" if mb >= max_mb * 0.9 else "下载完了但数据偏少",
        )
    except _Stop:
        seconds = max(0.01, time.time() - started)
        reached = state["bytes"] >= target * 0.9
        return NodeScore(
            "",
            ok=reached,
            mb=state["bytes"] / 1048576,
            seconds=seconds,
            status="拉满（扛得住）" if reached else f"只拉到 {state['bytes'] / 1048576:.1f}MB 就超时",
        )
    except Exception as exc:  # noqa: BLE001
        seconds = max(0.01, time.time() - started)
        text = str(exc).replace("\n", " ")
        status = "可用但被掐断" if state["bytes"] else "拉不到数据"
        return NodeScore("", ok=False, mb=state["bytes"] / 1048576, seconds=seconds, status=status, note=text[:120])


class _NullLogger:
    def debug(self, msg: str) -> None:
        pass

    def info(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        pass

    def error(self, msg: str) -> None:
        pass


# ---------------------------------------------------------------- 主流程


def sweep(
    api: ClashAPI,
    group: str,
    nodes: list[str],
    *,
    media: dict,
    max_mb: float,
    timeout: float,
    proxy: str,
    settle: float = 1.0,
    on_progress=None,
) -> list[NodeScore]:
    scores: list[NodeScore] = []
    for index, node in enumerate(nodes, 1):
        if on_progress:
            on_progress(index, len(nodes), node, None)
        try:
            api.select(group, node)
        except Exception as exc:  # noqa: BLE001
            score = NodeScore(node, status="切换失败", note=str(exc)[:80])
            scores.append(score)
            if on_progress:
                on_progress(index, len(nodes), node, score)
            continue
        time.sleep(settle)
        score = probe_download(media, proxy, max_mb=max_mb, timeout=timeout)
        score.name = node
        if score.seconds > 0 and score.mb > 0:
            score.speed_mbps = round(score.mb / score.seconds, 2)
        scores.append(score)
        if on_progress:
            on_progress(index, len(nodes), node, score)
    scores.sort(key=lambda s: s.rank, reverse=True)
    return scores


def format_report(scores: list[NodeScore], *, max_mb: float, group: str) -> str:
    lines = [f"节点压测结果（组：{group}；每个节点连续拉 {max_mb:.0f}MB，拉不满 = 扛不住大文件）", "=" * 92]
    lines.append(f"{'排名':<4}{'节点':<30}{'速度':<14}{'拉了':<8}{'结果':<14}说明")
    lines.append("-" * 92)
    for rank, s in enumerate(scores, 1):
        name = s.name if len(s.name) <= 28 else s.name[:27] + "…"
        speed = f"{s.speed_mbps:.2f} MB/s" if s.speed_mbps else "-"
        lines.append(
            f"{rank:<4}{name:<30}{speed:<14}{s.mb:<8.1f}{s.status:<14}{s.note[:60]}"
        )
    lines.append("-" * 92)
    good = [s for s in scores if s.ok]
    if good:
        best = good[0]
        lines.append(f"✔ 推荐：{best.name}（{best.speed_mbps:.2f} MB/s）")
        lines.append(f"  在 Clash Verge 里选中它，然后直接跑下载器（代理 {PROXY_HINT}）。")
        minutes = best.minutes_per_600mb
        if minutes:
            lines.append(f"  参考：按这个速度下 600MB 约 {minutes:.1f} 分钟，2GB 约 {minutes * 3.4:.0f} 分钟。")
    else:
        lines.append("⚠ 没有节点能连续拉满，说明当前线路对 YouTube 大流量不友好：")
        lines.append("  · 降低画质（720p60 体积约为 1080p60 的 1/3）")
        lines.append("  · 换支持流媒体的节点/套餐，或换一家机场")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="node_switcher",
        description="逐个切换 Clash 节点并实测 YouTube 下载，找出能扛住 600MB+ 的节点",
    )
    parser.add_argument("--controller", default=DEFAULT_CONTROLLER, help="Clash external-controller 地址")
    parser.add_argument("--secret", default="", help="external-controller 的 secret（没设就留空）")
    parser.add_argument("--group", default="", help="要切换的代理组（默认自动找承载 YouTube 的组）")
    parser.add_argument("--proxy", default=PROXY_HINT, help="本地混合代理端口，默认 http://127.0.0.1:7897")
    parser.add_argument("--mb", type=float, default=20, help="每个节点拉多少 MB，默认 20")
    parser.add_argument("--timeout", type=float, default=30, help="每个节点最长秒数，默认 30")
    parser.add_argument("--limit", type=int, default=0, help="只测前 N 个节点")
    parser.add_argument("--only", default="", help="只测名字包含该关键字的节点")
    parser.add_argument("--no-restore", action="store_true", help="测完不恢复原来的节点")
    parser.add_argument("--out", default="node_switch_report.json", help="结果 JSON")
    args = parser.parse_args(argv)

    api = ClashAPI(args.controller, args.secret)
    try:
        version = api.version()
    except Exception as exc:  # noqa: BLE001
        print(f"✘ 连不上 Clash 的 external-controller：{args.controller}")
        print(f"  {exc}")
        print("  请在 Clash Verge → 设置 → 外部控制器 里打开，并确认端口/secret；或者用 --controller 指定。")
        return 1
    print(f"Clash 已连接：{args.controller}  version={version}")

    group, nodes = find_manual_group(api, args.group)
    if args.only:
        nodes = [n for n in nodes if args.only in n]
    if args.limit:
        nodes = nodes[: args.limit]
    if not nodes:
        print("没有可测试的节点。")
        return 1
    print(f"代理组：{group}，待测 {len(nodes)} 个节点")

    original = (api.proxies().get(group) or {}).get("now") or ""
    print(f"当前选中：{original or '(未知)'}")

    print("先取一条 1080p60 直链作为压测素材…")
    try:
        media = pick_media_url(args.proxy)
    except Exception as exc:  # noqa: BLE001
        print(f"✘ 取直链失败：{exc}")
        return 1
    print(
        f"素材：{media['height']}p{int(media['fps'] or 0)} format={media['format_id']} "
        f"约 {(media['size'] or 0) / 1048576:.0f}MB"
    )

    def on_progress(index: int, total: int, node: str, score: Optional[NodeScore]) -> None:
        if score is None:
            print(f"  [{index}/{total}] 切到 {node} …", end="", flush=True)
        else:
            print(f"\r  [{index}/{total}] {node}：{score.status} {score.speed_mbps:.2f} MB/s".ljust(76))

    try:
        scores = sweep(
            api, group, nodes,
            media=media, max_mb=args.mb, timeout=args.timeout, proxy=args.proxy,
            on_progress=on_progress,
        )
    finally:
        if original and not args.no_restore:
            try:
                api.select(group, original)
                print(f"\n已恢复原节点：{original}")
            except Exception as exc:  # noqa: BLE001
                print(f"\n⚠ 恢复原节点失败：{exc}")

    print()
    print(format_report(scores, max_mb=args.mb, group=group))
    Path(args.out).write_text(
        json.dumps(
            [{"name": s.name, "ok": s.ok, "mb": round(s.mb, 2), "seconds": round(s.seconds, 2),
              "speed_mbps": s.speed_mbps, "status": s.status, "note": s.note} for s in scores],
            ensure_ascii=False, indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\n完整结果：{Path(args.out).resolve()}")
    return 0


if __name__ == "__main__":
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    sys.exit(main())
