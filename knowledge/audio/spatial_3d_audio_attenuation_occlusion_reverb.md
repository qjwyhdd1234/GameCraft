# GameCraft · 3D 空间声场、距离衰减曲线、遮挡与环境混响（Spatial 3D Audio, Attenuation, Occlusion & Reverb）

> 适用场景：3D 声源空间定位、自定义距离与角度衰减曲线、隔墙低通遮挡（Occlusion vs Obstruction）、Roblox 声学模拟（Acoustic Simulation）、第三人称听者定位与分区域平滑混响切换。

## 1. 全流程步骤

1. **规范 3D 声源挂载与单声道素材**：
   - 3D 点声源素材（脚步、枪声、火把、角色语音）统一导出为**单声道（Mono）**，避免立体声折叠浪费内存与声像偏移；立体声仅用于 2D UI、音乐与广域环境底噪。
   - 新音频 API 的 `AudioEmitter` 必须挂在 `Attachment`、`BasePart`/`PVInstance` 或 `Camera` 下（否则静默）；旧版 `Sound` 必须直接挂在 `BasePart` 或 `Attachment` 下（**挂在 `Model` 下会退化成全图 2D 播放**）。
2. **设定精确距离与方向衰减曲线**：
   - 新音频 API：将 `AudioEmitter.DistanceAttenuationMode` 设为 `Enum.DistanceAttenuationMode.Custom`，调用 `emitter:SetDistanceAttenuation(curve)`（字典映射 `距离(studs) -> 音量(0..1)`，最多 400 个控制点，点间线性插值、端点外平直钳位），确保在 `maxDist` 处归 `0` 彻底消声；有指向性的喇叭/NPC 语音可叠加 `SetAngleAttenuation(curve)`（`0..180°`）。
   - 旧版 `Sound`：优先使用 `Enum.RollOffMode.InverseTapered`（近处真实反比衰减、接近 `RollOffMaxDistance` 处平滑归零），避免纯 `Inverse` 在远端永远无法真正衰减到 0。
3. **配置第三人称听者（Listener）位置与朝向**：
   - 第三人称游戏的行业黄金法则是**位置跟随角色头部（决定距离衰减与遮挡起点）+ 朝向跟随相机旋转（决定屏幕左右声像定位）**，防止声源紧贴镜头时左右声道剧烈跳变。
   - Roblox 新音频 API 可通过 `AudioListener.PositionType = Enum.ListenerPositionType.Instance` 与 `PositionInstance` 精确解耦，或按需由脚本同步听者位置/朝向。
4. **实现遮挡低通滤波（Occlusion）或启用声学模拟**：
   - **区分阻挡与遮挡**：仅直达声被柱子挡住但反射仍可达叫 **Obstruction**；整堵墙隔绝直达声与混响叫 **Occlusion**。隔墙绝不能只调小音量，必须同步施加**低通滤波（Low-Pass Filter）**砍掉高频（通常将截止频率从 `22000 Hz` 平滑压至 **`500–1000 Hz`**，音量降 `0 ~ -12 dB`）。
   - **路线 A（Roblox 原生声学模拟，2026 年 9 月已正式全量发布）**：同时开启三处开关——`SoundService.AcousticSimulationEnabled = true`、`AudioEmitter.AcousticSimulationEnabled = true`、`AudioListener.AcousticSimulationEnabled = true`，并对不该挡声的装饰/透明空气墙设 `BasePart.AudioCanCollide = false`，用 `PhysicalProperties.Density` 与 `AcousticAbsorption` 控制隔声与吸音。
   - **路线 B（轻量可控射线遮挡）**：为 `AudioPlayer -> AudioFilter(Lowpass12dB, Q = 0.707) -> AudioEmitter` 做**降频射线检测（10–15 Hz 错峰轮询，且仅检测距听者 `<= maxDist` 的活跃声源）**，并将 `AudioFilter.Frequency` 平滑插值至 `500–1000 Hz` 或 `22000 Hz`，严禁每帧对所有闲置声源打射线或硬切开关。
