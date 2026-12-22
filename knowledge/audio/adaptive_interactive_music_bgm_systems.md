# GameCraft · 自适应动态配乐、垂直分层与水平无缝切段（Adaptive Interactive Music & BGM Systems）

> 适用场景：探索/潜行/紧张/战斗/Boss 态无缝动态音乐切换、垂直多轨分茎（Vertical Layering）、水平节拍量化切段（Horizontal Re-sequencing）、等功率交叉淡化（Equal-Power Crossfade）与 Roblox `AudioPlayer` 采样级同步调度。

## 1. 全流程步骤

1. **选择配乐架构（垂直分层 + 水平切段混合范式）**：
   - **垂直分层（Vertical Re-orchestration / Layering）**：同 BPM、同长度的多条分茎（如 `Exploration` 钢琴弦乐、`Tension` 低音脉冲、`Combat` 打击乐铜管、`Boss` 合唱）**同步起播**，随战斗强度平滑推拉各自 `AudioFader.Volume`。优势是毫秒级实时响应强度变化，代价是同时驻留多轨内存且不改变和声走向。
   - **水平切段（Horizontal Re-sequencing）**：按段落拆分曲目（前奏 Intro、主循环 Body、战斗段、胜利尾声），在**节拍/小节边界（Bar/Beat Quantized）**配合过渡尾音（Dovetail）或短过门（Stinger）切换。优势是和声调式自由、内存占用低，代价是需等待下一拍/小节落点。
   - **混合架构（行业标准）**：跨大区域或大状态（主城 → 副本 → Boss 战）用**水平切段**；同一状态内的强度梯度（遭遇小怪 → 激战 → 残血）用**垂直分层**。
2. **用等功率淡化（Equal-Power Crossfade）消除中点音量塌陷**：
   - 两条不相关曲目交叉淡化时，线性淡化（`1 - t` 与 `t`）在 `t = 0.5` 中点处总功率为 `0.5² + 0.5² = 0.5`，会造成人耳可闻的 **`-3 dB` 音量塌陷**。
   - 必须改用**等功率正余弦曲线**：`outGain = math.cos(t * math.pi / 2)`，`inGain = math.sin(t * math.pi / 2)`，保证 `outGain² + inGain² = 1` 能量恒定。
3. **基于 `SoundService:GetMixerTime()` 做采样级起播与节拍切段**：
   - 先将全部音乐分茎设 `AutoLoad = true`、`Looping = true`，等待所有分茎 `IsReady == true` 后，取 `local startTime = SoundService:GetMixerTime() + 0.1`，对全部 `AudioPlayer` 统一调用 `stem:Play(startTime)`，实现无帧率抖动的**采样级锁相起播**。
   - 同一资源实现“前奏 + 主体无缝循环”时，直接配置 `AudioPlayer.PlaybackRegion` 与 `AudioPlayer.LoopRegion = NumberRange.new(introEndSec, loopEndSec)`，严禁在脚本里用 `task.wait()` 轮询重置 `TimePosition`。
   - 水平切段按 `beatDur = 60 / bpm`、`barDur = beatDur * beatsPerBar` 计算下一个小节边界 `nextBarTime`，同步预约 `oldPlayer:Stop(nextBarTime + tailOverlap)` 与 `newPlayer:Play(nextBarTime)`；若状态在落点前反悔，用返回的 `actionId` 调 `player:Cancel(actionId)` 取消预约。
4. **规划“留白与防抖滞回（Silence & Hysteresis）”**：
   - 在音乐设计文档中明确哪些探索段应留白给环境声景，不要让 BGM 全程填满榨干玩家情绪。
   - 战斗音乐状态机设置进入/退出滞回（如遇敌立即进战斗，脱战持续 5–8 秒无威胁再淡出回探索），严禁小怪擦肩或每 10 秒进出潜行就反复切歌。

## 2. 常青品质与审美标准

- **零咔哒零断拍**：无论是循环回绕点、垂直轨淡入还是水平小节切段，都听不出丝毫爆音（Pop/Click）、漏拍或音量骤降。
- **素材格式无头尾静音**：无缝循环与切段素材统一以 **`.wav` 或 `.ogg`** 交付导出（48 kHz 优先对齐引擎内部采样率），避免 `.mp3` 编码器填充元数据造成循环缝隙卡顿。
- **情绪有呼吸感**：高潮前的留白、战后平滑收尾与过渡过门（Stinger）比全程轰炸更有史诗感。
- **状态防抖克制**：偶发小冲突不轻易打断当前区域主题曲，避免音乐频繁“精神分裂”切歌。

## 3. 量化参数与反模式

