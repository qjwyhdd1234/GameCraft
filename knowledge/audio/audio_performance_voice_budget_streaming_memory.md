# GameCraft · 音频性能预算、复音上限、对象池与客户端防爆音（Audio Performance, Voice Budget, Pooling & Anti-Clipping）

> 适用场景：高并发战斗与多人混战音频性能优化、复音数限制与声音窃取（Voice Limiting & Stealing）、客户端本地播放与距离剔除、对象池防 GC、`ContentProvider:PreloadAsync` 按需预加载、资产权限防静默与 MicroProfiler `Sound` 尖刺排查。

## 1. 全流程步骤

1. **确立“服务端发轻量事件、客户端本地播音”架构**：
   - 严禁在服务端脚本里为高频战斗、脚步、子弹、拾取反复 `Instance.new("Sound"/"AudioPlayer")` 播放并复制给全服（造成无谓网络复制带宽与操作延迟）。
   - 服务端仅通过轻量 `RemoteEvent`（或 `UnreliableRemoteEvent`）下发 `{ soundKey, worldPos, pitchSeed }`，由各客户端在 `SoundService.RespectFilteringEnabled = true`（默认）下本地播音。
2. **实施三重前置拦截（距离剔除 + 同 ID 冷却防抖 + 并发复音上限）**：
   - **距离剔除（Distance Culling）**：客户端收到世界坐标音效后，先算 `(listenerPos - worldPos).Magnitude <= maxDist`，超距直接丢弃，连池槽都不占用。
   - **同 ID 重触发冷却（Cooldown / Debounce）**：同一 `assetId` 在极短时间内（如多发霰弹同时命中或连续碰撞事件）只允许触发 1 次（在代码调用端做短窗防抖，如 `0.04–0.06 s`），避免相位叠加引发刺耳梳状滤波与瞬间爆表。
   - **分类复音上限与窃取（Voice Budget & Stealing）**：参考 FMOD/Wwise 实战规则（开放世界常在 ~70 活跃/虚拟声道附近设自定义距离与优先级裁剪），为每类池设置固定上限（如爆炸池 6 槽、普攻池 8 槽、脚步池 8 槽），槽满时按 `Quietest / Furthest / Oldest` 策略窃取最弱或最远槽位，绝不抢占高优先级语音与危险预警。
3. **预分配客户端对象池 + 禁用 `PlayOnRemove`**：
   - 启动时预创建固定数量的 `AudioPlayer` + `AudioEmitter`（或旧版 `Sound`）池槽并固定连好 `Wire`，播放时仅改坐标、`Asset`、`PlaybackSpeed`、`Volume` 后 `:Play()`。
   - 旧版 `Sound` 池槽严禁开启 `PlayOnRemove = true`（该属性在 `Destroy()`、`Parent = nil` 甚至**父祖先被移除**时都会意外触发播音）。
4. **末端强制主限幅（Anti-Clipping）与 Studio 计量巡检**：
   - 主母线末端强制串联 `AudioLimiter`（`MaxLevel = -1` dB，`Release = 0.05–0.1` s）；旧版 `SoundGroup` 架构则用 `CompressorSoundEffect` 兜底。
   - 压测时打开 Studio Audio 视口可视化与计量条（`0 ~ 1.5`）：图标**灰=停止、绿=正常、黄=接近削波、红=疑似削波**，确保高潮混战不持续标红。
5. **按需预加载与资产权限自检**：
   - 仅对**核心必用音频**（UI、首屏战斗、常用脚步、起始区域 BGM）调用 `ContentProvider:PreloadAsync(essentialList, callback)`，严禁把整个 `Workspace` 传给 `PreloadAsync`。
   - 回调中记录任何 `Enum.AssetFetchStatus.Failure`，提前暴露 Roblox **Audio Privacy（私有音频未授权给体验/团队）** 导致的线上静默事故；播放 `AudioPlayer` 前检查 `IsReady`（极端内存压力下引擎可能动态卸载并把 `IsReady` 翻回 `false`）。

## 2. 常青品质与审美标准

