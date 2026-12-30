<p align="center"><img src="docs/images/gamecraft-en.jpg" width="100%" alt="GameCraft · Build a world you can play. Lighthouse island concept illustration." /></p>

<p align="center"><strong>GameCraft · Build a world you can play.</strong></p>

<p align="center">An AI game development assistant for anyone who’s ever said, “You know what would make this game even better?”</p>

<p align="center"><a href="LICENSE"><img src="https://img.shields.io/badge/License-MITNC--1.0-red.svg" alt="License: MITNC-1.0" /></a> &nbsp; <a href="https://github.com/qjwyhdd1234/GameCraft/releases/tag/v0.10.15"><img src="https://img.shields.io/badge/Version-v0.10.15-blue.svg" alt="Version: v0.10.15" /></a> &nbsp; <a href="https://m8ven.ai/mcp/qjwyhdd1234-gamecraft-qwpaet?s=readme"><img src="https://m8ven.ai/badge/mcp/qjwyhdd1234-gamecraft-qwpaet?v=43cc37850e739dff280d106006ffdd74" alt="M8ven MCP Verified" /></a></p>

<p align="center"><a href="https://github.com/qjwyhdd1234/GameCraft/releases/latest"><strong>Download GameCraft</strong></a> · <a href="#features">Features</a> · <a href="#start">Quick start</a> · <a href="#future">Roadmap</a> · <a href="#source">Build from source</a> · <a href="README.md">简体中文</a></p>

**GameCraft is a desktop app for making games with an AI agent.** Point at something in a live view of Roblox Studio, talk through a change, or take the mouse and fine-tune it yourself. Start with an idea or pick up a project you’ve been working on for months.

**Roblox Studio is the primary real-time integration today**, alongside **Web (HTML5 / Three.js)**, **WeChat / Douyin Mini Game** (with 4MB initial-package checks), and **Godot 4** (first-class project creation, structured `.tscn` CAS editing, and undo). GameCraft is in early development (current baseline **`v0.10.15`**). Try it on a copy of your project first.

## For everyone who grew up playing games

I started with a little handheld that played Tetris. Then came the Game Boy Advance, the arcades, the PSP, and eventually phones, PCs, Xbox, and PlayStation. I lost count of the games a long time ago.

I still think about what a save file can hold. Load an old world and you might remember exactly which house you built, which road your friend laid down, and where the two of you left off that summer.

A lot of us have a world of our own in mind. Maybe it’s a story you’ve never found a way to tell. Maybe it’s a game you’ve spent years waiting for someone to make.

I started GameCraft so you could take a shot at making it yourself. **Even if you’re the only person who ever plays it, making it is reason enough.**

### Rome wasn’t built in a day

We can’t promise you a great game in one click. We don’t want GameCraft to become a way to churn out throwaway games, either.

I have a lot of respect for people who make games with AI. The judgment it takes to spot what feels off, scrap a perfectly functional idea, and try six more versions of a jump still matters.

If a scene that once took a month to build now takes a day, you could make thirty scenes in a month. You could also spend the other twenty-nine days making that one scene better than you ever thought you’d have time for.

**I’d love to see what you do with those twenty-nine days.**

> One click might get you a first draft. What you do with it is where the craft comes in.
>
> **Lower the barrier to making games. Keep the bar high for the games we make.**

[Read the full manifesto →](MANIFESTO.en.md)

<a id="features"></a>
## What you can do in GameCraft

### 01 · Point to the thing you mean

> “See that tree at the fork? Move it a little to the left so the sunlight hits the path.”

Freeze the live Studio view, click the tree, and check its outline and object path. GameCraft uses MobileSAM to help outline objects and 3D raycasts to locate them in the scene.

On the **design canvas**, put a reference image next to a scene capture. Mark the lighting, framing, or texture you’d like to keep and send those notes to the agent.

### 02 · Talk it through while you work (J.A.R.V.I.S. Holographic Voice)

Open the voice controls at the top of the window. Use push-to-talk or go hands-free. Interrupt a reply when you change your mind, then switch to chat to review the semantic timeline, tool calls, `+N -M` file diffs, and live command output.

A 7-layer Three.js + GLSL **J.A.R.V.I.S. 3D holographic voice orb** pairs with a calm butler voice (Web Audio DSP + 5 preview presets) and dual-pass local wake word detection. Hybrid voice mode supports local speech detection, recognition, and speaker verification, and Gemini Live supports real-time conversation with optional viewport frames. Some voice tasks let you compare several proposals before picking a direction.

