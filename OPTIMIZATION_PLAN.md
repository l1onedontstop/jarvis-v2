# Jarvis-v2 优化计划（借鉴灵驭思路，独立实现）

> 工作约定：每完成一项，在下方勾掉并写「完成记录」；下一项开始前先重读本文件。
> 约束：灵驭为 GPL-3.0，本项目 MIT —— 只借鉴思路，全部代码自行重写，不复制灵驭源码。
> Git 基线已提交（`Baseline: jarvis-v2 working on Windows`）。

## 总览

| # | 项目 | 状态 | 主要文件 |
|---|------|------|---------|
| 1 | 单步动作记忆缓存 | [x] | `src/speech/action_memory.py` |
| 2 | 多步序列记忆（自愈） | [x] | `src/speech/action_memory.py` |
| 3 | 屏幕标注层（SoM 编号 + 放大 + 坐标表） | [x] | `src/speech/visual_annotate.py` |
| 4 | 语音端点自适应 + 抢跑 | [x] | `src/speech/speech_endpoint.py` + `voice_assistant.py` |
| 5 | 长会话后台轮转 + 上下文交接 | [x] | `src/speech/claude_engine.py` + `session_handoff.py` |
| 6 | 本地风险判定 + 操作后变化复核 | [x] | `src/speech/safety_guard.py` + 执行器 |
| 7 | 执行中指令排队 + 紧急口令抢占 | [x] | `src/speech/command_queue.py` + `voice_assistant.py` |
| 8 | 零碎项（注入防护/应用索引/词归一/待机日志/HUD 防截屏） | [x] | 多文件 |
| 9 | 语音识别优化（SenseVoice 二遍校正 + A/B 测试） | [x] | `src/speech/asr_refine.py` + `voice_assistant.py` |

## 设计要点与验收标准

### 1. 单步动作记忆缓存（`action_memory.py`）
- 命令归一化：去空白/标点、去口语前后缀、固定同义词表；歧义词（这个/那个/继续…）与动态词不缓存。
- 记录：命令 → 坐标 + 目标点周围 48×48 缩为 16×16 灰度指纹；校验：MAE ≤ 9 且 ≥85% 采样差 ≤ 18。
- 只缓存 click/double_click/right_click；最多 200 条命令 × 3 变体，LRU；原子写 JSON。
- 支持内存帧环形缓冲、持久化、统计、清空。
- 验收：单元测试覆盖归一化、指纹匹配/失效（像素变化）、LRU/变体、持久化、歧义过滤。

### 2. 多步序列记忆（同一模块 `SequenceCache`）
- 2–8 步；每步动作 + 点击步的像素锚点 + 自适应等待上限（实测×1.8，夹在 450–1200ms）。
- 首步门控（0.2ms 级）不匹配零成本回退；连续失败 2 次删除；重复坐标绕路/开关拒绝；纯按键/open 链不记。
- 高风险词（支付/删除/发送/提交/回复/转账…）拒绝缓存。
- 验收：单元测试覆盖学习、首步校验、失败淘汰、高危/绕路拒绝、序列化。

### 3. 屏幕标注层（`visual_annotate.py`）
- `annotate(image, elements)`：给每个元素框画编号徽章（SoM）+ 可选区域放大 inset + 输出坐标表文本（归一化 0-1000 与像素坐标）。
- `draw_ruler(image)`：兜底坐标标尺（每 100 归一化刻度）。
- 只在内存副本绘制；支持 PIL Image 输入输出；提供 CLI `scripts/screen_annotate.py`：截屏 → 生成标注图 + `.txt` 坐标表。
- 验收：合成图像测试徽章绘制像素变化、坐标表格式、放大区域、ruler 兜底、空元素回退。

### 4. 语音端点自适应 + 抢跑（`speech_endpoint.py`）
- 纯逻辑类 `AdaptiveEndpoint`：20ms 帧能量门（连续 3 帧起说）；按有效发声时长（≤0.7s 短句）自适应判停阈值 180ms / 240ms；在判停前 60ms 触发 `precommit`（提前准备/预取）。
- 集成到 `voice_assistant.py` 唤醒监听分支：流式结果非空时，静音达到自适应阈值即视为端点，不必等 Silero 端点或 1.0s 兜底（可由 env `VOICE_ASSISTANT_ADAPTIVE_ENDPOINT=1` 开关，默认开）。
- 验收：单元测试帧流模拟短句/长句/噪声/长停顿；集成代码路径审查 + 启动自检。

