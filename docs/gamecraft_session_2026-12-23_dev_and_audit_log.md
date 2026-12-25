# GameCraft 2026-12-23 晚间开发日志与独立审计日志

- **时间跨度**：2026-12-23 17:32 — 2026-12-24 00:25（北京时间，CST）
- **仓库路径**：`/Users/yanjinghou/Downloads/GameCraft`
- **远端基线**：`github/main` 已同步至 `7cfd5cb`（`https://github.com/qjwyhdd1234/GameCraft.git`）
- **本机安装**：`/Applications/GameCraft.app`（`0.10.9-r2` / `0.10.9.2`，已重打包、同步并完成 `codesign --verify --deep --strict` 校验，当前无旧进程残留）
- **阶段判定**：M3 后期、视觉辅助编辑内测就绪（6 笔连续迭代提交，累计 78 文件次改动、`+5,924 / -714` 行；完成 5 轮独立本机复审，第 6 笔 `7cfd5cb` 待独立复审与真机 AI 创作验收）

---

## 一、晚间总览时间轴（开发提交 × 独立审计 × 测试基线）

| 时间 (CST) | 批次 / 提交 | 改动规模 | 对应独立审计结论 | 自动化测试基线 |
| --- | --- | --- | --- | --- |
| 17:32 → 18:00 | **Batch 1** `407d10d` | 13 文件 `+996 / -78` | 暂缓分发：发现 2 项 P0（旧前端混装、显式空 `scope` 扩大撤销）+ 4 项 P1 + 1 项 P2 | 后端 792/793（1 项 Worker 替身失败）；前端 12 文件 71/71 |
| 19:12 → 19:27 | **Batch 2** `29172ee` | 17 文件 `+1,482 / -42` | 部分通过：实机同名树射线通过，发现 4 项 P0 + 2 项 P1 | 后端 802/803（1 项 Worker 失败）；前端 13 文件 73/73 |
| 19:46 → 19:54 | **Batch 2.1** `01804a3` | 15 文件 `+976 / -92` | 回归全绿但视觉纠正未过：发现 4 项 P0 + 2 项 P1 | 后端 807/807（含 2 项独立 CLI 检查）；前端 13 文件 74/74 |
| 20:47 → 21:05 | **Batch 2.2** `5502fc7` | 11 文件 `+830 / -192` | 视觉纠正/部分撤销达标，发现 4 项 P0 + 4 项 P1 | 后端 809/812（离线语音测试偶发外网超时）；前端 13 文件 74/74 |
| 21:55 → 23:17 | **Batch 2.3** `abcf774` | 13 文件 `+789 / -92` | 有条件通过：上轮反例多数闭环，发现 2 项 P0 + 5 项 P1（`test_gates.py` 10 项反例失败） | 后端 819/819（离线语音 13/13 零外网请求）；前端 13 文件 75/75 |
| 00:21 → 00:25 | **Batch 2.3.1** `7cfd5cb` | 9 文件 `+851 / -218` | 已完成修复、提交、推送 GitHub 与本机重打包安装（待第 6 轮独立复审） | 新增 `test_batch231_gates.py`（+239 行）与前端回归（+127 行） |

---

## 二、开发日志（按提交批次）

### 1. Batch 1 — `407d10d`（2026-12-23 17:32:13 +0800）
`fix(runtime,vision,ui): Batch 1 (Three Master Plans + ba00fc5 review P0-01..P2)`
- **改动规模**：13 文件，`+996 / -78`
- **核心改动**：
  - 落地三份主方案（Agent 与性能、Skill 与评估、视觉与 Studio）首批核心能力并修复 `ba00fc5` 复审 P0–P2 问题。
  - 完善 `evidence.py` 图像尺寸解析与严格对比、统一工具参数 Schema（`tools.py`），加固 `delivery.py` / `loop.py` / `project.py` / `transactions.py` / `app.py`。
  - 新增 `backend/tests/test_batch1_three_plans.py`（+535 行）与前端 `SelectiveUndo.batchc1.test.tsx`（+61 行）。