<a id="workbench"></a>
### 03 · Plant a forest, then get one tree just right

| Workspace | What to try |
| --- | --- |
| **Model editor** | Start with a configurable tree or load a Studio selection. Adjust a part’s shape, size, or material and save a new draft. |
| **Map editor** | Preview a scatter pattern, change the spacing or random seed, and place objects in batches. Raise, lower, flatten, or smooth terrain, paint surfaces, and carve paths. |
| **VFX editor** | Tune a lantern’s flame, smoke, sparks, and glow separately. Preview the layers, then attach the effect to a specific instance. |
| **Entity inspector** | Check which properties you can edit. Adjust walk speed or jump power and try a jump on the preview stage. |
| **Design canvas** | Collect references, annotate screenshots, and show the agent what matters in each image. |
| **Playable template** | Deploy *Rainy Night Wayfinding* to a test scene. Compare two movement and camera presets and keep the settings you like. |
| **Asset library** | Reuse a saved draft, track its instances in the scene, and choose which ones to update. |

Once you’ve planted a forest, you might find that one tree blocks the view down the trail. Bring that instance back into the model editor, reshape its canopy, and apply the change to that tree alone.

Use the workbench’s 3D stage to compare drafts. Head back to Studio to check collisions, interactions, and how movement feels.

<a id="support"></a>
### 04 · Bring your own tools and assets

| Integration | What works today |
| --- | --- |
| **Roblox Studio** | Inspect and edit scenes, work on scripts, run spatial checks, and playtest through a local Studio MCP connection. |
| **Web (HTML5 / Three.js)** | Build, preview, and package playable web games directly inside the workspace. |
| **WeChat / Douyin Mini Game** | Mini-game project adapters with 4MB initial-package size checks and export guidance. |
| **Godot 4** | First-class project creation, structured `.tscn` CAS editing, static link checks, readback, and undo. |
| **Blender and Sculta** | Use separately installed modeling tools to create and process assets. Sculta was formerly called Forma. |
| **Roblox Creator Store** | Use Studio tools to search the store or your inventory and insert assets you have permission to use. |
| **Roblox Open Cloud** | Upload assets, check for duplicates, and track processing jobs. |

Before a GLB upload, GameCraft checks the file structure, triangle count, and scene dimensions. Once Open Cloud returns an operation ID, you can check the same job again after a timeout. A connection drop during the upload itself may require another upload.

<a id="agent"></a>
### 05 · Follow a playtester’s complaint back to the code

> “My friend was about to find the camp on their own, and the game gave away the answer. How does it know they’re lost?”

Ask the agent to inspect the [built-in template script](backend/gas/engines/playable_template.py) without changing anything. It turns out the hint runs on a timer. By default, if the fire is still unlit 15 seconds into the round, the game gives you directions. You could be standing right next to it.

Now you have a specific change to try.

> “Hold off on the hint while the player is getting closer to camp. Keep the campfire interaction and the restart logic as they are.”

Review the proposed script changes. Then play twice in Studio. Walk straight to camp the first time and wander in circles the second. When does the hint help? When does it spoil the discovery?

That’s the kind of question we want GameCraft to help you answer.

## How the agent works

### Game development know-how, when you need it

The [knowledge library](knowledge) contains **52 focused guides across seven disciplines** (plus 2D art and top-level experience guides). The [chat workflow](backend/gas/agent/domain_workflows.py) selects up to three per turn. If players keep taking the wrong turn, for instance, the agent can draw on [level flow and wayfinding](knowledge/level_design/spatial_flow_guiding_pacing.md).

[3D modeling (12)](knowledge/modeling) · [Level design (9)](knowledge/level_design) · [Gameplay (6)](knowledge/gameplay) · [Lighting and atmosphere (6)](knowledge/lighting_atmosphere) · [Animation and VFX (6)](knowledge/animation_vfx) · [UI and HUD (6)](knowledge/ui_hud) · [Audio (7)](knowledge/audio)

### Guidance that fits the model

GameCraft’s [S1–S5+ capability tiers](backend/gas/agent/model_strength.py) account for coding, visual understanding, spatial reasoning, and tool use. Models that benefit from step-by-step guidance get more detail. Stronger models can skip repeated instructions while keeping the goal, constraints, and acceptance criteria.

