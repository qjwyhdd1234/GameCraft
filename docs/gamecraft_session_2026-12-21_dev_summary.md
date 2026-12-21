# GameCraft 开发纪要与思想碰撞沉淀（2026-12-21）

- **仓库**：`/Users/yanjinghou/Downloads/dreamcraft-studio`（远端 `github`：`https://github.com/qjwyhdd1234/GameCraft.git`）
- **分支与已推送区间**：`main` 已推进至 `9c88ec3`（含 `46cbc40`、`d27611f`、`9c88ec3`），`github` 远端与本地 `v0.10.7` 标签已对齐 `9c88ec3`
- **当前本机状态（v0.10.7）**：已提交推送并完成全身体检闭环与 `test_04` 本地 TCP 鉴权复核（45/45 全通过）
- **桌面端打包状态**：`dist/GameCraft.app` 已按 `9c88ec3` 重打包并同步至 `/Applications/GameCraft.app`（`0.10.7`，`Dec 22 00:08:55`），通过 `codesign --verify --deep --strict` 与二进制一致性校验

---

## 一、开发主线总览

围绕 **v0.10.3 ~ v0.10.5 审计闭环**、**建模工作台 Phase 1/2 演进**、**Intent Resolution Engine（意图解析引擎）全链路落地**，以及 **v0.10.6 复审后的 v0.10.7 两批深度修补（防假完成、统一保护约束与终态核验）** 四个阶段连续推进，同步沉淀了关于产品哲学、AI 动作工作台、知识库蒸馏、自主蜂群协作以及「AI 创作是否算劳动」的核心思想碰撞。

---

## 二、分阶段开发记录

### 阶段 1：v0.10.3 ~ v0.10.5 审计修补与实机撤销闭环

1. **v0.10.3 树到实机全链路审计修补（`5595520`）**
   - 集中解决 14 项审计发现（2 P0、10 P1、2 P2），覆盖 `map_editor.py`、`procedural_tree.py`、`creation_flow.py`、`asset_vfx_workbench.py`、`studio_bridge.py`、`updater.py` 与 `CreatorWorkbenchPane.tsx`。
   - 补齐回归测试 `backend/tests/test_audit_47bb63a_fixes.py`。

2. **v0.10.4 复审 13 项问题修补与前端 Vitest 测试基建（`f2b3f74`）**
   - 修复复审发现的 13 项问题（3 P0、8 P1、2 P2），新增后端基线回归 `backend/tests/test_audit_5595520_baseline.py`。
   - 引入前端 `vitest.config.ts` 与 `CreatorWorkbenchPane.audit5595520.test.tsx`，建立前端自动化 UI 回归能力。

3. **v0.10.5 复审 12 项修补与 CI 构建同步（`28b352c`）**
   - 解决 `f2b3f74` 复审的全部 12 项问题，同步更新 `.github/workflows/build-macos.yml`、`.github/workflows/release.yml` 与 `version.json`，新增 `backend/tests/test_audit_f2b3f74_v0105.py`。

4. **RLE 地形体素快照撤销与实机 Luau/写回修补（`0c4082b`）**
   - 在 `backend/gas/engines/map_editor.py` 实现真实 RLE 地形体素快照撤销（`voxelSnapshot`）。
   - 修复自审阶段定位的实机 Studio Luau 协议与写回地面基准/旋转问题，同步更新 `asset_vfx_workbench.py` 与前后端回归测试。

---

### 阶段 2：建模工作台 Phase 1/2 与实时语音上下文路由

1. **建模工作台 Phase 1（`5ff5e38`）**
   - 在 `CreatorWorkbenchPane.tsx` 与 `RenderStage3D.tsx` 落地单部件属性直接编辑、Wedge 楔形几何体支持、相机自动居中适配（Auto-Fit）、建模操作 Undo/Redo 撤销栈以及 VFX Socket 挂点编辑器。
   - 新增前端测试 `frontend/src/components/__tests__/CreatorWorkbenchPane.modeling.test.tsx`。

