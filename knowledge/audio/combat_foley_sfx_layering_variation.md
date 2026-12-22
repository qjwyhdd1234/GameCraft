# GameCraft · 战斗打击音效、拟音三层叠加与反疲劳变体设计（Combat & Foley SFX Layering & Variation）

> 适用场景：近战/远程打击感音效分层、武器挥砍与受击材质反馈、角色脚步地面材质识别（Foley）、UI/连击奖励音效心理声学，以及彻底消除“机枪复读感（Machine-Gun Effect）”的变体系统。

## 1. 全流程步骤

1. **拆解战斗打击三层结构（Transient + Body + Tail）**：
   - **瞬态攻击层（Transient / Attack）**：极短清脆的撞击/金属刮擦/裂响，决定打击的“即时响应感”和速度感（短切收尾显快，长尾显重）。
   - **厚重躯干层（Body / Weight）**：中低频闷响与次低频重击（Thump / Sub），赋予力量与物理质量感。
   - **材质尾音与修饰层（Tail / Debris / Sweetener）**：碎石、火星、空气破空（Whoosh）与低频余震，用于区分命中材质（木、铁、血肉、护盾）和尺度大小。
2. **绑定动画事件与顿帧同步（Zero Arbitrary Timers）**：
   - 脚步、挥砍破空（Whoosh）和命中爆发严禁靠写死的 `task.wait()` 盲猜时机，必须绑定动画 `AnimationTrack:GetMarkerReachedSignal("Footstep" / "Swing" / "Hit")` 或精确命中判定帧。
   - 重击命中搭配 **3–6 帧 Hitstop（60 fps 下约 50–100 ms）** 时，瞬态层在命中第 0 帧准点爆发，尾音层顺延释放。
3. **搭建反机枪复读系统（Shuffle-Bag + 独立随机化）**：
   - 任何在一局游戏中会被连续听到 2 次以上的音效（脚步、普攻、拾取、点击）必须准备 **3–5 个资产变体**，放入 **洗牌袋（Shuffle-Bag / Round-Robin）** 并禁止连续重复上一次（或最近 2–3 次）播过的样本。
   - 对每个触发层独立施加微幅音高随机（Roblox `PlaybackSpeed` 推荐 **`0.92–1.08`**，约 ±1.4 半音；通用中间件常用 ±2 半音内）与音量微抖动（**`±1 dB`**，即线性倍率 `0.89–1.12`）。
   - 利用分层排列组合放大资产复利：4 个瞬态 × 4 个厚重层 × 3 个尾音 = 仅用 11 条素材即可生成 **48 种**不重样打击声。
4. **实现脚步与环境材质精准探测（Raycast 取代 `FloorMaterial`）**：
   - 在脚步 `KeyframeMarker` 触发时，从 `HumanoidRootPart` 向下发射短距离 `workspace:Raycast`（过滤角色自身），读取命中 `result.Material`（`Enum.Material`）映射到材质音效表（草地、石板、木头、金属、水洼），并配置默认兜底材质。
5. **设计 UI 与连击奖励音高阶梯**：
   - 微交互 UI 音效控制在 **100–300 ms** 内，起音干脆且混音电平低于核心战斗 SFX。
   - 确认/成功使用协和音程（如大三度），报错/禁止使用不协和音程（如小二度/三全音）；连击、拾取金币串使用音乐半音阶递增（`PlaybackSpeed = 2 ^ (step / 12)`）并在闲置超时后归零，设定最高音高上限防刺耳。

## 2. 常青品质与审美标准

- **听声辨材质与轻重**：闭上眼睛只听音频，就能清晰区分“轻击 vs 重击”“砍在铁甲 vs 砍在木盾”“踩在泥地 vs 踩在石阶”。
- **零复读疲劳**：连续奔跑 30 秒或连斩 15 刀时，人耳完全感知不到机械循环的节拍感或音高畸变。
- **音画毫秒级对齐**：挥剑破空先于命中瞬态，重击瞬态与火花粒子、震屏、Hitstop 同帧落下，绝无“人已落地半拍才出脚步声”的脱节感。
- **UI 克制不抢戏**：高频点击和悬停音效轻盈低疲劳，绝不比技能命中声更响。

