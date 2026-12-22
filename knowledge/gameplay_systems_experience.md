# GameCraft · 核心玩法、服务端权威与联机安全规范

> 适用于战斗、背包、商店、任务、养成、存档、交互机关与一切客户端/服务端联机逻辑。目标：架构清晰、重生不坏、外挂打不穿、Playtest 零报错。

## 1. 服务端权威与防外挂红线（Server Authority）
- **永不信任客户端参数**：客户端只上报“操作意图”（如点击购买、挥砍方向），严禁让客户端直接提交金币增量、伤害值、暴击率、掉落物或无冷却坐标瞬移；
- **每个 Remote 入口必做 5 项防线**：
  1. 参数类型校验（`typeof(x) == "number"` / `Instance`）；
  2. 数值有限性与上下限校验（过滤 `NaN`（`x ~= x`）、`±math.huge`、负数或超大值）；
  3. 频率限制（每玩家节流/冷却表，防刷包 DoS）；
  4. 距离与状态/归属权校验（交互目标在合法半径内、玩家存活且拥有该道具/权限）；
  5. `RemoteFunction.OnServerInvoke` 非法参数第一时间返回 `false/nil`，严禁抛出未捕获异常或挂起协程。

## 2. 角色重生安全与内存生命周期
- **严禁缓存过期角色引用**：所有角色控制脚本必须监听 `player.CharacterAdded` / `CharacterRemoving`，严禁把死亡前的 `Humanoid`、`HumanoidRootPart` 或 `Animator` 存成全局永久引用；
- **事件与线程清理**：玩家离场（`PlayerRemoving`）或对象销毁时及时 `Disconnect()` 监听、清理玩家状态表与冷却表，杜绝长期运行内存泄漏。

## 3. 持久化存档规范（DataStore / Save）
- 全部读写（`GetAsync / SetAsync / UpdateAsync / IncrementAsync`）必须包裹 `pcall` + 有限次指数退避重试；
- 关键经济/背包数据优先用 **`UpdateAsync`** 原子合并且附带版本/会话锁防并发覆盖；
- 必须同时在 `PlayerRemoving` 与 `game:BindToClose` 双重触发保存（预留关服安全缓冲）。

## 4. 数据驱动、目录约定、客户端预测与敌人 AI
- **配置表数据驱动 + 实时热调接口（对接画布快调）**：武器伤害、冷却、移速、跳跃、商店价格、掉落权重、怪物属性必须统一抽成标准共享配置模块（如 `src/shared/Configs/<System>Config.luau`，带中文注释与建议区间），**严禁把核心平衡数值硬编码散落在逻辑脚本里**；运行时优先读取 `ReplicatedStorage.LiveTuning` 对应 `Attribute` 覆写值（无覆写则回退 Config 默认值），方便在画布实时滑块调参并回写代码。
- **标准目录与防无限等待**：遵循清晰分仓（服务端放 `ServerScriptService`，双端共享模块与 Remote 放 `ReplicatedStorage/Shared`，客户端控制器放 `StarterPlayer.StarterPlayerScripts`），跨脚本 `WaitForChild(name, timeout)` 必带明确名称与保护，杜绝路径乱放导致 `Infinite yield possible`；
- **客户端预测 + 服务端纠偏**：移动、出招动画与受击特效可在客户端即时播放保低延迟手感，但扣血、扣钱、判定与道具发放一律以服务端结算为准，冲突时平滑回滚纠偏；
- **敌人 / NPC AI 规范**：明确警戒/仇恨半径、最大追击距离与脱战自动回位、多人围攻仇恨切换、寻路受阻超时脱困机制；严禁在服务端对每个怪物开高频 `while true` 空转死循环（应事件驱动或按合理间隔批量 Tick）。

## 5. 代码质量与 Studio 热更避坑
- 严禁使用 `loadstring`、`getfenv`、`setfenv`；用 `task.wait / task.spawn / task.delay` 替代已废弃的全局 `wait / spawn / delay`；`ModuleScript` 必须有顶层 `return`；
- **Studio Edit 模式 `ModuleScript` 缓存陷阱**：热更 `ModuleScript` 后，Edit 模式验收脚本直接 `require(mod)` 仍读到旧缓存；必须用 `local tmp = mod:Clone(); local m = require(tmp); tmp:Destroy()` 绕过缓存。

## 6. 玩法开发三道必过门禁
1. **离线静态门禁**：改完 `.luau` 必调 `qa_check_scripts` 至 **0 Error**；
2. **防外挂压测**：涉及 Remote/经济/战斗逻辑必调 `qa_check_security`（静态 + Playtest 恶意包压测）至 **0 高危漏洞**；
3. **运行态实机验收**：必调 `studio_verify_gameplay` 启动真实 Playtest 跑通交互、核查控制台 **0 Runtime Error / 0 Infinite yield**。
