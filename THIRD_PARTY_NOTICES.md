# Third-Party Notices

GameCraft incorporates design ideas and deterministic 2D game asset workflow patterns inspired by the following open-source project:

## agent-sprite-forge
- **Repository**: https://github.com/0x0funky/agent-sprite-forge
- **License**: MIT License
- **Usage in GameCraft**: Architectural inspiration for the decoupled pure-Python 2D PixelSpec rendering, pixel QA gates, border-connected chroma keying, shared-palette quantization, anchor registration, Wang-16/Blob-47 seam-verified autotiles, seamless parallax layering, and multi-engine sprite-sheet metadata export (`backend/gas/engines/sprite2d/` and `backend/gas/agent/runtime/sprite2d.py`).
- **Note on Generated Assets**: The MIT License applies strictly to the software pipeline code. Any artwork generated using external AI model providers remains subject to the terms of the respective provider selected by the user.
