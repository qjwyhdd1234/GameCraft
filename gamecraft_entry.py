"""PyInstaller frozen entry point for GameCraft (desktop GUI and CLI)."""

from __future__ import annotations

import multiprocessing
from pathlib import Path
import sys

_BACKEND_DIR = Path(__file__).resolve().parent / "backend"
if _BACKEND_DIR.is_dir() and str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

_CLI_COMMANDS = frozenset(
    {
        "--cli",
        "-h",
        "--help",
        "status",
        "capture",
        "audit",
        "isolate",
        "motion",
        "verify-gameplay",
        "worker",
        "desktop",
        "diff",
        "usage",
        "notify",
        "build",
        "scene-graph",
        "scene-patch",
        "evidence",
        "execute-luau",
        "check-scripts",
        "check-model",
        "check-security",
        "check-ui",
    }
)


def _main() -> None:
    multiprocessing.freeze_support()
    # Ultra-fast <100ms stdio bridge for external voice MCP hosts (zero FastAPI/WebView import)
    if len(sys.argv) >= 2 and sys.argv[1] in ("--voice-mcp-stdio", "voice-mcp-stdio"):
        from gas.voice_mcp_stdio import run_voice_mcp_stdio

        raise SystemExit(run_voice_mcp_stdio(sys.argv[2:]))

    is_frozen = bool(getattr(sys, "frozen", False))
    has_explicit_cli = len(sys.argv) >= 2 and sys.argv[1] in _CLI_COMMANDS
    if has_explicit_cli or (not is_frozen and Path(sys.argv[0]).stem.lower() in ("gamecraft", "dreamcraft")):
        from gas.cli import main as cli_main

        argv = sys.argv[2:] if (len(sys.argv) >= 2 and sys.argv[1] == "--cli") else sys.argv[1:]
        raise SystemExit(cli_main(argv))

    try:
        from gas.bootstrap_recovery import run_bootstrap_recovery
        run_bootstrap_recovery()
    except Exception:
        pass

    from gas.desktop import main

    main()


if __name__ == "__main__":
    try:
        _main()
    except SystemExit as _se:
        if _se.code not in (None, 0):
            try:
                import traceback
                from gas.config import APP_DATA_DIR

                APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
                with open(APP_DATA_DIR / "desktop_crash.log", "a", encoding="utf-8") as _fh:
                    _fh.write(f"SystemExit({_se.code}) argv={sys.argv!r}\n")
                    traceback.print_exc(file=_fh)
            except Exception:
                pass
        raise
    except BaseException:
        import traceback
        try:
            from gas.config import APP_DATA_DIR

            APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
            with open(APP_DATA_DIR / "desktop_crash.log", "a", encoding="utf-8") as _fh:
                _fh.write(f"Unhandled exception argv={sys.argv!r}\n")
                traceback.print_exc(file=_fh)
        except Exception:
            pass
        from gas.desktop import _ensure_stdio

        _ensure_stdio()
        traceback.print_exc()
        sys.exit(1)
