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
import hashlib
import json
import os
import sys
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
        for i in range(60):
            k = i / 60
            col = f"#{int(11 + 18 * k):02x}{int(15 + 26 * k):02x}{int(20 + 34 * k):02x}"
            self.canvas.create_rectangle(0, h * i / 60, w, h * (i + 1) / 60,
                                         fill=col, outline="")

        self.clock = self.canvas.create_text(
            w / 2, h * 0.32, text="", fill="#e8eef7",
            font=("Segoe UI Variable Display", 72))
        self.date = self.canvas.create_text(
            w / 2, h * 0.32 + 90, text="", fill="#9fb0c4",
            font=("Segoe UI Variable Text", 22))

        self.hint = self.canvas.create_text(
            w / 2, h * 0.55,
            text="首次使用：设置一个锁屏密码（两次）" if self.first_run else "输入密码解锁",
            fill="#7d8ea3", font=("Segoe UI Variable Text", 14))

        self.entry = tk.Entry(r, show="●", justify="center",
                              font=("Segoe UI", 18), bg="#1a232e", fg="#e8eef7",
                              insertbackground="#e8eef7", relief="flat")
        self.entry.place(relx=0.5, rely=0.62, anchor="center", width=320, height=44)
        self.entry.bind("<Return>", self._try_unlock)
        self.entry.focus_force()

        self.msg = self.canvas.create_text(
            w / 2, h * 0.68, text="", fill="#ff7b72",
            font=("Segoe UI Variable Text", 13))

        self._tick()
        self._poll_cmd()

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
        self.entry.delete(0, "end")
        self._status("locked")

    def _status(self, state: str):
        STATUS_FILE.write_text(json.dumps({
            "running": True, "pid": os.getpid(), "state": state,
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }), encoding="utf-8")

    def _try_unlock(self, _evt=None):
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


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "run":
        st = status()
        if st.get("running") and st.get("pid") != os.getpid() and _alive(st.get("pid", 0)):
            print("锁屏已经在跑了", file=sys.stderr)
            return 0
        LockScreen().run()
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