2. **建模工作台 Phase 2（`58a050c`）**
   - 接入 3D `TransformControls` Gizmo 拖拽变换并打通撤销栈。
   - 新增 `frontend/src/components/parametricProps.ts`，提供 5 套参数化非树道具预设与一键配色板。

3. **实时工作台上下文与轻量语音意图路由（`54f5295`）**
   - 打通前端当前工作台状态（激活编辑器、选中部件等）向语音引擎的实时同步。
   - 升级 `backend/gas/engines/voice_navigation.py` 轻量意图路由，并新增 `backend/tests/test_voice_modeling_routing.py`。

---

### 阶段 3：Intent Resolution Engine 全链路落地与冒烟复核

1. **后端确定性意图解析引擎（`8941a1a`）**
   - 新增 `backend/gas/engines/intent_resolution.py`（零额外 LLM 开销）：
     - 自动提取中英文保护约束（如「不要动 X」「保留 Y」）；
     - 检测与 M4 `mustPreserve` / 地图 `lockedObjects` 的硬约束冲突；
     - 输出 6 类执行策略：`confirm_constraint_conflict`、`confirm_high_risk`、`execute_local_preview`、`clarify_target`、`execute_preview_with_assumption`、`execute_with_checkpoint`。
   - 接入 `backend/gas/app.py`（新增 `POST /api/intent/resolve` 及聊天/WS 管线集成）与 `backend/gas/engines/voice_adapter.py`，新增 `backend/tests/test_intent_resolution.py`。

2. **前端轻提示条 UI 接入（`d68c242`）**
   - 新增可复用组件 `frontend/src/components/IntentResolutionBanner.tsx` 及 `IntentResolutionBanner.test.tsx`。
   - 接入 `ChatPane.tsx`、`DynamicIsland.tsx` 与 `App.tsx`，消费 `intent_resolution`、`voice_intent_resolution` 及审批卡 `intentResolution` 字段，展示策略提示与「一键撤回」入口。

3. **Orchestrator 动态回合注入（`23c1627`）**
   - 在 `backend/gas/engines/intent_resolution.py` 实现 `build_intent_turn_block`。
   - 在 `backend/gas/agent/orchestrator.py`（`run_turn` / `_run_turn_inner`）通过 `dynamic_turn_blocks` 动态注入本轮意图决策块，保持静态 `active_system_prompt` 不变以保留 KV-cache；常规明确编辑返回空块，零额外提示词开销。
   - 打通 `app.py`（HTTP + WS）与 `voice_adapter.py`（`_launch_async_job`）全路径透传。

4. **全局一键撤回直通工作台撤销栈（`17f6a05`）**
   - 在 `CreatorWorkbenchPane.tsx` 注册 `window` 级 `gamecraft-workbench-undo` 监听，按 4 级优先级执行：
     1. 激活的 AI 预览草稿（`undoDraft.restore()`）；
     2. 建模标签页 `modelUndoStack`（`undoModelEdit()`）；
     3. 地图标签页已提交批次（`POST /api/map-editor/undo`）或地形笔刷（`POST /api/map-editor/terrain/undo`）；
     4. 跨标签页建模栈兜底 / 全栈为空时温和提示。

5. **端到端冒烟复核与 2 处边界修补（`9a0c86d`）**
   - **高风险操作聊天通道护栏补齐**：在 `format_resolution_guidance` 与 `build_intent_turn_block` 中补充 `confirm_high_risk` 分支，对齐聊天与语音通道护栏。
   - **中文增量微调动词补全**：在 `_MUTATE_VERB_RE` 补齐 `调大/调小/调高/调低/调亮/调暗/变大/变小/变高/变低/变亮/变暗/改大/改小/改高/改低/改亮/改暗/加宽/加高/缩短/拉长`，修复无选中对象时「把这个调大一点」绕过 `clarify_target` 的漏判。

---

### 阶段 4：v0.10.6（`46cbc40`）复审、v0.10.7 全身体检闭环与发布（`d27611f` / `9c88ec3`）

