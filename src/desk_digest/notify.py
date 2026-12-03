# -*- coding: utf-8 -*-
"""监听 Windows 通知中心，把 QQ / 微信的推送攒成本地消息流。

为什么用这个：QQ NT 主面板不接受任何合成输入，点不动也打不了字；
但它的新消息会走 Windows 通知，通知里带发送人和内容摘要。

代价（写在这里免得以后忘）：
- 只能拿到「通知里显示的那部分文字」，长消息会被截断
- 只有应用真的发系统通知才有；被免打扰/关通知的会话拿不到
- 通知被手动划掉就没了，所以要常驻轮询
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime
from pathlib import Path

DEFAULT_STORE = Path(os.environ.get("LOCALAPPDATA", ".")) / "desk-digest" / "notifications.jsonl"

WANT_APPS = ("QQ", "微信", "WeChat", "Weixin", "TIM")


async def _snapshot() -> list[dict]:
    from winrt.windows.ui.notifications.management import UserNotificationListener

    l = UserNotificationListener.current
    ns = await l.get_notifications_async(0)
    out = []
    for n in ns:
        try:
            app = n.app_info.display_info.display_name or ""
            aumid = n.app_info.app_user_model_id or ""
        except Exception:  # noqa: BLE001
            app, aumid = "", ""
        texts: list[str] = []
        try:
            binding = n.notification.visual.get_binding("ToastGeneric")
            if binding:
                texts = [t.text for t in binding.get_text_elements() if t.text]
        except Exception:  # noqa: BLE001
            pass
        try:
            ctime = n.creation_time.isoformat()
        except Exception:  # noqa: BLE001
            ctime = ""
        out.append({
            "id": int(getattr(n, "id", 0)),
            "app": app,
            "aumid": aumid,
            "texts": texts,
            "created": ctime,
        })
    return out


def snapshot() -> list[dict]:
    return asyncio.run(_snapshot())


def _wanted(item: dict) -> bool:
    blob = f"{item.get('app','')} {item.get('aumid','')}".lower()
    return any(k.lower() in blob for k in WANT_APPS)


def collect(store: Path | None = None) -> int:
    """拉一次通知，把没见过的追加到 jsonl。返回新增条数。"""
    return asyncio.run(collect_async(store))


async def collect_async(store: Path | None = None) -> int:
    store = Path(store or DEFAULT_STORE)
    store.parent.mkdir(parents=True, exist_ok=True)

    seen: set[str] = set()
    if store.exists():
        for line in store.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            seen.add(f"{r.get('id')}|{r.get('created')}")

    added = 0
    with store.open("a", encoding="utf-8") as f:
        for item in await _snapshot():
            if not _wanted(item) or not item["texts"]:
                continue
            key = f"{item['id']}|{item['created']}"
            if key in seen:
                continue
            item["collected_at"] = datetime.now().isoformat(timespec="seconds")
            f.write(json.dumps(item, ensure_ascii=False) + "\n")
            f.flush()
            seen.add(key)
            added += 1
    return added


def today_messages(store: Path | None = None) -> list[dict]:
    """今天的通知（按本地时区），带上本地时间。"""
    from datetime import datetime as _dt

    store = Path(store or DEFAULT_STORE)
    if not store.exists():
        return []
    today = _dt.now().date()
    out = []
    for line in store.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        raw = r.get("created") or r.get("collected_at") or ""
        try:
            t = _dt.fromisoformat(raw)
            if t.tzinfo is not None:
                t = t.astimezone()
        except Exception:  # noqa: BLE001
            continue
        if t.date() != today:
            continue
        r["local_time"] = t.strftime("%H:%M")
        out.append(r)
    return out


def watch(interval: float = 3.0) -> None:
    """勤轮询。

    WinRT 的 add_notification_changed 在 Python 绑定下注册失败
    （传普通函数会报「元素未找到」，需要原生委托），所以退回短间隔轮询。
    通知通常会留在通知中心直到被手动划掉，3 秒一次足够抢在撤回/清理之前。
    """
    print(f"watching every {interval}s -> {DEFAULT_STORE}", flush=True)

    async def run():
        while True:
            try:
                n = await collect_async()
                if n:
                    print(f"[{datetime.now():%H:%M:%S}] +{n}", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"[{datetime.now():%H:%M:%S}] error: {e}", flush=True)
            await asyncio.sleep(interval)

    asyncio.run(run())


if __name__ == "__main__":
    import sys

    if "--watch" in sys.argv:
        watch()
    else:
        print("added:", collect())
        for m in snapshot():
            if _wanted(m):
                print(m)
