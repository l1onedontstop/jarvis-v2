# J.A.R.V.I.S. v2 — 双系统 AI 语音 Agent

> "At your service, sir."

贾维斯 (J.A.R.V.I.S.) 是一个运行在 **macOS / Windows** 上的 AI 语音 Agent：本地语音唤醒 + 声纹验证 + 活体检测，**Claude Code** 驱动的对话大脑，并且能真正动手**调用系统能力** —— 看窗口控件、点击、输入、打开应用、调音量、锁屏、截屏，说句话就能操作电脑。

---

## ✨ 功能

| 模块 | 说明 |
|------|------|
| 🎙️ **语音唤醒** | 离线唤醒词检测（sherpa-onnx KWS），说 "Jarvis" / "贾维斯" 即唤醒 |
| 🧠 **Claude Code 大脑** | 全功能 AI 助手：问答、文件操作、系统控制、网页搜索；三层路由（本地快捷指令 → 轻量快聊 → Claude Code） |
| 👁️ **桌面手眼（Windows）** | UIA 控件树 `see`：列出窗口 + 可操作控件；按元素编号 `click --ref` / `type --ref` 直接调用 UIA 模式，不抢焦点、不用动鼠标；支持批量点击，操作后自动校验结果 |
| 🛡️ **安全护栏** | 高风险操作二次确认、危险控件名底线、用户接管检测、双击 Esc 急停、过期观测拒绝执行 |
| 🗣️ **ASR + TTS** | sherpa-onnx SenseVoice 本地识别（流式 + 二次修正）；JARVIS-V2 MeloTTS ONNX 中英混合语音（默认）+ 可选 Piper 英音 + VITS 中文 |
| 🔐 **声纹验证** | 3D-Speaker 声纹识别 + AASIST 活体检测，只有你的声音能唤醒 |
| ⚡ **Quick Actions** | 本地快速指令，不经过模型：时间日期、音量、锁屏、截屏、打开应用、网页搜索、简单附和等，定义在 `config/quick_actions.json` |
| 🤖 **Agent 编排** | 说"组队"自动进入多 Agent 协作模式 |
| 🖥️ **HUD** | 粒子效果悬浮窗 + Control Center 控制中心 |
| 🎬 **打断词** | 播报中说 "shut up" / "wait wait" 打断 TTS |
| 🔄 **上下文持久** | 历史对话存 JSONL，重启不丢；跨层共享最近对话，可读长期记忆 |
| 📋 **系统集成** | macOS：日历、提醒事项、微信发送；Windows：系统控制、UIA 桌面自动化 |
| 🗂️ **Multica 工作区** | 查单、看评论、回评论（只读 + 回评论，其余先问）。依赖本机 `/usr/local/bin/multica` 转发到 Multica.app 内置 CLI，见下方「Multica 接入」 |

---

## 🖼️ 架构

```
┌─────────────────────────────────────────────────────┐
│                    语音前端                          │
│  唤醒词检测 → VAD → ASR → 声纹验证 → 活体检测        │
└──────────────────────┬──────────────────────────────┘
                       │ 转录文本
┌──────────────────────▼──────────────────────────────┐
│                    智能层                            │
│  Quick Actions ← 路由 → Claude Code (持久会话)       │
│                        → Agent 编排 (多 Agent)       │
└──────────────────────┬──────────────────────────────┘
                       │ 文本响应 + 工具调用
┌──────────────────────▼──────────────────────────────┐
│                    执行 / 输出层                     │
│  TTS 合成 → HUD → 系统通知 → 微信发送                │
│  桌面手眼：UIA 控件树 see / click --ref / type --ref │
│  系统动作：打开应用 / 音量 / 锁屏 / 截屏 / 搜索      │
└─────────────────────────────────────────────────────┘
```

---

## 🚀 快速开始

> 完整安装指引见 **[SETUP.md](SETUP.md)**

### macOS

```bash
# 一键安装
git clone <repo-url> jarvis-v2
cd jarvis-v2
./setup.sh

# 录入你的声纹
source venv/bin/activate
python3 scripts/enroll_speaker.py

# 启动语音模式
./start_voice.sh
```

说 **"Jarvis"** 或 **"贾维斯"** 唤醒。

### Windows

```powershell
git clone <repo-url> jarvis-v2
cd jarvis-v2
py -3.12 -m venv venv
venv\Scripts\pip install -r requirements.txt
# 按 .env.example 配置 CLAUDE_BIN 等环境变量，并按 SETUP.md 准备模型

start_jarvis.bat      # 语音内核 + Electron HUD
start_jarvis_ui.bat   # 再加 Control Center 控制中心
```

