# Security Policy

## Supported Versions

Only the latest `0.x` release line (currently **`v0.10.3`**) receives security fixes.

## Reporting a Vulnerability

Please **do not** disclose security vulnerabilities, exposed credentials, or exploit details in public Issues.

Instead, report them privately via GitHub **Security Advisories** (`https://github.com/qjwyhdd1234/GameCraft/security/advisories/new`).

Include:
- Affected version and OS (Windows / macOS arm64)
- Reproduction steps and impact
- Any relevant sanitized logs

## Security Boundaries

- **Never commit secrets**: API keys, GitHub PATs, and OAuth tokens are stored exclusively in local app-data directories (`%LOCALAPPDATA%\GameAgentStudio\` on Windows, `~/Library/Application Support/GameAgentStudio/` on macOS).
- Local MCP endpoints bind to `127.0.0.1` by default and require high-entropy secret tokens.
- High-risk Roblox Open Cloud actions (`DELETE`, publish, monetization writes) require explicit confirmation.