Codex 对 `0.10.6`（`46cbc40`）完成真实安装版前后端联调复审后（471/471 后端基础回归全过，但在真实交互中复现了语音假完成、保护约束绕过、复合指令丢后半句、高风险快捷指令未等待确认、旧检查点未二次确认、M4 冲突字段不一致等问题），随即推进了 **v0.10.7 Batch 1（`#01`–`#08`）与 Batch 2（`#09`–`#16`）** 全部修补：

1. **Batch 1（`#01`–`#08`）与基础加固**
   - 检查点递归备份与失败诚实回执；
   - 建模 6 字段漂移保护与 Studio 绑定一致性；
   - 自动回滚终态核验（不仅看返回码，还核对恢复后的实际数据）；
   - 地图单调操作序号（修复连续撤销重复请求同一操作或误选更早批次）。

2. **Batch 2（`#09`–`#16`）核心代码改动**
   - **语音防假完成与统一任务通道**（`backend/gas/engines/voice_navigation.py`、`voice_adapter.py`、`frontend/src/App.tsx`、`CreatorWorkbenchPane.tsx`）：
     - 新增 `_LOCAL_COMPOUND_OR_CONSTRAINT` 正则及句尾标点剥离，使复合指令（如「加个方块，然后把它改红色」）、带保护约束或高风险指令绕开本地单步快捷路径，进入完整任务规划；保留单步操作（如「镜像部件。」）的响应速度。
     - `_run_deterministic_stage_job` 在执行 `model_mirror_part` / `model_duplicate_part` 前检查选区，未选中时返回 `needs_clarification`（绝不假报 `done`）。
     - `_tool_dispatch` 将 `resolve_intent` 的高风险与约束冲突门禁前移到 `read_stage` **之前**，确保「清空整个场景，然后来个木屋」等指令正确进入 `awaiting_approval`。
     - `_tool_control_ui` 拦截 `VOICE_CONTENT_PREVIEW_ACTIONS`，强制内容修改走 `gamecraft_voice_dispatch` 后台任务通道。
     - `App.tsx` 增加 `workbenchActionRef`，`ui.workbench_action` 等待最多 `40 * 30ms` 获取 `CreatorWorkbenchPane` 的真实回执（`ok`、`mutated`、`needsClarification`、`spokenSummary`、`partCount`、`selectedPartName`），废弃硬编码 `{ ok: true }`；`_confirmed_ui` 同步校验 `needsClarification` 与 `mutated !== false`。
     - `CreatorWorkbenchPane.tsx` 增加 `localStageCmd` 兜底传递给 `RenderStage3D`。
   - **四编辑器统一保护约束与终态核验**（`backend/gas/agent/editor_tasks.py`）：
     - `_validate_values_constraints_before_apply` 统一覆盖 `preserve`、`forbid_modify`、`forbid_delete`；
     - `edit_stage` 对 `workbench`、`vfx`、`entity`、`map` 四个编辑器统一执行编译后终态与初始 `snapshot` 比对。
   - **M4 创意卡冲突契约对齐**（`frontend/src/components/CreatorWorkbenchPane.tsx`）：
     - `role="alert"` 冲突提示优先读取 `conflictsWithMustPreserve`（兜底 `conflicts` / `preservedConflicts`），展示 `impactSummary` 并渲染 `allowedDecisions` 操作按钮（`keep`→保留原设定、`update`→更新创意卡、`branch`→创建新分支）。
   - **旧检查点恢复二次确认**（`frontend/src/api.ts`、`WorkflowRunDrawer.tsx`、`App.tsx`）：
     - `restoreCheckpoint` 增加 `confirm_legacy?: boolean`；遇 `legacy_checkpoint_root_unverified` 时弹窗 `window.confirm`，用户确认后再携带 `confirm_legacy: true` 重试。

