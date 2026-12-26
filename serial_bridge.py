"""
串口桥：把 STM32 开发板和多智能体系统连起来。

用法：
    pip install pyserial
    python serial_bridge.py --port COM3 --baud 115200      # Windows
    python serial_bridge.py --port /dev/ttyUSB0            # Linux

约定：开发板每秒通过 UART 发送一行 JSON 并以 \n 结尾，例如
    {"device_id":"elderly-001","seq":1,"imu":{...},"physio":{...},"gps":{...},"sos":false}
本程序把智能体的下行指令（蜂鸣器开关等）也以一行 JSON 写回串口，
STM32 端解析 "cmd" 字段执行即可。
"""

from __future__ import annotations

import argparse
import json

import serial  # pyserial

from agents import ElderlyMonitorSystem


def main() -> None:
    parser = argparse.ArgumentParser(description="STM32 串口 <-> 多智能体系统")
    parser.add_argument("--port", required=True, help="串口号，如 COM3 或 /dev/ttyUSB0")
    parser.add_argument("--baud", type=int, default=115200)
    args = parser.parse_args()

    ser = serial.Serial(args.port, args.baud, timeout=1)

    def downlink(cmd: dict) -> None:
        line = json.dumps(cmd, ensure_ascii=False) + "\n"
        print(f"  [下发开发板] {line.strip()}")
        ser.write(line.encode("utf-8"))

    system = ElderlyMonitorSystem(downlink=downlink)
    print(f"已连接 {args.port} @ {args.baud}，等待开发板数据…（Ctrl+C 退出）")

    buffer = ""
    try:
        while True:
            chunk = ser.read(256).decode("utf-8", errors="ignore")
            if not chunk:
                continue
            buffer += chunk
            while "\n" in buffer:
                line, buffer = buffer.split("\n", 1)
                line = line.strip()
                if not line:
                    continue
                try:
                    telemetry = json.loads(line)
                except json.JSONDecodeError:
                    print(f"[忽略非JSON串口输出] {line}")
                    continue
                system.process(telemetry)
    except KeyboardInterrupt:
        print("\n已退出")
    finally:
        ser.close()


if __name__ == "__main__":
    main()
