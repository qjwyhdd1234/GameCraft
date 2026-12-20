# GameCraft 专项 Skill 知识库评估、路由修复与全量升级纪要

- **日期**：2026-12-20
- **项目路径**：`/Users/yanjinghou/Downloads/dreamcraft-studio`
- **运行环境**：macOS Apple Silicon（arm64），Python 虚拟环境 `.venv-mac/bin/python`
- **核心目标**：完成 7 大领域 51 个专项 Skill 的质量评估与实机路由诊断，修复两项高频路由缺陷，为早期缺少代码模板的 14 个 Skill 补齐可运行黄金代码与 Roblox 官方文档出处，并通过全套回归测试与 `GameCraft.app` 重打包验收。

## 1. 对话推进脉络与阶段成果

1. **Part 7 音频集群交付与 7 大集群里程碑盘点**
   - 完成 `knowledge/audio/` 6 个专项 Skill（含 83 条核验人类开发者一手出处 URL）并归档。
   - 按要求完整输出 Part 7 全部 83 条真实核验 URL。
2. **全库 51 个 Skill 质量回顾与实机路由诊断**
   - 对现有 7 大集群 51 个 Skill（评估前 495 条 URL、585.6 KB）执行磁盘结构审计与 10 组真实开发 Prompt 路由实测。
   - 发现两类可立即收益的改进点：
     - **路由缺陷 A**：口语化角色+武器指令（如「帮我做一个赛博朋克女角色和一把能量刀」）未命中角色/武器词表，被误分流至 `gameplay_system`。
     - **路由缺陷 B**：跨集群汇总时，0 命中的默认兜底项（如 `gameplay:multiplayer_server_authority_anticheat`）会在纯音频等非玩法回合挤占 `max_total=3` 的 1 个挂载槽位。
     - **内容短板**：早期编写的 14 个 Skill（`modeling` 4 个、`lighting_atmosphere` 4 个、`level_design` 6 个）缺少可直接落地的黄金代码片段，且 `modeling` 部分文件缺少 Roblox Studio 导入/网格/碰撞/`SurfaceAppearance` 官方文档核验引用。
3. **执行升级方案（路由修复 + 14 个 Skill 补全 + 回归测试 + 打包）**
   - 全部落地、通过 11 套核心测试（73 个用例）并完成 `dist/GameCraft.app` 重新构建与签名校验。

## 2. 路由修复详情（`backend/gas/agent/domain_workflows.py`）

### 2.1 修复点
- **扩展口语化角色与武器触发词**：扩充 `_CHAR_OUTFIT_RE`、`_HUMANOID_OUTFIT_RE`、`_WEAPON_GEAR_RE`、`_SCENE_PROP_RE` 以及 `MODELING_SUBTOPIC_SKILLS["weapons_gear"]`，覆盖 `女角色 / 男角色 / 主角 / 英雄角色 / 角色设计 / npc角色 / 赛博朋克角色 / 机甲少女 / 少女 / 少年 / 武士 / 法师 / 刺客 / 战士` 与 `能量刀 / 能量剑 / 光剑 / 太刀 / 武士刀 / 长刀 / 战刀 / 狙击枪 / katana / lightsaber / energy blade / blaster`。
- **修复 0 命中兜底项挤占槽位**：在 `select_turn_subtopic_skills()` 中增加过滤逻辑——只要任意集群存在显式关键词命中（`hits > 0`），自动丢弃所有 0 命中默认兜底项；同时向 `resolve_audio_subtopics()` 传入 `max_skills=max_total`，确保纯三主题音频指令可完整挂载 3 个音频 Skill。

### 2.2 修复前后路由对比

