"""开发板直连家属端：电脑连板子热点后运行本脚本。

链路：开发板 ESP8266 热点 (192.168.4.1:8080, TCP) 每秒广播一行状态 JSON
      -> 本脚本翻译成多智能体统一协议 -> POST 家属端 /api/telemetry

板端状态字段（卖家固件 Esp8266_BuildStatusJson）：
  f=跌倒确认标志 s=SOS hr=心率 sp=血氧 tx=体温x10 ha=生理报警位
  g=GPS定位有效 la/lo=经纬度 mv=姿态判断有效 am=报警静音
数值为 null 表示该传感器当前无有效读数。

用法：
  1. 电脑连接开发板热点 WIFI_xxxx
  2. 先启动家属端 family_web.py
  3. python board_link.py
注意：连板子热点时电脑没有外网，Gemini 问答会走模板兜底，属正常现象。
"""
import json
import socket
import sys
import time
import urllib.request

BOARD_HOST = "192.168.4.1"  # AP 直连地址；连手机热点时自动扫描发现
BOARD_PORT = 8080
_board_host = BOARD_HOST


def find_board() -> str:
    """先试 AP 直连地址；不行就扫描电脑所在网段找开放 8080 的开发板。

    改固件后板子会加入手机热点，IP 由手机分配、每次可能不同，
    所以靠扫描发现，不用手动查 IP。
    """
    import concurrent.futures

    def probe(host: str) -> str | None:
        try:
            with socket.create_connection((host, BOARD_PORT), timeout=0.6) as sk:
                sk.sendall(b'{"cmd":"discover"}\n')
                sk.settimeout(0.6)
                data = sk.recv(256)
                if b'"discover"' in data or b'"status"' in data:
                    return host
        except OSError:
            pass
        return None

    if probe(BOARD_HOST):
        return BOARD_HOST
    # 取电脑本机 IP，扫描同一 /24 网段
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.connect(("8.8.8.8", 80))
            local_ip = udp.getsockname()[0]
    except OSError:
        return BOARD_HOST
    prefix = ".".join(local_ip.split(".")[:3])
    print(f"AP 直连不通，正在扫描 {prefix}.x 网段寻找开发板...")
    hosts = [f"{prefix}.{i}" for i in range(2, 255)
             if f"{prefix}.{i}" != local_ip]
    with concurrent.futures.ThreadPoolExecutor(max_workers=64) as pool:
        for result in pool.map(probe, hosts):
            if result:
                print(f"找到开发板：{result}")
                return result
    return BOARD_HOST
FAMILY_URL = "http://127.0.0.1:8765/api/telemetry"


def to_telemetry(msg: dict, seq: int, fall_since: float | None) -> dict:
    """把板端状态 JSON 翻译成多智能体统一协议。

    板端暂未上报姿态角/活动强度，先填 0 并在 imu 里标注来源；
    still_seconds 用跌倒标志持续时长估算。后续改固件补齐真实特征。
    """
    fall = bool(msg.get("f"))
    # 新固件直接上报静止秒数 st；旧固件没有该字段时按跌倒持续时长估算
    still = msg.get("st")
    if still is None:
        still = int(time.time() - fall_since) if (fall and fall_since) else 0
    cos_x1000 = msg.get("co")
    # 余弦换算成倾斜角（度）：cos=1000 直立 0 度，cos=0 倾斜 90 度
    import math
    pitch = round(math.degrees(math.acos(max(-1.0, min(1.0, cos_x1000 / 1000.0)))), 1) \
        if cos_x1000 is not None else 0
    hr, spo2, tx = msg.get("hr"), msg.get("sp"), msg.get("tx")
    physio_valid = hr is not None or spo2 is not None
    gps_valid = bool(msg.get("g")) and msg.get("la") is not None
    return {
        "device_id": "elderly-001",
        "seq": seq,
        "ts": int(time.time()),
        "imu": {
            "fall_candidate": fall,
            "fall_flag_orig": fall,
            "fall_valid": bool(msg.get("mv")),
            "still_seconds": still,
            "pitch_deg": pitch,
            "motion_intensity": (msg.get("mo") or 0) / 1000.0,
            "svm_max_g": (msg.get("svm") or 0) / 1000.0,
            "source": "board_status_v2" if cos_x1000 is not None else "board_status_v1",
        },
        "physio": {
            "valid": physio_valid,
            "hr": hr,
            "spo2": spo2,
            "temp_c": (tx / 10.0) if tx is not None else None,
        },
        "gps": {
            "valid": gps_valid,
            "lat": msg.get("la"),
            "lng": msg.get("lo"),
            "inside_geofence": True,
        },
        "sos": bool(msg.get("s")),
        "user_cancel": False,
        "board_alarms": msg.get("ha"),
        "alarm_muted": bool(msg.get("am")),
    }


def post_family(telemetry: dict) -> None:
    req = urllib.request.Request(
        FAMILY_URL,
        data=json.dumps(telemetry).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=3) as resp:
        resp.read()


def run_once(seq: int, fall_since: float | None) -> tuple[int, float | None]:
    """连接一次开发板并持续接收；断开后返回，由 main 自动重连。"""
    global _board_host
    _board_host = find_board()
    print(f"连接开发板 {_board_host}:{BOARD_PORT} ...")
    with socket.create_connection((_board_host, BOARD_PORT), timeout=10) as sock:
        print("已连接，开始接收真实数据。Ctrl+C 停止。")
        # 主动发 get_status：既立刻拿到一帧，也避免连接被当成空闲踢掉
        sock.sendall(b'{"cmd":"get_status"}\n')
        sock.settimeout(2.0)
        last_ask = time.time()
        buf = b""
        while True:
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                chunk = b""
                if time.time() - last_ask >= 2.0:
                    sock.sendall(b'{"cmd":"get_status"}\n')
                    last_ask = time.time()
                continue
            if not chunk:
                print("开发板断开连接，2 秒后自动重连...")
                return seq, fall_since
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line.decode("utf-8", "ignore"))
                except json.JSONDecodeError:
                    print("收到非 JSON 行，跳过:", line[:80])
                    continue
                if msg.get("type") == "alarm_event":
                    print("报警事件:", msg)
                    continue
                if msg.get("type") != "status":
                    print("其他消息:", msg)
                    continue
                if msg.get("f") and fall_since is None:
                    fall_since = time.time()
                elif not msg.get("f"):
                    fall_since = None
                seq += 1
                telemetry = to_telemetry(msg, seq, fall_since)
                print(f"[{seq}] 跌倒={telemetry['imu']['fall_candidate']} "
                      f"SOS={telemetry['sos']} 心率={telemetry['physio']['hr']} "
                      f"血氧={telemetry['physio']['spo2']} "
                      f"体温={telemetry['physio']['temp_c']} "
                      f"GPS有效={telemetry['gps']['valid']}")
                try:
                    post_family(telemetry)
                except Exception as exc:  # 家属端没启动时不中断接收
                    print("  家属端未响应（先启动 family_web.py）:", exc)


def main() -> None:
    seq = 0
    fall_since: float | None = None
    while True:
        try:
            seq, fall_since = run_once(seq, fall_since)
        except OSError as exc:
            print("连接失败:", exc)
            print("检查：1) 板子通电了吗 2) 电脑连的是板子热点 WIFI_xxxx 吗 "
                  "3) 手机 APP 是否正占着连接（板子只允许 1 个 TCP 连接）")
        time.sleep(2)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
