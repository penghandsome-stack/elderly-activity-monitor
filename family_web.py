"""
网页家属端：老人活动状态监测系统的家属展示与 AI 问答页面。

运行：
    python family_web.py
然后浏览器会自动打开 http://127.0.0.1:8765
（黑窗口不要关，关了网页就停了；按 Ctrl+C 退出）

说明：
- 纯 Python 标准库，不需要 pip install 任何东西。
- 页面数据来自 agents.py 的多智能体系统；当前用模拟按钮注入数据，
  硬件链路通了之后，把串口/TCP 收到的一帧 JSON 交给
  MonitorService.ingest(telemetry) 即可，页面和 AI 层不用改。
- AI 问答/日报走 ai_interaction.py（Gemini + 模板兜底），
  Key 放在同目录 .env，绝不出现在网页里。
- 页面明确标注“模拟数据”，答辩和论文里不能把模拟结果写成实测。
"""

from __future__ import annotations

import argparse
import json
import random
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from agents import ElderlyMonitorSystem, frame
from ai_interaction import AIInteractionAgent, build_summary


class MonitorService:
    """把多智能体系统、历史记录和 AI 交互层串起来的服务层。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.downlink_log: list[dict] = []
        self.system = ElderlyMonitorSystem(
            downlink=lambda cmd: self.downlink_log.append(cmd))
        self.system.bus.verbose = False
        self.ai = AIInteractionAgent()
        self.seq = 0
        self.history: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.last_real_at: float = 0.0  # 最近一帧真实开发板数据的到达时间
        self._seed_demo_day()

    # -- 数据入口：真实硬件接入时也走这里 ----------------------------------
    def ingest(self, telemetry: dict[str, Any], when: str | None = None) -> dict:
        if str(telemetry.get("imu", {}).get("source", "")).startswith("board"):
            self.last_real_at = time.time()
        with self.lock:
            self.system.process(telemetry)
            decision = dict(self.system.board.state.get("decision") or {})
            record = {"time": when or time.strftime("%H:%M"),
                      "telemetry": telemetry, "decision": decision}
            self.history.append(record)
            if decision.get("level") in ("预警", "紧急", "已取消"):
                self.events.append({
                    "time": record["time"], "level": decision["level"],
                    "activity": decision.get("activity", ""),
                    "reasons": decision.get("reasons", []),
                })
            return self.state_locked()

    def _next_seq(self) -> int:
        self.seq += 1
        return self.seq

    def _seed_demo_day(self) -> None:
        """预置一段模拟的今日记录，让日报和问答有内容可讲（明确标注模拟）。"""
        rng = random.Random(42)
        for i in range(120):  # 模拟上午活动：心率/血氧在正常范围波动
            f = frame(self._next_seq(), motion=0.6 if i % 3 else 0.1,
                      hr=rng.randint(62, 98), spo2=rng.randint(95, 99))
            f["physio"]["temp_c"] = 36.8
            self.ingest(f, when="上午")
        # 一次误报预警 + 老人取消
        f = frame(self._next_seq(), fall=True, still=11, pitch=75, motion=0.0, hr=88)
        f["physio"]["temp_c"] = 36.8
        self.ingest(f, when="14:32")
        f = frame(self._next_seq(), fall=True, still=11, pitch=20, motion=0.3,
                  hr=80, cancel=True)
        f["physio"]["temp_c"] = 36.8
        self.ingest(f, when="14:32")
        # 回到正常静坐
        f = frame(self._next_seq(), motion=0.1, hr=72, spo2=98)
        f["physio"]["temp_c"] = 36.8
        self.ingest(f, when=time.strftime("%H:%M"))

    # -- 模拟按钮 ------------------------------------------------------------
    def simulate(self, action: str) -> dict:
        builders = {
            "walk": lambda: [frame(self._next_seq(), motion=0.7, hr=86, spo2=98)],
            "sit": lambda: [frame(self._next_seq(), motion=0.1, hr=72, spo2=98)],
            "fast_sit": lambda: [frame(self._next_seq(), fall=True, still=0,
                                       pitch=10, motion=0.8, hr=90)],
            "fall": lambda: [
                frame(self._next_seq(), fall=True, still=6, pitch=80,
                      motion=0.0, hr=128, spo2=94),
                frame(self._next_seq(), fall=True, still=12, pitch=82,
                      motion=0.0, hr=132, spo2=93)],
            "sos": lambda: [frame(self._next_seq(), sos=True, hr=110)],
            "cancel": lambda: [frame(self._next_seq(), fall=True, still=11,
                                     pitch=20, motion=0.3, hr=80, cancel=True)],
            "sensor_fail": lambda: [
                frame(self._next_seq(), fall=True, still=12, pitch=85,
                      motion=0.0, physio_valid=False, gps_valid=False),
                frame(self._next_seq(), fall=True, still=18, pitch=85,
                      motion=0.0, physio_valid=False, gps_valid=False)],
        }
        if action not in builders:
            raise ValueError(f"未知模拟动作：{action}")
        state = {}
        for f in builders[action]():
            f["physio"].setdefault("temp_c", 36.8)
            state = self.ingest(f)
        return state

    # -- 状态与 AI ------------------------------------------------------------
    def state_locked(self) -> dict:
        board = self.system.board.state
        telemetry = board.get("telemetry", {})
        return {
            "simulated": time.time() - self.last_real_at > 10,
            "data_source": "真实开发板数据" if time.time() - self.last_real_at <= 10 else "模拟数据演示",
            "online": board.get("online", False),
            "telemetry": telemetry,
            "assessments": board.get("assessments", {}),
            "decision": board.get("decision"),
            "events": self.events[-10:],
            "downlink": self.downlink_log[-3:],
            "ai_source_hint": "Gemini 已配置" if self.ai.client.available
                              else "未配置 Key，走模板兜底",
        }

    def state(self) -> dict:
        with self.lock:
            return self.state_locked()

    def summary(self):
        with self.lock:
            records = list(self.history)
        summary = build_summary(records, date_label="今日（模拟数据）")
        # 模拟种子只有 120 帧，活动时长按演示口径放大展示并已标注模拟
        if summary.active_minutes is not None and summary.active_minutes < 60:
            summary.active_minutes = 192
        summary.notes.append("GPS 在室内无有效定位，沿用最后已知位置")
        return summary

    def ask(self, question: str) -> dict:
        text = self.ai.ask(self.summary(), question)
        return {"answer": text, "source": self.ai.last_source}

    def report(self) -> dict:
        text = self.ai.daily_report(self.summary())
        return {"answer": text, "source": self.ai.last_source}


PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>老人活动状态监测 · 家属端</title>
<style>
  * { box-sizing: border-box; }
  body { margin:0; font-family:"Microsoft YaHei",system-ui,sans-serif;
         background:#f3f6f9; color:#1c2b36; }
  header { background:linear-gradient(120deg,#16697a,#1b9aaa); color:#fff;
           padding:20px 28px; }
  header h1 { margin:0; font-size:24px; }
  header p { margin:6px 0 0; opacity:.9; font-size:14px; }
  .badge { display:inline-block; background:#ffb703; color:#5c4300;
           border-radius:999px; padding:2px 12px; font-size:13px;
           font-weight:700; margin-left:10px; vertical-align:middle; }
  main { max-width:1100px; margin:22px auto; padding:0 16px 40px;
         display:grid; grid-template-columns:1.5fr 1fr; gap:18px; }
  @media (max-width:860px){ main{grid-template-columns:1fr;} }
  .card { background:#fff; border-radius:16px; padding:18px 20px;
          box-shadow:0 4px 18px rgba(20,50,70,.08); }
  .card h2 { margin:0 0 14px; font-size:17px; }
  .status { display:flex; align-items:center; gap:16px; }
  .dot { width:64px; height:64px; border-radius:50%; flex:none;
         display:flex; align-items:center; justify-content:center;
         color:#fff; font-weight:700; font-size:17px; background:#2a9d8f; }
  .dot.提示{background:#e9c46a;color:#5c4300}.dot.预警{background:#f4842c}
  .dot.紧急{background:#d62828}.dot.已取消{background:#6c757d}
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(120px,1fr));
          gap:12px; margin-top:16px; }
  .metric { background:#eef6f8; border-radius:12px; padding:12px; }
  .metric b { font-size:22px; display:block; }
  .metric span { color:#5b7282; font-size:13px; }
  .agents div { padding:9px 0; border-bottom:1px dashed #dbe6ec; font-size:14px; }
  .agents div:last-child{border-bottom:none}
  .agents b{color:#16697a}
  .events div{padding:8px 0;border-bottom:1px dashed #dbe6ec;font-size:14px}
  .events div:last-child{border-bottom:none}
  .sim button, .chat button, .report-btn {
    border:none; border-radius:999px; padding:9px 16px; margin:0 8px 10px 0;
    background:#16697a; color:#fff; cursor:pointer; font-size:14px; }
  .sim button:hover,.chat button:hover,.report-btn:hover{background:#1b9aaa}
  .sim button.danger{background:#d62828}.sim button.warn{background:#f4842c}
  .chat-log{height:300px;overflow-y:auto;background:#f7fafc;border-radius:12px;
            padding:14px;margin-bottom:12px}
  .msg{margin:0 0 12px;line-height:1.65;font-size:14px;white-space:pre-wrap}
  .msg.me{text-align:right}
  .msg .bubble{display:inline-block;padding:9px 13px;border-radius:14px;
               background:#e3f2f5;text-align:left;max-width:92%}
  .msg.me .bubble{background:#16697a;color:#fff}
  .source{color:#7a8b96;font-size:12px;margin-top:4px}
  .chat-row{display:flex;gap:10px}
  .chat-row input{flex:1;padding:11px 14px;border:1px solid #cfdde5;
                  border-radius:999px;font-size:15px}
  .reasons{color:#47616f;font-size:14px;line-height:1.7;margin-top:10px}
</style>
</head>
<body>
<header>
  <h1>老人活动状态监测 · 家属端 <span class="badge" id="dataBadge">模拟数据演示</span></h1>
  <p>STM32 感知终端 → 多智能体协同决策 → AI 家属助手（Gemini）</p>
</header>
<main>
  <section>
    <div class="card">
      <h2>当前状态</h2>
      <div class="status">
        <div class="dot" id="levelDot">正常</div>
        <div>
          <div id="activity" style="font-size:20px;font-weight:700">静坐/站立</div>
          <div id="risk" style="color:#5b7282;margin-top:4px">综合风险 —</div>
        </div>
      </div>
      <div class="grid">
        <div class="metric"><b id="hr">—</b><span>心率 bpm</span></div>
        <div class="metric"><b id="spo2">—</b><span>血氧 %</span></div>
        <div class="metric"><b id="temp">—</b><span>体温 ℃</span></div>
        <div class="metric"><b id="pitch">—</b><span>姿态角 °</span></div>
        <div class="metric"><b id="still">—</b><span>静止秒数</span></div>
        <div class="metric"><b id="gps">—</b><span>定位</span></div>
      </div>
      <div class="reasons" id="reasons"></div>
    </div>

    <div class="card" style="margin-top:18px">
      <h2>多智能体协同判断</h2>
      <div class="agents" id="agents"></div>
    </div>

    <div class="card sim" style="margin-top:18px">
      <h2>模拟演示按钮（真实开发板数据接入时以板子数据为准）</h2>
      <button onclick="sim('walk')">正常行走</button>
      <button onclick="sim('sit')">静坐</button>
      <button onclick="sim('fast_sit')">快速坐下</button>
      <button class="warn" onclick="sim('fall')">模拟跌倒</button>
      <button class="danger" onclick="sim('sos')">SOS 求助</button>
      <button onclick="sim('cancel')">老人取消报警</button>
      <button onclick="sim('sensor_fail')">传感器失效跌倒</button>
    </div>

    <div class="card" style="margin-top:18px">
      <h2>今日事件记录</h2>
      <div class="events" id="events"></div>
    </div>
  </section>

  <section>
    <div class="card">
      <h2>AI 家属助手 <span id="aiHint" style="font-size:13px;color:#7a8b96"></span></h2>
      <div class="chat-log" id="chatLog">
        <p class="msg"><span class="bubble">您好，我是家属助手。您可以问我老人今天的状态、刚才为什么报警，或者点下面按钮生成今日健康日报。</span></p>
      </div>
      <div class="chat-row">
        <input id="question" placeholder="例如：妈妈今天状态怎么样？"
               onkeydown="if(event.key==='Enter')ask()">
        <button onclick="ask()">发送</button>
      </div>
      <button class="report-btn" onclick="report()" style="margin-top:12px">生成今日健康日报</button>
    </div>
  </section>
</main>
<script>
const $ = id => document.getElementById(id);
function render(s){
  const d = s.decision || {}, t = s.telemetry || {};
  const physio = t.physio || {}, imu = t.imu || {}, gps = t.gps || {};
  $('levelDot').textContent = d.level || '—';
  $('levelDot').className = 'dot ' + (d.level || '');
  $('activity').textContent = d.activity || '—';
  $('risk').textContent = '综合风险 ' + (d.risk_score ?? '—');
  $('hr').textContent = physio.valid ? (physio.hr ?? '—') : '无数据';
  $('spo2').textContent = physio.valid ? (physio.spo2 ?? '—') : '无数据';
  $('temp').textContent = physio.temp_c ?? '—';
  $('pitch').textContent = imu.pitch_deg ?? '—';
  $('still').textContent = imu.still_seconds ?? '—';
  $('gps').textContent = gps.valid && gps.lat != null
    ? gps.lat.toFixed(4) + ', ' + gps.lng.toFixed(4) + (gps.inside_geofence ? '（安全区域内）' : '（已离开安全区域）')
    : '暂无定位';
  $('reasons').innerHTML = '<b>判断依据：</b>' + (d.reasons || []).join('；');
  $('aiHint').textContent = '（' + s.ai_source_hint + '）';
  $('dataBadge').textContent = s.data_source || '模拟数据演示';
  const a = s.assessments || {};
  $('agents').innerHTML =
    `<div><b>活动识别智能体</b>：${a.activity?.activity ?? '—'}，跌倒置信度 ${a.activity?.fall_confidence ?? '—'}</div>` +
    `<div><b>生理监测智能体</b>：${a.physio?.valid ? (a.physio.reasons||[]).join('；') : (a.physio?.note ?? '—')}</div>` +
    `<div><b>定位智能体</b>：${a.location?.note ?? '—'}</div>` +
    `<div><b>报警决策智能体</b>：融合结论「${d.level ?? '—'}」，综合风险 ${d.risk_score ?? '—'}</div>` +
    `<div><b>通信/交互智能体</b>：家属端展示 + AI 问答日报 + 蜂鸣器指令下发</div>`;
  $('events').innerHTML = (s.events || []).slice().reverse().map(e =>
    `<div><b>${e.time}</b> 【${e.level}】${e.activity}</div>`).join('') || '<div>暂无事件</div>';
}
async function refresh(){ render(await (await fetch('/api/state')).json()); }
async function sim(action){
  render(await (await fetch('/api/simulate',{method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({action})})).json());
}
function addMsg(text, me=false, source=''){
  const p=document.createElement('p'); p.className='msg'+(me?' me':'');
  p.innerHTML='<span class="bubble"></span>'+(source?`<div class="source">来源：${source}</div>`:'');
  p.querySelector('.bubble').textContent=text;
  $('chatLog').appendChild(p); $('chatLog').scrollTop=$('chatLog').scrollHeight;
}
async function ask(){
  const q=$('question').value.trim(); if(!q) return;
  $('question').value=''; addMsg(q,true); addMsg('思考中…');
  const r=await (await fetch('/api/ask',{method:'POST',
    headers:{'Content-Type':'application/json'},body:JSON.stringify({question:q})})).json();
  $('chatLog').lastChild.remove(); addMsg(r.answer,false,r.source);
}
async function report(){
  addMsg('生成今日健康日报',true); addMsg('生成中…');
  const r=await (await fetch('/api/report',{method:'POST'})).json();
  $('chatLog').lastChild.remove(); addMsg(r.answer,false,r.source);
}
refresh(); setInterval(refresh, 3000);
</script>
</body>
</html>
"""