| 真实测试指令 | 修复前行为 | 修复后行为 |
| :--- | :--- | :--- |
| `帮我做一个赛博朋克女角色和一把能量刀` | 误判为 `gameplay_system`，仅挂 0 命中兜底项 | 精准路由至 `character_outfit / humanoid_outfit`，挂载 `modeling:humanoid_characters_outfits` + `modeling:weapons_gear` |
| `搭建游戏音频总线、战斗打击分层音效和室内外低通遮挡混响` | `gameplay:multiplayer_server_authority_anticheat`（0 命中）挤占 1 槽，音频仅挂 2 个 | 丢弃 0 命中兜底项，完整挂载全部 **3 个音频 Skill**（`audio_architecture_buses_loudness_mixing`、`combat_foley_sfx_layering_variation`、`spatial_3d_audio_attenuation_occlusion_reverb`） |

## 3. 14 个早期 Skill 黄金代码与官方出处升级

所有新增代码片段均严格放入各文件 `## 4. 当前阶段（S1–S3）避坑要点`（保证 S4/S5+ 自适应裁剪机制干净生效），新增 Roblox 规则均经官方文档核验并附于 `## 6. 人类开发者教学与实战来源`。

### 3.1 `knowledge/modeling/`（4 个文件）
- `creatures_monsters.md`：新增 Blender 封闭体/20k 面数审计与 Roblox FBX 导出脚本（`FBX_SCALE_UNITS`、`add_leaf_bones=False`）+ 官方规范出处。
- `modular_architecture.md`：新增 Blender `1-Segment Bevel -> Weighted Normal` 与底面居中原点脚本、`CollisionFidelity` 运行时只读警示 + 官方出处。
- `scene_props_mechanisms.md`：新增 Roblox 铰链箱盖 Tween Luau 模板、`SurfaceAppearance` Plugin Security / `EnvironmentSpecularScale=1` / glTF `_Node` 避坑 + 官方出处。
- `weapons_gear.md`：新增 Roblox 武器安全挂手 `equipWeaponToRightHand`（`Motor6D`、`CanCollide=false`、`Massless=true`）模板、20k 面数与金属反光规范 + 官方出处。