5. **搭建分区域平滑混响（Per-Zone Reverb）**：
   - 弃用粗暴硬切且仅支持旧版 `Sound` 的 `SoundService.AmbientReverb`；改用独立混响总线（`AudioFader -> AudioReverb`），进入山洞、大厅、教堂、户外等标记区域时平滑插值 `AudioFader.Volume` 或 `AudioReverb` 参数（`DecayTime`、`DryLevel`、`HighCutFrequency`）。

## 2. 常青品质与审美标准

- **方向感与距离感一致**：玩家无需看小地图即可凭左右声像与衰减梯度准确判断敌人方位与远近，且绝不会隔着半张地图听到满音量打斗声。
- **物理可信的隔墙听感**：墙后传来的声音闷而厚重（高频被低通吃掉），走出门口时高频如幕布拉开般平滑恢复，无突兀“开关咔哒声”。
- **空间材质代入感**：从开阔草地步入石质地牢时，脚步与技能尾音在 0.5–1.5 秒内自然泛起石室反射，离开后平滑收干。
- **视角友好不晕耳**：第三人称转镜头时声像紧跟画面左右，走近声源时不会因听者放在过远的相机后方而听起来像“在身后很远”。

## 3. 量化参数与反模式

| 参数项 | 推荐数值 / 范围 | 依据 / 说明 |
| :--- | :--- | :--- |
| 隔墙低通截止频率 | **`500–1000 Hz`**（无遮挡 `22000 Hz`） | Roblox 官方 `AudioFilter` 示例用 `500 Hz` vs `22000 Hz` |
| 隔墙伴随音量衰减 | **`0 ~ -12 dB`**（平滑插值 `0..1`） | 避免只降音量不切高频的“变远假象” |
| `AudioFilter` 巴特沃斯 Q 值 | **`math.sqrt(2) / 2`（≈ `0.707`）** | `Lowpass12dB` 最平直无共振峰斜率 |
| 射线遮挡轮询频率 | **`10–15 Hz`**（仅限 `<= maxDist` 活跃源） | 严禁每帧 `Heartbeat` 扫全图闲置声源 |
| `SetDistanceAttenuation` 上限 | 最多 **400** 个 `{[dist] = vol}` 点 | 远端必须显式给 `[maxDist] = 0` |
| 空间比例换算 | `SoundService.DistanceFactor` 默认 **`3.33` studs/m** | 仅影响旧 `Sound` 多普勒/衰减，不影响 `AudioEmitter` |
| `AudioReverb` 参数范围 | `DecayTime` `0.1–20s`，`DryLevel` `-80~20 dB`，`HighCutFrequency` `20–20000 Hz` | 新音频 API 区域混响标准节点 |
| 旧版 `EqualizerSoundEffect` 频段 | Low `0–400`，Mid `400–4000`，High `4000+ Hz` | 固定频段不可调分频点，精度远低于 `AudioFilter` |

**典型反模式（严禁出现）**：
- 把旧版 `Sound` 放在 `Model`（如敌人根模型）里而不是 `HumanoidRootPart`/`Attachment`，导致全服玩家全图满音量听到 2D 噪音。
- 开启 `AcousticSimulationEnabled` 却忘了给装饰件、透明碰撞盒、粒子挂载块设 `BasePart.AudioCanCollide = false`，导致空旷处声音莫名闷哑。
- 把 `AudioEmitter.SimulationFidelity` 或 `Sound.EmitterSize`/`Sound.MaxDistance` 写进新代码（均为已弃用属性）。
- 依赖 `SoundService.AmbientReverb` 给 `AudioPlayer`/`AudioEmitter` 加混响（完全无效，它只作用于旧 `Sound`）。

## 4. 当前阶段（S1–S3）避坑要点