### 2. Batch 2 — `29172ee`（2026-12-23 19:12:22 +0800）
`feat(batch2): V1 frame binding, V3 read-only resolve & disambiguation, G4 read_many, S2/S3 skill contract, V4 local highlight`
- **改动规模**：17 文件，`+1,482 / -42`
- **核心改动**：
  - 实现 V1 帧绑定、V3 只读 `scene.resolve` 与同名实例消歧、G4 `project.read_many` 批读、S2/S3 Skill 契约及 V4 本地视口高亮。
  - 核心修改：`viewport_stream.py`（+203）、`scene.py`（+122）、`scene_luau.py`（+107）、`project.py`（+122）、`LiveStudioViewport.tsx`（+182）。
  - 新增 `backend/tests/test_batch2_vision_and_reads.py`（+394 行）与 `frontend/src/components/__tests__/LiveStudioViewport.batch2.test.tsx`（+209 行）。

### 3. Batch 2.1 — `01804a3`（2026-12-23 19:46:57 +0800）
`fix(batch2.1): remediate P0/P1 audit findings across scene resolve, readonly viewport highlight, partial undo persistence, and paged reads`
- **改动规模**：15 文件，`+976 / -92`
- **核心改动**：
  - 修复显式 `scope=null` 扩大撤销缺口、停流重连复用旧 JPEG 帧（过期 `pick` 与 `freeze` 统一 409）、`project.read_many` 批读游标截断丢字符、Skill 异常游标类型（`false`/`[]`/`{}`/`0`）与展示后缀混入正文。
  - 将工作台默认点选切为只读解析；补齐 `test_wave2_roles_sandbox_ui.py` 的 `is_worker` 参数适配，后端回归达到 807/807 全绿。

### 4. Batch 2.2 — `5502fc7`（2026-12-23 20:47:59 +0800）
`fix(agent): Batch 2.2 AI-native visual assessment, user highlight correction loop, scoped observation identity, and unified camera drift`
- **改动规模**：11 文件，`+830 / -192`
- **核心改动**：
  - 打通「用户改选 → 主循环下一次模型请求」链路，并统一 `scene.py` 与 `viewport_stream.py` 的实例 ID 及相机漂移校验。
  - 删除视觉判断的否定关键词匹配，转向结构化 `visualAssessment`；补齐 `journal.py` 中 `operationReceipt.recoveries` 的部分撤销持久化。
  - 修复子图中心反算 `KeyError('u')`，调整 `LiveStudioViewport.tsx` 适配生产候选字段。

### 5. Batch 2.3 — `abcf774`（2026-12-23 21:55:30 +0800）
`fix(batch2.3): enforce AI-native execution reliability and user control`
- **改动规模**：13 文件，`+789 / -92`
- **核心改动**：
  - `transactions.py` 写锁内增加目标版本二次复核，等写锁期间改选返回 `TARGET_CHANGED` 且零写入。
  - `voice_realtime.py` 移除纯 Live 转写分片直接触发 `stop`/`reject` 的本地抢跑，并完成离线语音测试网络隔离（13/13 零外部请求）。
  - 收紧显式 `observationId` 作用域与停流清空旧高亮；修复只读 `partial` 直接终止主循环，改为将可用片段和错误传回模型继续决策；缺 `visualAssessment` 时严格标记 `unconfirmed`。
  - 新增 `backend/tests/test_batch23_ai_native_control.py`（+502 行）。

