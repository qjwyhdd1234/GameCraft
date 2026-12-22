# GameCraft · 音频母线架构、响度标准与动态混音/闪避（Audio Architecture, Loudness & Dynamic Mixing）

> 适用场景：全游戏音频母线（Bus/Submix）规划、响度标准（LUFS/dBTP）统一、战斗与对话自动闪避（Sidechain Ducking）、频段让位（EQ Carving）与 Roblox 新音频图（`AudioFader`/`AudioCompressor`/`AudioFilter`/`AudioLimiter`/`Wire`）落地。

## 1. 全流程步骤

1. **确立母线层级与优先级（Bus Hierarchy）**：
   - 在客户端构建统一母线树，按信息优先级从高到低分层：`Dialogue / 关键提示 > UI / HUD > Combat SFX > Foley / 脚步 > Ambience / 环境 > Music / BGM`，最终全部汇入 `MasterFader -> MasterLimiter -> AudioDeviceOutput`。
   - **隔离原则**（Wwise HDR 混音实践）：将 **Dialogue、Music、非叙事 UI/HUD 与过场动画**独立于战斗 SFX 动态总线之外，用侧链压缩（Sidechain）或总线淡入淡出跨组让位，避免 SFX 爆发误压掉台词或 UI 反馈；辅助混响（Aux Reverb）总线须与干声（Dry）遵守同一动态规则，防止湿声相对干声暴涨。
2. **设定目标响度与真峰值天花板**：
   - 主机/PC 端按 **ITU-R BS.1770 / Sony ASWG-R001** 对齐 **-24 LKFS（= LUFS）** 综合响度（EBU R128 为 `-23 LUFS ±1 LU`，ATSC A/85 为 `-24 LKFS ±2 LU`），移动端/便携端按 ASWG-R001 便携规范对齐 **-18 LUFS**（或互联网/手游常用 `-16 ~ -18 LUFS`），全平台真峰值（True Peak）上限锁定 **`-1 dBTP`**（ATSC A/85 为 `-2 dBTP`）。
   - 短瞬态音效（爆炸、武器、技能）按 **Momentary Max（0.4 s 窗）** 归档电平，循环环境与 BGM 按 **Integrated** 归档电平。
3. **减法 EQ 频段让位（EQ Carving）**：
   - 在 `FoleyFader` 与 `AmbienceFader` 进入主总线前串联高通滤波器（`AudioFilter`，`FilterType = Enum.AudioFilterType.Highpass12dB`，`Frequency = 80..120 Hz`，`Q = math.sqrt(2) / 2` ≈ `0.707`），切掉无关低频浑浊，为重击、爆炸与低音留出动态余量（Headroom）。
   - 在对话活跃期间，若需保留 BGM 节奏感又让清人声，优先做 **1–4 kHz** 中高频让位或温控侧链压低。
4. **搭建侧链闪避（Sidechain Ducking）与主总线限幅**：
   - 在 `MusicFader` 下游挂载 `AudioCompressor`，将 `DialogueFader`（及重击/Boss 咆哮子总线）通过 `Wire` 接入其 **`TargetName = "Sidechain"`** 引脚，配置快速启动（Attack `5–30 ms`）与平滑释放（Release `300–800 ms`），让 BGM 自动让路再无痕恢复。
   - 效果链末端（紧贴 `AudioDeviceOutput` 前）强制放置 `AudioLimiter`（`MaxLevel = -1` dB，`Release = 0.05` s）作为防数字削波（Digital Clipping）的最终安全阀。
5. **暴露玩家独立音量控制与可热调配置**：
   - 将主音量、音乐、音效、语音、环境音量收口到 `AudioMixConfig`，所有 dB 设定通过 `10 ^ (dB / 20)` 换算为线性倍率驱动对应 `AudioFader.Volume`（或旧版 `SoundGroup.Volume`）。

## 2. 常青品质与审美标准