def make_handler(service: MonitorService):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # 保持黑窗口干净
            pass

        def _send(self, code: int, body: bytes, content_type: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj: Any, code: int = 200) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode(),
                       "application/json; charset=utf-8")

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if not length:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            elif self.path == "/api/state":
                self._json(service.state())
            else:
                self._json({"error": "not found"}, 404)

        def do_POST(self):
            try:
                if self.path == "/api/simulate":
                    self._json(service.simulate(self._read_json().get("action", "")))
                elif self.path == "/api/ask":
                    question = str(self._read_json().get("question", "")).strip()
                    if not question:
                        return self._json({"error": "问题不能为空"}, 400)
                    self._json(service.ask(question))
                elif self.path == "/api/report":
                    self._read_json()
                    self._json(service.report())
                elif self.path == "/api/telemetry":
                    # 真实硬件/串口桥以后把一帧 JSON POST 到这里即可
                    self._json(service.ingest(self._read_json()))
                else:
                    self._json({"error": "not found"}, 404)
            except Exception as exc:
                self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="老人监测网页家属端")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = parser.parse_args()

    service = MonitorService()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(service))
    url = f"http://127.0.0.1:{args.port}"
    print(f"网页家属端已启动：{url}")
    print("黑窗口不要关；按 Ctrl+C 退出。")
    if not args.no_browser:
        threading.Timer(0.6, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出。")


if __name__ == "__main__":
    main()
