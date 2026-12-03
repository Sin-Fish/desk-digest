# -*- coding: utf-8 -*-
"""命令行入口。

  desk-digest scan                  # 读会话列表（零点击）
  desk-digest read                  # 打开白名单群，读正文
  desk-digest json                  # scan+read，落到 raw-YYYY-MM-DD.json
  desk-digest markdown              # 由 raw json 生成朴素日报
  desk-digest send <file>           # 发到文件传输助手
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path

from . import wechat, win
from .wechat import parse_day

DEFAULT_CFG = {
    "wechat_window": "微信",
    "groups": [],
    "blacklist": ["小汉堡"],
    "ignore": ["公众号", "服务号", "微信支付", "腾讯新闻", "订阅号"],
    "out_dir": "daily",
    "max_messages": 40,
}

ACTION_HINTS = [
    "请问", "麻烦", "请", "需要", "截止", "之前", "尽快", "报名", "确认",
    "开会", "会议", "交", "提交", "填", "签到", "集合", "几点", "时间",
    "注意", "通知", "重要", "紧急", "记得", "别忘", "回复",
]


def load_cfg(path: str | None) -> dict:
    cfg = dict(DEFAULT_CFG)
    p = Path(path or "config.json")
    if p.exists():
        cfg.update(json.loads(p.read_text(encoding="utf-8-sig")))
    return cfg


def is_blocked(name: str, cfg: dict) -> bool:
    """黑名单必须对 OCR 误差鲁棒：宁可多挡，不可漏挡。"""
    for b in cfg.get("blacklist", []):
        if not b:
            continue
        if b in name or wechat.similar(name, b) >= 0.35:
            return True
    return False


def is_ignored(name: str, cfg: dict) -> bool:
    for n in cfg.get("ignore", []):
        if n and (n in name or wechat.similar(name, n) >= 0.75):
            return True
    return False


def is_today_session(s) -> bool:
    """会话列表里的时间是不是今天。判断不了就当不是，宁可漏不可错。"""
    from datetime import date
    d = parse_day(getattr(s, "time_text", "") or "")
    return d == date.today()


def hit_action(text: str) -> bool:
    if re.search(r"[?？]", text):
        return True
    if re.search(r"https?://", text):
        return True
    if re.search(r"[¥￥]\s*\d", text):
        return True
    return any(h in text for h in ACTION_HINTS)


def cmd_scan(cfg: dict) -> int:
    w = wechat.open_window(cfg["wechat_window"])
    if not w:
        print(json.dumps({"error": "找不到微信窗口"}, ensure_ascii=False))
        return 2
    sess = wechat.sessions(w)
    out = []
    for s in sess:
        if is_blocked(s.name, cfg):
            continue  # 黑名单：连名字都不输出
        if is_ignored(s.name, cfg):
            continue
        out.append({
            "name": s.name,
            "preview": s.preview,
            "time": s.time_text,
            "today": is_today_session(s),
        })
    print(json.dumps({"sessions": out}, ensure_ascii=False, indent=2))
    return 0


def cmd_read(cfg: dict) -> int:
    w = wechat.open_window(cfg["wechat_window"])
    if not w:
        print(json.dumps({"error": "找不到微信窗口"}, ensure_ascii=False))
        return 2
    result = {"groups": [], "others": []}
    sess = wechat.sessions(w)

    groups = []
    for name in cfg.get("groups", []):
        s = wechat.find_session(sess, name)
        if s and not is_blocked(s.name, cfg):
            groups.append(s.name)

    for real_name in groups:
        ok, msgs = wechat.read_chat(real_name, w)
        if not ok or not msgs:   # 打不开，或今天这个群没有新消息，都不进摘要
            continue
        cap = int(cfg.get("max_messages", 40))
        picked = [
            {"side": m.side, "sender": m.sender, "text": m.text,
             "action": hit_action(m.text)}
            for m in msgs[-cap:]
        ]
        result["groups"].append({"name": real_name, "ok": ok, "messages": picked})

    for s in sess:
        if is_blocked(s.name, cfg) or is_ignored(s.name, cfg):
            continue
        if "文件传输助手" in s.name:   # 自己，不算「谁找你」
            continue
        if re.search(r"(群|通知|助手|公众号|服务号|订阅号)$", s.name):
            continue                 # 群和服务号不是「人找我」
        if not is_today_session(s):
            continue
        if any(wechat.find_session([s], g) for g in groups):
            continue
        result["others"].append({"name": s.name, "preview": s.preview, "time": s.time_text})

    # QQ：只读已经打开的聊天窗口（QQ 对合成输入有防护，点不动列表）
    if cfg.get("qq", True):
        try:
            from . import qq
            for g in qq.read_all_open(cfg.get("qq_groups") or None):
                if is_blocked(g["name"], cfg):
                    continue
                cap = int(cfg.get("max_messages", 40))
                result.setdefault("qq_groups", []).append({
                    "name": g["name"],
                    "messages": [
                        {"side": m.side, "sender": m.sender, "text": m.text,
                         "action": hit_action(m.text)}
                        for m in g["messages"][-cap:]
                    ],
                })
        except Exception as e:  # noqa: BLE001
            print(f"[warn] QQ 读取失败：{e}", file=sys.stderr)

    # 通知流：QQ 主面板点不动，只能靠系统通知兜底（内容会被应用截断）
    if cfg.get("notifications", True):
        try:
            from . import notify
            seen_text = set()
            for g in result.get("groups", []) + result.get("qq_groups", []):
                for m in g.get("messages", []):
                    seen_text.add(m["text"][:20])
            for n in notify.today_messages():
                if is_blocked(" ".join(n.get("texts", [])), cfg):
                    continue
                title = n["texts"][0] if n.get("texts") else ""
                body = n["texts"][1] if len(n.get("texts", [])) > 1 else ""
                if body[:20] in seen_text:
                    continue
                result.setdefault("notifications", []).append({
                    "app": n.get("app", ""),
                    "title": title,
                    "text": body,
                    "time": n.get("local_time", ""),
                })
        except Exception as e:  # noqa: BLE001
            print(f"[warn] 通知读取失败：{e}", file=sys.stderr)

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _out_dir(cfg: dict) -> Path:
    d = Path(cfg.get("out_dir") or "daily")
    d.mkdir(parents=True, exist_ok=True)
    return d


def cmd_json(cfg: dict) -> int:
    import io
    from contextlib import redirect_stdout

    buf = io.StringIO()
    with redirect_stdout(buf):
        cmd_read(cfg)
    data = json.loads(buf.getvalue())
    data["generated_at"] = datetime.now().isoformat(timespec="seconds")
    p = _out_dir(cfg) / f"raw-{datetime.now():%Y-%m-%d}.json"
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(p)
    return 0


def cmd_markdown(cfg: dict, use_llm: bool = True) -> int:
    d = _out_dir(cfg)
    raw_path = d / f"raw-{datetime.now():%Y-%m-%d}.json"
    if not raw_path.exists():
        print(f"没有 {raw_path}", file=sys.stderr)
        return 2
    data = json.loads(raw_path.read_text(encoding="utf-8-sig"))

    md = ""
    if use_llm:
        try:
            from . import llm
            md = llm.summarize(data, cfg)
        except Exception as e:  # noqa: BLE001
            print(f"[warn] LLM 校对失败，退回规则日报：{e}", file=sys.stderr)
            md = ""
    if not md:
        md = _rule_markdown(data)

    md = f"# {datetime.now():%Y-%m-%d} 摘报\n\n" + md.strip() + "\n"
    p = d / f"{datetime.now():%Y-%m-%d}.md"
    p.write_text(md, encoding="utf-8")
    print(p)
    return 0


def _rule_markdown(data: dict) -> str:
    lines = []
    lines.append("## 要处理")
    n = 0
    for g in data.get("groups", []):
        for m in g.get("messages", []):
            if m.get("action"):
                n += 1
                who = m.get("sender") or ("我" if m.get("side") == "self" else "")
                head = f"{who}: " if who else ""
                t = m["text"] if len(m["text"]) <= 120 else m["text"][:120] + "…"
                lines.append(f"- [{g['name']}] {head}{t}")
    if not n:
        lines.append("- （今天没有明显需要你动手的）")

    lines += ["", "## 谁找你"]
    others = data.get("others", [])
    for o in others:
        lines.append(f"- {o['name']} 找你" + (f"（{o['time']}）" if o.get("time") else ""))
    if not others:
        lines.append("- （没有）")

    lines += ["", "## 群速览"]
    if not data.get("groups"):
        lines.append("- （今天这些群没有新消息）")
    for g in data.get("groups", []):
        msgs = g.get("messages", [])
        if not msgs:
            lines.append(f"- {g['name']}: 今天没新消息")
            continue
        for m in msgs[-4:]:
            who = m.get("sender") or ("我" if m.get("side") == "self" else "")
            head = f"{who}: " if who else ""
            t = m["text"] if len(m["text"]) <= 60 else m["text"][:60] + "…"
            lines.append(f"- {g['name']} | {head}{t}")

    md = "\n".join(lines) + "\n"
    return md


def cmd_send(cfg: dict, path: str, verify_only: bool = False) -> int:
    text = Path(path).read_text(encoding="utf-8-sig")
    ok, msg = wechat.send_to_file_helper(text, verify_only=verify_only)
    print(json.dumps({"ok": ok, "detail": msg}, ensure_ascii=False))
    return 0 if ok else 1


BUTLER_EMPTY = "没有什么您需要关注的信息"


def _tidy(text: str) -> str:
    return "\n".join(ln.rstrip() for ln in text.splitlines() if ln.strip())


def cmd_butler(cfg: dict, send: bool = False) -> int:
    """管家视角的单独一条：只挑跟我有关、需要我处理的事。"""
    d = _out_dir(cfg)
    raw_path = d / f"raw-{datetime.now():%Y-%m-%d}.json"
    if not raw_path.exists():
        print(f"没有 {raw_path}", file=sys.stderr)
        return 2
    data = json.loads(raw_path.read_text(encoding="utf-8-sig"))

    try:
        from . import llm
        text = llm.butler(data, cfg).strip()
        text = _tidy(text)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 管家判断失败：{e}", file=sys.stderr)
        return 1

    if not text:
        text = BUTLER_EMPTY
    if not text.startswith("【管家】"):
        text = "【管家】\n" + text

    p = d / f"{datetime.now():%Y-%m-%d}-管家.md"
    p.write_text(text + "\n", encoding="utf-8")
    print(p)

    if send:
        ok, detail = wechat.send_to_file_helper(text)
        print(json.dumps({"ok": ok, "detail": detail}, ensure_ascii=False))
        return 0 if ok else 1
    return 0


def _screen_cmd(cmd: str) -> bool:
    """给自绘锁屏下命令（收起/盖上），没在跑就忽略。"""
    try:
        from . import lock
        st = lock.status()
        if st.get("running") and lock._alive(st.get("pid", 0)):
            lock.send(cmd)
            time.sleep(1.2)
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def cmd_run(cfg: dict, send: bool = False) -> int:
    """完整一次：采集 → 日报 → 管家 → （可选）分别发送。"""
    from . import win

    d = _out_dir(cfg)
    today = f"{datetime.now():%Y-%m-%d}"
    done_marker = d / f".sent-{today}"

    if send and done_marker.exists():
        print("today already sent, skip")
        return 0

    if win.is_locked():
        print("screen locked, skip")
        return 3

    was_locked = False
    try:
        from . import lock
        st = lock.status()
        was_locked = st.get("running") and st.get("state") == "locked"
    except Exception:  # noqa: BLE001
        pass

    if was_locked:
        _screen_cmd("unlock")   # 收起自绘锁屏，让读取和点击能落在窗口上
    try:
        return _run_body(cfg, send, d, today, done_marker)
    finally:
        if was_locked:
            _screen_cmd("lock")


def _run_body(cfg: dict, send: bool, d: Path, today: str, done_marker: Path) -> int:
    raw_path = d / f"raw-{today}.json"
    buf = io.StringIO()
    with redirect_stdout(buf):
        cmd_read(cfg)
    data = json.loads(buf.getvalue())
    data["generated_at"] = datetime.now().isoformat(timespec="seconds")
    raw_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"raw: {raw_path}")

    md_path = d / f"{datetime.now():%Y-%m-%d}.md"
    if cmd_markdown(cfg) != 0:
        return 1

    from . import llm
    butler_text = _tidy(llm.butler(data, cfg).strip() or BUTLER_EMPTY)
    if not butler_text.startswith("【管家】"):
        butler_text = "【管家】\n" + butler_text
    butler_path = d / f"{datetime.now():%Y-%m-%d}-管家.md"
    butler_path.write_text(butler_text + "\n", encoding="utf-8")
    print(f"butler: {butler_path}")

    if send:
        ok1, d1 = wechat.send_to_file_helper(md_path.read_text(encoding="utf-8-sig"))
        print(json.dumps({"digest": {"ok": ok1, "detail": d1}}, ensure_ascii=False))
        if not ok1:
            return 1
        ok2, d2 = wechat.send_to_file_helper(butler_text)
        print(json.dumps({"butler": {"ok": ok2, "detail": d2}}, ensure_ascii=False))
        if not ok2:
            return 1
        done_marker.write_text(datetime.now().isoformat(timespec="seconds"), encoding="utf-8")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="desk-digest")
    ap.add_argument("-c", "--config", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("scan")
    sub.add_parser("read")
    sub.add_parser("json")
    sp = sub.add_parser("markdown")
    sp.add_argument("--no-llm", action="store_true", help="跳过模型校对，只出规则日报")
    sp2 = sub.add_parser("send")
    sp2.add_argument("file")
    sp2.add_argument("--verify-only", action="store_true")
    sp3 = sub.add_parser("butler")
    sp3.add_argument("--send", action="store_true")
    sp4 = sub.add_parser("run")
    sp4.add_argument("--send", action="store_true")
    sp5 = sub.add_parser("lock")
    sp5.add_argument("args", nargs=argparse.REMAINDER)

    a = ap.parse_args(argv)
    cfg = load_cfg(a.config)
    if a.cmd == "scan":
        return cmd_scan(cfg)
    if a.cmd == "read":
        return cmd_read(cfg)
    if a.cmd == "json":
        return cmd_json(cfg)
    if a.cmd == "markdown":
        return cmd_markdown(cfg, use_llm=not a.no_llm)
    if a.cmd == "send":
        return cmd_send(cfg, a.file, a.verify_only)
    if a.cmd == "butler":
        return cmd_butler(cfg, send=a.send)
    if a.cmd == "run":
        return cmd_run(cfg, send=a.send)
    if a.cmd == "lock":
        from . import lock
        return lock.main(["lock", *(a.args or [])])
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
