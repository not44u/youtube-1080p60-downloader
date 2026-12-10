"""基于 yt-dlp 的 YouTube 下载核心。

对外只暴露两个类：

* :class:`DownloadJob`  —— 一次下载任务的参数
* :class:`YouTubeDownloader` —— 探测 / 选流 / 下载

选流的做法：把 ``format`` 参数设成一个可调用对象（yt-dlp 支持），
每个视频进入下载流程时都会带着"这一个视频真实可用的格式列表"回调进来，
于是可以在回调里精确地挑 1080p60（或用户指定的规格），再交给 yt-dlp
原生解析器去执行。这样播放列表里每个视频都能各自选到最佳规格。

GUI 与 CLI 都只是这层的壳，所有 yt-dlp 相关的坑都收在这里。
"""

from __future__ import annotations

import os
import re
import shutil
import threading
import time
import urllib.parse
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

# yt-dlp 在 Python 3.10 上每次实例化都会往 stderr 直接打印
# "Deprecated Feature: Support for Python version 3.10..."，
# 它不是 warnings 里的东西，只能把这个方法静音（不影响任何下载行为）。
import yt_dlp
from yt_dlp.utils import IN_CLI as _YTDLP_IN_CLI

_YTDLP_IN_CLI.value = False
yt_dlp.YoutubeDL.deprecated_feature = lambda self, message: None  # type: ignore[method-assign]
warnings.filterwarnings("ignore", message=r"(?i).*deprecat.*")

from format_picker import (
    CODEC_MODERN,
    Pick,
    codec_brief,
    estimate_size,
    get_preset,
    human_size,
    pick_formats,
)
from proxy_util import apply_proxy_env, detect_proxy
from runtime_util import js_runtime_note, js_runtimes_option

# 进度回调：一个 dict，包含 stage/percent/speed/eta/...；回调里不要做重活
ProgressCallback = Callable[[dict], None]
LogCallback = Callable[[str], None]


class DownloadCancelled(Exception):
    """用户在下载过程中点了取消。"""


class UserFacingError(Exception):
    """可以直接展示给用户看的错误（网络、代理、Cookie、版权等）。"""


# ---------------------------------------------------------------- 工具函数

URL_RE = re.compile(r"^(https?://|www\.)", re.IGNORECASE)


def looks_like_url(text: str) -> bool:
    return bool(URL_RE.match((text or "").strip()))


def normalize_url(text: str) -> str:
    text = (text or "").strip().strip("<>\"'")
    if text and not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", text):
        text = "https://" + text
    return text


def youtube_video_id(text: str) -> Optional[str]:
    """从各种形态的 YouTube 链接里抠出 11 位视频 ID。"""
    text = (text or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", text):
        return text
    try:
        parsed = urllib.parse.urlparse(normalize_url(text))
    except ValueError:
        return None
    host = (parsed.netloc or "").lower()
    if "youtu.be" in host:
        vid = parsed.path.strip("/").split("/")[0]
        return vid if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid or "") else None
    params = urllib.parse.parse_qs(parsed.query)
    if params.get("v") and re.fullmatch(r"[A-Za-z0-9_-]{11}", params["v"][0]):
        return params["v"][0]
    match = re.search(r"/(?:shorts|embed|live|v)/([A-Za-z0-9_-]{11})", parsed.path or "")
    return match.group(1) if match else None


def is_playlist_url(text: str) -> bool:
    parsed = urllib.parse.urlparse(normalize_url(text))
    params = urllib.parse.parse_qs(parsed.query)
    if "list" in params:
        return True
    return "/playlist" in (parsed.path or "")


def ffmpeg_path() -> Optional[str]:
    """找到 ffmpeg 可执行文件（yt-dlp 合并音视频、转封装都要用）。"""
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg  # type: ignore

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def ffmpeg_dir() -> Optional[str]:
    path = ffmpeg_path()
    return str(Path(path).parent) if path else None


INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_filename(name: str, max_length: int = 120) -> str:
    name = INVALID_FILENAME_CHARS.sub("_", (name or "").strip())
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        name = "video"
    if len(name) > max_length:
        name = name[:max_length].rstrip(" .")
    if name.upper() in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"COM\d|LPT\d", name.upper()):
        name = "_" + name
    return name


