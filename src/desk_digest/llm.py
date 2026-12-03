# -*- coding: utf-8 -*-
"""把 OCR 原文交给模型，做校对 + 摘要。

OCR 对中文小字号有固有误差（"无法"会被拆成"无氵去"，"提交"认成"提父"），
这一步用上下文把它改回来，同时压成三块。

后端：
  opencode  —— 调用本机 `opencode run`，复用已有的模型配置，不需要 API key
  openai    —— 任何 OpenAI 兼容接口（DeepSeek / Kimi / 本地 Ollama 都行）
  none      —— 不调模型，退回规则生成的日报
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path

SYSTEM = """你是我的消息助理。下面是从微信桌面端用 OCR 读出来的聊天原文，一定带有识别错误。

请输出一份极简日报，严格用这三块，顺序不变：

## 要处理
需要我动手的事：有截止时间的、要回复的、要交东西的。一条一行，写清楚截止时间和来自哪个群。

## 要记住
时间、地点、金额、邮箱、链接、文件这类硬信息。一条一行。

## 谁找我
私聊找我的人，一行一个，只写名字。

规则：
1. 只依据原文，绝不补充原文没有的信息。某一块没有内容就写「没有」。
2. 修正明显的 OCR 错字，按上下文还原。常见的：
   - 「无氵去」= 无法，「起亻乍用」= 起作用，「提父」= 提交，「亻抛子」= 做好
   - 「℃om」= .com，「@126℃om」= @126.com
   - 名字被拆偏旁（「小氵又堡」= 小汉堡）
3. 保留精确的日期、时间、金额、邮箱、链接、文件名，一个字都不要改写。
4. 原文里没有明确出现的文件名、链接、金额、日期，一律不许写。如果只读到「文件」两个字，
   就写「收到一个文件（名称没识别到）」，不要编造文件名。
5. 总共不超过 12 行。不要标题之外的解释，不要复述原文。
"""

BUTLER = """你是我的生活助理。下面是我今天收到的消息原文（OCR 读出，可能有错字），
以及「我的情况」——我关心什么、什么情况必须提醒我。

你的任务：只挑出**我真的需要知道或动手**的事，像我私人助理一样提醒我。

必须提醒的：
1. 点名：消息里出现我的名字或 @我，并且要我做事
2. 关注：和「我的情况」里正在关注的事直接相关的新信息
3. 临近：3 天内截止的时间点
4. 待回复：有人直接问我、等我答复
5. 要操作：交钱、扫码、填表、点链接

不要提醒的：群闲聊、广告、公众号推文、已经过去的事、和我无关的通知。

输出格式，每行一条，最多 5 条：
- [点名] 群名：内容
- [关注] 群名：内容
- [临近] 群名：内容
- [待回复] 谁：内容
- [要操作] 群名：内容

要求：
- 一句话说清楚「哪个群 + 谁 + 要我做什么 + 什么时候截止」
- 有截止时间必须写出来
- 没把握的加「可能是」
- 修正常见 OCR 错字（无氵去→无法，提父→提交，℃om→.com）
- 一条都没有时，只输出这句话，不要加别的：
  没有什么您需要关注的信息
- 不要输出别的解释
"""

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _raw_to_text(raw: dict) -> str:
    lines: list[str] = []
    for g in raw.get("groups", []):
        lines.append(f"【群】{g['name']}")
        for m in g.get("messages", []):
            who = m.get("sender") or ("我" if m.get("side") == "self" else "（发言人未知）")
            lines.append(f"{who}: {m['text']}")
    for o in raw.get("others", []):
        lines.append(f"【私聊】{o['name']}（{o.get('time','')}）: {o.get('preview','')}")
    for g in raw.get("qq_groups", []):
        lines.append(f"【QQ群】{g['name']}")
        for m in g.get("messages", []):
            who = m.get("sender") or ("我" if m.get("side") == "self" else "（发言人未知）")
            lines.append(f"{who}: {m['text']}")
    for n in raw.get("notifications", []):
        lines.append(f"【通知·{n.get('app','')}】{n.get('title','')}（{n.get('time','')}）")
        if n.get("text"):
            lines.append(n["text"])
    return "\n".join(lines)


def _clean(out: str) -> str:
    out = ANSI.sub("", out)
    lines = [ln.rstrip() for ln in out.splitlines()]
    # 去掉 opencode 的头部提示行（> agent · model）
    lines = [ln for ln in lines if not ln.startswith("> ")]
    while lines and not lines[0].strip():
        lines.pop(0)
    return "\n".join(lines).strip()


def _run_opencode(prompt: str, body: str, model: str | None = None) -> str:
    """把完整要求写进附件，命令行只传一句短话，避开 Windows 命令行长度/换行问题。"""
    fd, tmp = tempfile.mkstemp(suffix=".txt", prefix="desk-digest-")
    os.close(fd)
    try:
        Path(tmp).write_text(prompt + "\n\n===== 以下是原文 =====\n\n" + body, encoding="utf-8")
        args = ["run", "请严格按附件里第一段的格式要求整理今天的消息，只输出结果。",
                "-f", tmp, "--archived"]
        if model:
            args += ["-m", model]
        if os.name == "nt":
            exe = shutil.which("opencode") or "opencode"
            cmdline = f'"{exe}" ' + subprocess.list2cmdline(args)
            p = subprocess.run(cmdline, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=240, shell=True)
        else:
            p = subprocess.run(["opencode", *args], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=240)
        if p.returncode != 0:
            raise RuntimeError(f"opencode 失败: {(p.stderr or p.stdout)[-300:]}")
        return _clean(p.stdout)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _run_openai(prompt: str, body: str, conf: dict) -> str:
    key_env = conf.get("api_key_env", "DEEPSEEK_API_KEY")
    key = os.environ.get(key_env, "")
    if not key:
        raise RuntimeError(f"没有环境变量 {key_env}")
    base = conf.get("base_url", "https://api.deepseek.com").rstrip("/")
    payload = {
        "model": conf.get("model", "deepseek-chat"),
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": body},
        ],
        "temperature": 0.2,
        "stream": False,
    }
    req = urllib.request.Request(
        base + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        data = json.loads(r.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"].strip()


def _call(prompt: str, body: str, cfg: dict) -> str:
    conf = cfg.get("llm") or {}
    backend = conf.get("backend", "opencode")
    if backend == "none":
        raise RuntimeError("llm.backend = none")
    if backend == "opencode":
        out = _run_opencode(prompt, body, conf.get("model"))
    elif backend == "openai":
        out = _run_openai(prompt, body, conf)
    else:
        raise RuntimeError(f"未知后端: {backend}")
    if not out:
        raise RuntimeError("模型返回空")
    return out


def summarize(raw: dict, cfg: dict) -> str:
    body = _raw_to_text(raw)
    if not body.strip():
        return "今天没有新消息。"
    return _call(SYSTEM, body, cfg)


def load_profile(cfg: dict) -> str:
    p = Path(cfg.get("profile_file") or "profile.md")
    if not p.exists():
        return ""
    return p.read_text(encoding="utf-8-sig").strip()


def butler(raw: dict, cfg: dict) -> str:
    """管家视角：只挑跟我有关、需要我处理的事。没有就说没有。"""
    profile = load_profile(cfg)
    body = _raw_to_text(raw)
    if not body.strip():
        return "没有什么您需要关注的信息"
    if profile:
        body = f"===== 我的情况 =====\n{profile}\n\n===== 今天的消息 =====\n{body}"
    return _call(BUTLER, body, cfg)