The [runtime policy](backend/gas/agent/runtime_policy.py) can condense long tool outputs, briefly reuse read-only queries, back off after rate limits, and cap steps and token use. Core runtime reliability is backed by reconnectable streaming (`RunStreamHub` + WebSocket `attach`), live sandbox `exec_output` streaming, line-anchored CAS `project.patch` editing, and `ReadOnlyWorkerPool` concurrency.

<a id="evolution"></a>
### What GameCraft can learn and change

- **Your project.** Save preferences and notes from previous attempts. Experimental idea cards capture who the player is, what they do, and which design choices you want to protect.
- **How it works with a model.** Task outcomes and rework can inform how much guidance the model gets. This doesn’t retrain the underlying model.
- **GameCraft itself.** With a source checkout and an executor configured, developers can experiment with L3 self-modification. Review proposed changes, validation results, and [recovery records](backend/gas/engines/evolution_watchdog.py). You can leave this off for everyday use.

### Keeping the parts you like

Creative misunderstandings happen. You should be able to see what changed and decide what to keep. Supported [scene transactions](backend/gas/engines/scene_transaction.py) record original values, and map batch undo can skip objects with conflicting edits. We’re still expanding target checks, change verification, and selective undo.

<a id="start"></a>
## Quick start

1. **Get the desktop app.** Check [the latest release](https://github.com/qjwyhdd1234/GameCraft/releases/latest) for available builds. On Windows x64, extract the entire ZIP and run `GameCraft/GameCraft.exe`. On Apple silicon, check [all releases](https://github.com/qjwyhdd1234/GameCraft/releases) for an arm64 build. Platform availability varies by release.
2. **Try a local edit.** Expand the control at the top of the window. Open Creator Workbench → Model Editor → Forest Tree (`创作工作台 → 建模编辑器 → 森林树`). Select `CanopyLower`, tint the lower canopy, and check that the trunk keeps its color. You can do this without Studio or an AI model.
3. **Connect a model.** In Settings, select a CLI you’ve installed and signed in to, or configure a model API. For a first task, ask the agent to find the player’s spawn point without editing anything.
4. **Play the sample.** Open a blank test project in Roblox Studio, enable Studio MCP, and keep the window visible. Check that GameCraft is connected to the right project. In Creator Workbench, choose More → Playable Template → Create Rainy Night Wayfinding (`更多 → 可玩样板 → 创建雨夜找路样板`). Deploy to the test scene (`部署到测试场景`), then press Play in Studio.

> **Use a project copy and keep backups.** Some tools write directly to files or scenes. Undo covers only supported operations. GameCraft’s recovery snapshots don’t back up your whole game or your cloud assets.

<details>
<summary>Connection, voice, and privacy</summary>

- **Studio isn’t listed.** Check Studio’s MCP settings. If discovery fails, set `ROBLOX_STUDIO_MCP_EXE` to the local StudioMCP executable and restart GameCraft.
- **Connected, but no picture.** Restore the Studio window. On macOS, check screen recording permissions. Window capture and editor control can fail independently.
- **No voice input.** Check microphone permissions, input device, and local speech models. If speaker verification is on, try enrolling again.

GameCraft supports local CLIs and the OpenAI Chat Completions, Responses, Anthropic, and Gemini protocols. Tool use, vision, and voice support vary by provider.

The desktop app runs locally on `127.0.0.1` with default high-entropy local token authentication and loopback `Host`/`Origin` enforcement. The auto-updater performs **fail-closed SHA-256 verification** (rejecting missing or mismatched digests), and diagnostic ZIP exports automatically redact secrets and tokens. Settings, sessions, logs, and snapshots can live in `%LOCALAPPDATA%\GameCraft` on Windows or `~/Library/Application Support/GameCraft` on macOS. Existing installations keep their original data directory.

Depending on your setup, external services may receive prompts, project excerpts, images, audio, or uploaded files. Review your provider settings before using private projects. Remove secrets, personal paths, and unpublished assets from logs before sharing them.

</details>

<a id="future"></a>
## Where we’re headed

Imagine opening GameCraft with this pitch.

> “I want a game set on floating islands. You build your own airship and fly between the ruins of a lost civilization. It should feel a little lonely up there, but I still want you to wonder what’s over the next ridge.”

Depending on the task and the model, the agent might start with one island and a flyable ship so you can get the handling right. Or it might build a short playable stretch with exploration, flight, and a reason to stop for supplies.

You take the controls. The islands feel too close together. The ship turns too sharply. Then you have an idea. What if there’s a whole city hanging upside down beneath the clouds?

We want you to be able to follow that idea without losing the parts of the game you’ve already fallen in love with.

### Roadmap

These are goals. Some have early implementations, while others are still on the drawing board.

| Area | What we’re working toward |
| --- | --- |
| **Spatial understanding** | Reason about sightlines, scale, composition, and how a player will move through a space. |
| **Connected editors** | Work on models, maps, effects, characters, and motion in a shared view of the running scene. |
| **A shared asset library** | Reuse local, generated, and cloud assets across projects. Choose which instances get an update. |
| **Character animation** | Capture motion from video, rig a character, retarget a clip, and preview it on different characters. |
| **Adaptive prototyping** | Choose between a small experiment, a step-by-step build, and a playable first pass based on the task and model. |
| **Automated playtesting** | Check progression, responsiveness, performance, and errors. Show the evidence behind each recommendation. |
| **Long-term memory** | Carry your taste, worldbuilding decisions, and project history across sessions. |
| **More engines** | Extend Godot support and explore Unity and Unreal Engine workflows. |
| **Improving GameCraft** | Learn new development techniques, identify recurring problems, and propose improvements to the tools. |
| **More independence for the agent** | Let the agent plan, build, playtest, and revise a game with as much hands-on direction as you want to give. |

### Milestones

```mermaid
flowchart LR
    A["M1<br/>Proof of concept"] --> B["M2<br/>A dependable assistant"]
    B --> C["M3<br/>An integrated workspace"]
    C --> D["M4<br/>A more autonomous agent"]

    style A fill:#174735,stroke:#4ade80,color:#ffffff
    style B fill:#183b60,stroke:#60a5fa,color:#ffffff
    style C fill:#382b59,stroke:#a78bfa,color:#ffffff
    style D fill:#49381d,stroke:#fbbf24,color:#ffffff
```

| Stage | Goal | Status |
| --- | --- | --- |
| M1 | Use tools to make changes in a real game engine. | Foundation in place |
| M2 | Understand requests, verify edits, and protect existing work. | Current focus |
| M3 | Connect the editors, asset library, and multiple engines. | Some features available |
| M4 | Plan, create, playtest, learn, and improve across iterations. | Long-term goal |

<a id="source"></a>
## For developers

<details>
<summary>Build from source, explore the architecture, and run tests</summary>

Upgrading an older source checkout? Update any custom shortcuts, launch scripts, or voice MCP stdio configurations to point to `gamecraft_entry.py`.

Install Python 3.11 or later, Node.js, and npm. Activate a dedicated Python virtual environment first.

```shell
git clone https://github.com/qjwyhdd1234/GameCraft.git
cd GameCraft
cd frontend
npm ci
npm run build
cd ..
python -m pip install -e ./backend
python gamecraft_entry.py
```

The frontend uses React, TypeScript, and Three.js. The [desktop entry point](backend/gas/desktop.py) loads the UI through PyWebView. [FastAPI](backend/gas/app.py) connects the [agent](backend/gas/agent/orchestrator.py), [editor tasks](backend/gas/agent/editor_tasks.py), and [engine tools](backend/gas/engines). Desktop releases are packaged via [macos/build_mac_app.sh](macos/build_mac_app.sh) and [.github/workflows/release.yml](.github/workflows/release.yml).

Run `npm run typecheck` inside `frontend`. From the repository root, install the test runner with `python -m pip install pytest` and run `python -m pytest backend/tests`. Some integrations require additional models, tools, or an engine environment.

</details>

## Get involved

If an edit misses the mark, tell us **what you wanted the player to experience, what you asked GameCraft to do, and what happened when you played**. Your version, platform, and steps to reproduce will help us track it down.

[Join the discussion](https://github.com/qjwyhdd1234/GameCraft/discussions) · [Report an issue](https://github.com/qjwyhdd1234/GameCraft/issues/new/choose) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Releases](https://github.com/qjwyhdd1234/GameCraft/releases) · [License · MITNC-1.0 (No Claude)](LICENSE)

## One last thing

I’d love for a kid to finish a game, turn to a friend, and say, “You know what I’d do if I made this?”

Then open GameCraft and give it a go.

And maybe, years later, get a message from that same friend.

**“You still got our old save? Wanna pick up where we left off tonight?”**

---

<p align="center"><strong>GameCraft</strong><br/><em>Build a world you can play.</em><br/><a href="MANIFESTO.en.md">For everyone who grew up playing games.</a></p>
