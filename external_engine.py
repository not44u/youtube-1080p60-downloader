"""外部 yt-dlp 引擎：直接调用官方 yt-dlp.exe 下载。

为什么需要这个模块：YouTube 现在默认给旧版 yt-dlp 发 `android_vr` 客户端，
该客户端拿到的直链经常在下载时 403。新版 yt-dlp（2026.10+）默认改用
`tv` / `visionos` 客户端，并带 JS 挑战求解器，能正常下载。

本机 Python 是 3.10，新版 yt-dlp 要求 3.11+，所以这里直接调用一个
独立的 yt-dlp.exe：优先用自己的 ``bin/yt-dlp/yt-dlp.exe``（用
``python tools/fetch_engine.py`` 拉取），也会顺带找本机 Captae 整合包里自带的那份。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

from downloader import (
    DownloadCancelled,
    DownloadJob,
    DownloadResult,
    UserFacingError,
    pick_summary,
)
from format_picker import estimate_size, get_preset, human_size, pick_formats

LOCAL_DIR = Path(__file__).resolve().parent


def _captae_candidates() -> list[Path]:
    """本机装了 Captae 整合包的话，它自带的 yt-dlp 也能直接用（可选，不依赖）。"""
    roots: list[Path] = []
    for env_name in ("CAPTAE_HOME", "CAPTAE_DIR"):
        value = os.environ.get(env_name)
        if value:
            roots.append(Path(value))
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        roots.append(Path(local_app) / "Captae")
    found: list[Path] = []
    for root in roots:
        for rel in ("yt-dlp/yt-dlp.exe", "app/yt-dlp/yt-dlp.exe"):
            candidate = root / rel
            if candidate.is_file():
                found.append(candidate)
    return found


EXE_CANDIDATES = (
    LOCAL_DIR / "bin" / "yt-dlp" / "yt-dlp.exe",
    LOCAL_DIR / "bin" / "yt-dlp.exe",
)

PROGRESS_TEMPLATE = (
    "PROG|%(progress._percent_str)s|%(progress.downloaded_bytes)s|"
    "%(progress.total_bytes)s|%(progress.speed)s|%(progress.eta)s|%(info.id)s"
)


def find_external_ytdlp() -> Optional[Path]:
    """返回一个可用的外部 yt-dlp.exe 路径（本仓库优先，其次本机 Captae）。"""
    env = os.environ.get("YTDLP_EXE")
    candidates: list[Path] = []
    if env:
        candidates.append(Path(env))
    candidates.extend(EXE_CANDIDATES)
    candidates.extend(_captae_candidates())
    for path in candidates:
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    found = shutil.which("yt-dlp")
    return Path(found) if found else None


def _run_capture(exe: Path, args: list[str], *, timeout: float = 180) -> tuple[int, str, str]:
    proc = subprocess.run(
        [str(exe), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def fetch_info(job: DownloadJob) -> dict:
    """用外部 yt-dlp 抓元数据（它默认的客户端能过 YouTube 的风控）。"""
    exe = find_external_ytdlp()
    if exe is None:
        raise UserFacingError("没找到外部 yt-dlp.exe")
    args = ["-J", "--no-warnings", "--no-playlist", job.url]
    if job.proxy:
        args += ["--proxy", job.proxy]
    if job.cookies_browser:
        args += ["--cookies-from-browser", job.cookies_browser]
    if job.cookie_file:
        args += ["--cookies", job.cookie_file]
    code, out, err = _run_capture(exe, args)
    if code != 0:
        raise UserFacingError(_explain(err or out))
    try:
        return json.loads(out)
    except json.JSONDecodeError as exc:
        raise UserFacingError(f"解析 yt-dlp 输出失败：{exc}") from exc


def _explain(text: str) -> str:
    lowered = (text or "").lower()
    if "sign in to confirm" in lowered or "not a bot" in lowered:
        return "YouTube 要求人机验证：请用浏览器 Cookies 再试。"
    if "http error 403" in lowered:
        return "下载被 YouTube 拒绝（403）：换个节点或用浏览器 Cookies。"
    if "timed out" in lowered:
        return "连接超时：检查代理。"
    last = [line for line in (text or "").strip().splitlines() if line.strip()]
    return last[-1][:200] if last else "外部 yt-dlp 执行失败"


def download(job: DownloadJob, info: dict, fmt: str, *, on_log, on_progress,
             cancel_event, summary: str = "", limit_bytes: Optional[int] = None) -> DownloadResult:
    """用外部 yt-dlp 下载。fmt 是已经算好的 -f 表达式。

    limit_bytes：只下这么多字节就主动停（用来做"节点能不能扛"的压测）。
    """
    exe = find_external_ytdlp()
    if exe is None:
        raise UserFacingError("没找到外部 yt-dlp.exe")

    output_dir = Path(job.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    outtmpl = str(output_dir / "%(title).150B [%(id)s].%(ext)s")

    args = [
        "--no-warnings",
        "--newline",
        "--progress",
        "--progress-delta", "0.3",
        "--progress-template", PROGRESS_TEMPLATE,
        "-f", fmt,
        "-o", outtmpl,
        "--merge-output-format", "mp4",
        "--no-playlist",
    ]
    if job.proxy:
        args += ["--proxy", job.proxy]
    if job.cookies_browser:
        args += ["--cookies-from-browser", job.cookies_browser]
    if job.cookie_file:
        args += ["--cookies", job.cookie_file]
    preset = get_preset(job.preset)
    if preset.kind == "audio":
        args += ["-x", "--audio-format", preset.audio_format or "m4a"]
    if job.embed_thumbnail:
        args += ["--embed-thumbnail"]
    if job.embed_subs:
        args += ["--embed-subs", "--sub-langs", "zh-Hans,zh-CN,zh,en"]
    if job.embed_metadata:
        args += ["--embed-metadata"]

    on_log(f"引擎：{exe}")
    on_log(f"格式：{fmt}")
    on_progress({"stage": "selected", "summary": summary})

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        [str(exe), *args, job.url],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=flags,
        bufsize=1,
    )
    result = DownloadResult(url=job.url, title=info.get("title") or "")
    percent = 0.0
    downloaded = 0
    started = None
    limit_hit = False
    tail: list[str] = []
    import time

    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            if cancel_event is not None and cancel_event.is_set():
                proc.terminate()
                raise DownloadCancelled()
            line = line.rstrip()
            if not line:
                continue
            tail.append(line)
            if len(tail) > 40:
                tail.pop(0)
            if line.startswith("PROG|"):
                parts = line.split("|")
                if len(parts) >= 7:
                    try:
                        percent = float(parts[1].replace("%", "").strip() or 0)
                        downloaded = int(float(parts[2] or 0))
                        total = int(float(parts[3] or 0))
                        speed = float(parts[4] or 0) if parts[4] not in ("NA", "None") else 0
                        eta = parts[5]
                    except (ValueError, IndexError):
                        continue
                    if started is None:
                        started = time.time()
                    on_progress({
                        "stage": "downloading",
                        "percent": percent,
                        "downloaded": downloaded,
                        "total": total,
                        "speed": speed,
                        "eta": float(eta) if eta.replace(".", "").isdigit() else None,
                    })
                    if limit_bytes and downloaded >= limit_bytes:
                        limit_hit = True
                        proc.terminate()
                        break
            elif line.startswith("[download] Destination:"):
                on_log(line)
            elif "Merging formats" in line or "[Merger]" in line:
                on_progress({"stage": "merging", "percent": 100.0})
                on_log(line)
            elif line.startswith("[ExtractAudio]") or "EmbedThumbnail" in line:
                on_progress({"stage": "postprocess", "postprocessor": line[:60]})
                on_log(line)
            elif line.startswith("ERROR:"):
                on_log(line)
        if not limit_hit:
            proc.wait(timeout=120)
    finally:
        if proc.poll() is None:
            proc.kill()

    if limit_hit:
        # 压测用：到量就停，不算失败
        result.bytes_downloaded = downloaded  # type: ignore[attr-defined]
        result.limit_hit = True  # type: ignore[attr-defined]
        on_progress({"stage": "done", "file": "", "limit_hit": True})
        return result

    if proc.returncode != 0:
        detail = next((l for l in reversed(tail) if l.startswith("ERROR:")), "")
        raise UserFacingError(_explain(detail or "\n".join(tail[-5:])))

    # 找最终文件
    files = sorted(
        (p for p in output_dir.glob("*.mp4") if info.get("id", "") in p.name),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not files:
        files = sorted(
            (p for p in output_dir.iterdir() if p.is_file() and info.get("id", "") in p.name),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    if files:
        result.files.append(str(files[0]))
        size = files[0].stat().st_size
        on_log(f"已保存：{files[0].name}（{human_size(size)}）")
        if summary:
            on_log(f"实际规格：{summary}")
    on_progress({"stage": "done", "file": result.files[0] if result.files else ""})
    return result


def _pick_summary(job: DownloadJob, info: dict) -> str:
    try:
        pick = pick_formats(info, job.preset, codec_mode=job.codec_mode)
        return pick.summary()
    except Exception:
        return ""