### 5. 长会话轮转 + 上下文交接（`claude_engine.py`、`session_handoff.py`）
- `ClaudeEngine` 记录轮数；达到阈值（默认 20，env `CLAUDE_SESSION_MAX_TURNS`）且一轮结束后，先用旧会话生成简短交接摘要（要点/决定/待办），写入 `data/voice_context/session_handoff.md`，再重置 `_session_id`，下一轮开新会话。
- `_build_context` 注入交接摘要 + 近期对话 + 长期记忆；摘要失败则保留旧会话（fail-safe）。
- 验收：单元测试用 fake runner 验证轮转、摘要写入、新会话初始 prompt 含摘要、失败不轮转。

### 6. 本地风险判定 + 变化复核（`safety_guard.py`）
- 本地多语言词表判定高风险语音指令（支付/删除/发送/提交/转录/安装/改密等），模型不能"降低"风险；`review` 模式下对高风险指令本地二次确认（"确认/取消"），确认才发给引擎。
- `verify_visible_change(before, after, bbox)`：操作前后截图对比，返回是否可见变化（MAE/变化像素比例），供动作记忆"仅验证通过才写入"使用。
- 验收：单元测试词表分类、中英混合、确认状态机、变化检测（相同帧为否、变化帧为是）。

### 7. 执行中排队 + 紧急抢占（`command_queue.py` + `voice_assistant.py`）
- `TurnQueue` 纯逻辑：最多 10 条；`urgent`（停止/取消/别动/停下/stop…）立即抢占；普通指令排队；`pop` 有序。
- 集成：处理中（且 TTS 未播放时）对麦克风做轻量流式识别；识别到端点文本：紧急词→取消当前 turn 立即执行；普通→入队并提示；当前 turn 结束后自动处理队列下一条。TTS 播放期间保持原有打断词方案（不吃回声）。
- 验收：单元测试队列逻辑；集成代码审查 + 启动自检。

### 8. 零碎项
- 提示词注入防护 + 禁止重复失败动作 + 使用桌面动作助手（写入 `claude_engine._ENGINE_RULES`）。
- 应用索引缓存 `app_index.py`：扫描桌面/开始菜单（Win）/Applications（mac），带缓存 TTL + 变化失效；会话级注入摘要。
- 文本归一化 `text_normalize.py`：口语前后缀、同义词、标点清理（供记忆缓存/路由复用）。
- 待机 ASR 日志降噪：仅当文本疑似唤醒词或 `JARVIS_STANDBY_ASR_VERBOSE=1` 时打印，减少环境闲聊刷屏（可留一行摘要）。
- HUD 防截屏：Electron HUD 调用 `win.setContentProtection(true)`。
- 验收：单元测试 + 启动自检。

### 9. 语音识别优化（SenseVoice 二遍校正 + A/B）
- 新增 `asr_refine.py`：端点后用 SenseVoiceSmall 对同一句音频重新识别；若结果非空且与流式结果不冲突则采用（记录两者）。
- 集成 `voice_assistant.py`：保留流式 Zipformer 做唤醒/实时预览；判出端点提交指令前，用缓存的本句 16k 音频做 SenseVoice 校正（env `VOICE_ASSISTANT_ASR_REFINE=sense_voice|off`，默认 sense_voice）。SenseVoice 懒加载，失败回退流式文本。
- A/B 测试：TTS 合成 10+ 条中英混合句子作 ground truth，分别用流式 Zipformer 与 SenseVoice 识别，计算字错率 CER 输出对比报告；写入 `docs/ASR_AB_REPORT.md`。
- 验收：单测（模拟 recognizer 校正/回退逻辑）+ 离线 A/B 报告 + 启动自检。

## 完成记录
（每项完成后追加：日期、改动摘要、测试命令与结果、遗留风险）

## 完成记录（2026-12-23）