### 6. Batch 2.3.1 — `7cfd5cb`（2026-12-24 00:21:21 +0800）
`fix(batch2.3.1): idempotent highlight versioning, stale pick guard, strict observation/instanceId binding, and multi-turn visual reset`
- **改动规模**：9 文件，`+851 / -218`
- **核心改动**：
  - `viewport_stream.py` 与 `LiveStudioViewport.tsx`：引入点选请求序号/代次门控，防止迟到的 `pick_ack` 覆盖最新目标或将旧代次相机带入新代次；实现无目标时重复清空幂等，避免空清除反复递增版本导致模型答复被丢弃；补全候选列表独立高亮框并禁止失效 ID 回落同名兄弟；统一相机时间基准并在 `frame_meta` 传出。
  - `voice_realtime.py`：移除混合语音模式（`fusion_auto`/`local_hybrid`）句尾触发休眠的抢跑分支。
  - `scene.py`：使用 `targetRef` 时先严格校验显式 `observationId` 存在性与作用域。
  - `loop.py`：修复同轮连续评估两张图时旧图 `visualAssessment` 残留到新图回执的问题。
  - 新增 `backend/tests/test_batch231_gates.py`（+239 行）及前端回归测试（+127 行）。
- **交付动作**：本地提交 `7cfd5cb`（排除未追踪 `node_modules/`）→ 推送 `5502fc7..7cfd5cb` 至 `github/main` → 编译前端（`tsc --noEmit && vite build`，1.36s）并重打包 `dist/GameCraft.app` → 同步安装 `/Applications/GameCraft.app` 并通过 `codesign --verify --deep --strict` 校验（本地 `.dmg` 因 `hdiutil: create failed - 设备未配置` 跳过，不影响 `.app` 使用）。

---

## 三、独立审计日志（5 轮复审发现与闭环追踪）

### 第 1 轮：`407d10d` 本机复审（2026-12-23 18:00）
- **报告路径**：`/Users/yanjinghou/Documents/Codex/2026-12-19/qin/outputs/GameCraft-407d10d-本机复审/本机复审.md`
- **结论**：暂缓作为下一版分发。

| 级别 | 审计发现 | 闭环状态 |
| --- | --- | --- |
| P0 | 已安装 Mac 包后端为 `407d10d`，前端 28 文件却混装 `26103b2` 旧 `dist`，缺少逐项撤销 UI | 已在 Batch 2 重打包校验排除 |
| P0 | 显式传 `scope: null` 且省略 `operationId` 仍会扩大为整轮撤销 | Batch 2.1 修复并复验通过 |
| P1 | 部分撤销后重开 SQLite，`operationReceipt` 仍将已撤项标为可撤 | Batch 2.2 补齐 `recoveries` 闭环 |
| P1 | 视觉测试适配器返回“没查看/看不见”仍报 `visualReviewed=true` | Batch 2.2/2.3 改为结构化 `visualAssessment` 闭环 |
| P1 | 视觉链未闭合（缺 `scene.resolve` 与实测相机） | Batch 2–2.3 逐步接入 |
| P1 | `test_wave2_roles_sandbox_ui.py` 替身不接收 `is_worker=True` 导致全量失败 | Batch 2.1 修复并全绿 |
| P2 | Skill 游标把 `false`/`[]`/`{}` 当首页，且展示后缀混入正文 | Batch 2.1 修复并全量 386 页复验通过 |

### 第 2 轮：`29172ee` Batch 2 复审（2026-12-23 19:27）
- **报告路径**：`/Users/yanjinghou/Documents/Codex/2026-12-19/qin/outputs/GameCraft-29172ee-Batch2复审/复审与修复任务.md`
- **结论**：部分通过（真实 `GameCraft-QA-0103.rbxlx` Edit 模式 872×440 视口 88×52 RayGrid 识别 64 候选 / 46 遮罩，三对同名松树 `_10`/`_11`/`_12` 均成功区分），暂缓开放视觉自动写入。