- **清晰度优先于绝对响度**：优秀的混音不是把所有音轨都拉满，而是让玩家在激战中依然能一耳听清“危险预警 > 自己命中 > 队友/NPC 台词 > 音乐情绪”。
- **动态余量与抗听觉疲劳**：保留合理动态范围，避免持续逼近 `0 dBFS` 导致高频刺耳与听觉疲劳；任何单次代表性实机游玩（建议 ≥ 30 分钟连续采样）都不应出现持续爆音或音量忽大忽小。
- **无痕闪避**：闪避恢复（Release）必须平滑自然，玩家在对话结束或重击过后应感到音乐“顺滑回流”，而不是突然“啪”一声弹回（Pumping 呼吸效应）。
- **单声道 vs 立体声电平校准**：单声道资源居中声像渲染时与立体声可能存在约 `~3 dB` 感知差异，最终电平务必在真实总线上下文中实听校准。

## 3. 量化参数与反模式

| 参数项 | 推荐数值 / 范围 | 依据 / 说明 |
| :--- | :--- | :--- |
| PC / 主机目标综合响度 | **-24 LKFS / LUFS**（±1~2 LU） | ITU-R BS.1770 / Sony ASWG-R001 / ATSC A/85 |
| 移动端 / 便携目标响度 | **-18 LUFS**（常用 `-16 ~ -18 LUFS`） | Sony ASWG-R001 Portable / AES 讨论参考 |
| 真峰值上限（True Peak） | **`-1 dBTP`**（`AudioLimiter.MaxLevel = -1`） | Sony ASWG-R001 / EBU R128 |
| 非低频总线高通（HPF） | **`80–120 Hz`**，`Highpass12dB`，`Q = 0.707` | 清理低频泥泞，给重击/爆炸留余量 |
| 侧链闪避起音（Attack） | **`0.005–0.030 s`**（5–30 ms） | Roblox `AudioCompressor.Attack` 单位为**秒** |
| 侧链闪避释放（Release） | **`0.30–0.80 s`**（语音常用 `~0.60 s`） | Roblox `AudioCompressor.Release` 单位为**秒** |
| 侧链压缩比（Ratio） | **`4:1` 起步**（HDR 参考 2:1 / 4:1） | 2:1 易于心算，+20 dB 优先级差压低次要轨 -10 dB |
| `AudioFader.Volume` | 线性倍率 **`0 ~ 10`**（非 dB） | dB 转线性：`math.clamp(10 ^ (db / 20), 0, 10)` |
| `AudioCompressor` 阈值 | **`-60 ~ 0 dB`**（`MakeupGain`: `-30 ~ 30 dB`） | 侧链引脚必须显式指定 `TargetName = "Sidechain"` |

**典型反模式（严禁出现）**：
- 把所有声音直接挂到默认输出，不做总线分层，玩家在设置里无法单独关掉 BGM。
- 用 `AudioEqualizer` 去做 `80–120 Hz` 高通滤波（其 `MidRange` 下限硬锁在 **`200 Hz`**，根本切不到 100 Hz）。
- 混用 dB 与线性倍率，或把毫秒直接填给 `AudioCompressor.Attack`/`Release`（例如填 `15` 而不是 `0.015` 秒，导致压缩器卡死）。
- 把 `AudioLimiter` 放在 `AudioFader` 上游或完全不放限幅器，导致多技能叠加直接削波炸耳。

## 4. 当前阶段（S1–S3）避坑要点

1. **单位陷阱双核查**：
   - `AudioFader.Volume`、`AudioPlayer.Volume`、`SoundGroup.Volume` 是**线性倍率（`0..10`）**；而 `AudioCompressor.Threshold`/`MakeupGain`、`AudioLimiter.MaxLevel`、`AudioEqualizer.*Gain`、`AudioFilter.Gain` 是**分贝（dB）**。
   - `AudioCompressor.Attack`（`0.0001–0.5`）、`Release`（`0.01–5`）和 `AudioLimiter.Release`（`0.001–1`）全部以**秒**为单位，绝不要填毫秒数值。
2. **必须用 `AudioFilter` 做 80–120 Hz 高通**：`AudioEqualizer.MidRange` 的有效区间是 `200–20000 Hz`，无法处理 200 Hz 以下的低切；高通必须用 `AudioFilter`（`FilterType = Enum.AudioFilterType.Highpass12dB`）。
3. **效果链顺序不可颠倒**：例如 `AudioChorus -> AudioDistortion` 与反向串联听感完全不同；`AudioLimiter` 必须固定放在整条母线链最末端（紧贴 `AudioDeviceOutput`）。
4. **`Wire.Connected` 静默断连排查**：忘记设置 `Wire.SourceInstance` / `TargetInstance`、侧链线忘记写 `TargetName = "Sidechain"`、或构图成环（Cyclic Graph）都会让 `Wire.Connected == false` 且无声报错。开发期应写断言校验每条 `Wire.Connected`。
5. **新旧 API 不混线**：旧版 `SoundGroup` 不支持 `Wire` 与侧链压缩；新项目统一采用 `AudioPlayer/AudioFader/AudioCompressor/AudioLimiter/Wire` 图架构。

