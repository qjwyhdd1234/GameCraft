<p align="center"><img src="docs/images/gamecraft-en.jpg" width="100%" alt="GameCraft · Build a world you can play. Lighthouse island concept illustration." /></p>

<p align="center"><a href="README.md">简体中文</a> &nbsp; / &nbsp; <strong>English</strong></p>

<p align="center"><strong>GameCraft is an open-source desktop AI assistant for Roblox Studio.</strong><br/>Pick an object, describe a change, and preview it before applying it in Studio.</p>

<p align="center"><a href="https://github.com/qjwyhdd1234/GameCraft/releases/download/v0.10.3/GameCraft-0.10.3-win64.zip"><strong>Windows x64 ↓</strong></a> &nbsp; · &nbsp; <a href="https://github.com/qjwyhdd1234/GameCraft/releases/download/v0.10.3/GameCraft-0.10.3-macOS-arm64.dmg"><strong>macOS arm64 ↓</strong></a><br/><sub><a href="https://github.com/qjwyhdd1234/GameCraft/releases/tag/v0.10.3">v0.10.3</a> &nbsp; / &nbsp; <a href="https://github.com/qjwyhdd1234/GameCraft/releases/latest">Latest release</a> &nbsp; / &nbsp; <a href="LICENSE">Apache-2.0</a></sub></p>

## Start with one change

> Give the selected tree a blue-green canopy. Leave the trunk alone.

In a test scene, pick a tree with separate parts for the trunk and canopy. Load the selection into the modeling editor. Type the request or use voice. Check that the trunk stayed the same, then apply the change to the current instance only. You can undo the preview before applying it.

![GameCraft on desktop with chat and a scene snapshot on the left, plus a preview and references on the right](docs/images/workspace-overview.png)

*This screenshot shows the desktop workspace. The lighthouse island in the header is concept art.*

## First launch

1. **Install the app.** On Windows, extract the entire ZIP and run `GameCraft/GameCraft.exe`. On an Apple Silicon Mac, drag GameCraft into Applications. A [macOS ZIP](https://github.com/qjwyhdd1234/GameCraft/releases/download/v0.10.3/GameCraft-0.10.3-macOS-arm64.zip) is also available.
2. **Choose a model.** Select a local CLI you have signed in to or configure a model API in Settings. Remote providers may charge for usage. You can start with text alone.
3. **Connect Studio.** Open a test project and check the connection in GameCraft. You can prepare asset drafts and preview effects offline. Applying changes to a scene requires a Studio connection.

## Explore the workspace

| Goal | Try this |
| --- | --- |
| Find an object | Locate it in the live viewport and confirm the selection |
| Refine a model | Adjust the size, rotation, color or transparency of a separate part |
| Dress a scene | Choose assets and an area, estimate spacing and count, then place a batch |
| Tune an effect | Preview layers and change a single layer’s color or enabled state |
| Configure a character | Inspect an entity and adjust existing properties within their allowed range |

**Current limits**　A single mesh can only be edited as a whole. The workbench restricts in-place updates when a preview is truncated above 64 parts or part names are ambiguous. Full editing workflows for Unity, Godot and Unreal are still in development.

<details>
<summary>View the design board, voice controls and proposal preview</summary>

### Design board
![Reference images and design cards](docs/images/canvas-board.png)

### Voice controls
<img src="docs/images/dynamic-island-voice.png" width="360" alt="Expanded voice controls" />

### Proposal preview
![Compare proposals in the workspace](docs/images/voice-proposal-deck.png)

</details>

<details>
<summary>For developers · Run from source and explore the architecture</summary>

Use Python 3.11 or later, Node.js and npm. Run the following in an active Python virtual environment.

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

```mermaid
flowchart TD
    A["Text, voice or selection"] --> B["Desktop workspace"]
    B --> C["Chat agent · task-specific guides"]
    B --> D["Editor · plan and preview"]
    C --> E["Run tools and check results"]
    D --> E
    E --> F["Roblox Studio and Open Cloud"]
    E --> G["Blender or Sculta"]
```

The chat agent selects from 51 guides in seven disciplines. Each editor has a separate planning path. Browse the [guides](knowledge) and [changelog](CHANGELOG.md).

</details>

## Help improve GameCraft

[Discussions](https://github.com/qjwyhdd1234/GameCraft/discussions) · [Report an issue](https://github.com/qjwyhdd1234/GameCraft/issues/new/choose) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

Include your version, platform, steps to reproduce and expected result. Remove credentials, personal information and private project details.
