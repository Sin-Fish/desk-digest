# -*- coding: utf-8 -*-
"""底层 Win32 能力：窗口、截图、离线 OCR、鼠标键盘。

设计原则：
1. 截图优先走 PrintWindow，不抢焦点、被遮挡也能截。
2. 文字识别用 Windows 自带 OCR，全离线，截图不出本机。
3. 所有坐标统一为「绝对屏幕坐标」，与截图 1:1。
"""
from __future__ import annotations

import asyncio
import ctypes
import ctypes.wintypes as wt
import io
import re
import threading
import time

# ---------- DPI ----------
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PER_MONITOR_AWARE
except Exception:  # noqa: BLE001
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:  # noqa: BLE001
        pass

_u = ctypes.windll.user32
_g = ctypes.windll.gdi32


# ---------- 窗口 ----------


def list_windows(substr: str = "") -> list[tuple[int, str]]:
    res: list[tuple[int, str]] = []

    def cb(h, _l):
        if _u.IsWindowVisible(h):
            n = _u.GetWindowTextLengthW(h)
            if n > 0:
                b = ctypes.create_unicode_buffer(n + 1)
                _u.GetWindowTextW(h, b, n + 1)
                t = b.value
                if t.strip() and substr in t:
                    res.append((h, t))
        return True

    _u.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)(cb), 0)
    return res


def find_window(substr: str) -> int | None:
    """按标题找窗口。精确匹配优先——像 'NVIDIA' 会同时命中
    'NVIDIA GeForce Overlay'（全屏浮层），子串匹配会选错。"""
    exact = None
    for h, t in list_windows(substr):
        if t.strip() == substr.strip():
            return h
        if exact is None:
            exact = h
    return exact


def find_window_any(substr: str) -> int | None:
    """包括隐藏/最小化窗口。"""
    res: list[int] = []

    def cb(h, _l):
        n = _u.GetWindowTextLengthW(h)
        if n > 0:
            b = ctypes.create_unicode_buffer(n + 1)
            _u.GetWindowTextW(h, b, n + 1)
            if substr in b.value:
                res.append(h)
        return True

    _u.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)(cb), 0)
    return res[0] if res else None


def restore_window(hwnd: int) -> None:
    _u.ShowWindow(hwnd, 9)  # SW_RESTORE
    time.sleep(0.25)


def rect(hwnd: int) -> tuple[int, int, int, int]:
    r = wt.RECT()
    _u.GetWindowRect(hwnd, ctypes.byref(r))
    return (r.left, r.top, r.right, r.bottom)


def focus(substr: str, wait: float = 0.35) -> tuple[int, tuple] | None:
    """置顶并聚焦。用 AttachThreadInput 绕过前台锁。"""
    h = find_window(substr)
    if not h:
        return None
    _u.ShowWindow(h, 9)  # SW_RESTORE
    time.sleep(0.12)
    fg = _u.GetForegroundWindow()
    cur = ctypes.windll.kernel32.GetCurrentThreadId()
    fg_t = _u.GetWindowThreadProcessId(fg, None)
    tg_t = _u.GetWindowThreadProcessId(h, None)
    for th in {fg_t, tg_t}:
        if th:
            _u.AttachThreadInput(cur, th, True)
    _u.BringWindowToTop(h)
    _u.SetForegroundWindow(h)
    _u.SetActiveWindow(h)
    _u.SetFocus(h)
    for th in {fg_t, tg_t}:
        if th:
            _u.AttachThreadInput(cur, th, False)
    time.sleep(wait)
    return (h, rect(h))


def foreground_title() -> str:
    h = _u.GetForegroundWindow()
    n = _u.GetWindowTextLengthW(h)
    b = ctypes.create_unicode_buffer(n + 1)
    _u.GetWindowTextW(h, b, n + 1)
    return b.value


# ---------- 截图 ----------