### 黄金 Luau 代码片段（客户端母线树 + 高通让位 + 侧链闪避 + 主限幅）

```luau
--!strict
local SoundService = game:GetService("SoundService")

local AudioMixBus = {}

local function dbToLinear(db: number): number
	return math.clamp(10 ^ (db / 20), 0, 10)
end

local function wireTo(source: Instance, target: Instance, targetPin: string?): Wire
	local w = Instance.new("Wire")
	w.SourceInstance = source
	w.SourceName = "Output"
	w.TargetInstance = target
	w.TargetName = targetPin or "Input"
	w.Parent = target
	assert(w.Connected, (`[AudioMixBus] Wire failed: {source.Name} -> {target.Name}.{w.TargetName}`))
	return w
end

function AudioMixBus.create()
	local root = Instance.new("Folder")
	root.Name = "ClientAudioBusGraph"
	root.Parent = SoundService

	local function makeFader(name: string, defaultDb: number): AudioFader
		local f = Instance.new("AudioFader")
		f.Name = name
		f.Volume = dbToLinear(defaultDb)
		f.Parent = root
		return f
	end

	local masterFader = makeFader("MasterFader", 0)
	local dialogueFader = makeFader("DialogueFader", 0)
	local uiFader = makeFader("UIFader", -3)
	local combatFader = makeFader("CombatFader", -2)
	local foleyFader = makeFader("FoleyFader", -6)
	local ambienceFader = makeFader("AmbienceFader", -12)
	local musicFader = makeFader("MusicFader", -8)

	-- 非低频总线 100 Hz 高通让位（AudioEqualizer 下限 200 Hz，必须用 AudioFilter）
	local hpf = Instance.new("AudioFilter")
	hpf.Name = "LowCut100Hz"
	hpf.FilterType = Enum.AudioFilterType.Highpass12dB
	hpf.Frequency = 100
	hpf.Q = math.sqrt(2) / 2
	hpf.Parent = root

	-- 音乐总线侧链闪避（对话 / 重击压低 BGM）
	local musicDucker = Instance.new("AudioCompressor")
	musicDucker.Name = "MusicSidechainDucker"
	musicDucker.Threshold = -18
	musicDucker.Ratio = 4
	musicDucker.Attack = 0.015 -- 15 ms（秒）
	musicDucker.Release = 0.45 -- 450 ms（秒）
	musicDucker.MakeupGain = 0
	musicDucker.Parent = root

	-- 主总线真峰值安全限幅（-1 dBTP 防爆音）
	local masterLimiter = Instance.new("AudioLimiter")
	masterLimiter.Name = "MasterSafetyLimiter"
	masterLimiter.MaxLevel = -1
	masterLimiter.Release = 0.05
	masterLimiter.Parent = root

	local output = Instance.new("AudioDeviceOutput")
	output.Name = "LocalDeviceOutput"
	output.Parent = root

	-- 路由连线
	wireTo(foleyFader, hpf)
	wireTo(ambienceFader, hpf)
	wireTo(hpf, masterFader)

	wireTo(musicFader, musicDucker, "Input")
	wireTo(dialogueFader, musicDucker, "Sidechain")
	wireTo(combatFader, musicDucker, "Sidechain")
	wireTo(musicDucker, masterFader)

	wireTo(dialogueFader, masterFader)
	wireTo(uiFader, masterFader)
	wireTo(combatFader, masterFader)
	wireTo(masterFader, masterLimiter)
	wireTo(masterLimiter, output)

	return {
		Root = root,
		Master = masterFader,
		Dialogue = dialogueFader,
		UI = uiFader,
		Combat = combatFader,
		Foley = foleyFader,
		Ambience = ambienceFader,
		Music = musicFader,
		SetBusDb = function(bus: AudioFader, db: number)
			bus.Volume = dbToLinear(db)
		end,
	}
end

return AudioMixBus
```