- **20 人混战不爆音、不卡顿**：同屏大量技能爆炸与受击叠加时，帧率平稳、MicroProfiler `Sound` 任务无异常长尖刺，听感依然扎实不破音。
- **关键音轨永不被挤掉**：无论周围有多少火焰与小怪惨叫，Boss 预警音、玩家自身命中与系统提示始终优先发声。
- **零权限静默与零泄漏**：发布到线上环境与跨账号测试时无“Studio 能响、真机全静音”的资产权限事故；运行 30 分钟后音频实例总数恒定不变。
- **合规轻量化素材**：导入资产严格满足 Roblox 规范（`.mp3`/`.ogg`/`.wav`/`.flac`，单文件 `< 20 MB`、`< 7 分钟`、`<= 48 kHz`），短音效优先单声道减半内存。

## 3. 量化参数与反模式

| 参数项 | 推荐数值 / 范围 | 依据 / 说明 |
| :--- | :--- | :--- |
| Roblox 单音频上传上限 | **`< 20 MB`**、**`< 7 min`**、**`<= 48 kHz`** | 官方支持 `.mp3`/`.ogg`/`.wav`/`.flac`（单音轨） |
| 月度免费导入配额 | 实名认证 **2,000 / 30 天**，未认证 **100 / 30 天** | 新导入资产默认**私有**，须授权给对应 Experience |
| 主总线限幅器安全值 | `AudioLimiter.MaxLevel = -1` dB，`Release = 0.05–0.1 s` | 范围 `-12 ~ 0 dB` / `0.001 ~ 1 s` |
| 旧版 `CompressorSoundEffect` | `Threshold` `-80~0 dB`，`Attack` `0.1~1 s`，`Release` `0~5 s` | 兼容旧 `SoundGroup` 防爆音与侧链 |
| 开放世界活跃声道参考 | 自定义距离/区域裁剪控在 **~70** 级以内 | FMOD 开放世界实战防 CPU 尖刺经验 |
| 视口削波颜色指示 | **绿=正常 / 黄=临近 / 红=削波**（Metering `0–1.5`） | Roblox Studio Audio Objects 官方可视化标准 |

**典型反模式（严禁出现）**：
- 把整个 `workspace:GetDescendants()` 直接塞进 `ContentProvider:PreloadAsync()`，把玩家卡死在加载屏。
- 在服务端 `Part.Touched` 中直接 `Sound:Clone():Play()`，单次碰撞 10 帧复制 10 个对象引发全服爆音与网络抖动。
- 对旧版池化 `Sound` 勾选 `PlayOnRemove = true`，导致回收到 `nil` 或切场景销毁父级时集体炸响。
- 忽视 `AudioPlayer.IsReady` 在内存吃紧时可能退回 `false` 的特性，也不处理资源加载失败日志。

## 4. 当前阶段（S1–S3）避坑要点

1. **新旧 API 共用底层引擎与 `Sound` MicroProfiler 标签**：Roblox 官方工程师在 DevForum 确认，新版 `AudioPlayer` 与旧版 `Sound` 共享同一底层音频引擎，均归入 MicroProfiler 的 **`Sound`** 任务标签；高频启停大量实例会直接在该标签下制造卡顿尖刺，对象池与距离剔除对新旧 API 同等重要。
2. **Audio Privacy 线上静音头号杀手**：开发者个人账号上传的音频默认私有，在 Team Create 或发布到 Group 体验时必须去 Creator Hub 授予该 Experience 使用权限，否则测试服/线上玩家听不到任何声音。
3. **`AudioPlayer.Asset` 替代废弃 `AssetId`**：避免继续读写已弃用的 `AudioPlayer.AssetId`。
4. **代码端防抖优于纯靠中间件冷却**：Audiokinetic/FMOD 工程师均强调，声音冷却（Cooldown）只是安全兜底，高频重复触发（如物理多点碰撞）必须优先在触发源头做时间窗节流。

### 黄金 Luau 代码片段（客户端距离剔除 + 同 ID 冷却 + 固定复音池 + 必要预加载自检）

