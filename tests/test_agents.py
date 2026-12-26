"""关键报警场景测试。

这些测试验证的是软件决策逻辑，不代表真实跌倒识别准确率。
运行方式：python -m unittest discover -s tests -v
"""

from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path

# 让测试无论从仓库根目录还是 tests 目录启动，都能找到 agents.py。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agents import ElderlyMonitorSystem, frame  # noqa: E402


class AgentDecisionTest(unittest.TestCase):
    def run_frames(self, frames: list[dict]) -> dict:
        """运行一组模拟帧，并返回最后一帧的决策。"""
        system = ElderlyMonitorSystem(downlink=lambda _cmd: None)
        # 测试只关心决策结果，隐藏演示日志，避免输出过长。
        with contextlib.redirect_stdout(io.StringIO()):
            for item in frames:
                system.process(item)
        return system.board.state["decision"]

    def test_normal_walking_is_normal(self) -> None:
        decision = self.run_frames([frame(1, motion=0.7)])
        self.assertEqual(decision["level"], "正常")

    def test_fast_sitting_does_not_trigger_fall_alarm(self) -> None:
        decision = self.run_frames(
            [frame(1, fall=True, still=0, pitch=10, motion=0.8)]
        )
        self.assertNotIn(decision["level"], {"预警", "紧急"})

    def test_fall_with_abnormal_physio_escalates_to_emergency(self) -> None:
        decision = self.run_frames(
            [
                frame(1, fall=True, still=6, pitch=80, motion=0.0, hr=128),
                frame(2, fall=True, still=12, pitch=82, motion=0.0, hr=132),
            ]
        )
        self.assertEqual(decision["level"], "紧急")
        self.assertGreaterEqual(decision["risk_score"], 0.85)

    def test_sos_is_emergency(self) -> None:
        decision = self.run_frames([frame(1, sos=True)])
        self.assertEqual(decision["level"], "紧急")
        self.assertEqual(decision["risk_score"], 1.0)

    def test_invalid_sensors_still_allow_degraded_decision(self) -> None:
        decision = self.run_frames(
            [
                frame(
                    1,
                    fall=True,
                    still=12,
                    pitch=85,
                    motion=0.0,
                    physio_valid=False,
                    gps_valid=False,
                ),
                frame(
                    2,
                    fall=True,
                    still=18,
                    pitch=85,
                    motion=0.0,
                    physio_valid=False,
                    gps_valid=False,
                ),
            ]
        )
        self.assertEqual(decision["level"], "紧急")
        self.assertTrue(any("重新分配权重" in reason for reason in decision["reasons"]))

    def test_user_cancel_downgrades_alarm(self) -> None:
        decision = self.run_frames(
            [
                frame(1, fall=True, still=11, pitch=75, motion=0.0),
                frame(2, fall=True, still=11, pitch=20, motion=0.3, cancel=True),
            ]
        )
        self.assertEqual(decision["level"], "已取消")
        self.assertEqual(decision["risk_score"], 0.0)


if __name__ == "__main__":
    unittest.main()
