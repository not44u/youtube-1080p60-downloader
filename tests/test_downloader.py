"""下载器错误处理/重试逻辑的单元测试（不联网）。"""

from __future__ import annotations

import os
import sys
import threading
import unittest
import warnings
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from conftest import quiet_ytdlp  # noqa: E402

quiet_ytdlp()

import yt_dlp

from downloader import (
    DownloadCancelled,
    DownloadJob,
    UserFacingError,
    YouTubeDownloader,
    _summary_from_info,
)
from format_picker import CODEC_MODERN


class FakeClock:
    """让退避等待瞬间走完。"""

    def __init__(self) -> None:
        self.now = 1000.0

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(0.0, float(seconds))


def make_job(**kwargs) -> DownloadJob:
    base = dict(
        url="https://www.youtube.com/watch?v=aqz-KE-bpKQ",
        output_dir=os.path.join(os.path.dirname(os.path.abspath(__file__)), "_tmp_out"),
        auto_proxy=False,
        max_attempts=3,
    )
    base.update(kwargs)
    return DownloadJob(**base)


class RetryTest(unittest.TestCase):
    def test_403_is_retried_with_backoff(self):
        downloader = YouTubeDownloader(make_job(), on_log=lambda _m: None)
        downloader.prepare()
        calls = {"n": 0}

        def fake_once(_url):
            calls["n"] += 1
            if calls["n"] < 3:
                error = UserFacingError("下载被 YouTube 中断（HTTP 403）")
                error.retry_after = 8.0
                raise error
            from downloader import DownloadResult

            return DownloadResult(url="x", title="ok")

        with mock.patch.object(YouTubeDownloader, "_download_once", side_effect=fake_once):
            with mock.patch("downloader.time", FakeClock()):
                result = downloader.download()

        self.assertEqual(calls["n"], 3)
        self.assertEqual(result.title, "ok")

    def test_non_retryable_error_raises_immediately(self):
        downloader = YouTubeDownloader(make_job(), on_log=lambda _m: None)
        downloader.prepare()
        calls = {"n": 0}

        def fake_once(_url):
            calls["n"] += 1
            raise UserFacingError("视频不可用：可能已删除")

        with mock.patch.object(YouTubeDownloader, "_download_once", side_effect=fake_once):
            with self.assertRaises(UserFacingError):
                downloader.download()
        self.assertEqual(calls["n"], 1)

    def test_retry_gives_up_after_max_attempts(self):
        downloader = YouTubeDownloader(make_job(max_attempts=2), on_log=lambda _m: None)
        downloader.prepare()
        calls = {"n": 0}

        def fake_once(_url):
            calls["n"] += 1
            error = UserFacingError("HTTP 403")
            error.retry_after = 8.0
            raise error

        with mock.patch.object(YouTubeDownloader, "_download_once", side_effect=fake_once):
            with mock.patch("downloader.time", FakeClock()):
                with self.assertRaises(UserFacingError):
                    downloader.download()
        self.assertEqual(calls["n"], 2)

    def test_cancel_stops_retry_loop(self):
        cancel = threading.Event()
        downloader = YouTubeDownloader(make_job(), cancel_event=cancel)
        downloader.prepare()

        def fake_once(_url):
            cancel.set()
            raise DownloadCancelled()

        with mock.patch.object(YouTubeDownloader, "_download_once", side_effect=fake_once):
            with self.assertRaises(DownloadCancelled):
                downloader.download()

    def test_retry_delay_classification(self):
        self.assertIsNotNone(YouTubeDownloader._retry_delay("unable to download video data: HTTP Error 403"))
        self.assertIsNotNone(YouTubeDownloader._retry_delay("Connection reset by peer"))
        self.assertIsNone(YouTubeDownloader._retry_delay("Video unavailable"))
        self.assertIsNone(YouTubeDownloader._retry_delay("Requested format is not available"))

    def test_explain_error_messages(self):
        cases = {
            "HTTP Error 403": "403",
            "HTTP Error 429": "429",
            "Sign in to confirm you're not a bot": "人机验证",
            "Video unavailable": "不可用",
            "Connection reset by peer": "连接被重置",
        }
        for raw, expected in cases.items():
            message = YouTubeDownloader._explain_error(Exception(raw))
            self.assertIn(expected, message, raw)


class SummaryTest(unittest.TestCase):
    def test_summary_from_requested_formats(self):
        info = {
            "requested_formats": [
                {"vcodec": "av01.0.09M.08", "width": 1920, "height": 1080, "fps": 60},
                {"vcodec": "none", "acodec": "mp4a.40.2"},
            ],
            "filesize": 159 * 1024 * 1024,
        }
        summary = _summary_from_info(info)
        self.assertIn("1920x1080", summary)
        self.assertIn("60fps", summary)
        self.assertIn("AV1", summary)
        self.assertIn("MB", summary)

    def test_summary_audio_only(self):
        self.assertIn("音频", _summary_from_info({"vcodec": "none", "acodec": "mp4a.40.2"}))


class JsRuntimeTest(unittest.TestCase):
    def test_js_runtimes_option_shape(self):
        from runtime_util import find_node, js_runtimes_option

        option = js_runtimes_option()
        node = find_node()
        if node:
            self.assertEqual(option, {"node": {"path": node}})
        else:
            self.assertEqual(option, {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
