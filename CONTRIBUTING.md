# Contributing to GameCraft

感谢你愿意参与 **GameCraft** 的共建！ / Thanks for contributing to **GameCraft**!

## Development Setup

1. **Fork & clone** `https://github.com/qjwyhdd1234/GameCraft.git`.
2. **Backend** (Python 3.11–3.13):
   ```bash
   pip install -e ./backend
   python -m pytest backend/tests
   ```
3. **Frontend** (Node.js 22):
   ```bash
   cd frontend
   npm ci
   npx tsc --noEmit
   npm run build
   ```
4. **Windows packaging check** (optional): run PyInstaller using your local spec or verify imports match `.github/workflows/release.yml`.
5. **macOS packaging check** (Apple Silicon):
   ```bash
   bash macos/build_mac_app.sh
   ```

## Conventions

- Keep pull requests focused, small, and linked to a clear problem or feature.
- Keep shell scripts (`*.sh`) and GitHub workflows (`*.yml`) in **LF** line endings.
- **Never commit** API keys, personal access tokens, OAuth state files, or local `config.json` files.
- If adding new backend modules imported dynamically, register them under `--hidden-import` in `.github/workflows/release.yml` and `macos/build_mac_app.sh`.
- Before submitting, ensure `npx tsc --noEmit`, `npm run build`, and relevant `backend/tests` pass.

## License

By submitting a contribution, you agree that it will be licensed under the **MIT + NO CLAUDE License (`MITNC-1.0` / `LicenseRef-MITNC-1.0`)** (`LICENSE`). Earlier releases published prior to the switch remain available under their original Apache License 2.0 terms.