```luau
--!strict
local ContentProvider = game:GetService("ContentProvider")
local SoundService = game:GetService("SoundService")

export type PooledVoice = {
	Host: BasePart,
	Player: AudioPlayer,
	Emitter: AudioEmitter,
	StartedAt: number,
	Priority: number,
}

local ClientSfxPool = {}

local function wire(src: Instance, dst: Instance): Wire
	local w = Instance.new("Wire")
	w.SourceInstance = src
	w.TargetInstance = dst
	w.Parent = dst
	return w
end

-- 1) 仅预加载核心必要音频，并在回调里捕获权限/加载失败
function ClientSfxPool.preloadEssential(assetIds: { string })
	local probes: { AudioPlayer } = {}
	for _, id in assetIds do
		local p = Instance.new("AudioPlayer")
		p.Asset = id
		table.insert(probes, p)
	end
	ContentProvider:PreloadAsync(probes, function(assetId: string, status: Enum.AssetFetchStatus)
		if status ~= Enum.AssetFetchStatus.Success then
			warn(`[ClientSfxPool] Audio preload failed (check Audio Privacy permissions): {assetId} -> {status.Name}`)
		end
	end)
	for _, p in probes do
		p:Destroy()
	end
end

-- 2) 固定大小客户端 3D 复音池（距离剔除 + 同 ID 冷却 + 优先级/最旧窃取）
function ClientSfxPool.create(poolSize: number, maxDist: number)
	local folder = Instance.new("Folder")
	folder.Name = "ClientAudioPool"
	folder.Parent = workspace

	local voices: { PooledVoice } = {}
	local lastPlayedByAsset: { [string]: number } = {}

	for i = 1, poolSize do
		local host = Instance.new("Part")
		host.Name = "VoiceHost_" .. i
		host.Anchored = true
		host.CanCollide = false
		host.CanTouch = false
		host.CanQuery = false
		host.AudioCanCollide = false
		host.Transparency = 1
		host.Size = Vector3.new(0.2, 0.2, 0.2)
		host.Parent = folder

		local player = Instance.new("AudioPlayer")
		player.AutoLoad = true
		player.Parent = host

		local emitter = Instance.new("AudioEmitter")
		emitter.DistanceAttenuationMode = Enum.DistanceAttenuationMode.Custom
		emitter:SetDistanceAttenuation({ [0] = 1, [10] = 1, [maxDist * 0.5] = 0.35, [maxDist] = 0 })
		emitter.Parent = host

		wire(player, emitter)

		table.insert(voices, {
			Host = host,
			Player = player,
			Emitter = emitter,
			StartedAt = 0,
			Priority = 0,
		})
	end

	local function playAt(
		asset: string,
		worldPos: Vector3,
		listenerPos: Vector3,
		opts: { Volume: number?, Pitch: number?, Cooldown: number?, Priority: number? }?
	): boolean
		-- 拦截 1：超距直接剔除
		if (listenerPos - worldPos).Magnitude > maxDist then
			return false
		end

		-- 拦截 2：同资产短窗防抖（防多点碰撞梳状滤波与爆音）
		local now = os.clock()
		local cooldown = if opts and opts.Cooldown then opts.Cooldown else 0.05
		local prev = lastPlayedByAsset[asset]
		if prev and (now - prev) < cooldown then
			return false
		end

		local reqPriority = if opts and opts.Priority then opts.Priority else 1

		-- 拦截 3：选空闲槽；池满时窃取优先级更低或最远/最旧槽位
		local chosen: PooledVoice? = nil
		for _, v in voices do
			if not v.Player.IsPlaying then
				chosen = v
				break
			end
		end

		if not chosen then
			local bestScore = math.huge
			for _, v in voices do
				if v.Priority <= reqPriority then
					local dist = (v.Host.Position - listenerPos).Magnitude
					local age = now - v.StartedAt
					-- 优先级越低、距离越远、播放越久越容易被窃取
					local score = v.Priority * 1000 - dist * 2 - age * 10
					if score < bestScore then
						bestScore = score
						chosen = v
					end
				end
			end
		end

		if not chosen then
			return false
		end

		lastPlayedByAsset[asset] = now
		chosen.Host.Position = worldPos
		chosen.Player.Asset = asset
		chosen.Player.Volume = math.clamp(if opts and opts.Volume then opts.Volume else 1, 0, 10)
		chosen.Player.PlaybackSpeed = math.clamp(if opts and opts.Pitch then opts.Pitch else 1, 0.05, 20)
		chosen.Player.TimePosition = 0
		chosen.StartedAt = now
		chosen.Priority = reqPriority
		chosen.Player:Play()
		return true
	end

	return {
		PlayAt = playAt,
		Destroy = function()
			folder:Destroy()
		end,
	}
end

return ClientSfxPool
```

