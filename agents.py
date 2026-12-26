"""
老人活动状态监测：多智能体协同最小原型（纯 Python 标准库）

核心思想
--------
智能体不是把一个大模型塞进 STM32，也不是把普通函数改个名字。
这里每个智能体都是一个职责独立的对象：
1. 只通过消息总线（发布/订阅）和其他智能体通信；
2. 共享一块“黑板”（Blackboard）保存最新状态；
3. 分别给出判断和置信度/风险值；
4. 由报警决策智能体做加权融合、冲突仲裁和故障降级；
5. 由通信智能体把结果变成家属能看懂的话，并向开发板下发蜂鸣器等指令。

开发板只需通过串口或 TCP 发送一行 JSON（见 README.md），
本文件不关心数据来自串口、MQTT 还是模拟器。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable


# ---------------------------------------------------------------------------
# 1. 消息与共享黑板：智能体之间唯一的通信方式
# ---------------------------------------------------------------------------

@dataclass
class Message:
    sender: str                 # 发送者，如 activity_agent
    msg_type: str               # 消息类型，如 activity_assessment
    payload: dict[str, Any]
    ts: float = field(default_factory=time.time)

    def __str__(self) -> str:
        return f"[{self.sender}] {self.msg_type}: {json.dumps(self.payload, ensure_ascii=False)}"


class MessageBus:
    """发布/订阅消息总线。智能体不直接调用彼此的内部方法。"""

    def __init__(self, verbose: bool = True) -> None:
        self._subscribers: dict[str, list[Callable[[Message], None]]] = defaultdict(list)
        self.verbose = verbose
        self.history: list[Message] = []   # 保存消息日志，便于复盘协同决策过程

    def subscribe(self, msg_type: str, handler: Callable[[Message], None]) -> None:
        self._subscribers[msg_type].append(handler)

    def publish(self, message: Message) -> None:
        self.history.append(message)
        if self.verbose:
            print("  " + str(message))
        for handler in list(self._subscribers.get(message.msg_type, [])):
            handler(message)


class Blackboard:
    """共享黑板：所有智能体读写的最新状态，避免每个智能体各存一份、互相不一致。"""

    def __init__(self) -> None:
        self.state: dict[str, Any] = {
            "device_id": None,
            "last_seq": None,
            "last_seen_at": None,
            "telemetry": {},
            "assessments": {},
            "decision": None,
            "online": False,
        }

    def update(self, **kwargs: Any) -> None:
        self.state.update(kwargs)


# ---------------------------------------------------------------------------
# 2. 六个智能体
# ---------------------------------------------------------------------------

class PerceptionAgent:
    """感知采集智能体：校验开发板数据、写黑板、维护在线心跳。"""

    name = "perception_agent"

    def __init__(self, bus: MessageBus, board: Blackboard) -> None:
        self.bus, self.board = bus, board

    def receive(self, telemetry: dict[str, Any]) -> None:
        # 最小校验：没有设备号或序号的数据直接丢弃，避免脏数据触发报警
        if "device_id" not in telemetry or "seq" not in telemetry:
            self.bus.publish(Message(self.name, "data_rejected",
                                     {"reason": "缺少 device_id 或 seq", "raw": telemetry}))
            return
        self.board.update(device_id=telemetry["device_id"], last_seq=telemetry["seq"],
                          last_seen_at=time.time(), telemetry=telemetry, online=True)
        self.bus.publish(Message(self.name, "telemetry", telemetry))


class ActivityAgent:
    """活动识别智能体：根据板端提取的特征判断活动状态并给出跌倒置信度。

    注意：原始加速度的高速采样和三段式跌倒初筛在 STM32 上完成，
    这里接收的是 1Hz 左右的特征（合加速度峰值、姿态角、静止时长），
    因此不需要、也不应该让大模型去读原始波形。
    """

    name = "activity_agent"

    def __init__(self, bus: MessageBus, board: Blackboard) -> None:
        self.bus, self.board = bus, board
        bus.subscribe("telemetry", self._on_telemetry)

    def _on_telemetry(self, msg: Message) -> None:
        imu = msg.payload.get("imu", {})
        fall_candidate = bool(imu.get("fall_candidate", False))
        still = float(imu.get("still_seconds", 0))
        pitch = abs(float(imu.get("pitch_deg", 0)))
        motion = float(imu.get("motion_intensity", 0))   # 0~1，板端归一化

        if fall_candidate and still >= 5 and pitch >= 55:
            activity, fall_conf = "疑似跌倒后静止", 0.92
        elif fall_candidate and still >= 2:
            activity, fall_conf = "疑似跌倒，待确认", 0.75
        elif fall_candidate and motion > 0.4:
            # 冲击后还能明显活动：更像快速坐下/弯腰，置信度主动调低
            activity, fall_conf = "冲击后恢复活动", 0.30
        elif fall_candidate:
            activity, fall_conf = "疑似跌倒", 0.55
        elif motion > 0.35:
            activity, fall_conf = "行走/活动", 0.02
        elif pitch >= 55:
            activity, fall_conf = "躺卧", 0.03
        else:
            activity, fall_conf = "静坐/站立", 0.02

        payload = {"seq": msg.payload["seq"], "activity": activity,
                   "fall_confidence": fall_conf, "still_seconds": still}
        self.board.state["assessments"]["activity"] = payload
        self.bus.publish(Message(self.name, "activity_assessment", payload))


class PhysiologyAgent:
    """生理监测智能体：心率/血氧/体温阈值与风险评分；数据无效时明确声明降级。"""

    name = "physiology_agent"

    def __init__(self, bus: MessageBus, board: Blackboard) -> None:
        self.bus, self.board = bus, board
        bus.subscribe("telemetry", self._on_telemetry)

    def _on_telemetry(self, msg: Message) -> None:
        p = msg.payload.get("physio", {})
        if not p.get("valid", False):
            payload = {"seq": msg.payload["seq"], "valid": False, "risk": None,
                       "note": "生理传感器无有效数据，请求降级判断"}
        else:
            hr, spo2, temp = p.get("hr"), p.get("spo2"), p.get("temp_c")
            risk, reasons = 0.05, []
            if hr is not None and (hr > 120 or hr < 45):
                risk = max(risk, 0.90); reasons.append(f"心率异常({hr} bpm)")
            elif hr is not None and (hr > 100 or hr < 55):
                risk = max(risk, 0.50); reasons.append(f"心率偏离({hr} bpm)")
            if spo2 is not None and spo2 < 90:
                risk = max(risk, 0.90); reasons.append(f"血氧过低({spo2}%)")
            elif spo2 is not None and spo2 < 94:
                risk = max(risk, 0.50); reasons.append(f"血氧偏低({spo2}%)")
            # DS18B20 是探头温度，只作趋势参考，阈值放宽且权重保守
            if temp is not None and temp >= 38.5:
                risk = max(risk, 0.70); reasons.append(f"体温偏高({temp}℃)")
            elif temp is not None and temp >= 37.8:
                risk = max(risk, 0.40); reasons.append(f"体温略高({temp}℃)")
            payload = {"seq": msg.payload["seq"], "valid": True, "risk": risk,
                       "reasons": reasons or ["生理指标在正常范围"]}
        self.board.state["assessments"]["physio"] = payload
        self.bus.publish(Message(self.name, "physio_assessment", payload))


class LocationAgent:
    """定位智能体：GPS 是否有效、是否在安全围栏内；室内无定位时不编造位置。"""

    name = "location_agent"

    def __init__(self, bus: MessageBus, board: Blackboard) -> None:
        self.bus, self.board = bus, board
        bus.subscribe("telemetry", self._on_telemetry)

    def _on_telemetry(self, msg: Message) -> None:
        g = msg.payload.get("gps", {})
        if not g.get("valid", False):
            payload = {"seq": msg.payload["seq"], "valid": False, "risk": 0.10,
                       "note": "暂无有效定位（可能在室内），沿用最后已知位置"}
        else:
            inside = bool(g.get("inside_geofence", True))
            payload = {"seq": msg.payload["seq"], "valid": True,
                       "lat": g.get("lat"), "lng": g.get("lng"),
                       "risk": 0.05 if inside else 0.70,
                       "note": "位于安全区域内" if inside else "已离开安全区域"}
        self.board.state["assessments"]["location"] = payload
        self.bus.publish(Message(self.name, "location_assessment", payload))


class CoordinatorAgent:
    """报警决策智能体（协调者）：加权投票 + 冲突仲裁 + 故障降级 + 参数建议。

    这是“协同”最核心的部分：任何单一智能体都不能直接触发紧急报警，
    必须经这里融合；SOS 是唯一例外（老人主动求助，优先级最高）。
    """

    name = "coordinator_agent"
    WEIGHTS = {"fall": 0.55, "physio": 0.25, "location": 0.05, "immobility": 0.15}

    def __init__(self, bus: MessageBus, board: Blackboard) -> None:
        self.bus, self.board = bus, board
        self._votes: dict[int, dict[str, dict]] = defaultdict(dict)
        self._warning_streak = 0
        self.fall_threshold_g = 2.5          # 板端冲击阈值，可被建议调整（有上下限）
        for t in ("activity_assessment", "physio_assessment", "location_assessment"):
            bus.subscribe(t, self._on_vote)

    def _on_vote(self, msg: Message) -> None:
        seq = msg.payload["seq"]
        kind = msg.msg_type.replace("_assessment", "")
        self._votes[seq][kind] = msg.payload
        if len(self._votes[seq]) < 3:        # 等三个智能体都投票后再决策
            return
        votes = self._votes.pop(seq)
        telemetry = self.board.state["telemetry"]
        self._decide(seq, votes, telemetry)

    def _decide(self, seq: int, votes: dict, telemetry: dict) -> None:
        # --- 仲裁规则 1：SOS 覆盖一切自动判断 ---
        if telemetry.get("sos"):
            return self._emit(seq, "紧急", 1.0, ["老人主动按下 SOS"], votes)

        # --- 仲裁规则 2：取消窗口内老人主动取消 -> 降级，并记录误报 ---
        if telemetry.get("user_cancel"):
            self._warning_streak = 0
            self._emit(seq, "已取消", 0.0, ["老人主动取消报警，按误报记录"], votes)
            # 参数自适应只“建议”、不擅自改，且有上限，家属确认后才下发
            if self.fall_threshold_g < 3.0:
                self.fall_threshold_g = round(self.fall_threshold_g + 0.1, 2)
                self.bus.publish(Message(self.name, "parameter_proposal", {
                    "param": "fall_impact_threshold_g",
                    "suggested_value": self.fall_threshold_g,
                    "reason": "出现一次误报，建议小幅提高冲击阈值，需家属确认后下发"}))
            return

        # --- 加权融合；某智能体数据无效时权重重新归一化（故障降级） ---
        fall = votes["activity"]["fall_confidence"]
        still = votes["activity"]["still_seconds"]
        immobility = 1.0 if still >= 10 else (0.5 if still >= 5 else 0.0)
        parts = {"fall": fall, "location": votes["location"]["risk"],
                 "immobility": immobility}
        degraded = []
        if votes["physio"]["valid"]:
            parts["physio"] = votes["physio"]["risk"]
        else:
            degraded.append("生理数据缺失，已按其余智能体判断重新分配权重")
        total_weight = sum(self.WEIGHTS[k] for k in parts)
        score = sum(parts[k] * self.WEIGHTS[k] for k in parts) / total_weight

        reasons = [f"活动状态：{votes['activity']['activity']}（跌倒置信度 {fall:.2f}）",
                   "；".join(votes["physio"].get("reasons", [votes["physio"].get("note", "")])),
                   votes["location"]["note"]] + degraded

        if score >= 0.85:
            level = "紧急"
        elif score >= 0.60:
            # --- 仲裁规则 3：预警持续且仍静止 -> 升级（时间维度的协同确认） ---
            self._warning_streak += 1
            if self._warning_streak >= 2 and still >= 5:
                level, reasons = "紧急", reasons + ["预警后仍持续静止，升级为紧急"]
            else:
                level = "预警"
        elif score >= 0.35:
            level, self._warning_streak = "提示", 0
        else:
            level, self._warning_streak = "正常", 0
        if level == "紧急":
            self._warning_streak = 0
        self._emit(seq, level, round(score, 3), reasons, votes)

    def _emit(self, seq: int, level: str, score: float, reasons: list[str], votes: dict) -> None:
        payload = {"seq": seq, "level": level, "risk_score": score,
                   "reasons": reasons,
                   "activity": votes["activity"]["activity"]}
        self.board.update(decision=payload)
        self.bus.publish(Message(self.name, "decision", payload))


class CommunicationAgent:
    """通信/交互智能体：把决策翻译成家属能懂的话，并向开发板下发指令。

    以后接大模型也只接在这里：让它根据黑板状态做问答和日报总结，
    而不是让它决定报不报警。即使大模型或网络挂了，报警链路照常工作。
    """

    name = "communication_agent"

    def __init__(self, bus: MessageBus, board: Blackboard,
                 downlink: Callable[[dict], None] | None = None) -> None:
        self.bus, self.board = bus, board
        self.downlink = downlink or (lambda cmd: print(f"  [下发开发板] {json.dumps(cmd, ensure_ascii=False)}"))
        bus.subscribe("decision", self._on_decision)
        bus.subscribe("parameter_proposal", self._on_proposal)

    def _on_decision(self, msg: Message) -> None:
        d = msg.payload
        text = {
            "正常": f"老人当前状态正常（{d['activity']}）。",
            "提示": f"请留意：{d['activity']}，综合风险 {d['risk_score']}。",
            "预警": f"疑似异常：{d['activity']}。已启动本地蜂鸣提示，等待老人取消或进一步确认。",
            "紧急": f"紧急事件：{d['activity']}，综合风险 {d['risk_score']}。正在通知紧急联系人。",
            "已取消": "老人已主动取消本次报警，系统继续监测。",
        }[d["level"]]
        print(f"  [家属端] {text}")
        print(f"  [判断依据] {'；'.join(d['reasons'])}")
        if d["level"] == "预警":
            self.downlink({"cmd": "buzzer", "action": "on", "duration_s": 15,
                           "cancel_window_s": 15})
        elif d["level"] == "紧急":
            self.downlink({"cmd": "buzzer", "action": "on", "duration_s": 60})
            # 真实部署时可在此接入短信或电话平台；原型只记录动作，避免误拨
            print("  [呼救链路] （原型）应在此按顺序拨打紧急联系人并发送位置")
        elif d["level"] in ("正常", "已取消"):
            self.downlink({"cmd": "buzzer", "action": "off"})

    def _on_proposal(self, msg: Message) -> None:
        print(f"  [参数建议] {msg.payload['reason']}："
              f"{msg.payload['param']} -> {msg.payload['suggested_value']}g")


# ---------------------------------------------------------------------------
# 3. 组装系统 + 模拟场景（没有开发板时先用模拟数据跑通全链路）
# ---------------------------------------------------------------------------

class ElderlyMonitorSystem:
    def __init__(self, downlink: Callable[[dict], None] | None = None) -> None:
        self.bus = MessageBus()
        self.board = Blackboard()
        self.perception = PerceptionAgent(self.bus, self.board)
        self.agents = [ActivityAgent(self.bus, self.board),
                       PhysiologyAgent(self.bus, self.board),
                       LocationAgent(self.bus, self.board),
                       CoordinatorAgent(self.bus, self.board),
                       CommunicationAgent(self.bus, self.board, downlink)]

    def process(self, telemetry: dict[str, Any]) -> None:
        self.perception.receive(telemetry)


def frame(seq: int, *, fall=False, still=0, pitch=5, motion=0.1,
          hr=72, spo2=98, temp_c=36.8, physio_valid=True,
          gps_valid=True, inside=True, sos=False, cancel=False) -> dict:
    """构造一帧与开发板协议一致的模拟数据。"""
    return {
        "device_id": "elderly-001", "seq": seq, "ts": int(time.time()),
        "imu": {"fall_candidate": fall, "still_seconds": still,
                "pitch_deg": pitch, "motion_intensity": motion, "svm_max_g": 2.8 if fall else 1.1},
        "physio": {"valid": physio_valid, "hr": hr, "spo2": spo2, "temp_c": temp_c},
        "gps": {"valid": gps_valid, "lat": 28.68, "lng": 115.85, "inside_geofence": inside},
        "sos": sos, "user_cancel": cancel, "battery": 86,
    }


SCENARIOS: list[tuple[str, list[dict]]] = [
    ("场景1 正常行走", [frame(1, motion=0.7)]),
    ("场景2 快速坐下（冲击后恢复活动，不应报警）",
     [frame(1, fall=True, still=0, pitch=10, motion=0.8)]),
    ("场景3 疑似跌倒后静止+心率异常（预警→持续静止→紧急）",
     [frame(1, fall=True, still=6, pitch=80, motion=0.0, hr=128),
      frame(2, fall=True, still=12, pitch=82, motion=0.0, hr=132)]),
    ("场景4 老人主动 SOS（直接紧急）", [frame(1, sos=True)]),
    ("场景5 生理传感器失效时跌倒（故障降级，仍能判断）",
     [frame(1, fall=True, still=12, pitch=85, motion=0.0, physio_valid=False, gps_valid=False),
      frame(2, fall=True, still=18, pitch=85, motion=0.0, physio_valid=False, gps_valid=False)]),
    ("场景6 误报后老人取消（降级 + 参数调整建议）",
     [frame(1, fall=True, still=11, pitch=75, motion=0.0),
      frame(2, fall=True, still=11, pitch=20, motion=0.3, cancel=True)]),
]


def main() -> None:
    parser = argparse.ArgumentParser(description="老人监测多智能体原型")
    parser.add_argument("--stdin", action="store_true",
                        help="从标准输入逐行读取开发板 JSON（串口桥也可复用此协议）")
    args = parser.parse_args()

    if args.stdin:
        system = ElderlyMonitorSystem()
        for line in sys.stdin:
            line = line.strip()
            if line:
                system.process(json.loads(line))
        return

    for title, frames in SCENARIOS:
        print(f"\n=== {title} ===")
        system = ElderlyMonitorSystem()   # 每个场景独立系统，避免状态串扰
        for f in frames:
            system.process(f)


if __name__ == "__main__":
    main()
