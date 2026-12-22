<p align="center"><img src="docs/images/gamecraft-en.jpg" width="100%" alt="GameCraft · Build a world you can play. Lighthouse island concept illustration." /></p>

<p align="center"><a href="README.md">简体中文</a> &nbsp; / &nbsp; <strong>English</strong></p>

<p align="center"><strong>GameCraft · A source-available desktop workspace for making games with AI</strong></p>

<p align="center"><a href="https://github.com/qjwyhdd1234/GameCraft/releases/download/v0.10.3/GameCraft-0.10.3-win64.zip"><strong>Windows x64 ↓</strong></a> &nbsp; · &nbsp; <a href="https://github.com/qjwyhdd1234/GameCraft/releases/download/v0.10.3/GameCraft-0.10.3-macOS-arm64.dmg"><strong>macOS arm64 ↓</strong></a><br/><sub><a href="https://github.com/qjwyhdd1234/GameCraft/releases/tag/v0.10.3">v0.10.3</a> &nbsp; / &nbsp; <a href="https://github.com/qjwyhdd1234/GameCraft/releases/latest">Latest release</a> &nbsp; / &nbsp; <a href="LICENSE">MITNC-1.0 (No Claude)</a></sub></p>

<p align="center"><a href="LICENSE"><img src="https://img.shields.io/badge/License-MITNC--1.0-red.svg" alt="License: MITNC-1.0" /></a> &nbsp; <a href="https://m8ven.ai/mcp/qjwyhdd1234-gamecraft-qwpaet?s=readme"><img src="https://m8ven.ai/badge/mcp/qjwyhdd1234-gamecraft-qwpaet?v=43cc37850e739dff280d106006ffdd74" alt="M8ven MCP Verified" /></a></p>

> I want to make a game about finding your way through the rain at night. You can hear the camp before you can see it. When you finally light the fire, you realize you’ve been walking in circles.

You already know where the player is going, what will guide them, and how the last moment should feel. The scripts, the placement of the sound source, and the interaction that lights the fire can come later.

**GameCraft is for players who want to start making games with an idea like that.** Talk through the rules with an AI agent, show it a reference, or point at a scene and say “that lamp is too bright.” Take over when you want to shape a model, adjust an effect, or try a different jump. The agent can inspect a project, edit files, and operate a connected editor. You can review the actions it took and decide what to change next.

**Roblox Studio is the primary target today.** Version 0.10.3 is an early development release. Use a project copy for prototypes and small edits. The walkthrough below uses the included *Rainy Night Wayfinding* template. The opening story is a design brief. The layout and pacing are yours to refine.