| 级别 | 审计发现 | 闭环状态 |
| --- | --- | --- |
| P0-1 | 观察结果与目标身份未统一：同帧框选后立即按编号取回报 `CANDIDATE_NOT_FOUND` | Batch 2.1 修复并复验通过 |
| P0-2 | 工作台点选仍调用 `Selection:Set` 且本地候选切标签不改框、不回流 Agent | Batch 2.1 切只读点选，Batch 2.2 打通改选回流 |
| P0-3 | 停流重连复用旧 JPEG 帧（新代次新时间戳），过期 `pick` 返回 HTTP 200 | Batch 2.1 修复（重连发新帧，过期统一 409） |
| P0-4 | 显式 `scope: null` 撤销缺口与重开回执残留未关闭 | Batch 2.1/2.2 闭环 |
| P1-1 | `project.read_many` 批读在游标计算后二次裁剪导致丢字符 | Batch 2.1 修复，10000/20000 双引号复原通过 |
| P1-2 | 视觉回执误报、Worker 替身与 Skill 异常游标收尾 | Batch 2.1/2.2/2.3 闭环 |

### 第 3 轮：`01804a3` Batch 2.1 复审（2026-12-23 19:54）
- **报告路径**：`/Users/yanjinghou/Documents/Codex/2026-12-19/qin/outputs/GameCraft-01804a3-Batch2.1复审/复审与修复任务.md`
- **结论**：自动化回归全绿（807/807），但视觉目标纠正未通过验收。

| 级别 | 审计发现 | 闭环状态 |
| --- | --- | --- |
| P0-1 | 模型等待期间从左树改选右树，第二次模型请求中仍无任何点击 ID 或路径 | Batch 2.2 修复并复验通过 |
| P0-2 | 候选串帧跨代、路径回退命中左树、`scene_luau` 与 `viewport_stream` 实例 ID 不统一 | Batch 2.2/2.3 收紧 |
| P0-3 | 子图中心反算触发 `KeyError('u')`，Agent 与点选相机漂移判定不一致 | Batch 2.2 修复并复验通过 |
| P0-4 | 生产候选缺少 `instanceId`/框，按 `Escape` 发往后端的清除消息数为 0 | Batch 2.2/2.3 修复主体，独立框在 Batch 2.3.1 补齐 |
| P1-5 | 部分撤销后重开，`operationReceipt.recoveries` 仍列两项为可撤 | Batch 2.2 修复并复验通过 |
| P1-6 | 视觉否定关键词匹配导致双向误判（“看不到树根”被误判未看图） | Batch 2.2 删除关键词、改结构化评估 |

### 第 4 轮：`5502fc7` Batch 2.2 复审（2026-12-23 21:05）
- **报告路径**：`/Users/yanjinghou/Documents/Codex/2026-12-19/qin/outputs/GameCraft-5502fc7-Batch2.2复审/复审与修复任务.md`
- **结论**：按 M3 后期内测管理；同名直接点选、在途改选、子图反算和部分撤销持久化达标，但用户改口/改选后仍可能执行旧意图。

| 级别 | 审计发现 | 闭环状态 |
| --- | --- | --- |
| P0-1 | 等写锁期间改选右树，释放锁后旧写入 `left.txt` 依然落地 | Batch 2.3 写锁内复核版本，复验零写入 |
| P0-2 | 纯 Live 语音转写分片“不要停止”“先别取消”触发 `stop` 或直接 `reject` 待审批项 | Batch 2.3 移除抢跑，复验通过 |
| P0-3 | 显式 `observationId` 不存在或跨观察仍能成功解析，停流后残留旧高亮 | Batch 2.3 修复主体（`targetRef` 组合延至 2.3.1） |
| P0-4 | 模型未返回 `visualAssessment` 时仍标 `visualReviewed=true`（`assumed_from_response`） | Batch 2.3 改为 `unconfirmed` 并复验通过 |
| P1-1 | 同名候选列表同步请求无独立框、`Escape` 零清除消息 | Batch 2.3 区分 ID，Batch 2.3.1 补独立框 |
| P1-2 | 只读 `project.read_many`/`skills.read` 部分成功时直接终止主循环且回复为空 | Batch 2.3 修复并复验通过 |
| P1-3 | 真实首帧为 `image_only` 却签发目标引用，相机新鲜度不足 | Batch 2.3 收紧至 0.35s，Batch 2.3.1 统一时间基准 |
| P1-4 | 离线语音测试在 `evaluate_ambient_gate` 发出 3 次真实 HTTP 请求导致超时 | Batch 2.3 彻底隔离，13/13 零外网请求通过 |