3. **全身体检闭环与 `d27611f` / `9c88ec3` 发布**
   - 针对 `GameCraft-0.10.7-全身体检报告.md` 给出的 2 项 P0 与 21 项 P1，`d27611f` 集中完成放行项收口（42 个文件，+6473 / -713）：
     - **P0 安全阻断清零**：全站 WebSocket `Origin` + 本地启动随机 Token 校验（拦截 CSWSH）、`/ws/events` 与 MCP 状态脱敏 secret URL、HTTP `Host` 白名单防 DNS Rebinding、收紧 CORS、`mask_for_ui` 对 API Key 脱敏。
     - **语音与跨通道门禁统一**：`voice_realtime.py` 将 7 个内容预览动作改派 `gamecraft_voice_dispatch`；`control_plane.py` `/api/control/command` 接入统一门禁；扩展高风险/复合句/四编辑器保护约束正则，`transfer_combo` 门禁前移。
     - **恢复、并发与越界防护**：检查点恢复失败返回 `409` 且前端校验 `res.ok`；`ConfigStore` 加 `RLock` 且未知项目 ID 返回 `None`；`AssetWorkbench`/`VfxWorkbench` 原子写 + `RLock`；补齐 `blender_runner` 路径穿越、`/api/workspace/search` 符号链接、`StudioBridge` `isError` 及 `map_editor` Luau 注入修复。
     - **工作台、Agent 与 CI**：M4 创意卡三按钮接入真实后端持久化；修复连发 `model_add_part` 闭包丢件与 `load_studio_target` 假 `ok:true`；补齐文件工具类型校验、截断/非对象 JSON 工具参数防错、`_execute_tool_batch` 无 `ok` 键判定；3 处 GitHub Actions CI 移除不存在的 `backend/requirements.txt`。
   - 新增 `backend/tests/test_audit_0107_p0_security.py`、`test_audit_0107_agent_ci.py`、`test_audit_0107_batch1.py`、`test_audit_0107_batch2.py`（共 45 项，含本地 TCP 鉴权 `test_04` 实测通过）及前端 `CreatorWorkbenchPane.audit0107.test.tsx`（前端 Vitest 合计 20/20）。
   - 紧随其后提交 `9c88ec3` 修复 Release Workflow 中的 Windows UTF-8 读取与 429 重试测试失败（`backend/gas/agent/models.py`、`backend/tests/test_batch_repair_regressions.py`），并将 `v0.10.7` 标签对齐至 `9c88ec3` 推送至 `github`。
   - 本机已按 `9c88ec3` 重打包 `dist/GameCraft.app` 并同步至 `/Applications/GameCraft.app` 通过签名与二进制校验；GitHub Actions `Run #14` 中 `build-windows-x64` 已成功产出 `release-windows-x64`（172 MB），`build-macos-arm64` 因托管 macOS arm64 Runner 容量受限排队 15m 超时，已通过重推 `v0.10.7` 标签重新触发双端构建发布。
   - 体检报告 B 组体验与架构债（`RenderStage3D` WebGL 生命周期拆分、建模写回字段级 diff 补丁、PBR 实机同步与 VFX 失败实机清理回滚、`model_strength.py` 跨档/反弹调优、技能路由 2 漏 1 误、3 处日志轮转与静默 `except` 清理、`EngineAdapter` 面向 Godot 契约解耦）留待 `0.10.8+` 推进。

---

## 三、验收与测试结果对比

| 检查项 | v0.10.5 (`9a0c86d`) | v0.10.6 复审 (`46cbc40`) | v0.10.7 最终发布（`9c88ec3`） |
| --- | --- | --- | --- |
| 后端全量回归 | 435/435（专项 93/93） | 471/471 ✅ | **485/485 ✅**（含路径补齐项） |
| v0.10.7 审计专项（4 份测试集） | — | 7/7 ✅ | **45/45 ✅**（含 `test_04` 本地 TCP 鉴权 0.754s 通过） |
| 前端 Vitest | 14/14 ✅ | 17/17 ✅ | **20/20 ✅**（4 个测试文件） |
| TypeScript + Vite 构建 | 0 报错 | 通过 ✅ | **0 报错**（1.76s） |
| Codex 约束复测脚本 `constraints.py` | — | 部分绕过 | **12/12 拦截 ✅**（`不变/不要动/别改` 覆盖四编辑器，`apply calls 0`） |
| Codex 语音复测脚本 `voice.py` | — | 4 场景假完成/绕过 | **已验证拦截 ✅**（复合/约束绕开快捷路径、高风险进 `awaiting_approval`、无选区镜像返回 `needs_clarification`、直调 `control_ui` 拒绝） |
| 完整界面导航测试 `navigation.cjs` | — | 失败 | 环境缺少全局 `playwright` 模块，未跑通 |
| macOS 本地应用打包与签名 | 通过 | 通过 | **通过 ✅**（按 `9c88ec3` 同步至 `/Applications/GameCraft.app` 并通过 `codesign`） |
| GitHub 远端推送与 CI | 已推送至 `9a0c86d` | 已推送 | **已推送 `9c88ec3` + 重推 `v0.10.7` 触发构建 ✅** |