启动统一走 `scripts/start.sh`（macOS 单实例 supervisor）：同一时刻只会有一个实例，
第二个调用者只等待不重复拉起；每次拉起/退出都记进 `logs/supervisor.log`
（pid、exit code、信号名、运行时长），非正常退出按 2s→60s 指数退避自动重启。
运行日志在 `logs/` 下有上限：`jarvis_run.log`（10MB × 5 轮转）、
`jarvis_diag.log`（仅 error，2MB × 3）、`console_*.log`（每进程一份，保留 10 份）。

```bash
./scripts/start.sh --status   # 看 supervisor / 子进程 / 18790 端口
./scripts/start.sh --stop     # 停 supervisor 与子进程
```

默认贾维斯 TTS 使用 `jarvis_v2_onnx_lang_sch`，模型目录为
`models/jarvis-v2-melotts-onnx-lang-sch/`。模型来源为 ModelScope 数据集
`rubintry/jarvis` 中的 `jarvis-v2-melotts-onnx-lang-sch.zip`；模型文件不会提交到仓库。
旧的英文 Piper 声音仍可通过 `config/assistants.json` 中的 `jarvis` 配置独立选择。

---

## 📋 系统要求

| 项目 | macOS | Windows |
|------|-------|---------|
| 操作系统 | macOS 14+ (Apple Silicon 推荐) | Windows 10 / 11 |
| Python | 3.10+ | 3.12+ |
| Claude Code | `claude` CLI 已安装并登录 | `claude` CLI 已安装并登录（在 `.env` 配置 `CLAUDE_BIN`） |
| 界面 | Flutter 3.24+（HUD 悬浮窗 + 控制中心） | Electron HUD（`apps/hud`）+ Flutter Control Center |
| 权限 | 麦克风、辅助功能已授权 | 麦克风（桌面自动化用 UIA，无需模拟鼠标） |

---

## 🎛️ 快捷指令

唤醒后直接说指令，无需等待：

> "锁屏" / "音量 50" / "截屏" / "打开计算器" / "搜索一下…" / "几点了"

本地指令定义在 `config/quick_actions.json`，命中就走本地执行器（毫秒级、不调模型）；说不准的自动交给 Claude Code 大脑。

想让它操作界面时，直接说目标即可，例如：

> "打开计算器，算一下 12 × 34" / "在这个窗口里点一下保存"

大脑会先 `see` 出控件表，再按编号点击/输入并校验结果。

---

## 📁 目录结构

```
jarvis-v2/
├── src/
│   ├── speech/          # 语音管线：唤醒词→VAD→ASR→对话→TTS；手眼（uia_*、desktop_action）、安全护栏、快捷指令
│   ├── adapters/        # 系统集成：macos/（日历、提醒、微信、系统控制）、windows/
│   └── main.py          # 入口
├── apps/                # HUD（Electron）、Control Center、Flutter overlay
├── config/              # 助手配置、关键词、快捷指令定义
├── models/              # MeloTTS ONNX + sherpa-onnx + Piper + VITS 模型
├── scripts/             # 工具脚本（桌面操作、UIA 探针、声纹录入、测试等）
├── prompts/             # SOUL.md 角色提示词
├── data/                # 运行时数据（声纹、对话历史、动作记忆）
├── setup.sh             # macOS 一键安装脚本
├── SETUP.md             # 详细安装指引
├── start_jarvis.bat     # Windows 启动
└── start_voice.sh       # macOS 语音模式启动
```

---

## 👥 多角色

| 角色 | 唤醒词 | 风格 |
|------|--------|------|
| 贾维斯 | "Jarvis" / "贾维斯" | 专业英式管家，Tony Stark's workshop |
| 林妹妹 | "林妹妹" | 红楼梦风格，娇俏中文 |

配置在 `config/assistants.json`，可扩展。

---

## 🗂️ Multica 接入（macOS）

贾维斯能直接操作 Multica 工作区（参宿一，issue 前缀 WS）：查单、看详情、读评论、回评论。走 CLI，不模拟鼠标键盘。

**依赖**：本机 `/usr/local/bin/multica` 转发到 Multica.app 内置的 CLI（只转发参数，不碰 token）：

```bash
#!/bin/bash
exec "/Applications/Multica.app/Contents/Resources/app.asar.unpacked/resources/bin/multica" "$@"
```

认证由 CLI 自己从本机读取，不需要 `MULTICA_*` 环境变量。换机器或重装 Multica.app 后要重建这个脚本。

**边界**：默认只给「读 + 回评论」。建单、改状态、改负责人、删单、改智能体/小队/自动任务，全部要先问。规则写在 `src/speech/claude_engine.py` 的 `_MULTICA_RULES`，随系统提示词每轮注入。

**已知限制**：`multica chat` 在非 chat 会话下没有权限，聊天室方向不走；回评论必须先写临时文件到当前目录再 `--content-file`（CLI 拒绝工作目录之外的路径）。

---

## 📄 License

MIT
