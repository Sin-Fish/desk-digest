# -*- coding: utf-8 -*-
"""QQ NT（Electron 版）的读屏。

跟微信不同的地方：
- 主窗口标题就叫 "QQ"，左侧 72px 是图标栏，右边才是会话列表
- 点会话会**另开一个窗口**，窗口标题就是群名/好友名
- 聊天窗口右侧有群公告/成员侧栏，正文只占左边约 69%
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import date

from . import win
from .wechat import Message, clean_name, parse_day, similar

MAIN_TITLE = "QQ"
RAIL = 72          # 左侧图标栏宽度
PANE_RATIO = 0.69  # 聊天窗口里正文区的宽度占比


@dataclass
class Session:
    name: str
    preview: str = ""
    time_text: str = ""
    x: int = 0
    y: int = 0


def main_window():
    h = win.find_window(MAIN_TITLE)
    if not h:
        return None
    return h, win.rect(h)


def _lines(title: str):
    return win.ocr_window(title)


def sessions():
    """读 QQ 主窗口的会话列表。"""
    mw = main_window()
    if not mw:
        return []
    h, box = mw
    left, top, right, bottom = box
    if right - left < 200:      # 被最小化/尺寸异常
        return []
    lines = [ln for ln in _lines(MAIN_TITLE) if ln[1] > left + RAIL + 10]
    lines.sort(key=lambda t: t[2])

    rows: list[list[tuple]] = []
    for ln in lines:
        if not rows or ln[2] - rows[-1][0][2] > 60:
            rows.append([ln])
        else:
            rows[-1].append(ln)

    out: list[Session] = []
    for row in rows:
        row.sort(key=lambda t: t[2])
        head = row[0]
        name = clean_name(head[0])
        if len(name) < 2:
            continue
        time_text = ""
        body: list[str] = []
        for t, x, y, ww, hh in row[1:]:
            if x > left + (right - left) * 0.72 and len(t) <= 14:
                time_text = t
            else:
                body.append(t)
        out.append(Session(name=name, preview="".join(body), time_text=time_text,
                           x=head[1] + head[3] // 2, y=head[2] + head[4] // 2))
    return out


def find_session(sess, name: str):
    name = (name or "").strip()
    if not name:
        return None
    for s in sess:
        if s.name == name:
            return s
    for s in sess:
        if name in s.name or s.name in name:
            return s
    best, r = None, 0.0
    for s in sess:
        v = similar(s.name, name)
        if v > r:
            best, r = s, v
    return best if r >= 0.6 else None


def _match_window(name: str):
    best, score = None, 0.0
    for h, t in win.list_windows(""):
        if t == MAIN_TITLE:
            continue
        v = 1.0 if name in t else similar(t, name)
        if v > score:
            best, score = t, v
    return best if score >= 0.55 else None


def open_chat(name: str, wait: float = 1.8) -> str | None:
    """点会话 → QQ 会另开一个标题带群名的窗口。返回那个窗口的标题。"""
    existing = _match_window(name)
    if existing:
        win.focus(existing, wait=0.8)
        return existing

    mw = main_window()
    if not mw:
        return None
    sess = sessions()
    s = find_session(sess, name)
    if not s:
        return None
    win.focus(MAIN_TITLE, wait=0.5)
    before = {h for h, _t in win.list_windows("")}
    win.click(s.x, s.y)
    time.sleep(wait)
    for h, t in win.list_windows(""):
        if h in before or t == MAIN_TITLE:
            continue
        if name in t or similar(t, name) >= 0.55:
            return t
    return _match_window(name)


def read_pane(title: str, today_only: bool = True) -> list[Message]:
    h = win.find_window(title)
    if not h:
        return []
    left, top, right, bottom = win.rect(h)
    width = right - left
    height = bottom - top
    pane_right = left + width * PANE_RATIO

    today = date.today()
    lines = [
        ln for ln in _lines(title)
        if left < ln[1] < pane_right and top + 80 < ln[2] < top + height * 0.66
    ]
    lines.sort(key=lambda t: t[2])

    items: list[tuple] = []
    pre: list[tuple] = []
    cur_day = None
    for t, x, y, ww, hh in lines:
        t = (t or "").strip()
        if not t:
            continue
        if hh >= 30 and ww <= 80 and re.fullmatch(r"[0-9oO|]+", t):
            continue  # 头像
        d = parse_day(t, today)
        if d is not None and len(t) <= 18:
            if cur_day is None and d == today:
                items.extend(pre)
            pre = []
            cur_day = d
            continue
        if today_only:
            if cur_day is None:
                pre.append((t, x, y, ww, hh))
            elif cur_day == today:
                items.append((t, x, y, ww, hh))
        else:
            items.append((t, x, y, ww, hh))

    out: list[Message] = []
    pending: list[tuple] = []
    sender = ""
    self_thr = pane_right - 90

    def flush():
        nonlocal pending, sender
        if not pending:
            return
        text = "".join(p[0] for p in pending).strip()
        r = max(p[1] + p[3] for p in pending)
        if text:
            out.append(Message(text=text, x=pending[0][1], y=pending[0][2],
                               side="self" if r >= self_thr else "other", sender=sender))
            sender = ""
        pending = []

    for i, (t, x, y, ww, hh) in enumerate(items):
        nxt = items[i + 1] if i + 1 < len(items) else None
        if 2 <= len(t) <= 20 and hh <= 19 and nxt and 0 < (nxt[2] - y) <= 26:
            flush()
            sender = re.sub(r"(群主|管理员)$", "", t)
            continue
        if pending and (y - pending[-1][2]) <= 30:
            pending.append((t, x, y, ww, hh))
        else:
            flush()
            pending = [(t, x, y, ww, hh)]
    flush()
    return out


def read_chat(name: str) -> tuple[bool, list[Message]]:
    title = open_chat(name)
    if not title:
        return False, []
    return True, read_pane(title)


def is_today(session) -> bool:
    d = parse_day(getattr(session, "time_text", "") or "")
    return d == date.today()


def _qq_pids() -> set[int]:
    import subprocess

    pids: set[int] = set()
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq QQ.exe", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, encoding="gbk",
                             errors="replace", timeout=15).stdout
        for line in out.splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) > 1 and parts[1].isdigit():
                pids.add(int(parts[1]))
    except Exception:  # noqa: BLE001
        pass
    return pids


SKIP_TITLES = {"QQ", "QQ9", "好友列表", "图片查看器", "消息管理器"}


def chat_windows() -> list[str]:
    """QQ 里已经打开的聊天窗口标题。

    QQ NT 对合成鼠标/键盘输入有防护（实测 mouse_event / SendInput / PostMessage 全部无效），
    所以这里只读「已经打开的窗口」，不点列表。
    """
    pids = _qq_pids()
    if not pids:
        return []
    out: list[str] = []
    for h, t in win.list_windows(""):
        if win.pid_of(h) not in pids:
            continue
        if t.strip() in SKIP_TITLES or not t.strip():
            continue
        l, tp, r, b = win.rect(h)
        if r - l < 320 or b - tp < 320:
            continue
        out.append(t)
    return out


def read_all_open(groups: list[str] | None = None) -> list[dict]:
    """读所有已打开的 QQ 聊天窗口里今天的消息。"""
    res = []
    for title in chat_windows():
        if groups:
            name = re.sub(r"（\d+）$", "", title)
            if not any(g in name or similar(name, g) >= 0.6 for g in groups):
                continue
        msgs = read_pane(title)
        if msgs:
            res.append({"name": re.sub(r"（\d+）$", "", title), "messages": msgs})
    return res
