"""格式选择与工具函数的单元测试（不联网）。

运行：python -m unittest discover -s tests -v
"""

from __future__ import annotations

import os
import sys
import unittest
import warnings

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from conftest import quiet_ytdlp  # noqa: E402

quiet_ytdlp()

from format_picker import (  # noqa: E402
    CODEC_COMPAT,
    CODEC_MODERN,
    CODEC_SMALLEST,
    PRESETS,
    describe_formats,
    get_preset,
    pick_formats,
)
from downloader import (  # noqa: E402
    default_download_dir,
    is_playlist_url,
    normalize_url,
    safe_filename,
    youtube_video_id,
)


def vfmt(fid, height, fps, vcodec, tbr, ext="mp4"):
    return {
        "format_id": fid, "height": height, "width": int(height * 16 / 9),
        "fps": fps, "vcodec": vcodec, "acodec": "none", "ext": ext,
        "tbr": tbr, "filesize": int(tbr * 1000 / 8 * 60),
        "url": f"https://example.invalid/{fid}.{ext}", "protocol": "https",
    }


def afmt(fid, acodec, abr, ext="m4a"):
    return {
        "format_id": fid, "vcodec": "none", "acodec": acodec, "abr": abr,
        "ext": ext, "tbr": abr, "filesize": int(abr * 1000 / 8 * 60),
        "url": f"https://example.invalid/{fid}.{ext}", "protocol": "https",
    }


def rich_video() -> dict:
    """模拟一个 4K60 + 1080p60 + 1080p30 视频（含三种编码）。"""
    return {
        "id": "test", "title": "t", "duration": 60,
        "formats": [
            vfmt("137", 1080, 30, "avc1.640028", 4000),
            vfmt("248", 1080, 30, "vp9", 2500, "webm"),
            vfmt("399", 1080, 60, "av01.0.09M.08", 1700),
            vfmt("303", 1080, 60, "vp9", 3300, "webm"),
            vfmt("299", 1080, 60, "avc1.64002A", 3600),
            vfmt("308", 1440, 60, "vp9", 6600, "webm"),
            vfmt("400", 1440, 60, "av01.0.12M.08", 4100),
            vfmt("315", 2160, 60, "vp9", 18500, "webm"),
            vfmt("401", 2160, 60, "av01.0.13M.08", 8800),
            vfmt("160", 144, 30, "avc1.4D400C", 60),
            afmt("140", "mp4a.40.2", 129),
            afmt("251", "opus", 129, "webm"),
            afmt("258", "mp4a.40.2", 388),
        ],
    }


