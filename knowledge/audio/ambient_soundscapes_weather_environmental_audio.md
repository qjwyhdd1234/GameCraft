# GameCraft · 环境声景、天气动态声场与世界沉浸感（Ambient Soundscapes, Weather & Environmental Audio）

> 适用场景：开放世界与关卡环境底噪（Room Tone / Bed）、随机化 3D 生态点声源（鸟鸣/虫叫/木板吱呀）、河流/海岸伪样条声源、昼夜与雨雪雷暴动态切换及室内外躲雨低通过渡。

## 1. 全流程步骤

1. **构建“2D 底噪 + 3D 随机点声源 + 区域/伪样条声源”三层声景**：
   - **底层（2D Stereo Bed）**：持续循环的无方向环境底噪（微风、城市远景、洞穴气流、室内底噪），走独立 `AmbienceFader` 总线，是全游戏唯一永不完全断声的层次；加载淡入至少 **500 ms**，循环接缝用 **250 ms** 交叉淡化（避免 `.mp3` 无 gapless 元数据造成的 ~24 ms 缝隙）。
   - **中层（3D 随机化单发点声源）**：鸟鸣、蝉鸣、树叶沙沙、远狼嚎、木屋吱呀等短音效，按随机时间间隔与随机方位在玩家周围触发，彻底打破单纯循环底噪在重复 ~3 次后就会被人耳识破的机械感。
   - **区域/线状层（河流、瀑布、篝火、海岸线）**：由于 Roblox 新音频 API 的 `AudioEmitter` 目前仅支持**点声源**（不支持原生体积形状发射），河流/海岸线需采用**伪样条追踪（Closest-Point Projection）**：每 `~0.1–0.2 s` 将听者位置投影到河流折线段的最近点，移动单个复用 `Attachment`/`AudioEmitter` 跟随该点；若仍使用旧版 `Sound`，则可在 Studio 开启 `SoundService.VolumetricAudio` 并将 `Sound` 挂在 `Block`/`Cylinder`/`Ball` 上实现表面体积发射。
2. **配置单发点声源反疲劳与并发预算**：
   - 每类生态点声源准备 **3–6 条**短样本，强制排除上一次刚播过的样本（Last-Picked Exclusion）。
   - 施加克制微随机：音高/播速 **`0.95–1.05`（±5%，超出 ±5% 自然环境声极易失真变怪）**、音量 **`0.7–1.0`**、随机声像/方位偏移（如 `±0.4`），并将同时播放的点声源并发上限锁在 **3–4 个**以内，防止密集堆叠冲垮混音。
3. **实现昼夜与多级天气动态声场**：
   - 随游戏时间平滑交叉淡化昼/夜环境底噪（白天鸟鸣风声 ↔ 夜间虫鸣冷风）。
   - 雨雪风暴按强度分层淡入（细雨 → 暴雨 → 狂风），闪电触发雷声时按真实声速 **`~343 m/s`**（结合 Roblox 默认 `SoundService.DistanceFactor = 3.33 studs/m`）计算物理延迟：`delaySec = distanceStuds / (343 * 3.33)`，先见闪电再闻远雷。
4. **实现区域检测与室内外躲雨低通过渡**：
   - 用 `CollectionService` 标记环境/室内区域 `BasePart`，每 **`~0.2 s`** 用 `workspace:GetPartBoundsInBox`（或 `part.CFrame:PointToObjectSpace(pos)`）判定听者所在区域，平滑淡化对应区域底噪，并在进入室内/山洞时将户外天气/环境总线的 `AudioFilter`（`Lowpass12dB`，`Q = 0.707`）截止频率从 **`22000 Hz`** 平滑压至 **`500 Hz`**。
5. **守住环境音混音电平与安全销毁**：
   - 环境声景整体电平保持在对话/人声之下约 **`~20 dB`**；对话触发时将环境总线平滑闪避 **`-12 dB`**（Attack `120 ms` / Release `450 ms`），**严禁通过 `Pause()` 暂停底噪来做闪避**。
   - 切换区域或卸载场景时，务必设 `disposed` 守卫标志并取消全部挂起的随机点声源计时器，防止旧地图的鸟鸣在新地牢里幽灵响起。

