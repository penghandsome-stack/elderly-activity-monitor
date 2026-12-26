"""
外部设备数据适配器示例：把不同设备的字段转换成统一协议。

前提：外部设备提供开放接口，例如 MQTT、HTTP API、Webhook 或串口。
如果设备没有开放接口，则无法通过本适配器获取数据。

用法：
    python adapter_example.py            # 用模拟外部数据演示转换与决策
    python adapter_example.py --webhook  # 启动 HTTP 服务接收 Webhook 推送
"""

from __future__ import annotations

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

from agents import ElderlyMonitorSystem

_seq = 0


def _pick(raw: dict, *names: str, default: Any = None) -> Any:
    """不同设备字段名不一致，按别名列表依次查找。"""
    for name in names:
        if name in raw and raw[name] is not None:
            return raw[name]
    return default


def normalize_vendor_payload(raw: dict) -> dict:
    """外部设备原始数据 -> 智能体统一协议（与 agents.py 的 frame 结构一致）。

    注意：外部设备没有提供的字段不要编造。例如只有跌倒报警事件、
    没有静止时长时，still_seconds 只能填 0，活动智能体的置信度会相应保守。
    """
    global _seq
    _seq += 1
    hr = _pick(raw, "hr", "heart_rate", "bpm", "heartRate")
    spo2 = _pick(raw, "spo2", "oxygen", "blood_oxygen", "SpO2")
    temp_c = _pick(raw, "temp_c", "temperature", "body_temperature")
    fall = bool(_pick(raw, "fall", "fall_alarm", "is_fall", "fallAlarm", default=False))
    lat = _pick(raw, "lat", "latitude")
    lng = _pick(raw, "lng", "lon", "longitude")
    return {
        "device_id": str(_pick(raw, "device_id", "deviceId", "imei", default="vendor-001")),
        "seq": _seq,
        "ts": int(_pick(raw, "ts", "timestamp", default=time.time())),
        "imu": {
            "fall_candidate": fall,
            "still_seconds": float(_pick(raw, "still_seconds", "still_time", default=0)),
            "pitch_deg": float(_pick(raw, "pitch", "pitch_deg", default=0)),
            "motion_intensity": float(_pick(raw, "motion", "motion_intensity", default=0)),
            "svm_max_g": float(_pick(raw, "svm_max_g", "acc_max", default=0)),
        },
        "physio": {"valid": hr is not None, "hr": hr, "spo2": spo2, "temp_c": temp_c},
        "gps": {"valid": lat is not None and lng is not None,
                "lat": lat, "lng": lng, "inside_geofence": True},
        "sos": bool(_pick(raw, "sos", "sos_alarm", default=False)),
        "user_cancel": bool(_pick(raw, "user_cancel", "cancel", default=False)),
        "battery": _pick(raw, "battery", "battery_level"),
    }


# --- 路线 1：外部设备支持 Webhook 时，启动 HTTP 服务接收推送 ------------------
def run_webhook(port: int = 8080) -> None:
    system = ElderlyMonitorSystem()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", 0))
            raw = json.loads(self.rfile.read(length) or b"{}")
            system.process(normalize_vendor_payload(raw))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def log_message(self, *args: Any) -> None:
            pass

    print(f"Webhook 接收服务已启动：POST http://0.0.0.0:{port}/ （Ctrl+C 退出）")
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()


# --- 路线 2：外部设备支持 MQTT 时（需 pip install paho-mqtt）------------------
def run_mqtt(broker: str, topic: str, username: str = "", password: str = "") -> None:
    import paho.mqtt.client as mqtt  # 延迟导入，没装也不影响其他功能

    system = ElderlyMonitorSystem()

    def on_message(_client: Any, _userdata: Any, msg: Any) -> None:
        raw = json.loads(msg.payload.decode("utf-8"))
        system.process(normalize_vendor_payload(raw))

    client = mqtt.Client()
    if username:
        client.username_pw_set(username, password)
    client.on_message = on_message
    client.connect(broker, 1883, 60)
    client.subscribe(topic)
    print(f"已订阅 MQTT {broker} 主题 {topic}，等待外部设备数据…")
    client.loop_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="外部设备数据适配器示例")
    parser.add_argument("--webhook", action="store_true", help="启动 Webhook 接收服务")
    args = parser.parse_args()
    if args.webhook:
        run_webhook()
        return
    # 模拟一段外部设备推送的数据（字段名与统一协议不同）
    vendor_data = {"imei": "860000000000001", "heart_rate": 126, "oxygen": 96,
                   "fall_alarm": 1, "still_time": 12, "pitch": 82,
                   "latitude": 28.68, "longitude": 115.85, "battery_level": 70}
    print("外部设备原始数据：", json.dumps(vendor_data, ensure_ascii=False))
    print("转换后协议：", json.dumps(normalize_vendor_payload(vendor_data), ensure_ascii=False))
    print("\n--- 送入多智能体系统 ---")
    ElderlyMonitorSystem().process(normalize_vendor_payload(vendor_data))


if __name__ == "__main__":
    main()