---

## 四、已提交清单（`5595520` ~ `9c88ec3`）

| Commit | 时间（+0800） | 提交说明 | 变更规模 |
| --- | --- | --- | --- |
| `9c88ec3` | 2026-12-21 23:48 | `fix(ci): resolve Windows UTF-8 read & 429 retry test failure in release workflow` | 2 files, +26 / -9 |
| `d27611f` | 2026-12-21 23:40 | `release(v0.10.7): harden local HTTP/WS auth, multi-channel voice gates, recovery integrity, workbench/bridge fixes & CI` | 42 files, +6473 / -713 |
| `46cbc40` | 2026-12-21 20:43 | `fix(audit): v0.10.6 batch 2 — 4-editor preserve guards, deterministic voice jobs, version diagnostic, VFX status parity & knowledge routing` | — |
| `9a0c86d` | 2026-12-21 18:17 | `fix(intent): guard confirm_high_risk in orchestrator prompt block & expand Chinese incremental edit verbs` | 2 files, +28 / -2 |
| `17f6a05` | 2026-12-21 18:10 | `feat(workbench): wire global gamecraft-workbench-undo event to active editor undo stack` | 2 files, +72 / -1 |
| `23c1627` | 2026-12-21 17:25 | `feat(agent): inject Intent Resolution guidance into orchestrator turn context` | 5 files, +92 |
| `d68c242` | 2026-12-21 17:21 | `feat(ui): wire Intent Resolution banners into ChatPane and DynamicIsland` | 7 files, +509 / -23 |
| `8941a1a` | 2026-12-21 17:14 | `feat: add Intent Resolution Engine for voice and chat pipelines` | 4 files, +830 / -4 |
| `54f5295` | 2026-12-21 16:57 | `feat(modeling): wire live workbench context & lightweight voice intent routing` | 5 files, +321 / -27 |
| `58a050c` | 2026-12-21 16:45 | `feat(modeling): phase 2 3D TransformControls gizmo, 5 parametric prop presets, and one-click palettes` | 4 files, +491 / -7 |
| `5ff5e38` | 2026-12-21 16:38 | `feat(modeling): phase 1 direct part editing, wedge geometry, auto-fit camera, undo/redo, and socket editor` | 3 files, +518 / -12 |
| `0c4082b` | 2026-12-21 16:28 | `v0.10.5: add RLE terrain voxelSnapshot undo & fix live-Studio Luau/writeback bugs from self-audit` | 5 files, +388 / -55 |
| `28b352c` | 2026-12-21 16:05 | `v0.10.5: resolve all 12 findings from v0.10.4 (f2b3f74) re-audit` | 11 files, +813 / -87 |
| `f2b3f74` | 2026-12-21 15:35 | `v0.10.4: resolve all 13 re-audit findings (3 P0, 8 P1, 2 P2)` | 17 files, +1853 / -71 |
| `5595520` | 2026-12-21 14:25 | `fix(v0.10.3): resolve all 14 audit findings (2 P0, 10 P1, 2 P2) across tree-to-studio flow` | 13 files, +902 / -98 |

---

## 五、思想碰撞与产品哲学沉淀

### 1. 最高产品原则与「不确定性与确定性边界原则」