## 2. 常青品质与审美标准

- **“关闭画面也能听出在哪儿与几点钟”**：森林清晨、雨夜酒馆、海边悬崖与地下墓穴各具辨识度，无需视觉提示即可建立空间沉浸感。
- **永不露馅的自然感**：听满 3 分钟环境声景感受不到任何循环接缝或固定节拍的鸟鸣复读。
- **庇护所温差感**：暴雨中推门走进木屋的一瞬间，雨声与风声高频被屋顶顺滑滤闷、壁炉噼啪声凸显出来，形成强烈安全感对比。
- **托底不抢戏**：环境声景负责铺满世界空气感，绝不掩盖敌人脚步、技能预警与 NPC 语音。

## 3. 量化参数与反模式

| 参数项 | 推荐数值 / 范围 | 依据 / 说明 |
| :--- | :--- | :--- |
| 单类点声源样本池 | **3–6 条**（禁连播上一条） | Zubin Khavarian 声景工程规范 |
| 环境点声源音高随机 | **`0.95–1.05`（±5%）** | 超出 ±5% 鸟鸣/风声极易显假 |
| 环境点声源音量随机 | **`0.7–1.0`** | 制造自然远近起伏 |
| 点声源并发上限 | **3–4 个并发** | 防止点声源堆叠塌陷或削波 |
| 底噪加载淡入 / 循环淡化 | 淡入 **≥500 ms** / 接缝 **250 ms** | 消除加载硬切与循环接缝 |
| 环境 vs 人声相对电平 | 低于人声 **`~20 dB`** | 对话闪避额外压 **`-12 dB`**（120ms/450ms） |
| 雷声声速物理延迟 | **`~343 m/s`**（`3.33 studs/m`） | `delay = distStuds / (343 * 3.33)` |
| 室内躲雨低通截止频率 | **`500 Hz`**（户外 `22000 Hz`） | `AudioFilter.Lowpass12dB`，`Q = 0.707` |
| 区域空间轮询周期 | **`~0.2 s`**（`GetPartBoundsInBox`） | 兼顾顺滑过渡与极低 CPU 开销 |

**典型反模式（严禁出现）**：
- 在 Roblox 新音频 API 里指望 `AudioEmitter` 像旧 `Sound` 一样自动按大 `Part` 表面发射体积音频（截至 2026 年 11 月 `AudioEmitter` 仍仅支持点发射，直接挂在大河流 `Part` 上会导致只有中心点有声）。
- 把 `SoundService.AmbientReverb` 当成新音频 API 的区域混响开关（仅对旧 `Sound` 有效）。
- 用 `Pause()`/`Stop()` 暂停环境底噪来做对话闪避，导致恢复时丢失循环相位并产生咔哒爆音。
- 离开森林进入地牢时未清理随机鸟鸣协程，导致地牢里继续定时响起鸟叫。

## 4. 当前阶段（S1–S3）避坑要点

1. **体积音频（VolumetricAudio）新旧 API 差异**：`SoundService.VolumetricAudio` 是 **Not Scriptable**（只能在 Studio 属性面板设置），且只对挂在 `Block`/`Cylinder`/`Ball` 上的旧版 `Sound` 生效，对 `MeshPart`、`Attachment` 与新版 `AudioEmitter` **均不生效**。新版 `AudioEmitter` 做河流/湖泊/海岸必须用**最近点投影移动单点发射器**。
2. **原生声学模拟三开关**：若依赖原生声学模拟实现室内外变化，需同时开启 `SoundService`/`AudioEmitter`/`AudioListener` 三处的 `AcousticSimulationEnabled = true`；可控性与性能更稳的方案是“区域盒检测 + `AudioFilter` 低通平滑”。
3. **定时器泄漏守卫**：所有循环调度随机点声源的 `task.spawn` / `task.delay` 必须绑定 `local disposed = false` 与 `task.cancel` 清理句柄。
4. **避免重叠相同底噪引发相位抵消**：两个区域交叉过渡时必须使用不同的底噪素材，切勿将同一段风声叠加两份微延迟播放引发梳状滤波（Comb Filtering）。