### 第 5 轮：`abcf774` Batch 2.3 复审（2026-12-23 23:17）
- **报告路径**：`/Users/yanjinghou/Documents/Codex/2026-12-19/qin/outputs/GameCraft-abcf774-Batch2.3复审/独立复审与修复任务.md`
- **结论**：有条件通过（后端 819/819、前端 75/75、离线语音 13/13 零外网请求，上轮直接反例多数通过）；放开视觉自动写入前需修复 `test_gates.py` 暴露的 10 项反例断言。

| 级别 | 审计发现 | 闭环状态 |
| --- | --- | --- |
| P0-1 | 迟到的点选结果覆盖最新目标，停流后还会把第 1 代相机带入第 2 代 | 已在 `7cfd5cb`（Batch 2.3.1）修复，待独立复审 |
| P0-2 | 无目标时重复清空反复递增版本，压力测试触发 16 次模型请求并 `blocked`、回复为空 | 已在 `7cfd5cb` 修复，待独立复审 |
| P1-1 | 混合语音模式（`fusion_auto`/`local_hybrid`）仍按句尾触发 `sleep_triggered` | 已在 `7cfd5cb` 修复，待独立复审 |
| P1-2 | 直接传 `targetRef` 时跳过显式 `observationId` 存在性与作用域校验 | 已在 `7cfd5cb` 修复，待独立复审 |
| P1-3 | 候选列表虽能区分同名 ID 但缺独立高亮框，失效 ID 同步/聚焦存在路径回退风险 | 已在 `7cfd5cb` 修复，待独立复审 |
| P1-4 | `cameraCapturedAt`（单调钟）与 `capturedAt`（墙上时间）基准不统一且 `frame_meta` 未下发 | 已在 `7cfd5cb` 修复，待独立复审 |
| P1-5 | 同轮连续评估两张图时，旧图 `visualAssessment` 残留在新图回执中 | 已在 `7cfd5cb` 修复，待独立复审 |

---

## 四、当前验证边界与下一步建议

### 已验证
- `abcf774` 之前全量 819 项后端测试、75 项前端 Vitest、离线语音 13/13 零外网请求隔离。
- 真实 Roblox Studio（`GameCraft-QA-0103.rbxlx` Edit 模式）只读视口流、88×52 RayGrid 与同名松树底层实例区分。
- 最新提交 `7cfd5cb` 已推送至 `github/main`，并同步重打包安装至 `/Applications/GameCraft.app`（签名校验通过，无旧版 PID 残留）。

### 尚未验证
- `7cfd5cb`（Batch 2.3.1）尚未经过独立只读复审与 `test_gates.py` 独立复测。
- 今晚 5 轮复审均未接入真实在线多模态模型、真实麦克风与 Live 音频，未在真实 Studio 工程执行写入/改色/复拍/撤销端到端联调，也未核验 Windows 包与 macOS DMG。

### 下一步验收建议
1. 对 `7cfd5cb` 跑一次精简独立复审，确认第 5 轮的 2 项 P0 + 5 项 P1 全部闭环。
2. 直接启动新版 `/Applications/GameCraft.app`，在隔离 QA 工程接入真实多模态模型与纯 Live 语音，完成核心用户旅程验收：
   - **视觉改选与撤销**：「先改左树 → 等待期间改选右树 → 只改右树树冠 → 同机位复拍 → 单步撤销」。
   - **语音控制边界**：「不要停止，继续把树做完」不误停、「把角色设为待机」不触发助手休眠，以及明确要求停止时精准停止。