def environment_problems() -> list[str]:
    """返回缺失依赖的中文说明，空列表表示一切就绪。"""
    problems: list[str] = []
    if ffmpeg_path() is None:
        problems.append(
            "没有找到 ffmpeg：YouTube 的 1080p/60fps 音视频是分开的，必须用 ffmpeg 合并。"
            "Windows 可执行：winget install Gyan.FFmpeg（装完重开窗口），"
            "或把 ffmpeg.exe 所在目录加入 PATH。"
        )
    return problems


# ---------------------------------------------------------------- 任务描述

@dataclass
class DownloadJob:
    """一次下载的完整参数。"""

    url: str
    output_dir: str
    preset: str = "1080"
    codec_mode: str = CODEC_MODERN      # modern | h264 | small
    proxy: Optional[str] = None         # None = 自动探测；"" = 强制直连
    auto_proxy: bool = True
    cookies_browser: Optional[str] = None   # chrome / edge / firefox ...
    cookie_file: Optional[str] = None
    playlist: bool = False              # 链接是播放列表时是否整列下载
    playlist_items: Optional[str] = None    # 例如 "1-10"
    embed_subs: bool = False
    embed_thumbnail: bool = False
    embed_metadata: bool = True
    max_workers: int = 4                # 分片并发数，越高越快也越容易被限速
    rate_limit: Optional[str] = None    # 例如 "8M"
    write_info_json: bool = False
    verbose: bool = False
    js_runtime: bool = False            # 默认关闭：实测开启 node 运行时更容易触发人机验证
    player_client: Optional[str] = None  # 强制 player client，如 android_vr / ios / tv；None=自动
    max_attempts: int = 3                # 网络类错误（如 403 断流）自动重试次数
    simulate: bool = False               # 只走选流/后处理流程，不真正下载媒体字节
    use_external_engine: bool = True     # 优先用外部新版 yt-dlp.exe（能过 YouTube 风控）


@dataclass
class DownloadResult:
    url: str
    title: str = ""
    files: list[str] = field(default_factory=list)
    picks: list[Pick] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    elapsed: float = 0.0


# ---------------------------------------------------------------- 主类