def capture_hwnd(hwnd: int):
    """PrintWindow 抓窗口内容（PW_RENDERFULLCONTENT），被遮挡也行。失败返回 None。"""
    from PIL import Image

    l, t, r, b = rect(hwnd)
    w, h = r - l, b - t
    if w <= 0 or h <= 0:
        return None

    hdc = _u.GetWindowDC(hwnd)
    mdc = _g.CreateCompatibleDC(hdc)
    bmp = _g.CreateCompatibleBitmap(hdc, w, h)
    _g.SelectObject(mdc, bmp)
    try:
        if not _u.PrintWindow(hwnd, mdc, 2):
            return None

        class BMIH(ctypes.Structure):
            _fields_ = [
                ("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD),
            ]

        bi = BMIH()
        bi.biSize = ctypes.sizeof(BMIH)
        bi.biWidth = w
        bi.biHeight = -h  # 负数 = 自上而下
        bi.biPlanes = 1
        bi.biBitCount = 32
        bi.biCompression = 0
        raw = ctypes.create_string_buffer(w * h * 4)
        if not _g.GetDIBits(mdc, bmp, 0, h, raw, ctypes.byref(bi), 0):
            return None
        img = Image.frombuffer("RGBA", (w, h), raw, "raw", "BGRA", 0, 1)
        return img.convert("RGB")
    finally:
        _g.DeleteObject(bmp)
        _g.DeleteDC(mdc)
        _u.ReleaseDC(hwnd, hdc)


def grab_window(title: str):
    """返回 (PIL.Image, origin_x, origin_y)。先 PrintWindow，纯黑再退屏幕抓取。"""
    import mss
    from PIL import Image

    h = find_window(title)
    if not h:
        raise ValueError(f"找不到窗口: {title}")
    img = capture_hwnd(h)
    if img is not None:
        small = img.resize((16, 16)).convert("L").tobytes()
        if sum(small) / len(small) > 3:  # 不是纯黑
            l, t, _r, _b = rect(h)
            return img, l, t

    l, t, r, b = rect(h)
    with mss.mss() as sct:
        g = sct.grab({"left": l, "top": t, "width": r - l, "height": b - t})
    return Image.frombytes("RGB", g.size, g.rgb), l, t


# ---------- OCR（Windows 离线） ----------


async def _ocr_async(png: bytes, lang: str):
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream.get_output_stream_at(0))
    writer.write_bytes(png)
    await writer.store_async()
    await writer.flush_async()
    stream.seek(0)

    decoder = await BitmapDecoder.create_async(stream)
    bmp = await decoder.get_software_bitmap_async()

    engine = OcrEngine.try_create_from_language(Language(lang))
    if engine is None:
        engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise RuntimeError("系统没有可用的 OCR 引擎（需安装中文语言包）")

    res = await engine.recognize_async(bmp)
    out = []
    for line in res.lines:
        words = list(line.words)
        if not words:
            continue
        x0 = min(w.bounding_rect.x for w in words)
        y0 = min(w.bounding_rect.y for w in words)
        x1 = max(w.bounding_rect.x + w.bounding_rect.width for w in words)
        y1 = max(w.bounding_rect.y + w.bounding_rect.height for w in words)
        out.append((line.text, int(x0), int(y0), int(x1 - x0), int(y1 - y0)))
    return out


def _ocr_sync(png: bytes, lang: str):
    box: dict = {}

    def run():
        loop = asyncio.new_event_loop()
        try:
            box["v"] = loop.run_until_complete(_ocr_async(png, lang))
        except Exception as e:  # noqa: BLE001
            box["e"] = e
        finally:
            loop.close()

    t = threading.Thread(target=run)
    t.start()
    t.join()
    if "e" in box:
        raise box["e"]
    return box.get("v", [])


def ocr_image(img, ox: int, oy: int, lang: str = "zh-Hans", scale: float = 2.0,
              compact: bool = True):
    """OCR 一张图，返回 [(text, x, y, w, h)]，坐标已换算回屏幕绝对坐标。"""
    from PIL import ImageOps

    if img.mode != "RGB":
        img = img.convert("RGB")
    # 深色主题自动反色，提升浅字识别率
    gray = img.convert("L").resize((64, 64))
    px = list(gray.getdata())
    if sum(px) / len(px) < 90:
        img = ImageOps.invert(img)

    w0, h0 = img.size
    if scale and scale != 1:
        img = img.resize((int(w0 * scale), int(h0 * scale)), 1)  # LANCZOS

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    lines = _ocr_sync(buf.getvalue(), lang)

    inv = 1.0 / scale if scale else 1.0
    out = []
    for t, x, y, w, h in lines:
        if compact:
            t = re.sub(r"\s+", "", t)
        out.append((t, int(x * inv) + ox, int(y * inv) + oy, int(w * inv), int(h * inv)))
    return out


def ocr_window(title: str, lang: str = "zh-Hans"):
    img, ox, oy = grab_window(title)
    return ocr_image(img, ox, oy, lang=lang)


# ---------- 动作 ----------


def click(x: int, y: int, double: bool = False) -> str:
    _u.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    _u.mouse_event(2, 0, 0, 0, 0)  # LEFTDOWN
    _u.mouse_event(4, 0, 0, 0, 0)  # LEFTUP
    if double:
        time.sleep(0.05)
        _u.mouse_event(2, 0, 0, 0, 0)
        _u.mouse_event(4, 0, 0, 0, 0)
    return f"clicked ({x},{y})"


def pid_of(hwnd: int) -> int:
    pid = wt.DWORD()
    _u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


def idle_seconds() -> float:
    """距离上一次键鼠输入过了多少秒。"""
    li = _LASTINPUTINFO()
    li.cbSize = ctypes.sizeof(_LASTINPUTINFO)
    if not _u.GetLastInputInfo(ctypes.byref(li)):
        return 0.0
    now = ctypes.windll.kernel32.GetTickCount()
    return max(0.0, (now - li.dwTime) / 1000.0)


