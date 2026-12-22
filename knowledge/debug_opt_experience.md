# GameCraft · 排查修复、防外挂与专项性能优化规范

> 专用于 Bug 定位、报错排查、卡顿掉帧治理、安全漏洞修复与专项回归质检。核心原则：**先抓证据再动手，最小侵入不动无关系统，修完必做回归验证**。

## 1. 排查与修复铁律（禁止盲猜乱改）
1. **证据先行**：动手改任何一行代码或场景前，必须先获取真实报错堆栈、控制台日志、离线静态体检（`qa_check_scripts`）或量化审计（`studio_audit_scene` / `studio_evidence_packet` / `qa_check_model`），锁死单一根因；
2. **最小侵入边界**：只修改与当前根因直接相关的函数、属性或资产，**严禁顺手重构无关模块、改写既有命名或挪动未提及的已完成场景**；
3. **不掩盖报错**：禁止用空 `pcall(function() ... end)` 静默吞掉运行期异常来“假装修复”，必须修复真正的空值、类型、时序或权限根因。

## 2. 帧率、物理与内存性能红线
- **严禁每帧分配与遍历风暴**：
  - 严禁在 `RunService.RenderStepped / Heartbeat / Stepped` 内每帧执行 `Instance.new`、`workspace:GetDescendants()`、整表深拷贝或无节流的全图射线检测；
  - 高频子弹、伤害飘字、受击粒子、脚步尘土必须走**对象池复用**并定时清理，严禁只建不毁导致内存持续攀升；
- **物理与碰撞瘦身**：
  - 一切纯装饰草丛、碎石、壁画、远景建筑、特效挂载件必须统一关闭 **`CanCollide = false`、`CanQuery = false`、`CanTouch = false`**，大幅削减物理宽相与射线查询开销；
  - 复杂模型优先用简模碰撞盒替代高面精确碰撞；
- **大地图与流式加载（StreamingEnabled）**：
  - 启用 `StreamingEnabled` 时，客户端脚本访问远端对象必须安全等待或监听加载（`WaitForChild` 必带合理超时或 `CollectionService` 标签监听），严禁假设全图实例首帧就已存在于客户端内存中；
- **渲染与资产预算**：
  - 重复树木、路灯、石柱坚持模板克隆/实例化复用；贴图严守平台上限（Roblox `≤1024px`），非核心道具面数压至 `≤3,000` 面；定位性能瓶颈时优先借助 Studio MicroProfiler 找耗时尖峰再开刀。

## 3. 回归验收闭环
- 代码 Bug / 安全修复：必跑 **`qa_check_scripts`**（0 Error）+ 对应 **`qa_check_security` / `qa_check_ui` / `studio_verify_gameplay`**（0 运行报错、0 新增警告）；
- 3D 资产 / 场景修复：必跑 **`qa_check_model(deep_audit=True)`** 或 **`studio_evidence_packet`** 核验原缺陷清零且无次生回归。