| 参数项 | 推荐数值 / 范围 | 依据 / 说明 |
| :--- | :--- | :--- |
| 等功率交叉淡化公式 | `out = cos(t·π/2)`，`in = sin(t·π/2)` | `out² + in² = 1`，消除线性淡化 `-3 dB` 中点塌陷 |
| 节拍/小节时长公式 | `beat = 60 / bpm`，`bar = beat * beatsPerBar` | 水平切段严格对齐小节线 |
| 无缝循环音频格式 | **`.wav` / `.ogg`**（`48 kHz` 对齐引擎） | `.mp3` 编码填充会产生 ~24 ms 循环静音缝 |
| 采样级同步起播余量 | `startTime = SoundService:GetMixerTime() + 0.1` | 预留 100 ms 调度缓冲确保所有分茎同采样起播 |
| 漂移纠偏阈值 | 仅在 `|drift| > 0.05 s` 时微调 | 避免频繁重设 `TimePosition` 引发咔哒声 |
| `AudioPlayer` 音量范围 | `AudioPlayer.Volume` / `AudioFader.Volume`: **`0 ~ 10`** | 推荐由外接 `AudioFader` 控制各轨淡入淡出 |

**典型反模式（严禁出现）**：
- 在 `task.wait()` 或 `Heartbeat` 里轮询 `TimePosition >= loopEnd` 再手动归零——帧率抖动必导致循环缝隙反复“啪啪”爆音与多轨相位漂移。
- 未等所有分茎 `IsReady == true` 就逐个调用无参 `stem:Play()`，导致鼓点与旋律错拍半秒。
- 把 `SoundService:GetMixerTime()` 通过 RemoteEvent 发给其他客户端做全服同步（官方文档明确指出该时钟起点随机且因设备而异，**仅限本机本地调度**）。
- 监听 `AudioPlayer.Ended` 来检测循环结束或手动停止（`Looping == true` 或提前 `Stop()` 时 `Ended` **不会触发**，应监听 `Looped` 或 `IsPlaying` 变更）。

## 4. 当前阶段（S1–S3）避坑要点

1. **内部 48 kHz 重采样与循环爆音**：Roblox 内部混音器固定运行在 **48 kHz**；使用 `22050 Hz` 等低采样率制作极短单周期或紧贴波形边界的 `LoopRegion` 时可能因重采样模糊产生循环爆音，音乐循环源统一按 **48 kHz** 导出并在过零点（Zero-Crossing）裁切。
2. **弃用 `AudioPlayer.AssetId`**：使用 `AudioPlayer.Asset` 或 `AudioPlayer.AudioContent`。
3. **内存压力下 `IsReady` 可能退回 `false`**：在触发切换前务必检查 `player.IsReady`，避免静音空切。
4. **本地独享播放**：`SoundService.RespectFilteringEnabled` 默认 `true`，客户端本地播放音乐互不干扰；切忌在服务端创建全局音乐 `AudioPlayer` 广播。

### 黄金 Luau 代码片段（锁相垂直分层 + 等功率交叉淡化 + 节拍量化切段）

```luau
--!strict
local RunService = game:GetService("RunService")
local SoundService = game:GetService("SoundService")

export type StemSpec = {
	Name: string,
	Asset: string,
	LoopStart: number,
	LoopEnd: number,
}

local AdaptiveMusic = {}

local function wire(src: Instance, dst: Instance): Wire
	local w = Instance.new("Wire")
	w.SourceInstance = src
	w.TargetInstance = dst
	w.Parent = dst
	return w
end

function AdaptiveMusic.createVerticalRig(musicBus: AudioFader, stems: { StemSpec }, bpm: number, beatsPerBar: number)
	local folder = Instance.new("Folder")
	folder.Name = "AdaptiveMusicRig"
	folder.Parent = SoundService

	local players: { [string]: AudioPlayer } = {}
	local faders: { [string]: AudioFader } = {}
	local currentGains: { [string]: number } = {}
	local targetGains: { [string]: number } = {}

	for _, spec in stems do
		local p = Instance.new("AudioPlayer")
		p.Name = spec.Name .. "Player"
		p.Asset = spec.Asset
		p.AutoLoad = true
		p.Looping = true
		if spec.LoopEnd > spec.LoopStart then
			p.LoopRegion = NumberRange.new(spec.LoopStart, spec.LoopEnd)
		end
		p.Parent = folder

		local f = Instance.new("AudioFader")
		f.Name = spec.Name .. "Fader"
		f.Volume = 0
		f.Parent = folder

		wire(p, f)
		wire(f, musicBus)

		players[spec.Name] = p
		faders[spec.Name] = f
		currentGains[spec.Name] = 0
		targetGains[spec.Name] = 0
	end

	local startMixerTime = 0
	local barDuration = (60 / bpm) * beatsPerBar

	-- 等所有分茎 IsReady 后采样级同帧起播
	local function startAllLocked(initialStem: string)
		for _, p in players do
			local deadline = os.clock() + 8
			while not p.IsReady and os.clock() < deadline do
				task.wait(0.05)
			end
		end
		startMixerTime = SoundService:GetMixerTime() + 0.1
		for name, p in players do
			local g = if name == initialStem then 1 else 0
			currentGains[name] = g
			targetGains[name] = g
			faders[name].Volume = g
			p:Play(startMixerTime)
		end
	end

	-- 计算下一个小节对齐时间戳（供水平切段 / 过门 Stinger 预约）
	local function getNextBarMixerTime(): number
		local now = SoundService:GetMixerTime()
		if startMixerTime <= 0 or now <= startMixerTime then
			return now + 0.05
		end
		local elapsed = now - startMixerTime
		local barsPassed = math.ceil(elapsed / barDuration)
		return startMixerTime + barsPassed * barDuration
	end

	-- 等功率平滑过渡（out = cos, in = sin，消除线性 -3 dB 中点塌陷）
	local fadeDuration = 1.5
	local fadeProgress: { [string]: { From: number, To: number, T: number } } = {}

	local function setStemTarget(name: string, target: number, durationSec: number?)
		local clamped = math.clamp(target, 0, 1)
		targetGains[name] = clamped
		fadeDuration = math.max(durationSec or 1.5, 0.05)
		fadeProgress[name] = { From = currentGains[name] or 0, To = clamped, T = 0 }
	end

	local conn = RunService.Heartbeat:Connect(function(dt: number)
		for name, st in fadeProgress do
			st.T = math.min(1, st.T + dt / fadeDuration)
			local t = st.T
			local g: number
			if st.To > st.From then
				-- 淡入用 sin(t * pi / 2)
				g = st.From + (st.To - st.From) * math.sin(t * math.pi * 0.5)
			else
				-- 淡出用 cos(t * pi / 2)
				g = st.To + (st.From - st.To) * math.cos(t * math.pi * 0.5)
			end
			currentGains[name] = g
			faders[name].Volume = g
			if t >= 1 then
				fadeProgress[name] = nil
			end
		end
	end)

	return {
		Players = players,
		Faders = faders,
		StartAllLocked = startAllLocked,
		SetStemTarget = setStemTarget,
		GetNextBarMixerTime = getNextBarMixerTime,
		Destroy = function()
			conn:Disconnect()
			folder:Destroy()
		end,
	}
end

return AdaptiveMusic
```