- **#1 单步动作记忆**：`src/speech/action_memory.py`（ActionCache + FrameStore + sample_patch/compare_patch），`text_normalize.py` 负责词归一/歧义/动态过滤；集成在 `voice_assistant._learn_from_turn / _try_local_replay`，配合 `scripts/desktop_action.py`（带前后截图变化复核，仅验证成功才入缓存）。测试：`tests/test_action_memory.py`、`tests/test_voice_integration.py`。
- **#2 多步序列记忆**：`action_memory.SequenceCache`（2–8 步、首步像素门控、失败 2 次淘汰、重复坐标/高危/纯按键拒绝、自适应等待上限）；同一学习/回放流程支持 2+ 步序列，回放每步前重新截屏校验锚点，失配交回主脑。测试：同上。
- **#3 屏幕标注层**：`src/speech/visual_annotate.py`（编号徽章 SoM + 局部 1.8x 放大 inset + 0-1000 坐标表 + 无元素时坐标标尺兜底），CLI：`scripts/screen_annotate.py` 与 `desktop_action.py annotate`。已在合成图与真实截图验证输出。
- **#4 端点自适应 + 抢跑**：`src/speech/speech_endpoint.py`（20ms 帧能量门、3 帧起说、短句 180ms/长句 240ms、precommit 60ms 提前触发、partial 节奏）+ `voice_assistant.py` 唤醒监听分支接入自适应早判停（`VOICE_ASSISTANT_ADAPTIVE_ENDPOINT`，默认开），判停前 60ms 由 `SpeculativeRefiner` 提前跑 SenseVoice 复核。测试：`tests/test_speech_endpoint.py`。
- **#5 长会话轮转**：`claude_engine.py` 达到 `CLAUDE_SESSION_MAX_TURNS`（默认 20）轮后，用旧会话生成交接摘要 → `session_handoff.py` 写入 `data/voice_context/session_handoff.md` → 重置会话；新会话 `_build_context` 注入交接摘要 + 近期对话 + 长期记忆；总结失败/为空则保持旧会话（fail-safe）。测试：`tests/test_session_rotation.py`。
- **#6 本地风险守卫 + 变化复核**：`src/speech/safety_guard.py`（多语言词表分类、模型声明只增不减、语音"确认/取消"状态机、`verify_visible_change`），接入 `_on_recognized` 高风险口令本地二次确认（`JARVIS_RISK_CONFIRM_MODE=matters|all|never`），动作助手用前后截图验证变化且只学已验证动作。测试：`tests/test_safety_guard.py`、集成测试。
- **#7 排队 + 紧急抢占**：`src/speech/command_queue.py`（TurnQueue 最多 10 条、去重、紧急词识别）；`voice_assistant.py` 处理中分支在 TTS 未播放时用独立流式 ASR 监听：紧急口令（停止/取消/停一下…）立即 stop_tts + 软停止并执行；普通指令排队并在当前轮结束后自动执行（TTS 期间保持原打断词方案防回声）。测试：`tests/test_command_queue.py`。
- **#8 零碎项**：`claude_engine.py` 注入注入防护/禁止重复失败/桌面助手规则+本机应用清单；`app_index.py` 缓存应用索引；`text_normalize.py` 词归一；待机 ASR 日志仅唤醒词相似时打印（`JARVIS_STANDBY_ASR_VERBOSE=1` 全开）；Electron HUD `setContentProtection(true)` 防截屏（`JARVIS_HUD_CAPTURE_PROTECTION=0` 可关）。测试：`tests/test_app_index_asr_refine.py`、`test_integration_extras.py`。
- **#9 ASR 优化 + A/B**：`asr_refine.py`（SenseVoice 二遍复核、失败回退、`SpeculativeRefiner` 抢跑）；`voice_assistant.py` 判停后复核并用复核文本，写 `data/asr_ab_log.jsonl`；`scripts/asr_ab_test.py` 生成 `docs/ASR_AB_REPORT.md`：14 条 TTS 指令平均 CER **流式 42.6% vs SenseVoice 21.1%**，完全正确 3/14 vs 6/14。
- **验证**：`pytest -q` → 85 passed；`scripts/desktop_action.py` 点击/输入在临时 Tk 窗口实测成功（点击触发 1 次、输入 "hello 你好" 正确）；`screen_annotate.py` CLI 实测输出标注图+坐标表；启动自检见最终验证。