class YouTubeDownloader:
    """把 yt-dlp 包装成"1080p60 优先"的下载器。"""

    def __init__(
        self,
        job: DownloadJob,
        *,
        on_progress: Optional[ProgressCallback] = None,
        on_log: Optional[LogCallback] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        self.job = job
        self.on_progress = on_progress or (lambda _p: None)
        self.on_log = on_log or (lambda _m: None)
        self.cancel_event = cancel_event or threading.Event()
        self.proxy: Optional[str] = None
        self.warnings: list[str] = []
        self._current_pick: Optional[Pick] = None
        self._picks: dict[str, Pick] = {}      # 视频 id -> 选流结果（播放列表里逐个记录）
        self._format_to_pick: dict[str, Pick] = {}  # format_id -> 选流结果
        self._last_emit = 0.0
        self._ydl: Optional[yt_dlp.YoutubeDL] = None
        self._compiled_selectors: dict[str, Any] = {}

    # ------------------------------ 内部工具

    def log(self, message: str) -> None:
        try:
            self.on_log(message)
        except Exception:
            pass

    def emit(self, **payload: Any) -> None:
        try:
            self.on_progress(payload)
        except Exception:
            pass

    def prepare(self) -> None:
        """解析代理并写进环境变量（ffmpeg 合并时也可能需要）。"""
        if self.job.proxy is not None:
            self.proxy = detect_proxy(self.job.proxy) if self.job.proxy else None
        elif self.job.auto_proxy:
            self.proxy = detect_proxy(None)
        else:
            self.proxy = None
        apply_proxy_env(self.proxy)
        self.emit(stage="prepared", proxy=self.proxy)

    def _base_opts(self) -> dict:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": not self.job.verbose,
            "noprogress": True,
            "logger": self._YtdlpLogger(self),
            "socket_timeout": 30,
            "retries": 5,
            "fragment_retries": 10,
            "extractor_retries": 3,
            "noplaylist": not self.job.playlist,
            "ignoreerrors": False,
            "no_color": True,
        }
        # 只在明确要求时才启用 node 运行时：实测开启后 YouTube 反而更容易弹人机验证
        if self.job.js_runtime:
            runtimes = js_runtimes_option()
            if runtimes:
                opts["js_runtimes"] = runtimes
        if self.proxy:
            opts["proxy"] = self.proxy
        ffdir = ffmpeg_dir()
        if ffdir:
            opts["ffmpeg_location"] = ffdir
        if self.job.rate_limit:
            opts["ratelimit"] = self.job.rate_limit
        if self.job.playlist_items:
            start, _, end = self.job.playlist_items.partition("-")
            if start.strip().isdigit():
                opts["playliststart"] = int(start)
            if end.strip().isdigit():
                opts["playlistend"] = int(end)
        if self.job.cookie_file:
            opts["cookiefile"] = self.job.cookie_file
        elif self.job.cookies_browser:
            opts["cookiesfrombrowser"] = (self.job.cookies_browser,)
        if self.job.player_client:
            opts["extractor_args"] = {"youtube": {"player_client": [self.job.player_client]}}
        return opts

    # ------------------------------ 探测

    def fetch_info(self, url: Optional[str] = None):
        """抓取视频/播放列表的元数据（不下载）。

        优先用外部新版 yt-dlp.exe：它默认的 player client（tv/visionos）能过
        YouTube 的风控，拿到的媒体直链也能正常下载；本机 Python 版拿的
        android_vr 直链经常 403。
        """
        url = normalize_url(url or self.job.url)
        external_error: Optional[Exception] = None
        if self.job.use_external_engine:
            try:
                import external_engine

                job = self.job
                original = job.url
                job.url = url
                try:
                    return external_engine.fetch_info(job)
                finally:
                    job.url = original
            except Exception as exc:  # noqa: BLE001
                external_error = exc
                self.log(f"外部 yt-dlp 取信息失败，回退到内置引擎：{str(exc).splitlines()[-1][:120]}")

        opts = self._base_opts()
        opts.update({"skip_download": True, "process": False, "extract_flat": False})
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                return ydl.extract_info(url, download=False)
        except yt_dlp.utils.DownloadError as exc:
            raise UserFacingError(self._explain_error(exc)) from exc
        except Exception as exc:  # pragma: no cover - 网络层杂项
            if isinstance(exc, UserFacingError):
                raise
            if external_error is not None:
                raise UserFacingError(str(external_error)) from exc
            raise UserFacingError(f"探测失败：{exc}") from exc

    def probe(self, url: Optional[str] = None) -> dict:
        """返回精简信息：标题/时长/选流结果/可用格式表。"""
        if self.proxy is None:
            self.prepare()
        info = self.fetch_info(url)
        if info is None:
            raise UserFacingError("没有取到视频信息，链接可能无效或视频不可见。")

        entries = info.get("entries")
        if entries is not None:
            entries = [e for e in entries if e]
            if not entries:
                raise UserFacingError("播放列表是空的。")
            first = entries[0]
            first_pick = pick_formats(first, self.job.preset, codec_mode=self.job.codec_mode)
            return {
                "kind": "playlist",
                "title": info.get("title") or "播放列表",
                "count": len(entries),
                "entries": [{"id": e.get("id"), "title": e.get("title")} for e in entries],
                "pick": first_pick,
                "info": info,
            }

        pick = pick_formats(info, self.job.preset, codec_mode=self.job.codec_mode)
        return {
            "kind": "video",
            "title": info.get("title") or "",
            "id": info.get("id"),
            "duration": info.get("duration"),
            "uploader": info.get("uploader") or "",
            "pick": pick,
            "info": info,
        }

    # ------------------------------ 下载

    def _download_opts(self) -> dict:
        job = self.job
        opts = self._base_opts()
        outtmpl = "%(title).150B [%(id)s].%(ext)s"
        if job.playlist:
            outtmpl = "%(playlist_title).80B/#%(playlist_index)02d - " + outtmpl
        opts.update(
            {
                "paths": {"home": job.output_dir},
                "outtmpl": {"default": outtmpl},
                "merge_output_format": "mp4",
                "format": self._make_format_selector,   # callable：每个视频单独选流
                "progress_hooks": [self._progress_hook],
                "postprocessor_hooks": [self._postprocessor_hook],
                "overwrites": False,
                "continuedl": True,
                "concurrent_fragment_downloads": max(1, int(job.max_workers or 1)),
            }
        )
        if job.simulate:
            opts["skip_download"] = True

        postprocessors: list[dict] = []
        if get_preset(job.preset).kind == "audio":
            container = get_preset(job.preset).audio_format or "m4a"
            postprocessors.append(
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": container,
                    "preferredquality": "0" if container == "flac" else "192",
                }
            )
        if job.embed_metadata:
            postprocessors.append({"key": "FFmpegMetadata", "add_metadata": True})
        if job.embed_thumbnail:
            opts["writethumbnail"] = True
            postprocessors.append({"key": "EmbedThumbnail"})
        if job.embed_subs:
            opts["writesubtitles"] = True
            opts["writeautomaticsub"] = True
            opts["subtitleslangs"] = ["zh-Hans", "zh-CN", "zh", "en"]
            postprocessors.append({"key": "FFmpegEmbedSubtitle"})
        if job.write_info_json:
            opts["writeinfojson"] = True
        opts["postprocessors"] = postprocessors
        return opts

    def _compile(self, spec: str):
        """把 -f 表达式编译成 yt-dlp 的原生选择器（缓存，避免每个视频重复解析）。"""
        cached = self._compiled_selectors.get(spec)
        if cached is None:
            cached = self._ydl.build_format_selector(spec)
            self._compiled_selectors[spec] = cached
        return cached

    def _make_format_selector(self, ctx: dict):
        """yt-dlp 的 format 可调用对象：按当前视频的可用格式精确选流。"""
        formats = list(ctx.get("formats") or [])
        pick = pick_formats(
            {"formats": formats}, self.job.preset, codec_mode=self.job.codec_mode
        )
        self._current_pick = pick
        self._format_to_pick[pick.format_selector()] = pick
        self._format_to_pick[pick.video["format_id"] if pick.video else "bestaudio"] = pick
        spec = pick.format_selector()
        with_audio = not pick.is_audio_only
        self.log(
            f"选流：{pick.summary()}"
            + (f"（{pick.note}）" if pick.note else "")
            + f"  [format={spec}]"
        )
        self.emit(stage="selected", summary=pick.summary(), format=spec, has_audio=with_audio)
        return self._compile(spec)(ctx)

    def download(self) -> DownloadResult:
        """下载，带网络类错误的自动重试（利用 .part 断点续传）。"""
        url = normalize_url(self.job.url)
        started = time.time()
        if self.proxy is None and (self.job.proxy is not None or self.job.auto_proxy):
            self.prepare()
        Path(self.job.output_dir).mkdir(parents=True, exist_ok=True)

        preset = get_preset(self.job.preset)
        self.log(f"目标画质：{preset.label}（{preset.detail}）")
        if self.proxy:
            self.log(f"使用代理：{self.proxy}")
        else:
            self.log("未使用代理（直连）")
        self.log(
            js_runtime_note() if self.job.js_runtime
            else "JS 运行时：由外部引擎内置处理（无需手动开启）"
        )
        if ffmpeg_path() is None:
            self.warnings.append("未找到 ffmpeg，可能无法合并 1080p 音视频")

        attempts = max(1, int(self.job.max_attempts or 1))
        last_error: Optional[UserFacingError] = None
        try:
            for attempt in range(1, attempts + 1):
                if self.cancel_event.is_set():
                    raise DownloadCancelled()
                try:
                    result = self._download_once(url)
                    result.elapsed = time.time() - started
                    result.warnings = list(dict.fromkeys(result.warnings + self.warnings))
                    return result
                except DownloadCancelled:
                    raise
                except UserFacingError as exc:
                    last_error = exc
                    retry_after = getattr(exc, "retry_after", None)
                    if attempt >= attempts or not isinstance(retry_after, float):
                        raise
                    delay = max(2.0, retry_after)
                    self.log(
                        f"第 {attempt}/{attempts} 次尝试失败：{exc}；"
                        f"{delay:.0f}s 后自动重试（已下载的部分会续传）"
                    )
                    self.emit(stage="retrying", attempt=attempt, total=attempts, delay=delay)
                    deadline = time.time() + delay
                    while time.time() < deadline:
                        if self.cancel_event.is_set():
                            raise DownloadCancelled()
                        time.sleep(0.2)
        finally:
            apply_proxy_env(None)

        assert last_error is not None
        raise last_error

    def _download_once(self, url: str) -> DownloadResult:
        # 优先用外部新版 yt-dlp.exe：YouTube 现在只给它干净的媒体直链
        if self.job.use_external_engine and not self.job.playlist:
            try:
                return self._download_external(url)
            except DownloadCancelled:
                raise
            except UserFacingError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.log(
                    f"外部 yt-dlp 下载失败，回退到内置引擎：{str(exc).splitlines()[-1][:120]}"
                )

        result = DownloadResult(url=url)
        try:
            with yt_dlp.YoutubeDL(self._download_opts()) as ydl:
                self._ydl = ydl
                self._compiled_selectors.clear()
                info = ydl.extract_info(url, download=True)
                self._collect_result(info, result)
        except DownloadCancelled:
            raise
        except yt_dlp.utils.DownloadError as exc:
            message = self._explain_error(exc)
            error = UserFacingError(message)
            error.retry_after = self._retry_delay(str(exc))  # type: ignore[attr-defined]
            raise error from exc
        return result

    def _download_external(self, url: str) -> DownloadResult:
        """用外部 yt-dlp.exe 下载（默认路径）。"""
        import external_engine

        info = external_engine.fetch_info(self.job)
        pick = pick_formats(info, self.job.preset, codec_mode=self.job.codec_mode)
        self._current_pick = pick
        fmt = pick.format_selector(with_audio=not pick.is_audio_only)

        def on_log(message: str) -> None:
            self.log(message)

        def on_progress(payload: dict) -> None:
            self.emit(**payload)

        result = external_engine.download(
            self.job, info, fmt,
            on_log=on_log, on_progress=on_progress, cancel_event=self.cancel_event,
            summary=pick_summary(pick),
        )
        result.picks.append(pick)
        return result

    def _collect_result(self, info: Optional[dict], result: DownloadResult, *, from_playlist: bool = False) -> None:
        if not info:
            return
        entries = info.get("entries")
        if entries is not None:
            for entry in entries:
                if not entry:
                    continue
                sub = DownloadResult(url=result.url)
                self._collect_result(entry, sub, from_playlist=True)
                result.files.extend(sub.files)
                result.warnings.extend(w for w in sub.warnings if w not in result.warnings)
                result.title = result.title or sub.title
            return

        title = info.get("title") or ""
        result.title = result.title or title
        # 播放列表是一次性拿到所有 entry 的，_current_pick 只剩最后一个；
        # 单个视频时它才是这个视频的选流结果。
        pick = None if from_playlist else (self._current_pick or self._pick_for_info(info))
        if pick:
            result.picks.append(pick)
        if self.job.simulate:
            summary = pick.summary() if pick else ""
            filename = info.get("filename") or ""
            if summary:
                self.log(f"模拟完成：将下载 {summary}")
            if filename:
                self.log(f"目标文件：{filename}")
            self.emit(stage="done", file=filename, title=title, simulated=True)
            return
        filename = _final_file_path(info)
        if filename:
            result.files.append(filename)
            size = os.path.getsize(filename) if os.path.exists(filename) else 0
            self.log(f"已保存：{os.path.basename(filename)}（{human_size(size)}）")
            summary = _summary_from_info(info) or (pick.summary() if pick else "")
            if summary:
                self.log(f"实际规格：{summary}")
        self.emit(stage="done", file=filename or "", title=title)

    def _pick_for_info(self, info: dict) -> Optional[Pick]:
        """按下载结果里的 format_id 反查当时选中的流。"""
        fmt_ids = []
        for fmt in info.get("requested_formats") or []:
            if fmt.get("format_id"):
                fmt_ids.append(str(fmt["format_id"]))
        if info.get("format_id"):
            fmt_ids.append(str(info["format_id"]))
        if info.get("vcodec") not in (None, "none") and info.get("format_id"):
            fmt_ids.append(str(info["format_id"]))
        for fmt_id in fmt_ids:
            if fmt_id in self._format_to_pick:
                return self._format_to_pick[fmt_id]
        # 合并后的 format_id 形如 "399+258"，拆开再找
        for fmt_id in fmt_ids:
            for part in fmt_id.split("+"):
                if part in self._format_to_pick:
                    return self._format_to_pick[part]
        return None

    # ------------------------------ yt-dlp 钩子

    def _check_cancel(self) -> bool:
        if self.cancel_event.is_set():
            self.log("已取消")
            self.emit(stage="cancelled")
            return True
        return False

    def _progress_hook(self, d: dict) -> None:
        status = d.get("status")
        if status == "downloading":
            if self._check_cancel():
                raise DownloadCancelled()
            now = time.time()
            if now - self._last_emit < 0.25:  # 限流 UI 刷新
                return
            self._last_emit = now
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            downloaded = d.get("downloaded_bytes") or 0
            percent = (downloaded / total * 100) if total else 0.0
            self.emit(
                stage="downloading",
                percent=round(percent, 1),
                downloaded=downloaded,
                total=total,
                speed=d.get("speed") or 0,
                eta=d.get("eta"),
                filename=d.get("filename") or "",
                fragment_index=d.get("fragment_index"),
                fragment_count=d.get("fragment_count"),
            )
        elif status == "finished":
            self.emit(stage="merging", percent=100.0, filename=d.get("filename") or "")
            self.log("下载完成，正在合并音视频…")
        elif status == "error":
            self.emit(stage="error")

    def _postprocessor_hook(self, d: dict) -> None:
        name = d.get("postprocessor") or ""
        if d.get("status") == "started":
            self.emit(stage="postprocess", postprocessor=name)
            if name:
                self.log(f"后处理：{name}")

    # ------------------------------ 错误翻译

    @staticmethod
    def _retry_delay(raw_message: str) -> Optional[float]:
        """返回重试等待秒数；None 表示这个错误重试也没用。"""
        lowered = (raw_message or "").lower()
        transient_markers = (
            "http error 403",
            "http error 429",
            "http error 500",
            "http error 502",
            "http error 503",
            "http error 504",
            "unable to download video data",
            "connection reset",
            "connection aborted",
            "timed out",
            "timeout",
            "incompleteread",
            "remote end closed connection",
            "temporary failure",
            "getaddrinfo failed",
            "proxy error",
            "ssl",
            "broken pipe",
        )
        if any(marker in lowered for marker in transient_markers):
            return 8.0
        return None

    @staticmethod
    def _explain_error(exc: Exception) -> str:
        text = str(exc)
        lowered = text.lower()
        if "http error 403" in lowered or "unable to download video data" in lowered:
            return (
                "下载被 YouTube 中断（HTTP 403）。常见原因：代理节点被限流/失效、IP 被风控、"
                "或下载链接过期。已下载的部分会自动续传，脚本会自动重试；"
                "仍然失败就换个代理节点，或在浏览器登录后用“浏览器 Cookies”再试。"
            )
        if "http error 429" in lowered:
            return "被 YouTube 限流（HTTP 429），等几分钟再试，或把分片并发调小。"
        if "timed out" in lowered or "timeout" in lowered:
            return "网络超时：连不上 YouTube。请确认代理可用（设置里的代理），或换个节点。"
        if "connection" in lowered and ("reset" in lowered or "refused" in lowered):
            return "连接被重置/拒绝：直连 YouTube 会被阻断，请开启代理后再试。"
        if "proxy" in lowered and ("refused" in lowered or "unable" in lowered or "tunnel" in lowered):
            return "代理连不上：请检查代理软件是否在运行、端口是否填对。"
        if "sign in to confirm" in lowered or "not a bot" in lowered:
            return (
                "YouTube 要求人机验证。解决办法：在浏览器里登录 YouTube 后，"
                "勾选“使用浏览器 Cookies”选 chrome/edge 再下载，或导出 cookies.txt。"
            )
        if "private" in lowered or "unavailable" in lowered or "removed" in lowered:
            return "视频不可用：可能已删除、设为私享、或地区/年龄限制。"
        if "unsupported url" in lowered:
            return "这个链接不是 YouTube 视频链接，或者地址不完整。"
        if "requested format" in lowered and "not available" in lowered:
            return "选中的清晰度不可用（源可能刚改过），请重试或降低画质。"
        if "members-only" in lowered:
            return "这是频道会员专属视频，需要已订阅账号的 Cookies。"
        if "no space" in lowered or "disk" in lowered:
            return "磁盘空间不足。"
        return text.replace("[youtube] ", "").strip() or "未知错误"

    # ------------------------------ 内部 logger

    class _YtdlpLogger:
        _ANSI = re.compile(r"\x1b\[[0-9;]*m")

        def __init__(self, owner: "YouTubeDownloader") -> None:
            self.owner = owner

        def _forward(self, msg: str) -> None:
            msg = self._ANSI.sub("", msg or "").rstrip()
            if not msg or self._is_noise(msg):
                return
            self.owner.log(msg)

        def _is_noise(self, msg: str) -> bool:
            if "Deprecated Feature:" in msg:
                return True
            lowered = msg.lower()
            return (
                "no supported javascript runtime" in lowered
                or "youtube extraction without a js runtime" in lowered
            )

        def debug(self, msg: str) -> None:
            if msg.startswith("[debug] "):
                if self.owner.job.verbose:
                    self._forward(msg[8:])
                return
            self._forward(msg)

        def info(self, msg: str) -> None:
            self._forward(msg)

        def warning(self, msg: str) -> None:
            self._forward(f"警告：{msg}")

        def error(self, msg: str) -> None:
            self._forward(f"错误：{msg}")