1. **声学模拟三开关缺一不可 + 性能护栏**：启用原生声学模拟必须同时保证 `SoundService.AcousticSimulationEnabled`（默认 `false`）、`AudioEmitter.AcousticSimulationEnabled`（默认 `true`）与 `AudioListener.AcousticSimulationEnabled`（默认 `true`）全为 `true`。同时注意 DevForum 社区在 2026 年仍有笔记本/低配端开启声学模拟掉帧与局部声像跳变的反馈，高密度战斗场景建议提供“自动降级为轻量射线低通”的开关或仅对关键声源开启。
2. **新旧版 3D 音频差异**：`SoundService.RolloffScale`、`DopplerScale`、`DistanceFactor`、`AmbientReverb` 与 `VolumetricAudio` **仅作用于旧版 `Sound`**，对 `AudioEmitter`/`AudioPlayer` 不生效（注：2026 年 11 月处于 Studio Beta 的 `Sounds Use Wiring` 正在为旧 `Sound` 引入 `AcousticSimulationEnabled`）。
3. **非阻塞件必须关 `AudioCanCollide`**：Roblox 默认除标准角色外所有 `BasePart.AudioCanCollide = true`，半透明特效块、触发区 Box、空气墙若未关闭此属性，会直接挡死声学模拟。
4. **遮挡插值防咔哒**：射线命中状态变化时切忌直接 `filter.Frequency = 500`，应按指数平滑（`freq += (target - freq) * (1 - math.exp(-10 * dt))`）在 ~150–250 ms 内过渡。

### 黄金 Luau 代码片段（自定义衰减 `AudioEmitter` + 降频平滑射线低通遮挡）

```luau
--!strict
local RunService = game:GetService("RunService")

export type OccludedEmitter = {
	Player: AudioPlayer,
	Filter: AudioFilter,
	Emitter: AudioEmitter,
	Destroy: (self: OccludedEmitter) -> (),
}

local function wire(src: Instance, dst: Instance): Wire
	local w = Instance.new("Wire")
	w.SourceInstance = src
	w.TargetInstance = dst
	w.Parent = dst
	return w
end

local function buildQuadraticCurve(minDist: number, maxDist: number, steps: number): { [number]: number }
	local curve: { [number]: number } = { [0] = 1, [minDist] = 1 }
	for i = 1, steps do
		local t = i / steps
		local d = minDist + (maxDist - minDist) * t
		curve[d] = (1 - t) * (1 - t)
	end
	curve[maxDist] = 0
	return curve
end

local function createOccludedEmitter(
	hostPart: BasePart,
	asset: string,
	minDist: number,
	maxDist: number,
	getListenerPos: () -> Vector3,
	ignoreList: { Instance }
): OccludedEmitter
	local player = Instance.new("AudioPlayer")
	player.Asset = asset
	player.Parent = hostPart

	local filter = Instance.new("AudioFilter")
	filter.FilterType = Enum.AudioFilterType.Lowpass12dB
	filter.Q = math.sqrt(2) / 2 -- 平直 12 dB/oct Butterworth
	filter.Frequency = 22000
	filter.Parent = hostPart

	local emitter = Instance.new("AudioEmitter")
	emitter.DistanceAttenuationMode = Enum.DistanceAttenuationMode.Custom
	emitter:SetDistanceAttenuation(buildQuadraticCurve(minDist, maxDist, 16))
	emitter.Parent = hostPart

	wire(player, filter)
	wire(filter, emitter)

	local rayParams = RaycastParams.new()
	rayParams.FilterType = Enum.RaycastFilterType.Exclude
	local exclude = table.clone(ignoreList)
	table.insert(exclude, hostPart)
	rayParams.FilterDescendantsInstances = exclude

	local targetFreq = 22000
	local currentFreq = 22000
	local accum = 0
	local POLL_INTERVAL = 0.08 -- ~12.5 Hz 降频轮询

	local conn = RunService.Heartbeat:Connect(function(dt: number)
		if not player.IsPlaying then
			return
		end
		accum += dt
		if accum >= POLL_INTERVAL then
			accum = 0
			local origin = getListenerPos()
			local delta = hostPart.Position - origin
			if delta.Magnitude <= maxDist then
				local hit = workspace:Raycast(origin, delta, rayParams)
				targetFreq = if hit then 700 else 22000
			else
				targetFreq = 22000
			end
		end
		-- 指数平滑避免硬切咔哒声
		local alpha = 1 - math.exp(-10 * dt)
		currentFreq += (targetFreq - currentFreq) * alpha
		filter.Frequency = math.clamp(currentFreq, 20, 22000)
	end)

	return {
		Player = player,
		Filter = filter,
		Emitter = emitter,
		Destroy = function(_self: OccludedEmitter)
			conn:Disconnect()
			player:Destroy()
			filter:Destroy()
			emitter:Destroy()
		end,
	}
end

return {
	createOccludedEmitter = createOccludedEmitter,
}
```