**本次新增核验的 Roblox Creator Hub 官方文档 URL**：
- [3D Modeling Specifications](https://create.roblox.com/docs/art/modeling/specifications)（单网格 ≤ 20,000 tris、watertight、无 N-gon）
- [Export Requirements](https://create.roblox.com/docs/art/modeling/export-requirements)（Blender FBX 导出 `FBX Unit Scale`、关闭 `Add Leaf Bones`）
- [3D Importer](https://create.roblox.com/docs/studio/importer)（`Scale Unit = Studs`、`Keep Zero Influence Bones = false`、glTF `_Node` 后缀）
- [CollisionFidelity Enum](https://create.roblox.com/docs/reference/engine/enums/CollisionFidelity) & [TriangleMeshPart](https://create.roblox.com/docs/reference/engine/classes/TriangleMeshPart)（`CollisionFidelity` 运行时只读）
- [SurfaceAppearance](https://create.roblox.com/docs/reference/engine/classes/SurfaceAppearance) & [SurfaceAppearance.MetalnessMap](https://create.roblox.com/docs/reference/engine/classes/SurfaceAppearance/MetalnessMap)（`Lighting.EnvironmentSpecularScale = 1` 与贴图属性安全级别）

### 3.2 `knowledge/lighting_atmosphere/`（4 个文件）
- `color_grading_post_processing_tonemapping.md`：补充 Roblox 线性 `ExposureCompensation` + `ColorGradingEffect` + 克制 `BloomEffect`/`ColorCorrectionEffect` Luau 模板。
- `lighting_performance_shadows_optimization.md`：补充 Roblox `SmallDecor` 批量关闭 `CastShadow` 与阴影 `PointLight.Range` 巡检 Luau 模板。
- `stylized_anime_lighting_cel_rim.md`：补充 Roblox 暖主光/冷阴影 + 遮挡 `Highlight` 轮廓描边 Luau 模板。
- `weather_fog_volumetrics_mood.md`：补充 Roblox `Atmosphere + Clouds + SunRaysEffect` 平滑天气过渡 Luau 模板。

### 3.3 `knowledge/level_design/`（6 个文件）
- `combat_arenas_stealth_encounters.md`：补充三档掩体高度校验（`HIGH ≥ 6.3` / `LOW 3.6–4.5` / `NOT_COVER ≤ 1.8`）+ 真实眼高 `targetY` 潜行视线 `Raycast` 模板。
- `dungeons_interiors_verticality.md`：补充分层 `targetY` 地面吸附射线 + 单向捷径门（`ShortcutUnlocked` 状态持久化）模板。
- `open_world_hubs_towns.md`：补充 40 秒 POI 视觉间距巡检（`535–715 studs`）+ 门前 `10.7 × 10.7 studs` AABB 净空校验模板。
- `platforming_obby_puzzles.md`：补充跳台公式可达性校验（理论极限 85% 安全阈值）+ 土狼时间（100ms）/ 跳跃预输入（80ms）起跳即时清零防二段跳模板。
- `spatial_flow_guiding_pacing.md`：补充出生点 `CFrame.lookAt` 锁定首个地标 + 眼高 `Sightline` 通视射线校验模板。
- `terrain_biomes_environment_storytelling.md`：补充 5 点射线贴地 + `≥40°` 陡坡过滤 + `15%` 嵌入式放置防悬空模板。

## 4. 全库最新量化盘点（升级后实测）

| 集群目录 | Skill 数量 | 代码模板覆盖率 | 核验 URL 数量 | 文件体积 |
| :--- | :--- | :--- | :--- | :--- |
| `modeling` | 12 | 12 / 12（100%） | 77 | 144.4 KB |
| `level_design` | 9 | 9 / 9（100%） | 59 | 108.1 KB |
| `lighting_atmosphere` | 6 | 6 / 6（100%） | 57 | 68.7 KB |
| `gameplay` | 6 | 6 / 6（100%） | 66 | 69.2 KB |
| `animation_vfx` | 6 | 6 / 6（100%） | 76 | 66.4 KB |
| `ui_hud` | 6 | 6 / 6（100%） | 87 | 66.4 KB |
| `audio` | 6 | 6 / 6（100%） | 83 | 79.4 KB |
| **合计** | **51** | **51 / 51（100%）** | **505** | **602.6 KB** |

## 5. 回归测试与 macOS 应用打包结果

- **新增回归用例**：在 `backend/tests/test_domain_workflows_v2.py` 追加 `test_17_colloquial_routing_zero_hit_fallback_and_full_code_coverage`，覆盖口语化角色+武器路由、纯三主题音频防 0 命中兜底挤占，以及 51/51 Skill 代码围栏全库断言。
- **11 套核心测试全量通过**：通过 `.venv-mac/bin/python -m unittest` 运行以下 11 套测试，共 **73 个用例 100% OK（0.478s）**：
  - `test_audio_subtopic_skills.py`
  - `test_ui_hud_subtopic_skills.py`
  - `test_animation_vfx_subtopic_skills.py`
  - `test_gameplay_subtopic_skills.py`
  - `test_lighting_atmosphere_subtopic_skills.py`
  - `test_level_design_subtopic_skills.py`
  - `test_modeling_subtopic_skills.py`
  - `test_domain_workflows_v2.py`
  - `test_model_strength_adaptation.py`
  - `test_macos_packaging.py`
  - `test_batch6_adaptive_m4.py`
- **应用包重打包与签名**：运行 `bash macos/build_mac_app.sh` 完成 `dist/GameCraft.app` 重建与本地 Ad-Hoc 代码签名；`codesign -v dist/GameCraft.app` 验证通过（`CODESIGN_OK`；沙盒环境下 `.dmg` 镜像步骤按预期跳过）。

## 6. 后续可选推进方向

1. **Part 8**：排查、性能优化与专项 QA 集群（`knowledge/debug_qa_opt/`，6 个 Skill）
2. **Part 9**：叙事、过场演出与镜头语言集群（`knowledge/narrative_cinematics/`，4–6 个 Skill）
3. **Part 10**：留存、商业化与 LiveOps 运营集群（`knowledge/liveops_monetization/`，4–6 个 Skill）
4. **产品功能开发**：启动暂存的「参数化树生成器 + 语音实时调参」或「非强制线性多入口创作流」设计与实现