### 黄金 Luau 代码片段（区域室内外低通 + 河流最近点伪样条 + 限并发随机点声源）

```luau
--!strict
local CollectionService = game:GetService("CollectionService")
local RunService = game:GetService("RunService")
local SoundService = game:GetService("SoundService")

local rng = Random.new()

-- 1) 线段最近点投影（把点发射器 AudioEmitter 变成“河流/海岸伪样条声源”）
local function closestPointOnPolyline(points: { Vector3 }, pos: Vector3): Vector3
	local best = points[1]
	local bestDistSq = math.huge
	for i = 1, #points - 1 do
		local a, b = points[i], points[i + 1]
		local ab = b - a
		local lenSq = ab:Dot(ab)
		local t = if lenSq > 1e-6 then math.clamp((pos - a):Dot(ab) / lenSq, 0, 1) else 0
		local candidate = a + ab * t
		local dSq = (pos - candidate):Dot(pos - candidate)
		if dSq < bestDistSq then
			bestDistSq = dSq
			best = candidate
		end
	end
	return best
end

-- 2) 闪电 -> 物理声速延迟雷声（343 m/s * 3.33 studs/m）
local function scheduleThunder(flashPos: Vector3, listenerPos: Vector3, playThunderFn: () -> ())
	local distStuds = (flashPos - listenerPos).Magnitude
	local studsPerSec = 343 * SoundService.DistanceFactor
	local delaySec = math.clamp(distStuds / studsPerSec, 0, 12)
	task.delay(delaySec, playThunderFn)
end

-- 3) 0.2s 轮询室内区域平滑切换户外天气低通（500 Hz 室内 vs 22000 Hz 户外）
local function createShelterLowpassController(
	weatherFilter: AudioFilter,
	getListenerPos: () -> Vector3,
	indoorTag: string
)
	local overlap = OverlapParams.new()
	overlap.FilterType = Enum.RaycastFilterType.Include
	local targetFreq = 22000
	local currentFreq = 22000
	local pollAccum = 0

	local conn = RunService.Heartbeat:Connect(function(dt: number)
		pollAccum += dt
		if pollAccum >= 0.2 then
			pollAccum = 0
			overlap.FilterDescendantsInstances = CollectionService:GetTagged(indoorTag)
			local hits = workspace:GetPartBoundsInBox(CFrame.new(getListenerPos()), Vector3.new(1, 1, 1), overlap)
			targetFreq = if #hits > 0 then 500 else 22000
		end
		local alpha = 1 - math.exp(-6 * dt)
		currentFreq += (targetFreq - currentFreq) * alpha
		weatherFilter.Frequency = math.clamp(currentFreq, 20, 22000)
	end)

	return function()
		conn:Disconnect()
	end
end

-- 4) 限并发（<=3）且带销毁守卫的 3D 随机生态点声源调度器
local function startOneShotSoundscape(
	assets: { string },
	getListenerPos: () -> Vector3,
	emitters: { { Part: BasePart, Player: AudioPlayer } }, -- 预池化 3~4 个点声源
	minIntervalSec: number,
	maxIntervalSec: number
): () -> ()
	local disposed = false
	local lastAsset: string? = nil
	local activeCount = 0
	local MAX_CONCURRENT = math.min(#emitters, 3)

	local thread = task.spawn(function()
		while not disposed do
			task.wait(rng:NextNumber(minIntervalSec, maxIntervalSec))
			if disposed or activeCount >= MAX_CONCURRENT or #assets == 0 then
				continue
			end
			-- 挑一个空闲池槽
			local slot = nil
			for _, e in emitters do
				if not e.Player.IsPlaying then
					slot = e
					break
				end
			end
			if not slot then
				continue
			end
			-- 排除上一次样本
			local pick = assets[rng:NextInteger(1, #assets)]
			if #assets > 1 and pick == lastAsset then
				pick = assets[(rng:NextInteger(1, #assets - 1)) % #assets + 1]
			end
			lastAsset = pick

			local angle = rng:NextNumber(0, math.pi * 2)
			local radius = rng:NextNumber(18, 45)
			local center = getListenerPos()
			slot.Part.Position = center + Vector3.new(math.cos(angle) * radius, rng:NextNumber(2, 10), math.sin(angle) * radius)
			slot.Player.Asset = pick
			slot.Player.PlaybackSpeed = rng:NextNumber(0.95, 1.05) -- ±5% 自然区间
			slot.Player.Volume = rng:NextNumber(0.7, 1.0)
			slot.Player.TimePosition = 0
			activeCount += 1
			slot.Player:Play()
			task.delay(math.max(slot.Player.TimeLength, 2), function()
				activeCount = math.max(0, activeCount - 1)
			end)
		end
	end)

	return function()
		disposed = true
		pcall(task.cancel, thread)
		for _, e in emitters do
			e.Player:Stop()
		end
	end
end

return {
	closestPointOnPolyline = closestPointOnPolyline,
	scheduleThunder = scheduleThunder,
	createShelterLowpassController = createShelterLowpassController,
	startOneShotSoundscape = startOneShotSoundscape,
}
```

