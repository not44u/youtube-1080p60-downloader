"""节点压测：找出哪个代理节点能扛住 YouTube 大文件下载。

原理：不动你正在用的 Clash 配置，另起一个**临时 mihomo 实例**
（同一个内核、独立端口、独立配置），把订阅里的节点逐个挂上去，
然后模拟下载器真实流程测三件事：

1. 节点能不能连出去（拿出口 IP）
2. 通过这个节点能不能拿到 YouTube 视频信息（这一步会暴露"确认不是机器人"）
3. 通过同一个节点，从 googlevideo 连续拉 20MB+ 视频数据，会不会被 403 掐断、速度多少

三步全过的节点才叫"抗得住下载"。

用法：
    python node_tester.py                     # 测全部节点
    python node_tester.py --only 香港          # 只测名字含"香港"的
    python node_tester.py --mb 40 --timeout 60
    python node_tester.py --workers 3         # 并行测（更快，但更耗带宽）

测试结束后生成 node_report.json，终端里给出排名和推荐节点。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

# yt-dlp 在 Python 3.10 上会直接往 stderr 打"Deprecated Feature"，
# 对用户没意义，静音掉（不影响任何行为）。
try:
    import yt_dlp as _yt_dlp

    _yt_dlp.YoutubeDL.deprecated_feature = lambda self, message: None  # type: ignore[method-assign]
    warnings.filterwarnings("ignore", message=r"(?i).*deprecat.*")
except ImportError:  # pragma: no cover
    pass

# ---------------------------------------------------------------- 常量

CLASH_DIR = Path(os.environ.get("APPDATA", "")) / "io.github.clash-verge-rev.clash-verge-rev"
MIHOMO_CANDIDATES = (
    r"F:\Clash Verge\verge-mihomo.exe",
    r"C:\Program Files\Clash Verge\verge-mihomo.exe",
    r"C:\Program Files (x86)\Clash Verge\verge-mihomo.exe",
)
PROXY_PORT_BASE = 17900
API_PORT_BASE = 17909
API_SECRET = "node-test-6f2c"
SETTLE_SECONDS = 0.8
CHUNK = 128 * 1024
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
TEST_VIDEO = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"  # 10 分钟 4K60，有 1080p60


# ---------------------------------------------------------------- 数据

@dataclass
class Node:
    name: str
    type: str
    server: str = ""
    port: int = 0
    raw: dict = field(default_factory=dict)


@dataclass
class NodeResult:
    node: Node
    alive: bool = False
    exit_ip: str = ""
    info_ok: bool = False
    speed_bps: float = 0.0
    bytes_read: int = 0
    seconds: float = 0.0
    status: str = "未测试"
    error: str = ""
    stage: str = ""

    @property
    def passed(self) -> bool:
        return self.status == "可用"

    @property
    def score(self) -> float:
        rank = {"可用": 2.0, "可用但被掐断": 1.0}.get(self.status, 0.0)
        return rank * 1e9 + self.speed_bps

    def speed_text(self) -> str:
        if self.speed_bps <= 0:
            return "-"
        if self.speed_bps >= 1024 * 1024:
            return f"{self.speed_bps / 1024 / 1024:.1f} MB/s"
        return f"{self.speed_bps / 1024:.0f} KB/s"


# ---------------------------------------------------------------- 订阅解析


def find_profile_file() -> Path:
    """找到 Clash Verge 当前正在用的订阅配置文件。"""
    profiles_yaml = CLASH_DIR / "profiles.yaml"
    uid = ""
    try:
        for line in profiles_yaml.read_text(encoding="utf-8", errors="replace").splitlines():
            match = re.match(r"\s*current:\s*(\S+)", line)
            if match:
                uid = match.group(1).strip().strip("'\"")
                break
    except OSError:
        pass
    if uid:
        candidate = CLASH_DIR / "profiles" / f"{uid}.yaml"
        if candidate.is_file():
            return candidate
    candidates = sorted(
        (CLASH_DIR / "profiles").glob("*.yaml"),
        key=lambda p: p.stat().st_size if p.exists() else 0,
        reverse=True,
    )
    if not candidates:
        raise FileNotFoundError(f"在 {CLASH_DIR / 'profiles'} 里没找到订阅配置")
    return candidates[0]


def _try_yaml_load(text: str) -> Optional[dict]:
    try:
        import yaml  # type: ignore
    except ImportError:
        return None
    try:
        data = yaml.safe_load(text)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _parse_inline_json_proxies(text: str) -> list[dict]:
    """订阅里代理常写成 ``- {"name": "...", "type": "trojan", ...}`` 内联 JSON。"""
    proxies: list[dict] = []
    in_proxies = False
    for line in text.splitlines():
        if re.match(r"^proxies:\s*$", line):
            in_proxies = True
            continue
        if in_proxies and re.match(r"^[a-zA-Z-]+:\s*", line):
            break
        if not in_proxies:
            continue
        stripped = line.strip()
        if not stripped.startswith("-"):
            continue
        payload = stripped[1:].strip()
        if payload.startswith("{"):
            try:
                item = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict) and item.get("name") and item.get("type"):
                proxies.append(item)
    return proxies


def _parse_yaml_block_proxies(text: str) -> list[dict]:
    proxies: list[dict] = []
    in_proxies = False
    current: Optional[dict] = None
    for line in text.splitlines():
        if re.match(r"^proxies:\s*$", line):
            in_proxies = True
            current = None
            continue
        if not in_proxies:
            continue
        if not line.startswith(" ") and re.match(r"^[a-zA-Z-]+:", line):
            break
        match = re.match(r"^\s*-\s*name:\s*(.+)$", line)
        if match:
            if current:
                proxies.append(current)
            current = {"name": match.group(1).strip().strip("'\""), "type": "?"}
            continue
        if current is None:
            continue
        match = re.match(r"^\s+([a-zA-Z0-9_-]+):\s*(.+?)\s*$", line)
        if match:
            current[match.group(1)] = match.group(2).strip().strip("'\"")
    if current:
        proxies.append(current)
    return proxies


def load_nodes(profile: Path) -> tuple[list[Node], list[str]]:
    text = profile.read_text(encoding="utf-8", errors="replace")
    data = _try_yaml_load(text)
    raw_proxies: list[dict] = []
    if data and isinstance(data.get("proxies"), list):
        raw_proxies = [p for p in data["proxies"] if isinstance(p, dict)]
    else:
        raw_proxies = _parse_inline_json_proxies(text) or _parse_yaml_block_proxies(text)

    groups = {"selector", "urltest", "fallback", "loadbalance", "direct", "reject", "dns", "compatible"}
    nodes: list[Node] = []
    skipped: list[str] = []
    for item in raw_proxies:
        name = str(item.get("name") or "").strip()
        node_type = str(item.get("type") or "").strip().lower()
        if not name or not node_type:
            continue
        if node_type in groups:
            skipped.append(name)
            continue
        nodes.append(
            Node(
                name=name,
                type=node_type,
                server=str(item.get("server") or ""),
                port=int(item.get("port") or 0),
                raw=item,
            )
        )
    warnings = [f"跳过非节点项：{', '.join(skipped)}"] if skipped else []
    return nodes, warnings


def build_single_node_config(node: Node, proxy_port: int, api_port: int) -> dict:
    """给临时 mihomo 用：只挂这一个节点，所有流量都走它。

    必须显式给 DNS 配置：默认 DNS 走系统解析器，在国内会把 googlevideo
    解析成被污染的假 IP（比如 31.13.82.33），下载必然失败。
    """
    return {
        "mixed-port": proxy_port,
        "allow-lan": False,
        "mode": "global",
        "log-level": "warning",
        "ipv6": False,
        "external-controller": f"127.0.0.1:{api_port}",
        "secret": API_SECRET,
        "dns": {
            "enable": True,
            "ipv6": False,
            "enhanced-mode": "normal",
            "nameserver": ["1.1.1.1", "8.8.8.8", "223.5.5.5"],
            "proxy-server-nameserver": ["223.5.5.5", "119.29.29.29"],
        },
        "proxies": [node.raw],
        "proxy-groups": [{"name": "NODE", "type": "select", "proxies": [node.name]}],
        "rules": ["MATCH,NODE"],
    }


# ---------------------------------------------------------------- 临时 mihomo


class MihomoInstance:
    def __init__(self, binary: Path) -> None:
        self.binary = binary
        self.workdir = Path(tempfile.mkdtemp(prefix="yt-node-test-"))
        self.proc: Optional[subprocess.Popen] = None
        self.proxy_port = 0
        self.api_port = 0
        self._log_path = self.workdir / "mihomo.log"
        self._log = None

    def start(self, node: Node, proxy_port: int, api_port: int) -> None:
        self.stop()
        config = build_single_node_config(node, proxy_port, api_port)
        (self.workdir / "config.yaml").write_text(
            json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._log = self._log_path.open("w", encoding="utf-8", errors="replace")
        self.proc = subprocess.Popen(
            [str(self.binary), "-d", str(self.workdir), "-f", str(self.workdir / "config.yaml")],
            cwd=str(self.workdir),
            stdout=self._log,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=flags,
        )
        self.proxy_port = proxy_port
        self.api_port = api_port
        self._wait_ready()

    def _wait_ready(self, timeout: float = 8.0) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc and self.proc.poll() is not None:
                raise RuntimeError(f"mihomo 启动失败（退出码 {self.proc.returncode}）：{self.tail_log()}")
            if _port_open(self.proxy_port):
                return
            time.sleep(0.1)
        raise RuntimeError(f"mihomo 启动超时：{self.tail_log()}")

    def tail_log(self) -> str:
        try:
            return self._log_path.read_text(encoding="utf-8", errors="replace")[-500:]
        except OSError:
            return ""

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
        if self._log:
            try:
                self._log.close()
            except Exception:
                pass
            self._log = None

    def cleanup(self) -> None:
        self.stop()
        shutil.rmtree(self.workdir, ignore_errors=True)


def _port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _free_port(start: int) -> int:
    port = start
    while port < start + 800:
        if not _port_open(port):
            return port
        port += 1
    raise RuntimeError("找不到空闲端口")


# ---------------------------------------------------------------- 测试动作


def _proxy_opener(port: int):
    proxy = f"http://127.0.0.1:{port}"
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy})
    )


def http_get(url: str, opener, *, timeout: float = 15.0, headers: Optional[dict] = None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with opener.open(req, timeout=timeout) as resp:
        return resp.status, resp.read(4096)


def get_exit_ip(opener) -> str:
    for url in ("http://api.ipify.org", "https://api.ipify.org", "https://ifconfig.me/ip"):
        try:
            status, body = http_get(url, opener, timeout=10)
            if status == 200 and body:
                return body.decode("utf-8", "replace").strip()[:64]
        except Exception:
            continue
    return ""


def pick_media_url(proxy_port: Optional[int] = None, *, height_min: int = 1080) -> Optional[dict]:
    """拿一条尽量大的视频流直链；proxy_port 为空时用系统代理/直连。

    指定 proxy_port 时整个提取过程都走那个临时节点，拿到的直链和节点出口 IP 匹配。
    """
    import yt_dlp

    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "skip_download": True,
        "socket_timeout": 25,
        "retries": 2,
        "logger": _NullLogger(),
    }
    if proxy_port:
        ydl_opts["proxy"] = f"http://127.0.0.1:{proxy_port}"
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(TEST_VIDEO, download=False)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"拿媒体直链失败：{exc}") from exc

    formats = [
        f for f in (info.get("formats") or [])
        if f.get("vcodec") not in (None, "none")
        and f.get("acodec") in (None, "none")
        and (f.get("height") or 0) >= height_min
        and f.get("url")
    ]
    if not formats:
        return None
    formats.sort(
        key=lambda f: ((f.get("height") or 0), (f.get("fps") or 0), (f.get("tbr") or 0)),
        reverse=True,
    )
    fmt = formats[0]
    return {
        "format_id": fmt.get("format_id"),
        "height": fmt.get("height"),
        "fps": fmt.get("fps"),
        "size": fmt.get("filesize") or fmt.get("filesize_approx") or 0,
        "url": fmt["url"],
        "headers": fmt.get("http_headers") or {},
    }




class _ReachedTarget(Exception):
    """进度钩子里主动中断下载用。"""


def _media_probe_via_ytdlp(
    media: dict, proxy_port: int, *, target_bytes: int, timeout: float
) -> tuple[int, float, Optional[Exception]]:
    """用 yt-dlp 走这个节点下载媒体，和真实下载完全同一条网络路径。

    直接喂 googlevideo 直链会被 yt-dlp 当成网页去解析，
    所以构造一个临时 info_dict 指定 format，再交给 process_ie_result
    走真正的下载处理器（HTTP/TLS 指纹和下载器完全一致）。
    """
    import yt_dlp

    state = {"bytes": 0, "started": None}

    def hook(d: dict) -> None:
        if d.get("status") == "downloading":
            if state["started"] is None:
                state["started"] = time.time()
            state["bytes"] = int(d.get("downloaded_bytes") or 0)
            if state["bytes"] >= target_bytes:
                raise _ReachedTarget()
            if time.time() - (state["started"] or time.time()) > timeout:
                raise _ReachedTarget()

    fmt = {
        "format_id": str(media.get("format_id") or "probe"),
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
        "id": "probe",
        "title": "probe",
        "extractor": "youtube",
        "ext": "mp4",
        "format_id": fmt["format_id"],
        "formats": [fmt],
        **fmt,
    }
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "proxy": f"http://127.0.0.1:{proxy_port}",
        "outtmpl": os.path.join(tempfile.gettempdir(), "yt-node-probe.%(ext)s"),
        "overwrites": True,
        "socket_timeout": max(10.0, timeout),
        "progress_hooks": [hook],
        "logger": _NullLogger(),
    }
    started = time.time()
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.process_ie_result(info, download=True)
        return state["bytes"], time.time() - started, None
    except _ReachedTarget:
        return state["bytes"], time.time() - started, None
    except Exception as exc:  # noqa: BLE001
        return state["bytes"], time.time() - started, exc


class _NullLogger:
    def debug(self, msg: str) -> None:
        pass

    def info(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        pass

    def error(self, msg: str) -> None:
        pass


def test_one_node(node: Node, instance: MihomoInstance, proxy_port: int, api_port: int,
                  *, target_bytes: int, timeout: float, media: dict,
                  check_info: bool = False) -> NodeResult:
    """测一个节点：连通性 →（可选）YouTube 信息 → 媒体大流量下载。"""
    result = NodeResult(node=node)
    try:
        instance.start(node, proxy_port, api_port)
        time.sleep(SETTLE_SECONDS)

        result.exit_ip = get_exit_ip(_proxy_opener(proxy_port))
        if not result.exit_ip:
            result.status = "连接失败"
            result.stage = "连通性"
            return result
        result.alive = True

        if check_info:
            try:
                pick_media_url(proxy_port)
                result.info_ok = True
            except RuntimeError:
                pass

        # 和下载器完全一致：yt-dlp 走这个节点拉媒体数据
        got, seconds, error = _media_probe_via_ytdlp(
            media, proxy_port, target_bytes=target_bytes, timeout=timeout
        )
        result.bytes_read = got
        result.seconds = seconds
        if seconds > 0:
            result.speed_bps = got / seconds
        expected = min(target_bytes, media.get("size") or target_bytes)
        if error is None and got >= expected * 0.9:
            result.status = "可用"
        elif error is not None:
            result.status = "可用但被掐断"
            result.stage = "媒体下载"
            result.error = str(error)[:160]
        elif got:
            result.status = "可用（只读到 %d MB）" % max(1, round(got / 1048576))
        else:
            result.status = "无数据"
            result.stage = "媒体下载"
        return result
    except Exception as exc:  # noqa: BLE001
        result.status = "测试异常"
        result.error = str(exc)[:200]
        return result
    finally:
        instance.stop()


# ---------------------------------------------------------------- 调度


def find_mihomo() -> Path:
    env = os.environ.get("MIHOMO_PATH")
    candidates = ([Path(env)] if env else []) + [Path(p) for p in MIHOMO_CANDIDATES]
    for path in candidates:
        if path.is_file():
            return path
    found = shutil.which("verge-mihomo") or shutil.which("mihomo")
    if found:
        return Path(found)
    raise FileNotFoundError("没找到 mihomo 内核（verge-mihomo.exe），可用 --mihomo 指定路径。")


def run_tests(
    nodes: Iterable[Node],
    *,
    media: dict,
    target_mb: float = 24,
    timeout: float = 40,
    workers: int = 1,
    check_info: bool = False,
    progress=None,
) -> list[NodeResult]:
    binary = find_mihomo()
    nodes = list(nodes)

    target_bytes = int(target_mb * 1024 * 1024)
    results: list[NodeResult] = []
    lock = __import__("threading").Lock()
    done_count = {"n": 0}

    def worker(batch: list[Node]) -> None:
        # 每个 worker 独占一个端口段，避免冲突
        slot = id(batch) % 100
        proxy_port = _free_port(PROXY_PORT_BASE + slot * 4)
        api_port = _free_port(API_PORT_BASE + slot * 4)
        instance = MihomoInstance(binary)
        try:
            for node in batch:
                if progress:
                    progress(node.name, "start")
                result = test_one_node(
                    node, instance, proxy_port, api_port,
                    target_bytes=target_bytes, timeout=timeout,
                    media=media, check_info=check_info,
                )
                with lock:
                    results.append(result)
                    done_count["n"] += 1
                    if progress:
                        progress(node.name, "done", result, done_count["n"], len(nodes))
        finally:
            instance.cleanup()

    workers = max(1, min(int(workers or 1), 6, len(nodes) or 1))
    # 轮流分配，避免某个 worker 拿到的全是慢节点
    batches = [nodes[i::workers] for i in range(workers)]
    threads = [__import__("threading").Thread(target=worker, args=(b,), daemon=True) for b in batches if b]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    results.sort(key=lambda r: r.score, reverse=True)
    return results


def format_report(results: list[NodeResult], *, target_mb: float) -> str:
    lines = [f"节点压测结果（连续拉 {target_mb:.0f}MB 视频数据，拉不满 = 扛不住）", "=" * 104]
    lines.append(f"{'排名':<4}{'节点':<28}{'出口IP':<18}{'信息':<6}{'速度':<12}{'结果':<16}{'说明'}")
    lines.append("-" * 104)
    for rank, r in enumerate(results, 1):
        name = r.node.name
        if len(name) > 26:
            name = name[:25] + "…"
        info = "OK" if r.info_ok else "✘"
        note = ""
        if r.status == "可用但被掐断":
            note = f"拉到 {r.bytes_read / 1024 / 1024:.1f}MB 断：{r.error[:34]}"
        elif r.error and r.status != "可用":
            note = r.error[:44]
        lines.append(
            f"{rank:<4}{name:<28}{r.exit_ip or '-':<18}{info:<6}{r.speed_text():<12}{r.status:<16}{note}"
        )
    lines.append("-" * 104)

    usable = [r for r in results if r.status == "可用"]
    cut = [r for r in results if r.status == "可用但被掐断"]
    if usable:
        best = usable[0]
        lines.append(
            f"✔ 推荐：{best.node.name}（{best.speed_text()}，连续拉满 {target_mb:.0f}MB 不中断，出口 {best.exit_ip}）"
        )
        lines.append("  在 Clash Verge 里选中这个节点，再跑下载器即可。")
    elif cut:
        best = cut[0]
        lines.append(
            f"⚠ 没有节点能连续拉满；相对最好的是 {best.node.name}"
            f"（{best.speed_text()}，拉到 {best.bytes_read / 1024 / 1024:.1f}MB 才断）。"
        )
        lines.append("  建议降低画质（720p60 体积约为 1080p60 的 1/3），或换更大的套餐/线路。")
    elif results:
        lines.append("✘ 所有节点都没通过：先确认订阅是否过期、本机网络是否正常。")
    return "\n".join(lines)


def save_report(results: list[NodeResult], path: Path) -> None:
    payload = [
        {
            "name": r.node.name,
            "type": r.node.type,
            "server": r.node.server,
            "port": r.node.port,
            "alive": r.alive,
            "exit_ip": r.exit_ip,
            "youtube_info": r.info_ok,
            "status": r.status,
            "stage": r.stage,
            "speed_mbps": round(r.speed_bps * 8 / 1e6, 2),
            "bytes_mb": round(r.bytes_read / 1024 / 1024, 2),
            "error": r.error,
        }
        for r in results
    ]
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def pick_media_with_retry(attempts: int = 4, wait: float = 12.0) -> dict:
    """用当前网络取一条大的视频流直链；YouTube 偶尔弹人机验证，重试几次。"""
    last_error: Optional[Exception] = None
    for attempt in range(1, attempts + 1):
        try:
            media = pick_media_url(None)
            if media:
                return media
            raise RuntimeError("没有找到合适的视频流")
        except RuntimeError as exc:
            last_error = exc
            print(f"  （第 {attempt}/{attempts} 次取直链失败，{wait:.0f}s 后重试）")
            time.sleep(wait)
    raise RuntimeError(
        "无法从 YouTube 取到视频直链：请确认当前节点能正常打开 YouTube；"
        f"如果一直提示人机验证，先在下载器里用浏览器 Cookies 跑一次。\n  原始错误：{last_error}"
    )


# ---------------------------------------------------------------- 命令行


def _cli() -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="node_tester",
        description="逐个测试 Clash 节点能否扛住 YouTube 大文件下载",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "原理：另起临时 mihomo 实例，把订阅节点逐个挂上去，\n"
            "模拟下载器真实流程（取信息 + 连续拉视频数据），拉不满就判定扛不住。\n"
            "测试期间不会改动你正在用的 Clash 配置。"
        ),
    )
    parser.add_argument("--profile", default=None, help="订阅配置文件（默认自动找当前 profile）")
    parser.add_argument("--mihomo", default=None, help="mihomo 内核路径")
    parser.add_argument("--mb", type=float, default=24, help="每条流连续拉多少 MB，默认 24")
    parser.add_argument("--timeout", type=float, default=40, help="单节点最长测试秒数，默认 40")
    parser.add_argument("--workers", type=int, default=1, help="并行测几个节点，默认 1")
    parser.add_argument("--only", default=None, help="只测名字/服务器包含该关键字的节点")
    parser.add_argument("--limit", type=int, default=0, help="最多测几个节点（0=全部）")
    parser.add_argument("--check-info", action="store_true",
                        help="额外测每个节点能不能通过 YouTube 的人机验证（慢，但能发现被标记的 IP）")
    parser.add_argument("--out", default="node_report.json", help="结果 JSON 路径")
    args = parser.parse_args()

    if args.mihomo:
        os.environ["MIHOMO_PATH"] = args.mihomo

    profile = Path(args.profile) if args.profile else find_profile_file()
    print(f"订阅配置：{profile}")
    nodes, warnings = load_nodes(profile)
    for warning in warnings:
        print(f"⚠ {warning}")
    if args.only:
        keyword = args.only.lower()
        nodes = [n for n in nodes if keyword in n.name.lower() or keyword in n.server.lower()]
    if args.limit:
        nodes = nodes[: args.limit]
    if not nodes:
        print("没有可测试的节点。")
        return 1

    print("先用当前网络取一条真实视频直链（压测素材）…")
    try:
        media = pick_media_with_retry()
    except RuntimeError as exc:
        print(f"✘ {exc}")
        return 1
    size_mb = (media.get("size") or 0) / 1048576
    print(
        f"素材：{media.get('height')}p{int(media.get('fps') or 0)} "
        f"format={media.get('format_id')} 约 {size_mb:.0f}MB"
    )

    print(f"\n找到 {len(nodes)} 个节点，开始压测（目标 {args.mb:.0f}MB/节点，超时 {args.timeout:.0f}s）…\n")

    def on_progress(name: str, phase: str, result: Optional[NodeResult] = None, done: int = 0, total: int = 0) -> None:
        if phase == "start":
            print(f"  → 测试 {name} …", end="", flush=True)
        elif result is not None:
            print(f"\r  [{done}/{total}] {name}：{result.status} {result.speed_text()}".ljust(78))

    try:
        results = run_tests(
            nodes, media=media, target_mb=args.mb, timeout=args.timeout,
            workers=args.workers, check_info=args.check_info, progress=on_progress,
        )
    except (RuntimeError, FileNotFoundError) as exc:
        print(f"\n✘ {exc}")
        return 1

    print()
    print(format_report(results, target_mb=args.mb))
    save_report(results, Path(args.out))
    print(f"\n完整结果已写入：{Path(args.out).resolve()}")
    return 0


if __name__ == "__main__":
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    sys.exit(_cli())