## 5. 专属实机验收红线

- **独立音量开关验证**：在设置中依次将 `Music`、`Combat`、`Ambience`、`UI`、`Dialogue` 单独拉至静音，对应类别必须 100% 静音且不影响其他总线。
- **侧链闪避实测**：触发 NPC 对话或重击特写时，BGM 明显平滑退让，结束 0.4–0.8 s 内平滑回升，无生硬断层或抽搐泵感。
- **零爆音防削波**：同时触发 5 个以上技能爆炸与 BGM 叠加时，Studio Audio 计量条不得持续标红削波，`MasterSafetyLimiter` 保持 `MaxLevel <= -1 dB` 且无 `Bypass = true`。
- **零断线校验**：客户端启动后遍历母线图下全部 `Wire`，100% 满足 `Wire.Connected == true` 且无循环图警告。

## 6. 人类开发者教学与实战来源

- http://gameaudiopodcast.com/ASWG-R001.pdf — Sony ASWG-R001 游戏响度规范（-24 LKFS 主机目标、-1 dBTP 真峰值、ITU-R BS.1770-3 计量）
- https://ansoaudio.com/2016/07/27/loudness-and-metering-in-game-audio/ — 游戏音频响度计量综述（EBU R128 -23 LUFS / -1 dBTP、ATSC A/85 -24 LKFS / -2 dBTP、ASWG-R001 便携 -18 LUFS 与 ≥30 分钟采样窗口）
- https://dev.epicgames.com/community/learning/tutorials/zwEJq/unreal-engine-fab-audio-tools-case-study-2-audio-normalizer — 音频标准化案例（ITU-R BS.1770-5、ASWG-R001 v1.2 与单声道/立体声 -3 dB 感知偏差）
- https://www.audiokinetic.com/ja/community/blog/wwise-hdr-overview-and-best-practices-for-game-mixing/ — PlayStation Studios 资深音效师 Wwise HDR 混音指南（比率、包络、Active Range、辅助混响一致与对话/音乐独立出线）
- https://www.gamedeveloper.com/audio/the-game-audio-mixing-revolution — Rob Bridgett 经典游戏混音复盘（动态范围、优先级快照与防听觉疲劳）
- https://voicefinder.io/en/blog/audio-ducking — 侧链闪避参数指南（Attack 5–30 ms、Hold ~350 ms、Release 300–800 ms、4:1+ 压缩比与 1–4 kHz 人声让位）
- https://www.steinberg.net/cubase/learn/5-essential-tips-to-get-a-better-mix/ — 减法 EQ 混音教程（非低频音轨 80–120 Hz 高通去泥泞）
- https://create.roblox.com/docs/reference/engine/classes/AudioCompressor — Roblox 官方 `AudioCompressor` API（`Attack`/`Release` 秒单位、`Threshold`、`Ratio`、`Sidechain` 引脚）
- https://create.roblox.com/docs/reference/engine/classes/AudioFader — Roblox 官方 `AudioFader` API（`Volume` 0–10 线性倍率与 `Bypass`）
- https://create.roblox.com/docs/reference/engine/classes/AudioLimiter — Roblox 官方 `AudioLimiter` API（`MaxLevel` -12~0 dB、`Release` 0.001~1 s）
- https://create.roblox.com/docs/reference/engine/classes/AudioEqualizer — Roblox 官方 `AudioEqualizer` API（`MidRange` 下限 200 Hz 约束说明）
- https://create.roblox.com/docs/reference/engine/classes/AudioFilter — Roblox 官方 `AudioFilter` API（`Highpass12dB`、20–22000 Hz 与平直 Butterworth `Q = sqrt(2)/2`）
- https://create.roblox.com/docs/reference/engine/classes/Wire — Roblox 官方 `Wire` API（`Connected`、`SourceInstance`/`TargetInstance`/`TargetName`）
- https://create.roblox.com/docs/reference/engine/classes/AudioDeviceOutput — Roblox 官方 `AudioDeviceOutput` API
- https://create.roblox.com/docs/reference/engine/classes/SoundGroup/Volume — Roblox 官方旧版 `SoundGroup.Volume`（0–10 线性倍率）参考