## 3. 量化参数与反模式

| 参数项 | 推荐数值 / 范围 | 依据 / 说明 |
| :--- | :--- | :--- |
| 单动作素材变体数 | **3–5 个**（Shuffle-Bag 禁连播） | Wwise 建议 Avoid Repeating Last = 2–3 |
| 音高随机范围（自然拟音） | `PlaybackSpeed`: **`0.92–1.08`**（≈ ±1.4 半音） | 通用上限 ±2 半音，超出会显变声卡通感 |
| 音量微抖动（Volume Jitter） | **`±1 dB`**（线性倍率 `0.89–1.12`） | 打破机械等幅感而不破坏混音层级 |
| 重击 Hitstop 同步窗 | **3–6 帧**（60 fps ≈ **50–100 ms**） | 瞬态第 0 帧触发，尾音自然延展 |
| UI 微交互时长 | **`100–300 ms`** | 短促清晰，低疲劳，电平低于战斗 SFX |
| 连击半音阶公式 | `2 ^ (math.min(combo, 8) / 12)` | 每连击升 1 半音，封顶防高频尖刺 |
| `AudioPlayer.PlaybackSpeed` | 引擎范围 `0 ~ 20`（会同时改时长） | 优先用于微小防复读随机，零额外延迟 |
| `AudioPitchShifter.Pitch` | 引擎范围 `0.5 ~ 2`（不改时长） | 频域处理有 `WindowSize` 延迟，慎用于极短瞬态 |

**典型反模式（严禁出现）**：
- 脚步或连斩只用 1 个音频且固定 `PlaybackSpeed = 1`，听起来像老式电报机/机枪。
- 依赖 `Humanoid.FloorMaterial` 触发落地/脚步声，导致角色还在空中距地 3–5 个物理步时就提前播响脚步，或布娃娃状态下材质失准。
- 使用旧版 `PitchShiftSoundEffect` 却忘了它的默认 `Octave` 是 **`1.25`**（不是 `1.0`），一挂上去全员变花栗鼠，且官方文档明确警告其计算开销高昂。
- 每次攻击/脚步都 `Instance.new("AudioPlayer")` + `Instance.new("Wire")` 播完再销毁，造成高频 GC 抖动。

## 4. 当前阶段（S1–S3）避坑要点

1. **废弃属性 `AudioPlayer.AssetId`**：新版 `AudioPlayer` 已弃用 `AssetId`，必须改用 `AudioPlayer.Asset`（ContentId 字符串）或 `AudioPlayer.AudioContent`。
2. **用 `PlaybackSpeed` 而不是 `AudioPitchShifter` 做微抖动**：`AudioPitchShifter` 通过频域窗口（`WindowSize`）变调，窗口越大音质越好但**延迟越高**，会拖慢战斗瞬态的打击感；`±8%` 以内的防复读随机直接调 `AudioPlayer.PlaybackSpeed` 零延迟且几乎无音色畸变。
3. **旧版 `PitchShiftSoundEffect.Octave` 默认 `1.25`**：若项目仍兼容旧 `Sound`，挂载 `PitchShiftSoundEffect` 时务必显式重置 `Octave = 1`，并避免大规模并发使用。
4. **`Humanoid.FloorMaterial` 提前跳变坑**：DevForum 实测证实 `FloorMaterial` 在角色落地前 3–5 个物理步就可能从 `Air` 跳成地面材质；改用向下短射线 `workspace:Raycast(hrp.Position, Vector3.new(0, -4.5, 0), params)` 精准判定脚下材质。
5. **三层同时触发用对象池复用**：预先为高频角色/武器池化 `AudioPlayer` 实例（`AutoLoad = true` 并检查 `IsReady`），触发时只切换 `Asset`/`PlaybackSpeed`/`Volume` 并调用 `:Play()`。

