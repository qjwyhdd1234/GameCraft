# Security Policy

## Supported Versions

Only the latest `0.x` release line (currently **`v0.10.15`**) receives security fixes.

## Reporting a Vulnerability

Please **do not** disclose security vulnerabilities, exposed credentials, or exploit details in public Issues.

Instead, report them privately via GitHub **Security Advisories** (`https://github.com/qjwyhdd1234/GameCraft/security/advisories/new`).

Include:
- Affected version and OS (Windows / macOS arm64)
- Reproduction steps and impact
- Any relevant sanitized logs

## Security Boundaries

- **Never commit secrets**: API keys, GitHub PATs, and OAuth tokens are stored exclusively in local app-data directories (`%LOCALAPPDATA%\GameCraft\` on Windows, `~/Library/Application Support/GameCraft/` on macOS).
- **Default local token auth**: Local FastAPI and MCP endpoints bind to `127.0.0.1` by default, enforce loopback `Host` / `Origin` checks, and require high-entropy local auth tokens.
- **Fail-closed SHA-256 updater**: The desktop updater verifies downloaded release packages against `SHA256SUMS.txt` / `build-manifest.json` and fails closed when a checksum is missing or mismatched.
- **High-risk action confirmation & redaction**: High-risk Roblox Open Cloud actions (`DELETE`, publish, monetization writes) require explicit confirmation, and exported diagnostic ZIP bundles automatically redact secrets and tokens.