## 5. 专属实机验收红线

- **距离归零验证**：听者移动到超过 `maxDist`（或 `RollOffMaxDistance`）处，声源必须完全静音，不得出现全图穿透泄漏。
- **隔墙低通验证**：绕到实体墙后时，声源高频明显变闷且音量温和下降；走出墙角 0.25 s 内平滑恢复清亮，无“啪嗒”硬切。
- **第三人称声像准确**：角色背对或侧对声源旋转镜头，左右声道准确对应屏幕左侧与右侧，贴近声源不发生剧烈左右闪跳。
- **非阻塞件零误遮挡**：穿越透明触发区、草丛或特效空气墙时，声源不出现异常闷哑。

## 6. 人类开发者教学与实战来源

- https://create.roblox.com/docs/reference/engine/classes/AudioEmitter — Roblox 官方 `AudioEmitter` API（`SetDistanceAttenuation` 400 点曲线、`SetAngleAttenuation`、`AcousticSimulationEnabled`）
- https://create.roblox.com/docs/reference/engine/classes/AudioListener — Roblox 官方 `AudioListener` API（`PositionType`、`PositionInstance` 与声学模拟）
- https://create.roblox.com/docs/reference/engine/classes/AudioFilter — Roblox 官方 `AudioFilter` API（`Lowpass12dB`、`Q = sqrt(2)/2` 与 `500 Hz` vs `22000 Hz` 射线遮挡示例）
- https://create.roblox.com/docs/reference/engine/classes/AudioReverb — Roblox 官方 `AudioReverb` API（`DecayTime`、`Density`、`Diffusion`、`DryLevel`、`HighCutFrequency`）
- https://create.roblox.com/docs/reference/engine/classes/SoundService — Roblox 官方 `SoundService` API（`AcousticSimulationEnabled`、`AmbientReverb`、`DopplerScale`、`DistanceFactor = 3.33`、`VolumetricAudio`）
- https://create.roblox.com/docs/reference/engine/enums/RollOffMode — Roblox 官方旧版 `RollOffMode`（`Inverse`/`Linear`/`LinearSquare`/`InverseTapered` 精确公式）
- https://create.roblox.com/docs/reference/engine/classes/ReverbSoundEffect — Roblox 官方旧版 `ReverbSoundEffect` 参数范围与默认值
- https://create.roblox.com/docs/reference/engine/classes/EqualizerSoundEffect — Roblox 官方旧版 `EqualizerSoundEffect` 固定三分频段说明
- https://create.roblox.com/docs/audio/objects — Roblox 官方 3D 音频对象配置与 Studio 衰减球可视化文档
- https://devforum.roblox.com/t/full-release-acoustic-simulation-emit-audio-with-presence/4307121 — Roblox 官方 2026-09-22 声学模拟全量发布说明（`AudioCanCollide`、`AcousticAbsorption`、`Density`）
- https://devforum.roblox.com/t/studio-beta-sounds-support-acoustic-simulation-for-more-immersive-audio/5003368 — Roblox 官方 2026-11-24 `Sounds Use Wiring` Beta 说明与非阻塞件 `AudioCanCollide` 提醒
- https://devforum.roblox.com/t/how-can-i-make-these-sounds-play-globally-for-other-clients/2168422 — DevForum 实证将 `Sound` 挂于 `Model` 下会退化为全局 2D 播放
- https://dev.epicgames.com/community/learning/tutorials/4l3G/epic-for-indies-correct-tps-audio-listener-in-unreal-engine-en — 第三人称音频听者定位指南（位置绑头部、旋转绑相机）
- https://hypercho.com/dictionary/games/audio-occlusion — Obstruction 与 Occlusion 区别及 `0 ~ -12 dB` + `500–1000 Hz` 低通标准
- https://www.audiokinetic.com/en/public-library/2026.1.5_9357/?source=Help&id=understanding_positioning_in_wwise — Audiokinetic Wwise 3D 空间定位与单声道点声源规范