## 5. 专属实机验收红线

- **多轨锁相零漂移**：连续播放探索+战斗双分茎 3 分钟以上，鼓点与旋律始终严丝合缝，无重影错拍。
- **循环零爆音**：完整听过前奏进入 `LoopRegion` 及至少 3 次完整循环衔接点，无“啪”咔哒声或明显静音缝。
- **等功率过渡饱满**：探索态切战斗态交叉淡化中点无明显音量塌陷感，反切回探索态自然回落。
- **状态防抖**：快速进出遇敌边界 3 次，音乐不会抖动狂切或遗留幽灵音轨。

## 6. 人类开发者教学与实战来源

- https://create.roblox.com/docs/reference/engine/classes/AudioPlayer — Roblox 官方 `AudioPlayer` API（`LoopRegion`、`PlaybackRegion`、`IsReady`、`Play(atTime)`/`Stop(atTime)`/`Cancel`）
- https://create.roblox.com/docs/reference/engine/classes/AudioFader — Roblox 官方 `AudioFader` API（`Volume` 0–10 与总线淡入淡出）
- https://create.roblox.com/docs/reference/engine/classes/SoundService — Roblox 官方 `SoundService:GetMixerTime()`（本机采样级时钟及不可跨网同步说明）与 `RespectFilteringEnabled`
- https://create.roblox.com/docs/audio/effects — Roblox 官方音频总线与侧链闪避配置文档
- https://devforum.roblox.com/t/some-looped-audios-make-a-repeating-popping-noise/4751982 — DevForum 实证 `task.wait()` 轮询循环爆音、`LoopRegion` 接缝与 48 kHz 内部重采样问题
- https://devforum.roblox.com/t/new-audio-api-beta-elevate-sound-and-voice-in-your-experiences/2848873?page=23 — DevForum `AudioPlayer` 多轨分茎同步与漂移讨论
- https://devforum.roblox.com/t/sound-and-audioplayer-timeposition-increases-even-when-playbackspeed-is-0-in-studio/3672079 — DevForum `PlaybackSpeed = 0` 时 `TimePosition` 推进缺陷及 2025 年 6 月修复记录
- https://starchild.music/blog/how-video-game-music-adapts — 动态游戏配乐教程（水平切段、垂直分层与 FMOD/Wwise 过渡范式）
- https://www.audiokinetic.com/en/community/blog/about-dynamic-music-design-part-1-design-classification/ — Audiokinetic Wwise 动态音乐设计分类（垂直混音、水平重排与 MIDI 自适应）
- https://www.thegameaudioco.com/making-your-game-s-music-more-dynamic-vertical-layering-vs-horizontal-resequencing — 垂直分层 vs 水平切段优劣对比与混合配乐实践
- https://www.gamedeveloper.com/audio/design-with-music-in-mind-a-guide-to-adaptive-audio-for-game-designers — Game Developer 动态配乐设计文档、Dovetail 衔接与留白策略指南
- https://vector-dsp.com/blog/dry-wet-gain-match/ — 线性淡化 vs 等功率交叉淡化（`cos`/`sin`）能量数学推导
- https://dsp.stackexchange.com/questions/14754/equal-power-crossfade — Signal Processing SE 不相关信号等功率淡化平方和恒等于 1 证明
- https://www.reddit.com/r/gamedev/comments/1yg2ok/3_simple_methods_for_implementing_adaptive_music/ — 独立开发者动态音乐避坑（避免 `.mp3` 循环静音与高频切态）