[Get started](#start) · [Creator workbench](#workbench) · [How the agent works](#agent) · [Self-evolution](#evolution) · [Support](#support) · [Run from source](#source)

## From an idea to the first playtest

### Start with something a player can do

“Build a forest at night in the rain” might give you a beautiful forest. What happens once someone walks into it? Try phrasing the idea as a question you can test.

> Can a first-time player find camp by sound alone, without signs? Give them a little light if they keep getting lost.

In the main chat, ask the agent for the smallest playable test of that idea. Put references on the design canvas, mark the composition or lighting you want to keep, and send the annotations and sticky notes to the agent. For supported voice tasks, compare alternative proposals before fine-tuning fog or brightness.

### Walk the route early

Expand the control at the top of the window and open **Creator workbench → More → Playable template → Create Rainy Night Wayfinding**. Creating a session and deploying it to a test scene are separate steps. Connect exactly one Roblox Studio test project for deployment.

The template takes you from spawn through an audio cue and a hint for lost players to lighting the campfire and trying again. Play it in Studio. Try the grounded movement preset, then the responsive one. On the same stretch of trail, a slower walk might create suspense or simply test your patience. A playtest tells you more than a speed value can.

### Find the one thing that breaks the experience

If the player can see the destination from spawn, start with the view from spawn. Freeze the live viewport, pick the lamp above the trees, check the object path, and give the agent a narrow instruction.

> Change only the selected lamp so it lights the ground at my feet. Keep the campfire and the other lights as they are.

Compare the same camera angle before and after. Then walk the route again. **Can you tell which way to turn at the fork without seeing the destination?** If you still get lost, try changing only the audio cue on the next pass.

<a id="workbench"></a>
## The creator workbench

**Chat, canvas, and live view serve different purposes.** Review plans, tool calls, and file changes in chat. Collect references and scene snapshots on the canvas. The live viewport follows the Studio window. Freeze a frame, pick an object, inspect its outline, and take it into the workbench. The separate 3D stage lets you experiment while the live view shows the current scene.

| Workspace | Try this | Scope in this release |
| --- | --- | --- |
| Map editor | Compare 12 trees with 48 in the same clearing. Inspect a top-down draft before placing a batch. | The scatter panel covers an 80×80 area. Adjust the asset mix, count, spacing, and seed. General terrain brushes are unavailable. |
| Model editor | Load a Studio selection, tint a part, and inspect the wireframe. Practice with the built-in tree or lantern. | Manual scale sliders affect the whole model. A single MeshPart cannot be split into trunk and crown here. Use external tools for UV editing and texture baking. |
| Effects editor | Isolate the lantern flame. Turn off smoke, adjust the core, sparks, and glow, then check visibility at dusk. | Local particles are a preview. Attaching an effect requires a Studio target and socket. Check the result in the engine. |
| Entity inspector | Read editable properties from a selection, change movement or jump settings, and try a test jump. | Only supported fields can be written. Test collisions and movement in the engine as well. |
| Playable template | Compare two movement presets and tune walk speed and jump power in *Rainy Night Wayfinding*. | One template is included. Structural changes such as moving spawn or camp take effect on the next deployment. |

**You can start halfway through an existing project.** To change a lampshade in a finished level, pull the Studio selection into the model editor, preview it, and choose to replace only the current object. The workbench restricts in-place writes if a preview is truncated above 64 parts or contains duplicate part names. Narrow the selection or fix the names first.

### Direct the scene by voice

The expandable control at the top of the window shows connection status and opens voice controls or the workbench. Hold a shortcut to talk, use hands-free listening, or interrupt a reply. Hybrid mode can use local speech detection, recognition, and speaker verification, calling a model as needed. Gemini Live supports real-time conversation with optional viewport keyframes.

“A little to the left” depends on context. **Pick the target, describe the change, then check the result.** Speaker verification helps identify who is talking. Check the target and scope before an important edit.

### Bring assets into a scene

Start with an existing Studio object or let the agent use an installed copy of **Blender** or **Sculta (formerly Forma)** to build an asset. Studio tools can search the Creator Store or inventory and insert assets you have permission to use. Availability depends on the account and permissions Studio provides.

Before a GLB upload, GameCraft inspects file structure, triangle counts, and scene dimensions. Open Cloud upload deduplication uses creator scope, asset type, and file content. If the cloud service has returned an operation ID, GameCraft can resume checking that job after a local timeout. A connection lost during the file transfer may still require a new upload.

<a id="agent"></a>
## How the agent decides what to do

**Fixing the campsite might mean adjusting a single setting, tracing a script, or undoing an earlier edit.**

- **“There are too many sparks.”** Adjust the sparks in the effects editor and keep the flame and smoke intact. The editor validates the agent’s proposed changes against the current draft before updating the preview.
- **“I press the button next to the fire and nothing happens.”** Ask the main agent to inspect the interaction script and trigger conditions. Review its explanation and the file diff, then try the fix in Studio.
- **“Undo that batch of trees, but keep the ones I moved by hand.”** Map batch undo can skip conflicting objects to preserve later edits. Operations that use [scene transactions](backend/gas/engines/scene_transaction.py) record original values for verification and rollback.

File operations in chat and some Studio tools can modify your project directly. If you want to review a plan first, ask for a read-only inspection and use a project copy or version control.

### Bring in relevant experience

The [knowledge library](knowledge) contains **51 focused guides across seven disciplines**. If players keep missing a turn, see [routing and guidance](knowledge/level_design/spatial_flow_guiding_pacing.md). If they cannot see a light, check [trees and foliage](knowledge/modeling/trees_foliage.md) or [weather and fog](knowledge/lighting_atmosphere/weather_fog_volumetrics_mood.md).

[Modeling · 12](knowledge/modeling) · [Level design · 9](knowledge/level_design) · [Lighting · 6](knowledge/lighting_atmosphere) · [Gameplay · 6](knowledge/gameplay) · [Animation and VFX · 6](knowledge/animation_vfx) · [UI · 6](knowledge/ui_hud) · [Audio · 6](knowledge/audio)

The main agent’s [topic selector](backend/gas/agent/domain_workflows.py) selects up to three of these guides per turn. Project context, conversation history, images, and tool output also count toward model usage.

### Adjust the level of guidance

[Model capability tiers](backend/gas/agent/model_strength.py) run from S1 to S5+ and consider coding, spatial reasoning, vision, and tool use separately. Models that need guidance get more detailed steps and reminders about common mistakes. Stronger models can skip repeated explanations. The highest tier can combine intermediate steps while keeping goals, constraints, and acceptance criteria in view. The result still needs testing.

The [runtime policy](backend/gas/agent/runtime_policy.py) supports folding long outputs, briefly caching read-only queries, backing off after rate limits, and limiting steps and tokens per turn. Use action logs and usage estimates to spot repeated attempts. Check your provider’s bill for actual charges.

<a id="evolution"></a>
## What “self-evolution” means in GameCraft

“Remember that this project uses sound to guide the player” and “add a new feature to GameCraft” change different things.

- **Creative experience** includes saved preferences and notes for later tasks. The experimental M4 creative card records the player’s role, core loop, and constraints to check whether a proposal strays from the brief.
- **Model experience** tracks outcomes and rework to inform how much guidance later tasks need. It does not retrain the underlying model.
- **Changes to GameCraft itself (experimental L3)** require a source environment and a configured executor. The evolution console exposes proposals, approval settings, snapshots, and recovery records. Source changes involve workspace isolation, path checks, and validation. After a failed startup, recovery can attempt to restore a working version.

Keep independent backups before trying L3. **GameCraft’s recovery snapshots do not cover your entire game project or uploaded cloud assets.** You can use the creative tools with L3 turned off.

<a id="start"></a>
## Get started

1. **Install the desktop app.** On Windows x64, extract the entire ZIP and run `GameCraft/GameCraft.exe`. On Apple Silicon Macs, open the DMG and drag the app to Applications. A [macOS ZIP](https://github.com/qjwyhdd1234/GameCraft/releases/download/v0.10.3/GameCraft-0.10.3-macOS-arm64.zip) is also available.
2. **Try a local preview.** Expand the top control and open Creator workbench → Model editor → Forest tree (`创作工作台 → 建模编辑器 → 森林树`). Select `CanopyLower`, tint the lower crown, check the trunk, then reset. This exercise requires no Studio connection or paid model call.
3. **Connect an AI provider.** Select an installed, authenticated CLI in settings or configure a model API. Start with “Inspect this project without changing it and tell me where players spawn.” Compare the answer with the tool log.
4. **Connect a project.** Open a test copy in Roblox Studio, enable Studio MCP, and leave the window unminimized. Confirm the connection and target in GameCraft. Capture a snapshot before trying a small edit.

<details>
<summary>Troubleshooting Studio, video, and voice</summary>

- **Studio is missing.** Check Studio’s MCP settings. If discovery fails, set `ROBLOX_STUDIO_MCP_EXE` to the local StudioMCP executable and restart GameCraft.
- **Studio connects but the viewport is blank.** Restore the window. On macOS, check screen recording permission for GameCraft. Window capture and the control connection can fail independently.
- **Voice is unresponsive.** Check microphone permission, the input device, and listening mode. Verify local speech model resources if applicable. Re-enroll your voice if speaker verification is enabled. Text chat works independently.

</details>

### Local data and external services

The desktop app runs on your machine. Its default data folder is `%LOCALAPPDATA%\GameAgentStudio` on Windows or `~/Library/Application Support/GameAgentStudio` on macOS. It can contain settings, sessions, logs, and snapshots.

Depending on the services you choose, a CLI, model API, voice provider, or cloud asset service may receive prompts, project excerpts, images, audio, or uploaded files. Review permissions before working on private projects. Remove credentials, tokens, personal paths, and private assets before sharing logs.

<a id="support"></a>
## Current support and direction

| Integration | Scope in v0.10.3 |
| --- | --- |
| Roblox Studio | Primary integration. Local Studio MCP controls the scene. Window capture, MobileSAM outlines, and spatial targeting help identify objects. |
| Blender and Sculta | Optional external modeling tools. Install them separately. |
| Godot 4 | Experimental `.tscn` file operations for moving, verifying, and undoing changes to selected Node3D objects. No equivalent live workspace yet. |
| Unity and Unreal Engine | Full editing workflows are unavailable. |
| AI providers | Local CLIs such as Codex and Antigravity, plus OpenAI Chat Completions, Responses, Anthropic, and Gemini protocols. Tool, vision, and voice support varies by provider. |

The long-term goal is for the agent to choose between a small experiment and a playable first draft based on the task and the model. Today’s template and capability tiers are steps toward that goal. **Can someone play the first version? Can they change just the part that feels wrong? Does the next iteration keep what already worked?** Those are the tests that matter to us.

<a id="source"></a>
## Run from source

Install Python 3.11 or later, Node.js, and npm. Activate a dedicated Python virtual environment first.

```shell
git clone https://github.com/qjwyhdd1234/GameCraft.git
cd GameCraft
cd frontend
npm ci
npm run build
cd ..
python -m pip install -e ./backend
python dreamcraft_entry.py
```

The frontend uses React, TypeScript, and Three.js. The [desktop entry point](backend/gas/desktop.py) loads the UI through PyWebView. [FastAPI](backend/gas/app.py) connects the [agent](backend/gas/agent/orchestrator.py), [editor tasks](backend/gas/agent/editor_tasks.py), and [engine tools](backend/gas/engines). Desktop releases are packaged via [macos/build_mac_app.sh](macos/build_mac_app.sh) and [.github/workflows/release.yml](.github/workflows/release.yml).

Run `npm run typecheck` inside `frontend`. From the repository root, install the test runner with `python -m pip install pytest` and run `python -m pytest backend/tests`. Some integrations require additional models, tools, or an engine environment.

## Contribute

If a change misses the mark, tell us **what you wanted the player to experience, what you asked for, and what happened**. Include your version, platform, and reproduction steps so we can trace the issue to interpretation, execution, or verification.

[Discuss workflows](https://github.com/qjwyhdd1234/GameCraft/discussions) · [Report an issue](https://github.com/qjwyhdd1234/GameCraft/issues/new/choose) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md) · [MITNC-1.0](LICENSE)
