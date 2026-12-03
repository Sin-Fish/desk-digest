# DeskDigest

把桌面聊天窗口"看"成一份每天几行的摘报。**不碰数据库、不取密钥、不 hook 进程。**

> Read your desktop chat windows with Windows' built-in OCR and turn them into a
> short daily digest. No SQLite decryption, no DLL injection, no account keys.

![status](https://img.shields.io/badge/status-early%20preview-orange)

## 为什么

微信 / QQ 的聊天数据都在本地加密库里，想程序化读取，通常要：

- 从进程内存 dump 出 SQLCipher 密钥再解密（客户端一升级就断，属于灰色手段）
- 或者用 Bot 协议端重新登录一个账号（和桌面客户端抢登录）

这两条路都不便宜，而且都脆弱。

DeskDigest 换个思路：**你屏幕上已经显示出来的东西，本来就不需要解密**。
用 `PrintWindow` 抓窗口（被遮挡也能抓，不抢焦点），再用 Windows 自带的离线 OCR
识别文字，最后按版面几何还原"谁说的、是不是在问我"。

代价是：只能看到屏幕上那一屏，图片/语音/文件内容拿不到。对"一天不到十条消息"
的人，这个代价换来的稳定性是划算的。

## 能做什么

```
# 读会话列表（零点击，最安全）
desk-digest scan

# 打开白名单群，读正文
desk-digest read

# 落盘为 daily/raw-YYYY-MM-DD.json
desk-digest json

# 日报（默认带模型校对）
desk-digest markdown [--no-llm]

# 管家视角：只挑跟我有关、要我做事的（单独一条）
desk-digest butler [--send]

# 全套：采集 → 日报 → 管家 → 分别发到文件传输助手
desk-digest run [--send]
```

## 日报和管家是两条消息

| | 日报 | 管家 |
| --- | --- | --- |
| 作用 | 今天发生了什么 | 跟你有关、要你做什么 |
| 依据 | 只按原文 | 原文 + `profile.md`（你是谁、在关注什么） |
| 例子 | 「12月8日截止，奖学金表交 dfxzyq@126.com」 | 「[关注] 23计算机1：班长通知奖学金评比，你之前在关注评优」 |
| 没有内容时 | 「今天没有新消息」 | 「没有什么您需要关注的信息」 |

`profile.md` 是纯文本，写清楚你在关注什么（找实习 / 比赛 / 毕业论文），
管家就会按这个筛。改完下一次运行生效，不进仓库。

## 原理

```
PrintWindow(SW_RENDERFULLCONTENT)   →   PIL Image
        ↓                                  ↓
   被遮挡也能截                     Windows.Media.Ocr（离线，中文）
        ↓                                  ↓
   版面几何：会话行 / 气泡左右 / 头像 → 发言人
        ↓
   本地规则预筛（问句、@、时间、金额、链接、文件）
        ↓
   LLM 校对 + 三行摘要（可关）
```

## 校对这一步为什么必须有

Windows 自带 OCR 对中文小字号会拆偏旁，实测：

| OCR 输出 | 实际 |
| --- | --- |
| 学校系统无氵去上传 | 无法上传 |
| 提父至 | 提交至 |
| dfxzyq@126℃om | dfxzyq@126.com |
| 《关于亻抛子2026年…》 | 《关于做好2026年…》 |

调缩放比例压不干净。所以最后一步把原文交给模型，让它按上下文还原，
同时压成三块。模型只做「改写 + 摘录」，提示词里明确禁止编造原文没有的文件名、链接、金额。

三种后端：

```json
"llm": { "backend": "opencode" }                      // 复用本机 opencode 的模型配置，无需 key
"llm": { "backend": "openai", "base_url": "https://api.deepseek.com",
         "model": "deepseek-chat", "api_key_env": "DEEPSEEK_API_KEY" }
"llm": { "backend": "none" }                          // 只出规则日报
```

三个关键判断都是几何做的，不依赖像素模板：

| 判什么 | 怎么判 |
| --- | --- |
| 一个会话行 | 左侧栏内，相邻行 y 差 > 58px 就换行 |
| 谁说的 | 气泡起始 x < 窗口宽度的 60% = 对方，否则是自己 |
| 发言人是谁 | 紧跟头像（≥40px 方块）、字号更小（字宽 < 18px）、长度 ≤ 14 |

## 快速开始

要求 Windows 10/11 + Python 3.10+，并且系统装了中文 OCR 语言包
（设置 → 时间和语言 → 语言 → 中文(简体) → 可选功能 → 光学字符识别）。

```powershell
git clone https://github.com/<you>/desk-digest.git
cd desk-digest
python -m venv .venv
.\.venv\Scripts\activate
pip install -e .
copy config.example.json config.json
```

改 `config.json`：

```json
{
  "wechat_window": "微信",
  "groups": ["人工智能比赛项目组", "23计算机1"],
  "blacklist": ["某个人"],
  "ignore": ["公众号", "服务号", "微信支付"],
  "out_dir": "daily",
  "max_messages": 40
}
```

- `groups`：要读正文的群/会话，名字用微信里显示的前几个字即可（模糊匹配）
- `blacklist`：**永不读取**的会话。对 OCR 误差做了容错，宁可多挡
- `ignore`：服务号、公众号这类不想看的

## 安全边界

- **只读**：默认不发消息。`send` 子命令是唯一会写入微信的操作，且目标被硬编码为
  "文件传输助手"，发送前用标题栏 OCR 校验，不匹配就放弃。
- **黑名单是硬拒绝**：命中的会话连名字都不会出现在输出里。
- **不联网**：OCR 全程本地。除非你自己把输出交给云端模型。
- **抢焦点前先校验**：前台不是目标窗口就绝不下鼠标。

## 已知限制

- 只读当前可见的一屏，不滚动。要看更多历史得自己加滚动。
- **只报今天**：聊天里的日期分隔符决定归属，分隔符之前的一律不算今天，宁可漏不可错。
- 图片、语音、文件、合并转发的内层内容读不到。
- 微信升级改版面时，比例参数（`LIST_END` / 气泡分界 60%）可能要调。
- OCR 会把"汉堡"认成"氵又堡"这类字，所以名字匹配都走相似度而不是相等。
- 只在微信 4.x 上验证过；QQ 还没接。

## Roadmap

- [x] 会话列表解析
- [x] 群聊正文 + 发言人还原
- [x] 本地规则预筛 + 日报
- [x] 发到文件传输助手（带目标校验）
- [ ] 伪锁屏 + IPC（无人值守时保持屏幕解锁但不敞开门）
- [ ] 计划任务：定时唤醒 → 跑 → 盖回
- [ ] QQ 接入
- [ ] UIA 控件树通道（Electron 系客户端比 OCR 稳）

## 免责声明

本项目只读取你自己电脑上、你自己已经登录的客户端所显示的内容，用于个人归档。
请自行确认这符合你所用软件的服务条款和当地法律。作者不对账号风险负责。

## License

MIT
