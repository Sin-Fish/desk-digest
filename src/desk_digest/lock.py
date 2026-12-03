# -*- coding: utf-8 -*-
"""自绘锁屏：看起来像锁屏，实际只是盖了一层窗口。

为什么不用 Windows 锁屏：锁屏后窗口读不到、点不了。
关掉系统锁屏 + 盖上这一层，agent 可以临时收起它干活，人看到的是"锁着的"。

安全边界（必须说清楚）：
- 挡得住路过的人，挡不住按 Ctrl+Alt+Del / Win 键的人
- 进程崩溃会自动转成 Windows 真锁屏（兜底）
- 密码只存 PBKDF2 哈希，明文不落盘
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import os
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

STATE_DIR = Path(os.environ.get("LOCALAPPDATA", ".")) / "desk-digest"
STATE_DIR.mkdir(parents=True, exist_ok=True)
CMD_FILE = STATE_DIR / "lock.cmd"
STATUS_FILE = STATE_DIR / "lock.status"
CONF_FILE = STATE_DIR / "lock.json"

ITER = 200_000


def _hash(password: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITER).hex()


def set_password(pw: str) -> None:
    salt = os.urandom(16)
    CONF_FILE.write_text(json.dumps({
        "salt": salt.hex(), "hash": _hash(pw, salt),
    }), encoding="utf-8")


def check_password(pw: str) -> bool:
    if not CONF_FILE.exists():
        return False
    c = json.loads(CONF_FILE.read_text(encoding="utf-8"))
    return _hash(pw, bytes.fromhex(c["salt"])) == c["hash"]


def _lock_workstation() -> None:
    ctypes.windll.user32.LockWorkStation()


def send(cmd: str) -> None:
    """给正在运行的锁屏进程下命令。"""
    CMD_FILE.write_text(cmd, encoding="utf-8")


def status() -> dict:
    if not STATUS_FILE.exists():
        return {"running": False}
    try:
        return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"running": False}


def _alive(pid: int) -> bool:
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return False
    ctypes.windll.kernel32.CloseHandle(h)
    return True


class LockScreen:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Windows")
        self.root.configure(bg="#0b0f14")
        self.visible = True
        self.idle_limit = float(os.environ.get("DESK_DIGEST_IDLE_LOCK", "600"))
        self._hold_until = 0.0
        self._build()

    def _build(self):
        r = self.root
        r.attributes("-fullscreen", True)
        r.attributes("-topmost", True)
        r.protocol("WM_DELETE_WINDOW", lambda: None)
        r.overrideredirect(True)

        self.first_run = not CONF_FILE.exists()
        self._pw_stage = 0
        self._pw_first = ""

        # 壁纸：跟系统那张明显不同（渐变 + 网格感）
        self.canvas = tk.Canvas(r, bg="#0b0f14", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        w = r.winfo_screenwidth()
        h = r.winfo_screenheight()
        self._bg_image = None
        if not self._draw_wallpaper(w, h):
            for i in range(60):
                k = i / 60
                col = f"#{int(11 + 18 * k):02x}{int(15 + 26 * k):02x}{int(20 + 34 * k):02x}"
                self.canvas.create_rectangle(0, h * i / 60, w, h * (i + 1) / 60,
                                             fill=col, outline="")
        # 暗化，保证白字能读
        if not self._bg_image:
            self.canvas.create_rectangle(0, 0, w, h, fill="#000000", stipple="gray25", outline="")
        self.clock = self.canvas.create_text(
            w / 2, h * 0.26, text="", fill="#ffffff",
            font=("Segoe UI Variable Display", 96))
        self.date = self.canvas.create_text(
            w / 2, h * 0.26 + 92, text="", fill="#d6dfea",
            font=("Segoe UI Variable Text", 24))

        # 右下角状态图标（Windows 锁屏有的那几个）
        icon_font = ("Segoe MDL2 Assets", 18)
        self.icon_net = self.canvas.create_text(
            w - 40, h - 34, text="\uE701", fill="#e9f0f8", font=icon_font)   # Wi-Fi
        self.icon_acc = self.canvas.create_text(
            w - 84, h - 34, text="\uE776", fill="#e9f0f8", font=icon_font)   # 无障碍
        self.icon_pwr = self.canvas.create_text(
            w - 128, h - 34, text="\uE7E8", fill="#e9f0f8", font=icon_font)  # 电源
        self.canvas.tag_bind(self.icon_pwr, "<Button-1>", lambda e: None)
        self.canvas.tag_bind(self.icon_net, "<Button-1>", lambda e: None)

        # 初始状态：只有时钟和「点击任意处」
        self.prompt = self.canvas.create_text(
            w / 2, h * 0.62, text="点击任意位置或按任意键进入登录",
            fill="#e9f0f8", font=("Segoe UI Variable Text", 15))

        # ---- 以下为登录区，初始隐藏 ----
        self.hint = self.canvas.create_text(
            w / 2, h * 0.58,
            text="首次使用：设置一个锁屏密码（两次）" if self.first_run else "输入密码",
            fill="#e9f0f8", font=("Segoe UI Variable Text", 15), state="hidden")

        self.avatar_ring = self.canvas.create_oval(
            w / 2 - 40, h * 0.42 - 40, w / 2 + 40, h * 0.42 + 40,
            fill="#39424c", outline="#8b96a3", width=1, state="hidden")
        self.avatar_text = self.canvas.create_text(
            w / 2, h * 0.42, text="", fill="#ffffff",
            font=("Segoe UI Variable Display", 32), state="hidden")
        self.who = self.canvas.create_text(
            w / 2, h * 0.42 + 58, text="", fill="#e9f0f8",
            font=("Segoe UI Variable Text", 17), state="hidden")

        # 圆角输入框（Windows 11 的登录框是圆角浅灰）
        bw, bh = 340, 46
        self._box = self._round_rect(w / 2 - bw / 2, h * 0.645, w / 2 + bw / 2, h * 0.645 + bh,
                                     radius=10, fill="#2a2f36", outline="#6b7684",
                                     state="hidden")
        self.entry = tk.Entry(r, show="●", justify="left",
                              font=("Segoe UI", 16), bg="#2a2f36", fg="#ffffff",
                              insertbackground="#ffffff", relief="flat",
                              highlightthickness=0, bd=0)
        self.entry.bind("<Return>", self._try_unlock)

        self.arrow = self.canvas.create_text(
            w / 2 + bw / 2 - 26, h * 0.645 + bh / 2, text="→",
            fill="#cfd8e3", font=("Segoe UI", 20), state="hidden")
        self.canvas.tag_bind(self.arrow, "<Button-1>", self._try_unlock)

        self.msg = self.canvas.create_text(
            w / 2, h * 0.73, text="", fill="#ff7b72",
            font=("Segoe UI Variable Text", 13), state="hidden")

        self._signin_items = [self.hint, self.avatar_ring, self.avatar_text, self.who,
                              self._box, self.arrow, self.msg]
        self._activated = False
        r.bind("<Button-1>", self._activate)
        r.bind("<Key>", self._activate)
        self._load_identity()

        self._start_hotkey()
        self._tick()
        self._poll_cmd()

    def _start_hotkey(self):
        """Ctrl+Alt+L：锁屏并关显示器（不依赖桌面快捷方式）。"""
        def run():
            u = ctypes.windll.user32
            MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x0001, 0x0002, 0x4000
            if not u.RegisterHotKey(None, 1, MOD_ALT | MOD_CONTROL | MOD_NOREPEAT, ord("L")):
                print("热键 Ctrl+Alt+L 注册失败（可能被占用）", file=sys.stderr)
                return
            msg = wt.MSG()
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message == 0x0312:      # WM_HOTKEY
                    self.root.after(0, self._lock_and_off)

        threading.Thread(target=run, daemon=True).start()

    def _lock_and_off(self):
        self._hold_until = 0.0
        self.show()
        try:
            self.root.update()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.35)
        _monitor_off()

    def _load_identity(self):
        """头像和名字：有账户图片就用，没有就画个首字母。"""
        name = os.environ.get("USERNAME", "")
        try:
            pic_dir = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "AccountPictures"
            if pic_dir.exists():
                pics = sorted(pic_dir.glob("*.jpg")) + sorted(pic_dir.glob("*.png"))
                if pics:
                    from PIL import Image, ImageTk, ImageDraw
                    img = Image.open(pics[-1]).convert("RGB")
                    img = img.resize((80, 80), Image.LANCZOS)
                    mask = Image.new("L", (80, 80), 0)
                    ImageDraw.Draw(mask).ellipse((0, 0, 80, 80), fill=255)
                    out = Image.new("RGB", (80, 80), (42, 47, 54))
                    out.paste(img, (0, 0), mask)
                    self._avatar_img = ImageTk.PhotoImage(out)
                    w, h = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
                    self._avatar_photo = self.canvas.create_image(
                        w / 2, h * 0.34, image=self._avatar_img, state="hidden")
                    self._signin_items.append(self._avatar_photo)
                    self.canvas.itemconfigure(self.avatar_ring, state="hidden")
        except Exception:  # noqa: BLE001
            pass
        self.canvas.itemconfigure(self.avatar_text, text=(name[:1].upper() if name else "?"))
        self.canvas.itemconfigure(self.who, text=name)

    def _activate(self, _evt=None):
        if self._activated:
            return
        self._activated = True
        self.canvas.itemconfigure(self.prompt, state="hidden")
        for item in self._signin_items:
            self.canvas.itemconfigure(item, state="normal")
        w = self.root.winfo_screenwidth()
        h = self.root.winfo_screenheight()
        self.entry.place(x=w / 2 - 340 / 2 + 16, y=h * 0.645 + 9, width=340 - 80, height=46 - 18)
        self.entry.focus_force()

    def _round_rect(self, x1, y1, x2, y2, radius=10, **kw):
        pts = [
            x1 + radius, y1, x2 - radius, y1, x2, y1,
            x2, y1 + radius, x2, y2 - radius, x2, y2,
            x2 - radius, y2, x1 + radius, y2, x1, y2,
            x1, y2 - radius, x1, y1 + radius, x1, y1,
        ]
        return self.canvas.create_polygon(pts, smooth=True, **kw)

    def _draw_wallpaper(self, w, h) -> bool:
        """用 lock-bg.* 当壁纸，等比铺满（cover）。返回是否成功。"""
        try:
            from PIL import Image, ImageTk
        except Exception:  # noqa: BLE001
            return False
        cands = list(STATE_DIR.glob("lock-bg.*"))
        if not cands:
            return False
        try:
            img = Image.open(cands[0]).convert("RGB")
        except Exception:  # noqa: BLE001
            return False
        sw, sh = img.size
        scale = max(w / sw, h / sh)
        nw, nh = int(sw * scale + 0.5), int(sh * scale + 0.5)
        img = img.resize((nw, nh), Image.LANCZOS)
        left = (nw - w) // 2
        top = (nh - h) // 2
        img = img.crop((left, top, left + w, top + h))
        # 像 Windows 锁屏那样压暗一点，白字才清楚
        try:
            from PIL import ImageEnhance
            img = ImageEnhance.Brightness(img).enhance(0.62)
        except Exception:  # noqa: BLE001
            pass
        self._bg_image = ImageTk.PhotoImage(img)
        self.canvas.create_image(0, 0, anchor="nw", image=self._bg_image)
        return True

    def _tick(self):
        now = time.localtime()
        self.canvas.itemconfigure(self.clock, text=time.strftime("%H:%M", now))
        wk = "一二三四五六日"[now.tm_wday]
        self.canvas.itemconfigure(self.date,
                                  text=time.strftime(f"%Y年%m月%d日 星期{wk}", now))
        # 空闲到点自动盖上（相当于屏保）。日报跑的时候会 hold 一段时间。
        if not self.visible and time.time() > self._hold_until:
            try:
                from .win import idle_seconds
                if idle_seconds() >= self.idle_limit:
                    self.show()
            except Exception:  # noqa: BLE001
                pass
        self.root.after(1000, self._tick)

    def _poll_cmd(self):
        try:
            if CMD_FILE.exists():
                cmd = CMD_FILE.read_text(encoding="utf-8").strip()
                CMD_FILE.unlink(missing_ok=True)
                if cmd == "unlock":
                    self._hold_until = time.time() + 900   # 15 分钟内不要再自动盖回去
                    self.hide()
                elif cmd == "lock":
                    self._hold_until = 0.0
                    self.show()
        except Exception:  # noqa: BLE001
            pass
        self.root.after(400, self._poll_cmd)

    def hide(self):
        self.root.withdraw()
        self.visible = False
        self._status("unlocked")

    def show(self):
        self.root.deiconify()
        self.root.attributes("-topmost", True)
        self.visible = True
        self._activated = False
        self.entry.place_forget()
        self.entry.delete(0, "end")
        for item in self._signin_items:
            self.canvas.itemconfigure(item, state="hidden")
        self.canvas.itemconfigure(self.prompt, state="normal")
        self.canvas.itemconfigure(self.msg, text="")
        self._status("locked")

    def _status(self, state: str):
        STATUS_FILE.write_text(json.dumps({
            "running": True, "pid": os.getpid(), "state": state,
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }), encoding="utf-8")

    def _try_unlock(self, _evt=None):
        if not self._activated and not self.first_run:
            return
        pw = self.entry.get()
        if self.first_run:
            if not pw:
                return
            if self._pw_stage == 0:
                self._pw_first = pw
                self._pw_stage = 1
                self.entry.delete(0, "end")
                self.canvas.itemconfigure(self.hint, text="再输入一次确认")
                return
            if pw != self._pw_first:
                self._pw_stage = 0
                self._pw_first = ""
                self.canvas.itemconfigure(self.hint, text="两次不一致，重来")
                self.entry.delete(0, "end")
                return
            set_password(pw)
            self.first_run = False
            self.canvas.itemconfigure(self.hint, text="输入密码解锁")
            self.entry.delete(0, "end")
            return

        if check_password(pw):
            self.hide()
        else:
            self.canvas.itemconfigure(self.msg, text="密码不对")
            self.entry.delete(0, "end")
            self.root.after(1500, lambda: self.canvas.itemconfigure(self.msg, text=""))

    def run(self):
        self._status("locked")
        try:
            self.root.mainloop()
        except Exception:  # noqa: BLE001
            _lock_workstation()
            raise
        finally:
            if STATUS_FILE.exists():
                try:
                    STATUS_FILE.unlink()
                except OSError:
                    pass


def _monitor_off() -> None:
    HWND_BROADCAST = 0xFFFF
    WM_SYSCOMMAND = 0x0112
    SC_MONITORPOWER = 0xF170
    ctypes.windll.user32.SendMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2)


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "run":
        st = status()
        if st.get("running") and st.get("pid") != os.getpid() and _alive(st.get("pid", 0)):
            print("锁屏已经在跑了", file=sys.stderr)
            return 0
        LockScreen().run()
        return 0
    if len(argv) >= 3 and argv[1] == "set-wallpaper":
        import shutil

        src = Path(argv[2])
        if not src.exists():
            print(f"找不到 {src}", file=sys.stderr)
            return 2
        for old in STATE_DIR.glob("lock-bg.*"):
            old.unlink(missing_ok=True)
        dst = STATE_DIR / f"lock-bg{src.suffix.lower()}"
        shutil.copyfile(src, dst)
        print(f"壁纸已设置：{dst}")
        return 0
    if len(argv) >= 2 and argv[1] == "set-password":
        import getpass

        pw = argv[2] if len(argv) >= 3 else getpass.getpass("新密码： ")
        if not pw:
            print("密码不能为空", file=sys.stderr)
            return 2
        set_password(pw)
        print("密码已设置")
        return 0
    if len(argv) >= 2 and argv[1] == "now":
        st = status()
        if not st.get("running") or not _alive(st.get("pid", 0)):
            print("锁屏进程没在跑", file=sys.stderr)
            return 1
        send("lock")
        time.sleep(1.2)
        _monitor_off()
        print("已锁屏并关闭显示器")
        return 0
    if len(argv) >= 2 and argv[1] in ("lock", "unlock", "status"):
        if argv[1] == "status":
            print(json.dumps(status(), ensure_ascii=False))
            return 0
        st = status()
        if not st.get("running") or not _alive(st.get("pid", 0)):
            print("锁屏进程没在跑", file=sys.stderr)
            return 1
        send(argv[1])
        print("sent", argv[1])
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