## 5. 专属实机验收红线

- **室内外低通过渡**：雨天走进标记为室内的建筑，雨声高频在 ~0.5 s 内平滑变闷至 `500 Hz`，走出门平滑恢复清亮，无硬切咔哒声。
- **河流沿线连贯**：沿河岸奔跑 100 studs，水声始终贴近离玩家最近的河段，无“走到桥中央突然有声、走开两步全没声”的单点穿帮。
- **生态反疲劳与清理**：野外静听 2 分钟无机械循环感、并发生态声源不超过 3–4 个；传送到地牢后彻底停止野外鸟鸣。
- **雷电声速延迟**：远处闪电划过后再按物理距离延迟响雷，不出现远雷与闪电零延迟同帧齐响。

## 6. 人类开发者教学与实战来源

- https://zubin.dev/blog/web-game-soundscapes-1-concepts/ — 游戏声景核心工程规范（底噪 + 随机点声源、3–6 样本池禁连播、±5% 音高、3–4 并发上限、500 ms 淡入/250 ms 循环淡化、-12 dB 对话闪避与销毁守卫）
- https://create.roblox.com/docs/reference/engine/classes/AudioEmitter — Roblox 官方 `AudioEmitter` API（点发射定位、`SetDistanceAttenuation`、`AcousticSimulationEnabled`）
- https://create.roblox.com/docs/reference/engine/classes/AudioFilter — Roblox 官方 `AudioFilter` API（`Lowpass12dB`、`Q = 0.707`、`500 Hz` vs `22000 Hz` 遮挡过渡）
- https://create.roblox.com/docs/reference/engine/classes/AudioListener — Roblox 官方 `AudioListener` API
- https://create.roblox.com/docs/reference/engine/classes/SoundService — Roblox 官方 `SoundService`（`VolumetricAudio`、`DistanceFactor = 3.33`、`CollectionService` 区域检测示例）
- https://create.roblox.com/docs/reference/engine/classes/SoundService/AmbientReverb — Roblox 官方确认 `AmbientReverb` 仅作用于旧版 `Sound`
- https://devforum.roblox.com/t/volumetric-sounds-public-release/1894881 — Roblox 官方公告：旧版 `SoundService.VolumetricAudio` 仅支持 `Block`/`Cylinder`/`Ball`
- https://devforum.roblox.com/t/volumetric-audio-for-audioemitter/5007277 — DevForum（2026 年 11 月）确认 `AudioEmitter` 仍无原生体积发射模式
- https://devforum.roblox.com/t/ways-to-smoothly-transition-ambient-audio/2398912 — DevForum `GetPartBoundsInBox` 每 ~0.2 s 轮询平滑切换环境音实践
- https://devforum.roblox.com/t/introducing-overlapparams-new-spatial-query-api/1435720 — Roblox 官方 `OverlapParams` 与 `WorldRoot:GetPartBoundsInBox` 空间查询文档
- https://www.red5.net/blog/streaming-at-the-speed-of-thought/ — 干燥空气 68°F 声速 `~343 m/s` 与雷电距离延迟物理依据
- https://selektaudio.com/sound-lab/textures/atmosphere — 环境底噪混音基准（低于人声约 ~20 dB 与区域渐变过渡）
