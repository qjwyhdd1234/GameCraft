# GameCraft · 2D/Web 游戏程序化音效（SFX）设计规范

> 适用于 Web、微信小游戏、抖音小游戏及轻量 2D/3D 原型；使用 `sfx.generate` 确定性合成 16-bit PCM WAV，自动通过响度、静音与防削波 QA 门禁。

## 常用游戏音效分层配方参考
- **跳跃（Jump）**：`square` 或 `triangle` 波形，频率快速上扫 `startHz: 180 → endHz: 560`，时长 `0.16s`，极短起音 `attackSec: 0.004`。
- **金币 / 拾取（Coin / Pickup）**：`square` 或 `sine` 双音琶音 `arpeggioHz: [987.77, 1318.51]`（B5→E6），时长 `0.22s`，可开 `variations: 2..3` 避免听觉疲劳。
- **受击 / 碰撞（Hit / Impact）**：两层叠加——`noise`（`lowpassHz: 1200`, `0.10s`）+ `saw`/`triangle` 低频下扫（`160 → 48Hz`, `0.14s`）。
- **按钮 / UI 确认（UI Click）**：短 `sine`/`triangle`（`720 → 960Hz`, `0.06s`, `releaseSec: 0.03`）。
- **爆炸（Explosion）**：`noise`（`lowpassHz: 650`, `durationSec: 0.55`, `decaySec: 0.25`, `sustainLevel: 0.2`）+ 低频 `sine`（`90 → 28Hz`）。

## 体积与迭代原则
- 小游戏主包 4MB 限制下，默认 `sampleRate: 22050` 单声道即可兼顾清晰度与极小体积（0.25s 约 11KB）。
- 修改音高或时长优先传 `assetId` + `baseVersion` + `voicePatches` 原位迭代，保留撤销回滚能力。

## 最小调用示例
```json
{
  "title": "jump_sfx",
  "sampleRate": 22050,
  "voices": [
    {
      "waveform": "square",
      "startHz": 180,
      "endHz": 560,
      "durationSec": 0.16,
      "attackSec": 0.004
    }
  ]
}
```