### 黄金 Luau 代码片段（洗牌袋防复读 + 三层打击合成 + 射线材质脚步）

```luau
--!strict
local rng = Random.new()

-- 1) 洗牌袋（确保不连续重复上一次样本）
export type ShuffleBag = {
	Next: (self: ShuffleBag) -> string,
}

local function createShuffleBag(assets: { string }): ShuffleBag
	assert(#assets > 0, "ShuffleBag requires at least 1 asset")
	local order = table.clone(assets)
	local cursor = #order + 1
	local lastPlayed: string? = nil

	local function reshuffle()
		for i = #order, 2, -1 do
			local j = rng:NextInteger(1, i)
			order[i], order[j] = order[j], order[i]
		end
		if #order > 1 and order[1] == lastPlayed then
			order[1], order[2] = order[2], order[1]
		end
		cursor = 1
	end

	return {
		Next = function(_self: ShuffleBag): string
			if cursor > #order then
				reshuffle()
			end
			local pick = order[cursor]
			cursor += 1
			lastPlayed = pick
			return pick
		end,
	}
end

-- 2) 三层打击触发（瞬态 + 厚重 + 材质尾音，每层独立微随机）
local function playLayeredImpact(
	players: { Transient: AudioPlayer, Body: AudioPlayer, Tail: AudioPlayer },
	bags: { Transient: ShuffleBag, Body: ShuffleBag, Tail: ShuffleBag },
	baseVol: number
)
	local function fire(p: AudioPlayer, bag: ShuffleBag, gainScale: number)
		p.Asset = bag:Next()
		p.PlaybackSpeed = rng:NextNumber(0.92, 1.08)
		-- ±1 dB 音量微抖动（0.891 ~ 1.122）
		p.Volume = math.clamp(baseVol * gainScale * rng:NextNumber(0.89, 1.12), 0, 10)
		p.TimePosition = 0
		p:Play()
	end

	fire(players.Transient, bags.Transient, 1.0)
	fire(players.Body, bags.Body, 0.9)
	fire(players.Tail, bags.Tail, 0.75)
end

-- 3) 绑定动画 Footstep 标记 + 向下射线材质探测（避开 FloorMaterial 提前跳变坑）
local function bindCharacterFootsteps(
	character: Model,
	track: AnimationTrack,
	footstepPlayer: AudioPlayer,
	materialBags: { [Enum.Material]: ShuffleBag },
	fallbackBag: ShuffleBag
): RBXScriptConnection
	local hrp = character:WaitForChild("HumanoidRootPart") :: BasePart
	local rayParams = RaycastParams.new()
	rayParams.FilterType = Enum.RaycastFilterType.Exclude
	rayParams.FilterDescendantsInstances = { character }

	return track:GetMarkerReachedSignal("Footstep"):Connect(function()
		local hit = workspace:Raycast(hrp.Position, Vector3.new(0, -4.5, 0), rayParams)
		if not hit then
			return
		end
		local bag = materialBags[hit.Material] or fallbackBag
		footstepPlayer.Asset = bag:Next()
		footstepPlayer.PlaybackSpeed = rng:NextNumber(0.93, 1.07)
		footstepPlayer.Volume = rng:NextNumber(0.89, 1.12)
		footstepPlayer.TimePosition = 0
		footstepPlayer:Play()
	end)
end

-- 4) 连击/金币递增音高（按半音阶上升并封顶）
local function getComboPlaybackSpeed(comboCount: number, maxSteps: number?): number
	local capped = math.clamp(comboCount, 0, maxSteps or 8)
	return 2 ^ (capped / 12)
end

return {
	createShuffleBag = createShuffleBag,
	playLayeredImpact = playLayeredImpact,
	bindCharacterFootsteps = bindCharacterFootsteps,
	getComboPlaybackSpeed = getComboPlaybackSpeed,
}
```

