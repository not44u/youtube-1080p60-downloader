"""画质预设 + 格式选择逻辑。

YouTube 现在把 1080p60 / 1440p60 / 2160p60 都作为独立的视频流（DASH）提供，
常见编码有三种：

* H.264 (avc1)  —— 兼容性最好，但文件最大
* VP9   (vp9)    —— 体积小，现代浏览器/播放器都能放
* AV1   (av01)   —— 体积最小，需要较新的播放器/显卡才能硬解

本模块不依赖 yt-dlp，只做纯计算：传入 ``-J/--dump-json`` 出来的
``formats`` 列表，返回应下载的格式（音视频分别给出）。

核心目标：**优先 1080p 及以上、优先 60fps**，也就是保证"1080p60"，
源视频没有 60fps 时再退到 30fps，源视频没有 1080p 时再退到更低分辨率。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

# ---------------------------------------------------------------- 画质预设

CODEC_COMPAT = "h264"     # 兼容模式：锁定 H.264，任何设备都能播
CODEC_MODERN = "modern"   # 现代模式：同等分辨率下选体积更小的 VP9 / AV1
CODEC_SMALLEST = "small"  # 体积优先：优先 AV1

FPS_ANY = "any"


@dataclass(frozen=True)
class Preset:
    """一个可选的下载规格。"""

    id: str
    label: str
    detail: str
    min_height: int = 1080      # 允许的最低分辨率（0 = 不限）
    fps: int = 60               # 目标帧率下限（0 = 不限）
    kind: str = "video"         # video | audio
    audio_format: str = "m4a"   # audio 预设的输出格式
    max_height: int = 0         # 分辨率上限（0 = 不封顶；避免 720p 预设下到 1080p）


PRESETS: dict[str, Preset] = {
    "1080": Preset("1080", "1080p60", "1080p 60fps，不足时自动回退（默认）", 1080, 60, max_height=1440),
    "1440": Preset("1440", "1440p60", "2K 60fps，没有时回退到 1080p60", 1440, 60, max_height=2160),
    "2160": Preset("2160", "2160p60", "4K 60fps，没有时逐级回退", 2160, 60),
    "720": Preset("720", "720p60", "省流量", 720, 60, max_height=1080),
    "best": Preset("best", "最高画质", "不设下限，直接取源视频最高规格", 0, 0),
    "h264": Preset("h264", "1080p60 H.264", "兼容模式：只取 H.264，老设备/剪辑软件友好", 1080, 60,
                   max_height=1440),
    "audio": Preset("audio", "仅音频", "导出 M4A 音频", 0, 0, kind="audio"),
}

DEFAULT_PRESET = "1080"

# yt-dlp 的音频提取后处理器支持的编码
AUDIO_CONTAINERS = ("m4a", "mp3", "opus", "flac", "wav")


def get_preset(preset_id: Optional[str]) -> Preset:
    return PRESETS.get((preset_id or "").strip().lower()) or PRESETS[DEFAULT_PRESET]


def preset_list() -> list[dict]:
    return [vars(p) for p in PRESETS.values()]


# ---------------------------------------------------------------- 选流

@dataclass
class Pick:
    """选流结果。video 为 None 表示纯音频。"""

    video: Optional[dict] = None
    audio: Optional[dict] = None
    preset: Preset = field(default_factory=lambda: PRESETS[DEFAULT_PRESET])
    note: str = ""
    warnings: list[str] = field(default_factory=list)

    @property
    def is_audio_only(self) -> bool:
        return self.video is None

    def format_selector(self, with_audio: bool = True) -> str:
        """拼出给 yt-dlp 的 -f 表达式。

        注意 yt-dlp 的 ``/`` 是"整条备选"，所以每个备选都要自带音频：
        ``399+m4a备选/m4a备选/best``，而不是 ``399+m4a / +m4a``。
        """
        if self.video is None:
            return "bestaudio/best"
        if not with_audio:
            return self.video["format_id"]
        audio = "bestaudio[acodec^=mp4a]/bestaudio"
        return f"{self.video['format_id']}+{audio}/{audio}/best"

    def summary(self) -> str:
        if self.video is None:
            return f"{self.preset.audio_format.upper()} 音频"
        parts = [
            f"{self.video.get('width') or '?'}x{self.video.get('height') or '?'}",
            f"{int(self.video.get('fps') or 0)}fps",
            codec_brief(self.video.get("vcodec") or ""),
        ]
        size = estimate_size(self.video, self.audio)
        if size:
            parts.append(_human_size(size))
        return " · ".join(str(p) for p in parts if p)


def codec_family(vcodec: Optional[str]) -> str:
    vc = (vcodec or "").lower()
    if vc.startswith("av01") or vc.startswith("av1"):
        return "av1"
    if vc.startswith("vp9") or vc.startswith("vp09"):
        return "vp9"
    if vc.startswith("avc1") or vc.startswith("h264") or vc.startswith("avc"):
        return "h264"
    if vc.startswith("vp8"):
        return "vp8"
    return "other"


def codec_brief(vcodec: Optional[str]) -> str:
    return {"av1": "AV1", "vp9": "VP9", "h264": "H.264", "vp8": "VP8"}.get(
        codec_family(vcodec), (vcodec or "未知编码")
    )


def _height(fmt: dict) -> int:
    return int(fmt.get("height") or 0)


def _fps(fmt: dict) -> int:
    try:
        return int(round(float(fmt.get("fps") or 0)))
    except (TypeError, ValueError):
        return 0


def _is_video_stream(fmt: dict) -> bool:
    """只认纯视频流（音视频分开的 DASH 流），渐进式单文件单独处理。"""
    if fmt.get("vcodec") in (None, "none"):
        return False
    if fmt.get("acodec") not in (None, "none"):
        return False
    if fmt.get("ext") in ("mhtml", "jpg", "png", "webp"):
        return False
    proto = fmt.get("protocol") or ""
    return not proto.startswith("mhtml")


def _is_audio_stream(fmt: dict) -> bool:
    return fmt.get("acodec") not in (None, "none") and fmt.get("vcodec") in (None, "none")


def estimate_size(video: Optional[dict], audio: Optional[dict]) -> Optional[int]:
    """估算最终文件大小（字节）。优先用 filesize，其次 tbr 推算。"""
    total = 0
    found = False
    for fmt in (video, audio):
        if not fmt:
            continue
        size = fmt.get("filesize") or fmt.get("filesize_approx")
        if not size:
            tbr = fmt.get("tbr") or 0
            duration = fmt.get("duration") or 0
            if tbr and duration:
                size = float(tbr) * 1000 / 8 * float(duration)
        if size:
            total += int(size)
            found = True
    return total if found else None


def _human_size(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024 or unit == "TB":
            return f"{num:.0f}{unit}" if unit == "B" else f"{num:.1f}{unit}"
        num /= 1024
    return f"{num:.1f}TB"


def _rank_video(fmt: dict, codec_mode: str) -> tuple:
    """同一分辨率/帧率下，越小越好；H.264 模式则优先 H.264。"""
    family = codec_family(fmt.get("vcodec"))
    tbr = fmt.get("tbr") or 0
    try:
        tbr = float(tbr)
    except (TypeError, ValueError):
        tbr = 0.0

    if codec_mode == CODEC_COMPAT:
        codec_rank = {"h264": 0}.get(family, 1)
    elif codec_mode == CODEC_SMALLEST:
        codec_rank = {"av1": 0, "vp9": 1, "h264": 2}.get(family, 3)
    else:  # modern：同分辨率下优先省流量的编码
        codec_rank = {"av1": 0, "vp9": 1, "h264": 2}.get(family, 3)

    return (codec_rank, tbr, fmt.get("format_id") or "")


def _pick_video(videos: list[dict], preset: Preset, codec_mode: str) -> tuple[Optional[dict], Optional[str]]:
    """返回 (选中视频流, 说明文字)。"""
    min_h = preset.min_height
    max_h = preset.max_height or 0
    fps = preset.fps or 0

    if codec_mode == CODEC_COMPAT:
        h264_only = [f for f in videos if codec_family(f.get("vcodec")) == "h264"]
        if h264_only:
            videos = h264_only

    def in_band(fmt: dict) -> bool:
        height = _height(fmt)
        if min_h and height < min_h:
            return False
        if max_h and height > max_h:
            return False
        return True

    def choose(pool: list[dict], *, prefer_highest: bool) -> dict:
        """在候选池里挑：先定分辨率，再定帧率，最后挑编码。"""
        heights = sorted({_height(f) for f in pool})
        if prefer_highest:
            target_h = heights[-1]
        else:
            # 取"目标分辨率区间内最接近下限"的那一档：1080p 请求不会被自动升到 4K
            target_h = next(h for h in heights if h >= min_h) if min_h else heights[0]
        top = [f for f in pool if _height(f) == target_h]
        best_fps = max(_fps(f) for f in top)
        top_fps = [f for f in top if _fps(f) == best_fps]
        return min(top_fps, key=lambda f: _rank_video(f, codec_mode))

    if min_h <= 0 and not fps:
        return choose(videos, prefer_highest=True), ""

    # 逐级放宽：目标分辨率+帧率 -> 保 60fps 降到更低分辨率
    #           -> 保持分辨率回退帧率 -> 任意可用
    tiers: list[tuple[list[dict], str, bool]] = [
        (
            [f for f in videos if in_band(f) and (not fps or _fps(f) >= fps)],
            "",
            False,
        ),
        (
            [f for f in videos if (not min_h or _height(f) < min_h) and (not fps or _fps(f) >= fps)],
            f"源视频没有 {min_h}p{fps or ''}，已降到较低分辨率以保住帧率",
            True,
        ),
        (
            [f for f in videos if in_band(f)],
            f"源视频没有 {fps}fps，已回退到较低帧率",
            True,
        ),
        (videos, "按最佳可用画质回退", True),
    ]

    for pool, note, prefer_highest in tiers:
        if not pool:
            continue
        chosen = choose(pool, prefer_highest=prefer_highest)
        extra = ""
        if preset.min_height and _height(chosen) < preset.min_height:
            extra = f"（低于目标 {preset.min_height}p）"
        return chosen, note + extra

    return None, "没有可用的视频流"


def _pick_audio(audios: list[dict]) -> Optional[dict]:
    """优先 m4a（可以直接装进 mp4，不用二次转码），同等条件取码率最高的。"""

    def rank(fmt: dict) -> tuple:
        family = codec_family(fmt.get("acodec"))
        m4a_rank = 0 if family == "h264" or (fmt.get("acodec") or "").startswith("mp4a") else 1
        abr = fmt.get("abr") or fmt.get("tbr") or 0
        try:
            abr = float(abr)
        except (TypeError, ValueError):
            abr = 0.0
        return (m4a_rank, -abr, fmt.get("format_id") or "")

    if not audios:
        return None
    return min(audios, key=rank)


def pick_formats(
    info: dict,
    preset: Preset | str | None = None,
    *,
    codec_mode: str = CODEC_MODERN,
) -> Pick:
    """根据 yt-dlp 的 info dict 选出要下载的流。"""
    preset = get_preset(preset) if isinstance(preset, (str, type(None))) else preset
    formats: Iterable[dict] = info.get("formats") or []
    formats = list(formats)
    warnings: list[str] = []

    if preset.kind == "audio":
        audio = _pick_audio([f for f in formats if _is_audio_stream(f)])
        if audio is None:
            warnings.append("没有独立音频流，将使用视频自带音轨")
        return Pick(None, audio, preset, "仅音频", warnings)

    videos = [f for f in formats if _is_video_stream(f)]
    audios = [f for f in formats if _is_audio_stream(f)]

    if not videos:
        # 极少数视频只有渐进式单文件（含音轨）
        progressive = [
            f for f in formats
            if f.get("acodec") not in (None, "none") and f.get("vcodec") not in (None, "none")
        ]
        if progressive:
            chosen = max(progressive, key=lambda f: (_height(f), _fps(f)))
            warnings.append("该视频只有音视频合一的单文件流，已直接下载")
            return Pick(chosen, None, preset, "单文件", warnings)
        raise ValueError("该链接没有可选视频流")

    video, note = _pick_video(videos, preset, codec_mode)
    audio = _pick_audio(audios)

    if video is None:
        raise ValueError("该链接没有可选视频流")

    # 记录低于预期的情况，界面上提示用户
    if preset.min_height and _height(video) < preset.min_height:
        warnings.append(f"该视频最高只有 {_height(video)}p")
    if preset.fps and _fps(video) < preset.fps:
        warnings.append(f"该视频最高只有 {_fps(video)}fps")

    return Pick(video, audio, preset, note, warnings)


# ---------------------------------------------------------------- 文本报告


def describe_formats(info: dict, limit: int = 40) -> str:
    """生成 ``-F`` 风格的可读格式表，便于排查。"""
    rows = [f for f in (info.get("formats") or []) if (_is_video_stream(f) or _is_audio_stream(f) or (f.get("vcodec") not in (None, "none") and f.get("acodec") not in (None, "none")))]
    if not rows:
        return "（没有可下载的格式）"
    rows.sort(key=lambda f: (_is_video_stream(f), _height(f), _fps(f), f.get("format_id") or ""))

    lines = [f"{'ID':<6}{'容器':<7}{'分辨率':<12}{'帧率':<7}{'编码':<8}{'码率':<10}{'大小'}"]
    lines.append("-" * 68)
    for fmt in rows:
        if _is_audio_stream(fmt):
            res, fps, codec = "音频", "", fmt.get("acodec") or ""
        else:
            res = f"{fmt.get('width') or '?'}x{fmt.get('height') or '?'}"
            if fmt.get("acodec") not in (None, "none"):
                res += "+a"
            fps = str(_fps(fmt) or "")
            codec = codec_brief(fmt.get("vcodec"))
        tbr = fmt.get("tbr") or 0
        size = estimate_size(fmt, None)
        lines.append(
            f"{fmt.get('format_id', ''):<6}{(fmt.get('ext') or ''):<7}{res:<12}"
            f"{fps:<7}{codec:<8}{(f'{float(tbr):.0f}k' if tbr else ''):<10}"
            f"{_human_size(size) if size else ''}"
        )
        if len(lines) - 2 >= limit:
            lines.append("…（已截断）")
            break
    return "\n".join(lines)


def human_size(num: Optional[float]) -> str:
    return "?" if not num else _human_size(float(num))
