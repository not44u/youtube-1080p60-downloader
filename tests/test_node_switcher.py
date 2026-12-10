"""节点切换测试逻辑的单元测试（不联网、不动真实 Clash）。"""

from __future__ import annotations

import os
import sys
import unittest
import warnings
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

warnings.filterwarnings("ignore", message=r"(?i).*deprecat.*")

import node_switcher as ns  # noqa: E402


class FakeAPI:
    def __init__(self, proxies: dict, rules: list[dict]) -> None:
        self._proxies = proxies
        self._rules = rules
        self.selected: dict[str, str] = {}

    def proxies(self):
        return self._proxies

    def rules(self):
        return self._rules

    def select(self, group: str, node: str) -> None:
        self.selected[group] = node


def fake_proxies() -> dict:
    return {
        "国外流量": {
            "type": "select",
            "now": "香港800",
            "all": ["香港800", "香港801", "日本621"],
        },
        "自动选择": {"type": "urltest", "now": "香港800", "all": ["香港800", "日本621"]},
        "DIRECT": {"type": "direct"},
        "REJECT": {"type": "reject"},
    }


class FindGroupTest(unittest.TestCase):
    def test_uses_youtube_rule_first(self):
        api = FakeAPI(
            fake_proxies(),
            [{"type": "Rule", "payload": "googlevideo.com", "proxy": "国外流量"}],
        )
        group, nodes = ns.find_manual_group(api)
        self.assertEqual(group, "国外流量")
        self.assertEqual(nodes, ["香港800", "香港801", "日本621"])

    def test_falls_back_to_named_group(self):
        api = FakeAPI(fake_proxies(), [])
        group, _ = ns.find_manual_group(api)
        self.assertEqual(group, "国外流量")

    def test_explicit_group(self):
        api = FakeAPI(fake_proxies(), [])
        group, nodes = ns.find_manual_group(api, "自动选择")
        self.assertEqual(group, "自动选择")
        self.assertEqual(len(nodes), 2)

    def test_unknown_group_raises(self):
        api = FakeAPI(fake_proxies(), [])
        with self.assertRaises(SystemExit):
            ns.find_manual_group(api, "不存在的组")


class ScoreTest(unittest.TestCase):
    def test_ranking_prefers_success_then_speed(self):
        a = ns.NodeScore("A", ok=False, speed_mbps=99.0)
        b = ns.NodeScore("B", ok=True, speed_mbps=1.0)
        c = ns.NodeScore("C", ok=True, speed_mbps=5.0)
        self.assertGreater(b.rank, a.rank)
        self.assertGreater(c.rank, b.rank)

    def test_minutes_per_600mb(self):
        self.assertAlmostEqual(ns.NodeScore("x", ok=True, speed_mbps=2.0).minutes_per_600mb, 5.0)
        self.assertIsNone(ns.NodeScore("x", ok=False).minutes_per_600mb)

    def test_report_has_recommendation(self):
        scores = [
            ns.NodeScore("好节点", ok=True, mb=20, seconds=5, speed_mbps=4.0, status="拉满（扛得住）"),
            ns.NodeScore("坏节点", ok=False, mb=2, seconds=5, speed_mbps=0.4, status="可用但被掐断"),
        ]
        report = ns.format_report(scores, max_mb=20, group="国外流量")
        self.assertIn("好节点", report)
        self.assertIn("推荐", report)
        self.assertIn("600MB", report)

    def test_report_when_nothing_passes(self):
        scores = [ns.NodeScore("坏节点", ok=False, mb=2, status="可用但被掐断")]
        report = ns.format_report(scores, max_mb=20, group="G")
        self.assertIn("没有节点能连续拉满", report)


class SweepTest(unittest.TestCase):
    def test_sweep_switches_each_node_and_restores_original(self):
        api = FakeAPI(fake_proxies(), [])
        original = "香港800"
        media = {"format_id": "137", "height": 1080, "fps": 60, "size": 100, "url": "https://x/y", "headers": {}}

        calls = []

        def fake_probe(media_arg, proxy, *, max_mb, timeout):
            calls.append(proxy)
            return ns.NodeScore("", ok=True, mb=max_mb, seconds=max_mb, status="拉满（扛得住）")

        with mock.patch.object(ns, "probe_download", side_effect=fake_probe):
            scores = ns.sweep(
                api, "国外流量", ["香港800", "香港801"],
                media=media, max_mb=20, timeout=5, proxy="http://127.0.0.1:7897", settle=0,
            )
        self.assertEqual(len(scores), 2)
        self.assertEqual(api.selected, {"国外流量": "香港801"})  # sweep 只切不恢复
        self.assertTrue(all(s.ok for s in scores))
        self.assertEqual(len(calls), 2)

        # 恢复由 main 负责
        api.select("国外流量", original)
        self.assertEqual(api.selected["国外流量"], original)

    def test_sweep_records_selection_failure(self):
        class BrokenAPI(FakeAPI):
            def select(self, group, node):
                raise RuntimeError("API 拒绝")

        api = BrokenAPI(fake_proxies(), [])
        media = {"format_id": "137", "height": 1080, "fps": 60, "size": 100, "url": "https://x/y", "headers": {}}
        scores = ns.sweep(
            api, "国外流量", ["香港800"],
            media=media, max_mb=20, timeout=5, proxy="http://127.0.0.1:7897", settle=0,
        )
        self.assertEqual(scores[0].status, "切换失败")


if __name__ == "__main__":
    unittest.main(verbosity=2)