## 5. 专属实机验收红线

- **高并发防爆音压测**：1 秒内同坐标连发 30 次爆炸事件，触发冷却与复音池拦截生效，Studio Audio 计量条不持续标红、听感无破音失真。
- **超距零消耗**：在 `maxDist` 外触发 50 次音效，池中活跃 `IsPlaying` 计数保持 `0`。
- **零内存与实例泄漏**：连续战斗压测 5 分钟，`ClientAudioPool` 子节点数量恒定等于 `poolSize`，MicroProfiler `Sound` 标签无周期性大尖刺。
- **预加载权限零报错**：启动日志中 `PreloadAsync` 回调无 `AssetFetchStatus.Failure`，真机发布版全音效正常发声。

## 6. 人类开发者教学与实战来源

- https://create.roblox.com/docs/audio/assets — Roblox 官方音频导入限制（`.mp3`/`.ogg`/`.wav`/`.flac`、`<20 MB`、`<7 min`、`<=48 kHz`、月度配额）与 Audio Privacy 权限规范
- https://create.roblox.com/docs/audio/objects — Roblox 官方音频对象视口削波配色（灰/绿/黄/红）与 `0–1.5` 实时计量条说明
- https://create.roblox.com/docs/reference/engine/classes/AudioPlayer — Roblox 官方 `AudioPlayer` API（`Asset` 替代废弃 `AssetId`、`IsReady` 内存压力动态卸载与 `AutoLoad`）
- https://create.roblox.com/docs/reference/engine/classes/AudioLimiter — Roblox 官方 `AudioLimiter` API（`MaxLevel` `-12~0 dB`、`Release` `0.001~1 s`）
- https://create.roblox.com/docs/reference/engine/classes/CompressorSoundEffect — Roblox 官方旧版 `CompressorSoundEffect` 参数范围与 `SideChain` 说明
- https://create.roblox.com/docs/reference/engine/classes/ContentProvider/PreloadAsync — Roblox 官方 `PreloadAsync` 按需预加载与回调状态检查规范
- https://create.roblox.com/docs/reference/engine/classes/Sound/PlayOnRemove — Roblox 官方文档确认 `PlayOnRemove` 在 `Destroy()`、`Parent = nil` 及祖先移除时均会意外触发
- https://create.roblox.com/docs/reference/engine/classes/Sound/RollOffMaxDistance — Roblox 官方 `RollOffMaxDistance` 衰减截断距离说明
- https://javierzumer.com/blog/2022/2/26/fmod-event-macros — 游戏音频工程师实战解析实例 vs 复音数、Stealing 策略、对象池与 Cooldown 兜底
- https://qa.fmod.com/t/active-voices-and-virtualization/20181 — FMOD 官方论坛讨论 512 默认通道与开放世界 ~70 活跃声道自定义裁剪实践
- https://www.audiokinetic.com/qa/8231/event-and-voice-cooldown-feature-request — Audiokinetic Wwise 官方问答：强调优先在代码侧修复高频重复触发而非单纯依赖冷却
- https://devforum.roblox.com/t/audio-api-performance-issue/3928632 — Roblox 工程师确认 `Sound` 与 `AudioPlayer` 共享底层音频引擎及 `Sound` MicroProfiler 标签
- https://devforum.roblox.com/t/extreme-microprofilerlag-spikes-regarding-sound/3126038 — DevForum 排查 MicroProfiler `Sound` 任务尖刺的实战案例