def is_locked() -> bool:
    DESKTOP_SWITCHDESKTOP = 0x0100
    h = _u.OpenInputDesktop(0, False, DESKTOP_SWITCHDESKTOP)
    if not h:
        return True
    _u.CloseDesktop(h)
    return False


def window_at(x: int, y: int) -> int:
    class POINT(ctypes.Structure):
        _fields_ = [("x", wt.LONG), ("y", wt.LONG)]
    p = POINT(int(x), int(y))
    h = _u.WindowFromPoint(p)
    return _u.GetAncestor(h, 2) or h  # GA_ROOT


def raise_window(hwnd: int) -> None:
    HWND_TOPMOST = -1
    SWP_NOMOVE = 0x0002
    SWP_NOSIZE = 0x0001
    SWP_SHOWWINDOW = 0x0040
    _u.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
    _u.SetForegroundWindow(hwnd)
    time.sleep(0.25)


def click_in(hwnd: int, x: int, y: int, double: bool = False) -> tuple[bool, str]:
    """只在目标窗口确实位于该点最上层时才点击，避免误触别的程序。"""
    top = window_at(x, y)
    raised = False
    if top != hwnd:
        raise_window(hwnd)
        raised = True
        top = window_at(x, y)
    if top != hwnd:
        return False, f"该坐标被别的窗口挡住（{hex(top)} != {hex(hwnd)}），拒绝点击"
    click(x, y, double)
    if raised:
        _u.SetWindowPos(hwnd, -2, 0, 0, 0, 0, 0x0001 | 0x0002)  # HWND_NOTOPMOST，避免把窗口永久置顶
    return True, "ok"


_k32 = ctypes.windll.kernel32
_k32.GlobalAlloc.restype = ctypes.c_void_p
_k32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
_k32.GlobalLock.restype = ctypes.c_void_p
_k32.GlobalLock.argtypes = [ctypes.c_void_p]
_k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
_k32.GlobalFree.argtypes = [ctypes.c_void_p]
_u.SetClipboardData.restype = ctypes.c_void_p
_u.SetClipboardData.argtypes = [wt.UINT, ctypes.c_void_p]
_u.GetClipboardData.restype = ctypes.c_void_p
_u.GetClipboardData.argtypes = [wt.UINT]
_u.OpenClipboard.argtypes = [ctypes.c_void_p]
_u.CloseClipboard.argtypes = []
_u.EmptyClipboard.argtypes = []


def set_clipboard(text: str) -> None:
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    data = text.encode("utf-16-le") + b"\x00\x00"

    _u.OpenClipboard(None)
    try:
        _u.EmptyClipboard()
        h = _k32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        p = _k32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        _k32.GlobalUnlock(h)
        _u.SetClipboardData(CF_UNICODETEXT, h)
    finally:
        _u.CloseClipboard()


def get_clipboard() -> str:
    CF_UNICODETEXT = 13
    if not _u.OpenClipboard(None):
        return ""
    try:
        h = _u.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return ""
        p = _k32.GlobalLock(h)
        try:
            return ctypes.c_wchar_p(p).value or ""
        finally:
            _k32.GlobalUnlock(h)
    finally:
        _u.CloseClipboard()


def type_text(text: str) -> str:
    """中文走剪贴板 + Ctrl+V。"""
    old = ""
    try:
        old = get_clipboard()
    except Exception:  # noqa: BLE001
        pass
    set_clipboard(text)
    time.sleep(0.08)
    hotkey("ctrl+v")
    time.sleep(0.12)
    try:
        if old:
            set_clipboard(old)
    except Exception:  # noqa: BLE001
        pass
    return "typed"


_VK = {
    "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B,
    "enter": 0x0D, "esc": 0x1B, "tab": 0x09, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "home": 0x24, "end": 0x23,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
}


def hotkey(keys: str) -> str:
    parts = [p.strip().lower() for p in keys.split("+") if p.strip()]
    codes = []
    for p in parts:
        if p in _VK:
            codes.append(_VK[p])
        elif len(p) == 1:
            codes.append(ord(p.upper()))
        else:
            raise ValueError(f"不认识的键: {p}")
    for c in codes:
        _u.keybd_event(c, 0, 0, 0)
    for c in reversed(codes):
        _u.keybd_event(c, 0, 2, 0)
    return f"hotkey {keys}"


def scroll(amount: int, x: int | None = None, y: int | None = None) -> str:
    """滚轮：正数向上、负数向下。amount 是「格」数（每格 120）。"""
    if x is not None and y is not None:
        _u.SetCursorPos(int(x), int(y))
        time.sleep(0.05)
    step = 120 * (1 if amount > 0 else -1)
    for _ in range(abs(int(amount))):
        _u.mouse_event(0x0800, 0, 0, step, 0)  # MOUSEEVENTF_WHEEL
        time.sleep(0.03)
    return f"scrolled {amount}"