class PickTest(unittest.TestCase):
    def test_default_is_1080p60_not_4k(self):
        pick = pick_formats(rich_video(), "1080", codec_mode=CODEC_MODERN)
        self.assertEqual((pick.video["height"], pick.video["fps"]), (1080, 60))
        self.assertIn(pick.video["format_id"], {"399", "303", "299"})

    def test_modern_mode_prefers_smaller_codec(self):
        pick = pick_formats(rich_video(), "1080", codec_mode=CODEC_MODERN)
        self.assertEqual(pick.video["format_id"], "399")  # AV1 体积最小

    def test_smallest_mode_picks_av1(self):
        pick = pick_formats(rich_video(), "1080", codec_mode=CODEC_SMALLEST)
        self.assertEqual(pick.video["format_id"], "399")

    def test_h264_mode_is_strict(self):
        pick = pick_formats(rich_video(), "1080", codec_mode=CODEC_COMPAT)
        self.assertEqual(pick.video["format_id"], "299")
        self.assertTrue(pick.video["vcodec"].startswith("avc1"))

    def test_1440_request(self):
        pick = pick_formats(rich_video(), "1440", codec_mode=CODEC_MODERN)
        self.assertEqual(pick.video["height"], 1440)

    def test_2160_request(self):
        pick = pick_formats(rich_video(), "2160", codec_mode=CODEC_MODERN)
        self.assertEqual(pick.video["height"], 2160)

    def test_best_request(self):
        pick = pick_formats(rich_video(), "best", codec_mode=CODEC_MODERN)
        self.assertEqual(pick.video["height"], 2160)

    def test_audio_is_m4a_highest_bitrate(self):
        pick = pick_formats(rich_video(), "1080", codec_mode=CODEC_MODERN)
        self.assertEqual(pick.audio["format_id"], "258")

    def test_selector_string_is_valid_syntax(self):
        """用 yt-dlp 自带解析器验证 -f 表达式合法，且能选中预期的音视频组合。"""
        import yt_dlp

        pick = pick_formats(rich_video(), "1080", codec_mode=CODEC_COMPAT)
        spec = pick.format_selector()
        self.assertEqual(
            spec, "299+bestaudio[acodec^=mp4a]/bestaudio/bestaudio[acodec^=mp4a]/bestaudio/best"
        )
        ydl = yt_dlp.YoutubeDL({"quiet": True})
        selector = ydl.build_format_selector(spec)  # 语法错误会抛 SyntaxError
        ctx = {
            "formats": rich_video()["formats"],
            "has_merged_format": False,
            "incomplete_formats": False,
        }
        result = list(selector(ctx))
        self.assertTrue(result)
        self.assertEqual(result[0]["format_id"], "299+258")

    def test_selector_without_audio(self):
        pick = pick_formats(rich_video(), "1080", codec_mode=CODEC_COMPAT)
        self.assertEqual(pick.format_selector(with_audio=False), "299")

    def test_audio_only_selector(self):
        pick = pick_formats(rich_video(), "audio")
        self.assertTrue(pick.is_audio_only)
        self.assertEqual(pick.format_selector(), "bestaudio/best")

    def test_fps_fallback_when_no_60fps(self):
        """只有 1080p30 和 720p60 时，保 60fps 降到 720p；说明文字要提示。"""
        info = {
            "formats": [
                vfmt("137", 1080, 30, "avc1.640028", 4000),
                vfmt("136", 720, 60, "avc1.4D401F", 1500),
                afmt("140", "mp4a.40.2", 129),
            ]
        }
        pick = pick_formats(info, "1080", codec_mode=CODEC_COMPAT)
        self.assertEqual(pick.video["height"], 720)
        self.assertEqual(pick.video["fps"], 60)
        self.assertIn("较低分辨率", pick.note)

    def test_fps_fallback_keeps_1080_when_720_not_60fps(self):
        """只有 1080p30 和 720p30 时，没有 60fps 可选，回退到 1080p30。"""
        info = {
            "formats": [
                vfmt("137", 1080, 30, "avc1.640028", 4000),
                vfmt("136", 720, 30, "avc1.4D401F", 1500),
                afmt("140", "mp4a.40.2", 129),
            ]
        }
        pick = pick_formats(info, "1080", codec_mode=CODEC_COMPAT)
        self.assertEqual(pick.video["height"], 1080)
        self.assertEqual(pick.video["fps"], 30)
        self.assertTrue(any("fps" in w for w in pick.warnings))
        self.assertIn("较低帧率", pick.note)

    def test_resolution_fallback_when_no_1080p(self):
        info = {
            "formats": [
                vfmt("135", 480, 30, "avc1.4D401F", 800),
                vfmt("136", 720, 60, "avc1.4D401F", 2000),
                afmt("140", "mp4a.40.2", 129),
            ]
        }
        pick = pick_formats(info, "1080", codec_mode=CODEC_COMPAT)
        # 没有 1080p 时，保 60fps 降分辨率到 720p
        self.assertEqual(pick.video["height"], 720)
        self.assertEqual(pick.video["fps"], 60)
        self.assertIn("较低分辨率", pick.note)

    def test_progressive_only_video(self):
        info = {
            "formats": [
                {"format_id": "18", "height": 360, "fps": 30, "vcodec": "avc1.42001E",
                 "acodec": "mp4a.40.2", "ext": "mp4", "tbr": 379},
            ]
        }
        pick = pick_formats(info, "1080")
        self.assertEqual(pick.video["format_id"], "18")
        self.assertIsNone(pick.audio)
        self.assertIn("单文件", pick.note)

    def test_no_formats_raises(self):
        with self.assertRaises(ValueError):
            pick_formats({"formats": []}, "1080")

    def test_describe_formats_runs(self):
        text = describe_formats(rich_video())
        self.assertIn("1080", text)
        self.assertIn("音频", text)

    def test_preset_lookup_fallback(self):
        self.assertEqual(get_preset("nonsense").id, "1080")
        self.assertEqual(get_preset(None).id, "1080")
        for key in PRESETS:
            self.assertEqual(get_preset(key).id, key)


class UtilTest(unittest.TestCase):
    def test_video_id(self):
        cases = {
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ": "dQw4w9WgXcQ",
            "https://youtu.be/dQw4w9WgXcQ?t=10": "dQw4w9WgXcQ",
            "https://www.youtube.com/shorts/dQw4w9WgXcQ": "dQw4w9WgXcQ",
            "https://m.youtube.com/watch?v=dQw4w9WgXcQ&list=PL1": "dQw4w9WgXcQ",
            "dQw4w9WgXcQ": "dQw4w9WgXcQ",
        }
        for url, expected in cases.items():
            self.assertEqual(youtube_video_id(url), expected, url)
        self.assertIsNone(youtube_video_id("https://example.com/video"))

    def test_normalize_url(self):
        self.assertEqual(normalize_url("youtu.be/abc"), "https://youtu.be/abc")
        self.assertEqual(normalize_url(" https://a.com/x "), "https://a.com/x")

    def test_playlist_detection(self):
        self.assertTrue(is_playlist_url("https://www.youtube.com/playlist?list=PL123"))
        self.assertTrue(is_playlist_url("https://www.youtube.com/watch?v=abc&list=PL123"))
        self.assertFalse(is_playlist_url("https://youtu.be/abc"))

    def test_safe_filename(self):
        self.assertEqual(safe_filename('a/b:c*d?"e'), "a_b_c_d__e")
        self.assertEqual(safe_filename("   "), "video")
        self.assertEqual(safe_filename("CON"), "_CON")
        self.assertLessEqual(len(safe_filename("x" * 500)), 120)

    def test_default_download_dir(self):
        self.assertTrue(default_download_dir())


if __name__ == "__main__":
    unittest.main(verbosity=2)
