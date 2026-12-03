# -*- coding: utf-8 -*-
"""微信桌面端（4.x）的读与发。

只在「屏幕上」工作：不碰数据库、不取密钥、不 hook 进程。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from . import win

_LEAD = re.compile(r"^[0|oO○●·•:：@\s]+")
_TAIL = re.compile(r"[．.。，“”\"'、,;；:：\s]+$")
_TIMETAIL = re.compile(r"\d{1,2}[：:]\d{2}$")
_TIMEHEAD = re.compile(r"^(昨天|前天|星期[一二三四五六日天]|\d{1,2}/\d{1,2}|\d{4}年)")
NOISE_NAMES = {"搜索", "通讯录", "收藏", "聊天", "朋友圈", "小程序"}


def clean_name(text: str) -> str:
    t = _TIMETAIL.sub("", text or "")
    t = _LEAD.sub("", t)
    t = _TAIL.sub("", t)
    if _TIMEHEAD.match(t):
        return ""
    return t.strip()


def similar(a: str, b: str) -> float:
    from difflib import SequenceMatcher
    return SequenceMatcher(None, a, b).ratio()


@dataclass
class Session:
    name: str
    preview: str = ""
    time_text: str = ""
    x: int = 0
    y: int = 0
    h: int = 0

    @property
    def key(self) -> str:
        return f"{self.name}@{self.y}"


@dataclass
class Message:
    text: str
    x: int
    y: int
    side: str = "other"  # other / self
    sender: str = ""


@dataclass
class Window:
    title: str
    hwnd: int
    box: tuple[int, int, int, int]

    @property
    def left(self):
        return self.box[0]

    @property
    def top(self):
        return self.box[1]

    @property
    def width(self):
        return self.box[2] - self.box[0]

    @property
    def height(self):
        return self.box[3] - self.box[1]

    # 微信 4.x 的会话列表是固定像素宽（不是按窗口比例），默认 460px @100% 缩放
    LIST_W = 460

    def in_list(self, x: int) -> bool:
        return x < self.left + self.LIST_W

    def in_pane(self, x: int) -> bool:
        return x >= self.left + self.LIST_W


def open_window(title: str = "微信") -> Window | None:
    h = win.find_window(title)
    if not h:
        h = win.find_window_any(title)     # 最小化/隐藏到托盘
        if h:
            win.restore_window(h)
    if not h:
        return None
    box = win.rect(h)
    if box[0] <= -30000:                    # 还在最小化状态
        win.restore_window(h)
        box = win.rect(h)
    return Window(title, h, box)


def ocr(w: Window, lang: str = "zh-Hans"):
    return win.ocr_window(w.title, lang=lang)


# ---------- 会话列表 ----------


def parse_sessions(lines, w: Window) -> list[Session]:
    """把 OCR 行按 y 聚成会话行。"""
    col = [ln for ln in lines if w.in_list(ln[1])]
    col.sort(key=lambda t: t[2])

    rows: list[list[tuple]] = []
    for ln in col:
        if not rows or ln[2] - rows[-1][0][2] > 58:
            rows.append([ln])
        else:
            rows[-1].append(ln)

    out: list[Session] = []
    for row in rows:
        row.sort(key=lambda t: t[2])
        if row[0][2] < w.top + 70:  # 顶部搜索栏，不是会话
            continue

        name, head = "", None
        rest: list[tuple] = []
        for ln in row:
            if not name:
                cand = clean_name(ln[0])
                if len(cand) >= 2 and cand not in NOISE_NAMES:
                    name, head = cand, ln
                    continue
            rest.append(ln)
        if not name or head is None:
            continue

        time_text = ""
        body: list[str] = []
        for t, x, y, ww, hh in rest:
            if x > w.left + w.LIST_W * 0.75 and len(t) <= 12 and (
                ":" in t or "：" in t or "昨" in t or "星" in t or "/" in t
            ):
                time_text = t
            else:
                body.append(re.sub(r"^[0-9oO|]+", "", clean_name(t) or t))
        out.append(Session(
            name=name, preview="".join(body), time_text=time_text,
            x=head[1] + head[3] // 2, y=head[2] + head[4] // 2, h=head[4],
        ))
    return out


def sessions(w: Window | None = None) -> list[Session]:
    w = w or open_window()
    if not w:
        raise RuntimeError("找不到微信窗口")
    return parse_sessions(ocr(w), w)


def find_session(sess: list[Session], name: str) -> Session | None:
    name = (name or "").strip()
    if not name:
        return None
    for s in sess:
        if s.name == name:
            return s
    for s in sess:
        if name in s.name or s.name in name:
            return s
    best, best_r = None, 0.0
    for s in sess:
        r = similar(s.name, name)
        if r > best_r:
            best, best_r = s, r
    return best if best_r >= 0.6 else None


# ---------- 打开会话 ----------


def _header_text(w: Window) -> str:
    lines = win.ocr_window(w.title)
    top = [ln for ln in lines if w.in_pane(ln[1]) and ln[2] < w.top + 80]
    top.sort(key=lambda t: t[2])
    return "".join(t[0] for t in top)


def _foreground_is(w: Window) -> bool:
    t = win.foreground_title()
    return bool(t) and (w.title in t or t in w.title)


def open_chat(name: str, w: Window | None = None, wait: float = 1.2) -> bool:
    """点击左侧会话打开聊天，并用标题栏校验。前台不是微信时绝不点击。"""
    w = w or open_window()
    if not w:
        return False
    key = name.replace(" ", "")
    if key in _header_text(w).replace(" ", ""):
        return True   # 已经就在这个会话，不用点

    sess = sessions(w)
    target = find_session(sess, name)

    win.focus(w.title)
    if not _foreground_is(w):
        return False  # 抢不到前台就不点，避免误触其他窗口

    if target:
        if not (w.left <= target.x <= w.box[2] and w.top <= target.y <= w.box[3]):
            return False

        key = name.replace(" ", "")
        for attempt in range(2):
            if not win.click_in(w.hwnd, target.x, target.y)[0]:
                return False
            time.sleep(wait if attempt == 0 else 0.9)
            head = _header_text(w)
            if key in head.replace(" ", ""):
                return True
            if not head:
                break   # 窗口没反应（被遮挡/未渲染），不要反复点
        return False

    # 会话不在可见区（列表被滚动过）→ 先把列表滚回顶部再找
    if not target:
        win.scroll(30, w.left + int(w.LIST_W * 0.5), w.top + 400)
        time.sleep(0.8)
        sess = sessions(w)
        target = find_session(sess, name)
    if not target:
        return False

    if not (w.left <= target.x <= w.box[2] and w.top <= target.y <= w.box[3]):
        return False

    key = name.replace(" ", "")
    for attempt in range(2):
        win.click(target.x, target.y)
        time.sleep(wait if attempt == 0 else 0.9)
        head = _header_text(w)
        if key in head.replace(" ", ""):
            return True
        if not head:
            break   # 窗口没反应（被遮挡/未渲染），不要反复点
    return False


# ---------- 读消息 ----------


_TIME_ONLY = re.compile(
    r"^(?:(?:\d{4}年)?\d{1,2}月\d{1,2}日|昨天|前天|星期[一二三四五六日天])?"
    r"(?:\d{1,2}[：:]\d{2})?$"
)
_DATE_ONLY = re.compile(r"^(?:\d{4}年)?\d{1,2}月\d{1,2}日$|^\d{1,2}/\d{1,2}$")
_JUNK = {"聊天记录", "查看更多消息", "以下为新消息", "消息", "0"}

_SEP = re.compile(
    r"^(?:(?P<y>\d{4})年)?(?:(?P<m>\d{1,2})月(?P<d>\d{1,2})日|(?P<rel>昨天|前天))?"
    r"\s*(?P<hh>\d{1,2})[：:](?P<mm>\d{2})$"
)
_SLASH = re.compile(r"^(?:(?P<y>\d{4})/)?(?P<m>\d{1,2})/(?P<d>\d{1,2})$")
_WEEK = re.compile(r"^星期(?P<w>[一二三四五六日天])\s*(?P<hh>\d{1,2})[：:](?P<mm>\d{2})$")


def parse_day(text: str, today: "date | None" = None):
    """把时间分隔符解析成日期。解析不出来返回 None。"""
    from datetime import date, timedelta

    today = today or date.today()
    t = (text or "").replace(" ", "")
    if not t:
        return None
    m = _WEEK.match(t)
    if m:
        idx = "一二三四五六日".find(m.group("w"))
        if m.group("w") == "天":
            idx = 6
        if idx < 0:
            return None
        delta = (today.weekday() - idx) % 7
        return today - timedelta(days=delta)
    m = _SLASH.match(t)
    if m:
        try:
            return date(int(m.group("y") or today.year), int(m.group("m")), int(m.group("d")))
        except ValueError:
            return None
    m = _SEP.match(t)
    if not m:
        return None
    if m.group("rel"):
        return today - timedelta(days=1 if m.group("rel") == "昨天" else 2)
    if m.group("m"):
        try:
            return date(int(m.group("y") or today.year), int(m.group("m")), int(m.group("d")))
        except ValueError:
            return None
    return today  # 只有 HH:MM，就是今天


def _is_time(text: str) -> bool:
    t = text.replace(" ", "")
    if not t:
        return False
    if _DATE_ONLY.match(t):
        return True
    return bool(re.fullmatch(r"(?:(?:昨天|前天|星期[一二三四五六日天]|"
                             r"(?:\d{4}年)?\d{1,2}月\d{1,2}日)?\s*\d{1,2}[：:]\d{2})", t))


def read_pane(w: Window | None = None, today_only: bool = True) -> list[Message]:
    """读当前聊天窗口正文，按气泡合并，尽量还原「谁说的」。

    微信 4.x 的长消息会整段居中排版，单行 x 会来回跳，
    所以左右判断用「右边缘」而不是「起始 x」。
    """
    from datetime import date

    w = w or open_window()
    if not w:
        return []
    today = date.today()
    lines = win.ocr_window(w.title)
    body = [
        ln for ln in lines
        if w.in_pane(ln[1]) and w.top + 90 < ln[2] < w.top + w.height - 130
    ]
    body.sort(key=lambda t: t[2])

    right = w.box[2] - 40          # 自己发的气泡右侧对齐到这里附近
    self_thr = right - 80

    items: list[tuple] = []
    pre: list[tuple] = []      # 第一个日期分隔符之前的内容，先存着
    cur_day = None
    for t, x, y, ww, hh in body:
        t = (t or "").strip()
        if not t:
            continue
        if hh >= 40 and ww <= 90 and re.fullmatch(r"[0-9oO|]+", t):
            continue                       # 头像
        if t in _JUNK:
            continue
        if _is_time(t):
            d = parse_day(t, today)
            if d:
                if cur_day is None and d == today:
                    items.extend(pre)      # 顶部没有分隔符的块：下面就是今天 → 算今天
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

    def flush():
        nonlocal pending, sender
        if not pending:
            return
        text = "".join(p[0] for p in pending).strip()
        x0 = pending[0][1]
        r = max(p[1] + p[3] for p in pending)
        if text:
            out.append(Message(
                text=text, x=x0, y=pending[0][2],
                side="self" if r >= self_thr else "other",
                sender=sender,
            ))
            sender = ""
        pending = []

    for i, (t, x, y, ww, hh) in enumerate(items):
        char_w = ww / max(len(t), 1)
        nxt = items[i + 1] if i + 1 < len(items) else None
        # 群聊发言人：单独一行、字号更小（行高 <=19）、很短，紧跟下面一个气泡
        if (2 <= len(t) <= 8 and hh <= 19 and nxt and 0 < (nxt[2] - y) <= 50):
            flush()
            sender = t
            continue
        if pending and (y - pending[-1][2]) <= 34:
            pending.append((t, x, y, ww, hh))
        else:
            flush()
            pending = [(t, x, y, ww, hh)]
    flush()
    return out


def read_chat(name: str, w: Window | None = None) -> tuple[bool, list[Message]]:
    w = w or open_window()
    if not w:
        return False, []
    if not open_chat(name, w):
        return False, []
    return True, read_pane(w)


# ---------- 发送 ----------


def send_to_file_helper(text: str, w: Window | None = None,
                        verify_only: bool = False) -> tuple[bool, str]:
    """只发到「文件传输助手」。标题不匹配一律不发。"""
    w = w or open_window()
    if not w:
        return False, "找不到微信窗口"

    if not open_chat("文件传输助手", w, wait=1.2):
        return False, "打不开文件传输助手"

    head = _header_text(w)
    if "文件传输助手" not in head:
        return False, f"标题校验失败：{head!r}"

    if verify_only:
        return True, "标题校验通过"

    if not _foreground_is(w):
        return False, "前台不是微信，放弃发送"

    # 输入框在聊天区底部偏上（下面是表情/文件/发送工具栏）
    ix = w.left + int(w.width * 0.62)
    iy = w.top + int(w.height * 0.83)
    if not win.click_in(w.hwnd, ix, iy)[0]:
        return False, "输入框被别的窗口挡住"
    time.sleep(0.3)
    win.hotkey("ctrl+a")          # 清掉残留草稿
    time.sleep(0.15)
    win.hotkey("delete")
    time.sleep(0.3)
    if not _input_empty(w):
        return False, "输入框没清空，放弃发送"

    win.type_text(text)
    time.sleep(0.5)

    # 回车前必须确认文字真的进了输入框，否则不发（避免空回车或发到别处）
    flat = re.sub(r"\s+", "", text)
    got = re.sub(r"\s+", "", _input_text(w))
    if not got or len(got) < 6:
        return False, "输入框是空的，放弃发送"
    # 输入框会滚到末尾，OCR 也有噪声 → 只要有任意一个 8 字窗口命中就算进去
    hit = any(flat[i:i + 8] in got for i in range(max(1, len(flat) - 7)))
    if not hit:
        return False, f"输入框内容和日报对不上（读到 {got[-40:]!r}）"

    win.hotkey("enter")
    time.sleep(0.8)
    return True, "已发送"


def _input_text(w: Window) -> str:
    """读聊天窗口底部的输入区文字，用来确认粘贴成功。"""
    lines = win.ocr_window(w.title)
    bottom = [ln for ln in lines if ln[2] > w.top + w.height - 260 and w.in_pane(ln[1])]
    bottom.sort(key=lambda t: t[2])
    return "".join(ln[0] for ln in bottom)


def _input_empty(w: Window) -> bool:
    t = re.sub(r"\s+", "", _input_text(w))
    return not t or "开始说话" in t or "长按鼠标语音输入" in t or len(t) <= 3