- **定位**：普通玩家的造梦工厂——「降低创造的门槛，永远不降低作品的质量标准」，绝不做批量制造电子垃圾的工具。
- **核心边界原则（2026-12-21 确立）**：「允许智能存在不确定性，尽可能让工程执行保持确定性」。
  - **错误分层**：工程安全错误（写错对象、跨工程误写、撤销破坏、虚假完成）**零容忍**；创意理解与决策偏差允许存在，通过低成本恢复与实时交互迭代化解。
  - **拒绝繁琐审批流**：用实时画面、空间选区、低成本试错（临时创作层、局部/语义撤销、实时打断、创作分支）替代反复追问技术参数。
- **十大长期原则**：
  1. 每个人都有创造游戏的权利；
  2. 用户只需拥有想法，技术细节逐步交给 AI；
  3. 永远保留创作者对作品的最终决定权（绝不覆盖用户手动修改）；
  4. 保护最初创意与作品辨识度（用创意卡防同质化，AI 具备温和提出异议的能力）；
  5. 降低门槛同时坚持 12 维品质标准（概念原型 → 可玩样板 → 完整作品 → 精修作品 → 发布候选）；
  6. AI 必须能质疑、实机验证、回读核对并改善结果（无实机证据不报成功）；
  7. 每一次创作与纠正沉淀为可复用能力（素材库 / 模块库 / 工具库 / 偏好记忆）；
  8. 所有重要成果可查看、可修改、可保存、可精确撤回与恢复；
  9. 持续接纳新模型、多引擎与新技术，允许淘汰过时工作流；
  10. 让用户把时间花在想象、体验与创造上。
- **三条独立进度轴**：
  - **产品里程碑**：M1 技术可行 → M2 可靠创作助手 → M3 一体化创作平台（共享实机 + 四工作区 + 统一素材库 + 第二引擎 Godot）→ M4 自主智能创作平台。
  - **Agent 五阶段**：1 会执行 → 2 会理解 → 3 会验证 → 4 会学习 → 5 会进化。
  - **自进化 8 级优先级**：保护用户项目/成果/决定权 > 理解并实现真实体验 > 提升作品质量 > 提升表达自由度 > 降低技术门槛 > 提效稳定 > 降本省额度 > 持续学习新模型/技术。
- **2026-12-21 资源分配建议**：工程可靠性与统一执行层 **30%**、建模编辑器实际创作能力 **35%**、意图/语音/上下文智能 **15%**、用户偏好与经验学习 **10%**、性能/测试/发布维护 **10%**。

### 2. AI 动作工作台架构纠偏与现实校验

基于源码 `5595520` 与实测 Windows 开发机（i5-12400F / RTX 2060 **6GB 显存** / Blender 5.2.2 LTS / Python 3.13.17）的关键结论：

- **双管线解耦（核心架构修正）**：严禁「静态模型 → 绑骨 → 动捕」串行耦合，改为两条独立可并行管线：
  1. 视频 → 人体姿态识别 → 动作解算与清洗 → 标准化动作资产（`MotionClip`）→ 动作库；
  2. 模型 → 已有骨骼识别/映射或快速绑骨与自动蒙皮（`RigAsset`）→ 变形检查 → 角色资产库；
  3. 「试穿动作」时通过 `BoneMap` 与 `MotionBinding` 重定向，并独立分层缓存（姿态 / 蒙皮 / 重定向）。
- **首版务实选型与排除**：
  - 默认动捕：**MediaPipe Pose Landmarker Lite (float16 v1, CPU)**（实测初始化 `0.608s`、首次推理 `21.28ms`、**中位 `8.58 ms/帧`**、P95 `11.07 ms/帧`、150/150 有效 33 关键点）。
  - 默认绑骨：**Blender 5.2.2 Automatic Weights**（标准双足 A/T 姿人形）。
  - 排除项：**SkinTokens**（官方需 ≥14GB 显存，6GB 显存不满足）、**GVHMR**（商用许可限制）、**FreeMoCap**（AGPL 需另评估）。