# ---------------------------------------------------------------- 辅助

def _summary_from_info(info: dict) -> str:
    """从下载后的 info 里读出实际的 分辨率/帧率/编码。"""
    requested = info.get("requested_formats") or []
    video = None
    for fmt in requested:
        if fmt.get("vcodec") not in (None, "none"):
            video = fmt
            break
    if video is None and info.get("vcodec") not in (None, "none"):
        video = info
    if video is None:
        acodec = info.get("acodec") or ""
        return f"音频 {acodec}" if acodec else ""

    height = video.get("height")
    width = video.get("width")
    fps = video.get("fps") or 0
    parts = [f"{width}x{height}" if width and height else f"{height}p", f"{int(fps)}fps"]
    codec = codec_brief(video.get("vcodec"))
    parts.append(codec)
    size = info.get("filesize") or info.get("filesize_approx")
    if size:
        parts.append(human_size(size))
    return " · ".join(str(p) for p in parts)


def pick_summary(pick: Pick) -> str:
    """选流结果的规格摘要（用它，而不是从 info 顶层读，避免读到 4K 元数据）。"""
    video = pick.video
    if video is None:
        return f"{pick.preset.audio_format.upper()} 音频"
    parts = []
    width, height = video.get("width"), video.get("height")
    parts.append(f"{width}x{height}" if width and height else f"{height}p")
    if video.get("fps"):
        parts.append(f"{int(video['fps'])}fps")
    parts.append(codec_brief(video.get("vcodec")))
    size = estimate_size(video, pick.audio)
    if size:
        parts.append(human_size(size))
    return " · ".join(str(p) for p in parts)


def _final_file_path(info: dict) -> Optional[str]:
    """拿到合并、转码之后最终生成的文件路径。"""
    for item in info.get("requested_downloads") or []:
        path = item.get("filepath")
        if path and os.path.exists(path):
            return path
    for item in info.get("requested_downloads") or []:
        base = item.get("filepath")
        if not base:
            continue
        stem, _ = os.path.splitext(base)
        for ext in (".mp4", ".mkv", ".webm", ".m4a", ".mp3", ".opus", ".flac", ".wav"):
            if os.path.exists(stem + ext):
                return stem + ext
    path = info.get("_filename") or info.get("filepath")
    return path if path and os.path.exists(path) else None


def default_download_dir() -> str:
    """默认下载到 用户/下载/YouTube1080p。"""
    home = Path.home()
    for name in ("Downloads", "下载"):
        candidate = home / name
        if candidate.is_dir():
            return str(candidate / "YouTube1080p")
    return str(home / "Downloads" / "YouTube1080p")
