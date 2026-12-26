"""
TCP 桥：开发板改 WiFi 联网模式后，通过 ESP8266 把 JSON 行发到电脑。

板端（ESP8266 AT 指令，大意）：
    AT+CWMODE=1                                  # STA 联网模式
    AT+CWJAP="路由器SSID","密码"                  # 连家里/宿舍 WiFi
    AT+CIPSTART="TCP","电脑局域网IP",9000         # 连到本程序
    AT+CIPSEND=<长度>                             # 发送一行 JSON + \n

电脑端：
    python tcp_bridge.py --port 9000

智能体的下行指令（蜂鸣器等）会通过同一条 TCP 连接发回板子。
与 serial_bridge.py 共用同一套 JSON 协议，换通道不用改智能体。
"""

from __future__ import annotations

import argparse
import json
import socket

from agents import ElderlyMonitorSystem


def serve(port: int) -> None:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("0.0.0.0", port))
    server.listen(1)
    print(f"TCP 桥已启动，监听 0.0.0.0:{port}，等待开发板连接…（Ctrl+C 退出）")

    while True:
        conn, addr = server.accept()
        print(f"开发板已连接：{addr}")

        def downlink(cmd: dict) -> None:
            line = json.dumps(cmd, ensure_ascii=False) + "\n"
            print(f"  [下发开发板] {line.strip()}")
            try:
                conn.sendall(line.encode("utf-8"))
            except OSError as e:
                print(f"  [下发失败] {e}")

        system = ElderlyMonitorSystem(downlink=downlink)
        buffer = ""
        try:
            while True:
                chunk = conn.recv(1024)
                if not chunk:
                    break
                buffer += chunk.decode("utf-8", errors="ignore")
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        system.process(json.loads(line))
                    except json.JSONDecodeError:
                        print(f"[忽略非JSON数据] {line}")
        except OSError as e:
            print(f"连接异常：{e}")
        finally:
            conn.close()
            print("开发板已断开，继续等待连接…")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="开发板 TCP <-> 多智能体系统")
    parser.add_argument("--port", type=int, default=9000)
    serve(parser.parse_args().port)