- **3 大必补「虚假完成」缺口**：
  1. 假绑骨：拆分为「骨架结构配置 / 层级校验 / 蒙皮权重 / 变形测试 / 引擎播放验证」5 状态；
  2. 假动态预览：需固定机位 + 真实关节角读回 + 目标实例与方向检查；
  3. 假发布：拆分为「本地已保存 / Studio 已试播 / 已发布 / 目标项目已验证播放」4 状态，首版走 Studio 临时副本 `KeyframeSequenceProvider` 试播 + `Animation Editor` 正式发布。
- **Token 控本**：提取、解算与绑骨全在本地执行，Agent 仅注册 1 个按需加载的 `motion_action` 工具；计划补充 4 份 Skill（`video_mocap_quality.md`、`humanoid_auto_rig.md`、`motion_retargeting.md`、`motion_validation.md`）。

### 3. 知识库蒸馏标准与 S1–S5 自适应引擎

- **必须源自真实人类开发者教材**：每份 Skill 动笔前需检索并精读 3–4 篇经成果检验的教程（如 80 Level、Polycount Wiki、GDC、Blender Studio 及「迷有事」等创作者视频），改写成适配 AI 的参数化/可量化经验。
- **统一 5+1 段式结构**（强制附第 6 节核验出处，目标 **Blender 5.2+**）：
  1. 全流程步骤（S5+ 自动折叠）
  2. 常青品质与审美标准
  3. 量化参数与反模式
  4. 当前阶段（S1–S3）避坑要点（S4/S5+ 自动裁剪）
  5. 专属实机验收红线（永不降级）
  6. 人类开发者教学与实战来源
- **面向未来模型质变的四档自适应调度**：`S1_S2`（10 步）、`S3`（14 步）、`S4`（16 步，裁第 4 节）、`S5_PLUS`（24 步，裁第 1 & 4 节 + 动态阶段折叠，纯靠实测零返工战绩解锁），覆盖 `code`/`spatial`/`visual`/`tool_use` 四维独立能力矩阵与秒级回落。

### 4. 自主蜂群协作模式（Swarm 默认策略）

- **默认自主派生子代理蜂群**的并行场景：多模块/多文件开发、测试与审计、教程蒸馏与调研、代码库排查与上下文隔离、多集/多段创作准备、多配置交叉验证。
- **保留主线程**的场景：强串行依赖、独占资源冲突与琐碎单步任务。

### 5. 关于「AI 提示词做游戏是否算劳动」的思辨要点

针对主播 ZQC 相关争议以及「马克思异化劳动 vs 自主创造」的讨论沉淀：

- **核心定位**：通过提示词与 AI 协作做游戏属于**脑力劳动**，核心价值在于构思、审美导向、结构判断、反复调试与最终决策。
- **针对常见反驳的回应框架**：
  - **「这只是在玩游戏 / 按规则娱乐」**：区分在既有规则内消费娱乐体验，与将个人意图转化为独立外部可运行产出的创造过程。
  - **「就像阿拉丁神灯许愿拥有无限资源」**：真正决定作品质量的不是执行成本趋零，而是约束条件下的取舍、迭代验证与「让作品变成你想要的那个东西」的持续控制。
  - **「和学习知识、中路对线思考没区别 / 只是搭积木」**：可反问——任何脑力活动是否都算劳动？建筑师、程序员、设计师使用成熟软件、引擎和现成组件进行创作，是否也只是在「搭积木」？

---

## 六、待确认与下一步可选方向

1. **确认 `v0.10.7` Release 双端附件落盘**：待重推 `v0.10.7` 触发的 GitHub Actions 构建完成后，核对 Release 页面已挂上 macOS 与 Windows 安装包（并在后续提交升级 CI 的 Node.js 24 兼容 Action 版本）。
2. **开启 `0.10.8` 体检 B 组体验与架构债收口**：拆分 `RenderStage3D` WebGL 生命周期、建模写回字段级 diff、PBR 实机同步与 VFX 失败清理、`model_strength.py` 调优、技能路由 2 漏 1 误与 `EngineAdapter` 解耦。
3. **启动 AI 动作工作台第 0–1 批**：落地真实短视频驱动标准人偶 + R15 三已知姿势桥接实验（P0）。
