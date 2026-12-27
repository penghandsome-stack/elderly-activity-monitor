"""
AI 交互层：用 Gemini 做家属问答、健康日报和报警解释。

设计边界（论文和答辩都要讲清）
------------------------------
1. 大模型只解释和建议，绝不决定报不报警。报警结论来自 agents.py
   里的多智能体融合决策，本模块只把结论翻译成家属能懂的话。
2. 不把每秒一帧的原始数据喂给大模型。先由本模块把历史记录汇总成
   一份简短的结构化摘要，再让大模型基于摘要回答，减少胡说和费用。
3. 没有 Key、断网、接口报错时，自动退回本地模板文案，
   保证家属端永远有话可说，报警链路不受影响。
4. Key 只从环境变量 GEMINI_API_KEY 或同目录 .env 文件读取，
   绝不写进代码、绝不提交到 GitHub、论文截图要打码。

用法
----
    python ai_interaction.py demo            # 模拟数据演示（无 Key 也能跑，走模板）
    python ai_interaction.py report          # 生成今日健康日报（模拟数据）
    python ai_interaction.py ask "妈妈今天状态怎么样？"

在自己的程序里用：
    from ai_interaction import AIInteractionAgent, build_summary
    agent = AIInteractionAgent()
    summary = build_summary(history_records)   # history_records 见 build_summary 说明
    print(agent.ask(summary, "刚才为什么报警？"))
    print(agent.daily_report(summary))
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_MODEL = "gemini-flash-lite-latest"   # 免费层级可用；可用环境变量 GEMINI_MODEL 覆盖
API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
TIMEOUT_S = 8  # 连板子热点无外网时快速失败、走模板兜底，避免页面长时间“思考中”


# ---------------------------------------------------------------------------
# 1. 数据摘要：把历史记录压成大模型能读懂、也不容易胡说的结构化摘要
# ---------------------------------------------------------------------------

@dataclass
class HealthSummary:
    """一天（或一段时间）的健康数据摘要，是喂给大模型的唯一数据来源。"""

    date_label: str = "今日"
    active_minutes: float | None = None        # 活动时长（分钟）
    hr_min: int | None = None
    hr_max: int | None = None
    spo2_min: int | None = None
    temp_max: float | None = None
    current_activity: str | None = None
    current_level: str | None = None           # 多智能体给出的当前结论
    events: list[str] = field(default_factory=list)   # 报警/预警/取消等事件，带时间
    notes: list[str] = field(default_factory=list)    # 传感器失效、定位缺失等说明

    def to_text(self) -> str:
        lines = [f"日期：{self.date_label}"]
        if self.active_minutes is not None:
            lines.append(f"活动时长：约 {self.active_minutes:.0f} 分钟")
        if self.hr_min is not None and self.hr_max is not None:
            lines.append(f"心率范围：{self.hr_min}–{self.hr_max} bpm")
        if self.spo2_min is not None:
            lines.append(f"血氧最低：{self.spo2_min}%")
        if self.temp_max is not None:
            lines.append(f"体温最高：{self.temp_max}℃（探头温度，仅作趋势参考）")
        if self.current_activity:
            lines.append(f"当前活动状态：{self.current_activity}")
        if self.current_level:
            lines.append(f"系统当前结论：{self.current_level}")
        if self.events:
            lines.append("今日事件：")
            lines += [f"  - {e}" for e in self.events]
        else:
            lines.append("今日事件：无报警或异常事件")
        if self.notes:
            lines.append("数据说明：" + "；".join(self.notes))
        return "\n".join(lines)


def build_summary(records: list[dict[str, Any]], date_label: str = "今日") -> HealthSummary:
    """从历史记录生成摘要。

    records 是按时间排列的记录列表，每条形如：
        {"time": "14:32", "telemetry": {...开发板一帧JSON...},
         "decision": {"level": "预警", "activity": "疑似跌倒后静止", ...}}
    decision 可缺省。硬件链路通了之后，把串口/TCP 收到的数据
    按这个格式存下来（比如写进 SQLite 或 JSON 文件）即可复用。
    """
    summary = HealthSummary(date_label=date_label)
    hrs, spo2s, temps = [], [], []
    active_frames = 0
    for rec in records:
        t = rec.get("telemetry", {})
        imu, physio = t.get("imu", {}), t.get("physio", {})
        if float(imu.get("motion_intensity", 0)) > 0.35:
            active_frames += 1
        if physio.get("valid"):
            if physio.get("hr") is not None:
                hrs.append(int(physio["hr"]))
            if physio.get("spo2") is not None:
                spo2s.append(int(physio["spo2"]))
            if physio.get("temp_c") is not None:
                temps.append(float(physio["temp_c"]))
        d = rec.get("decision") or {}
        if d.get("level") in ("预警", "紧急", "已取消"):
            when = rec.get("time", "")
            summary.events.append(f"{when} {d['level']}：{d.get('activity', '')}".strip())
        if d.get("activity"):
            summary.current_activity = d["activity"]
        if d.get("level"):
            summary.current_level = d["level"]
    # 原型按 1 帧/秒估算活动时长；真实系统按实际采样间隔换算
    if records:
        summary.active_minutes = active_frames / 60.0
    if hrs:
        summary.hr_min, summary.hr_max = min(hrs), max(hrs)
    if spo2s:
        summary.spo2_min = min(spo2s)
    if temps:
        summary.temp_max = max(temps)
    return summary


def demo_summary() -> HealthSummary:
    """没有真实硬件数据时的模拟摘要，仅用于演示，论文里不能当真实结果。"""
    return HealthSummary(
        date_label="今日（模拟数据）",
        active_minutes=192,
        hr_min=62, hr_max=98,
        spo2_min=95,
        temp_max=36.8,
        current_activity="静坐/站立",
        current_level="正常",
        events=["14:32 预警：疑似跌倒后静止，老人已主动取消，按误报记录"],
        notes=["GPS 在室内无有效定位，沿用最后已知位置"],
    )


# ---------------------------------------------------------------------------
# 2. Gemini 客户端（纯标准库，不需要 pip install 任何东西）
# ---------------------------------------------------------------------------

def _load_dotenv() -> None:
    """读取同目录 .env 里的 GEMINI_API_KEY / GEMINI_MODEL（已设置的环境变量优先）。"""
    env_path = Path(__file__).with_name(".env")
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


class GeminiClient:
    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        _load_dotenv()
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY", "").strip()
        self.model = model or os.environ.get("GEMINI_MODEL", DEFAULT_MODEL)

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def generate(self, prompt: str) -> str:
        """调用 Gemini 生成文本；失败时抛异常，由上层退回模板。"""
        if not self.available:
            raise RuntimeError("未设置 GEMINI_API_KEY")
        url = f"{API_BASE}/{self.model}:generateContent"
        body = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.3, "maxOutputTokens": 600},
        }).encode("utf-8")
        req = urllib.request.Request(
            url, data=body, method="POST",
            headers={"Content-Type": "application/json",
                     "x-goog-api-key": self.api_key})
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        parts = data["candidates"][0]["content"]["parts"]
        text = "".join(p.get("text", "") for p in parts).strip()
        if not text:
            raise RuntimeError("Gemini 返回了空文本")
        return text


# ---------------------------------------------------------------------------
# 3. AI 交互智能体：问答 / 日报 / 报警解释，全部带模板兜底
# ---------------------------------------------------------------------------

SYSTEM_RULES = """你是老人健康监测系统的家属助手。必须遵守：
1. 只能根据下面提供的数据摘要回答，数据里没有的就明确说没有记录，绝不编造。
2. 不做医疗诊断，不给用药建议；指标异常时只建议联系家人或就医咨询。
3. 报警结论已由监测系统给出，你只负责解释，不质疑、不更改结论。
4. 用温和、简洁的中文回答，家属能看懂，不要堆术语。"""


class AIInteractionAgent:
    """通信/交互智能体的 AI 增强版：Gemini 负责表达，模板负责兜底。"""

    def __init__(self, client: GeminiClient | None = None) -> None:
        self.client = client or GeminiClient()
        self.last_source = "模板"   # 记录上次回答来自 Gemini 还是模板，方便演示说明

    def _ask_gemini(self, task: str, summary: HealthSummary) -> str:
        prompt = f"{SYSTEM_RULES}\n\n数据摘要：\n{summary.to_text()}\n\n任务：{task}"
        return self.client.generate(prompt)

    def _run(self, task: str, summary: HealthSummary, fallback: str) -> str:
        if self.client.available:
            try:
                text = self._ask_gemini(task, summary)
                self.last_source = f"Gemini（{self.client.model}）"
                return text
            except Exception as exc:  # 断网、限流、Key 无效等一律退回模板
                self.last_source = f"模板（Gemini 调用失败：{type(exc).__name__}）"
                return fallback
        self.last_source = "模板（未设置 GEMINI_API_KEY）"
        return fallback

    def ask(self, summary: HealthSummary, question: str) -> str:
        fallback = (f"根据{summary.date_label}的记录："
                    f"当前状态{summary.current_level or '未知'}"
                    f"（{summary.current_activity or '活动状态未知'}），"
                    + ("；".join(summary.events) if summary.events else "没有报警或异常事件")
                    + "。更详细的问题等 AI 服务恢复后可以再问我。")
        return self._run(f"回答家属的问题：「{question}」", summary, fallback)

    def daily_report(self, summary: HealthSummary) -> str:
        fallback = "【健康日报】\n" + summary.to_text()
        return self._run("生成一份简短的健康日报，先一句话总结，再分点说明活动、"
                         "生理指标和事件，最后给一句温馨提示。", summary, fallback)

    def explain_alarm(self, summary: HealthSummary, event_text: str) -> str:
        fallback = f"系统记录了一次事件：{event_text}。请尽快与老人确认情况。"
        return self._run(f"向家属解释这次报警事件：「{event_text}」。"
                         "说明系统为什么报警、现在是什么状态、家属下一步该做什么。",
                         summary, fallback)


# ---------------------------------------------------------------------------
# 4. 命令行演示
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="AI 交互层演示（Gemini + 模板兜底）")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("demo", help="模拟数据跑一遍问答、日报、报警解释")
    sub.add_parser("report", help="生成模拟健康日报")
    ask_p = sub.add_parser("ask", help="向家属助手提问（模拟数据）")
    ask_p.add_argument("question")
    args = parser.parse_args()

    agent = AIInteractionAgent()
    summary = demo_summary()
    print("=== 数据摘要（喂给 Gemini 的就是这份，不是原始数据）===")
    print(summary.to_text())

    if args.cmd == "ask":
        print("\n=== 家属问答 ===")
        print(agent.ask(summary, args.question))
        print(f"[来源：{agent.last_source}]")
    elif args.cmd == "report":
        print("\n=== 健康日报 ===")
        print(agent.daily_report(summary))
        print(f"[来源：{agent.last_source}]")
    else:  # demo 或无参数
        print("\n=== 家属问答：妈妈今天状态怎么样？===")
        print(agent.ask(summary, "妈妈今天状态怎么样？"))
        print(f"[来源：{agent.last_source}]")
        print("\n=== 健康日报 ===")
        print(agent.daily_report(summary))
        print(f"[来源：{agent.last_source}]")
        print("\n=== 报警解释 ===")
        print(agent.explain_alarm(summary, summary.events[0]))
        print(f"[来源：{agent.last_source}]")
        if not agent.client.available:
            print("\n提示：当前没检测到 GEMINI_API_KEY，所以走的是模板兜底。"
                  "把 Key 放进同目录 .env 文件（参考 .env.example）后重跑，"
                  "就会换成 Gemini 真实回答。")


if __name__ == "__main__":
    sys.exit(main())