## 5. 专属实机验收红线

- **反机枪复读验证**：连续触发同一脚步或普攻 10 次，不得出现相邻两次完全相同音色与音高的机械复读感；`PlaybackSpeed` 维持在自然波动区间无怪异变调。
- **材质切换准确**：角色从草地走上石桥再走入木屋，脚步声实时切换对应材质且空中起跳/未落地前不提前误触发。
- **三层打击同帧同步**：录屏逐帧核对，命中瞬态与 Hitstop/受击粒子同帧对齐，无明显音画滞后。
- **零每帧实例化**：连续高频攻击 20 秒，未反复创建销毁 `AudioPlayer`/`Wire`，无内存爬升或掉帧尖刺。

## 6. 人类开发者教学与实战来源

- https://www.daviddumaisaudio.com/how-to-turn-thunder-into-massive-explosion-sound-effects/ — 爆炸与重击音效分层拆解（Transient 瞬态、Body/Sub 厚重层与中高频/低频 Tail 尾音）
- https://sinfullstudios.com/game-feel-why-games-feel-different/ — 游戏手感音频规范（3–6 帧 Hitstop、低频 Thump 叠加、短长尾音节奏感与动画通知同步）
- https://cursa.app/en/article/game-feel-how-to-make-your-game-controls-feedback-and-movement-instantly-satisfying — 手感音效清单（Thump + Crack + Whoosh 分层、瞬态清晰度与音高音量随机化）
- https://www.musicradar.com/tuition/tech/how-to-avoid-the-machine-gun-effect-using-round-robin-sampling-632302 — Round-Robin 轮播采样消除“机枪效应”教程
- https://www.skillsdirectory.com/skills/neversight-game-audio — 音频中间件实战参数（3–5 变体、Shuffle 模式、Avoid Repeating Last 2–3、±2 半音、±1 dB）
- https://sfxengine.com/blog/best-practices-for-game-ui-sounds — 游戏 UI 音效设计规范（100–300 ms 微交互时长、协和/不协和音程、上升音高轮廓与低疲劳混音）
- https://create.roblox.com/docs/audio/effects — Roblox 官方音频效果文档（`AudioPitchShifter`/`AudioEqualizer`/`AudioCompressor`/`AudioFader` 对比与串联顺序）
- https://create.roblox.com/docs/reference/engine/classes/AudioPlayer — Roblox 官方 `AudioPlayer` API（`Asset` 替代已弃用 `AssetId`、`PlaybackSpeed` 0–20、`Play(atTime)`）
- https://create.roblox.com/docs/reference/engine/classes/AudioPitchShifter — Roblox 官方 `AudioPitchShifter` API（`Pitch` 0.5–2 与 `WindowSize` 延迟权衡）
- https://create.roblox.com/docs/reference/engine/classes/PitchShiftSoundEffect — Roblox 官方旧版 `PitchShiftSoundEffect` API（默认 `Octave = 1.25` 陷阱与高计算开销警告）
- https://create.roblox.com/docs/reference/engine/classes/Sound/PlaybackSpeed — Roblox 官方旧版 `Sound.PlaybackSpeed` API
- https://devforum.roblox.com/t/custom-jump-humanoid-floormaterial-changes-prematurely/3030207 — Roblox DevForum 实测 `Humanoid.FloorMaterial` 落地前 3–5 物理步提前跳变并建议改用 Raycast
- https://devforum.roblox.com/t/whats-better-using-humanoidstatetype-or-a-raycast-to-detect-if-a-player-is-in-the-air/2724048 — DevForum 确认 Raycast 在战斗/布娃娃状态下比 `FloorMaterial` 更可靠
- https://devforum.roblox.com/t/working-on-a-footsteps-animation-script-i-dont-know-how-to-add-a-sit-script/2455267 — DevForum `GetMarkerReachedSignal("Footstep")` 脚步同步范式
