"""Cross-platform native desktop shell (Windows EdgeWebView2 frameless + macOS Cocoa WebKit native)."""

from __future__ import annotations

import argparse
import ctypes
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from typing import Any

if sys.platform == "win32":
    from ctypes import wintypes

    def _win_user32():
        u32 = ctypes.windll.user32
        if not getattr(u32, "_gas_typed", False):
            u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            u32.GetWindowRect.restype = wintypes.BOOL
            u32.SetWindowPos.argtypes = [
                wintypes.HWND,
                wintypes.HWND,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
            ]
            u32.SetWindowPos.restype = wintypes.BOOL
            u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
            u32.GetCursorPos.restype = wintypes.BOOL
            u32.ReleaseCapture.argtypes = []
            u32.ReleaseCapture.restype = wintypes.BOOL
            u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            u32.PostMessageW.restype = wintypes.BOOL
            u32.GetAsyncKeyState.argtypes = [ctypes.c_int]
            u32.GetAsyncKeyState.restype = ctypes.c_short
            u32._gas_typed = True
        return u32
else:
    wintypes = None  # type: ignore

    def _win_user32():
        return None

import uvicorn

from .app import create_app
from .config import APP_DATA_DIR, SERVER_INFO_PATH, bundle_root


def _ensure_macos_path() -> None:
    """macOS GUI .app bundles launch with a minimal PATH; prepend Homebrew/user CLI dirs."""
    if sys.platform != "darwin":
        return
    home = Path.home()
    extra = [
        "/opt/homebrew/bin",
        "/opt/homebrew/sbin",
        "/usr/local/bin",
        str(home / ".local" / "bin"),
        str(home / ".npm-global" / "bin"),
        str(home / ".volta" / "bin"),
        str(home / ".cargo" / "bin"),
        "/Applications/Blender.app/Contents/MacOS",
    ]
    cur_parts = [p for p in os.environ.get("PATH", "").split(":") if p]
    merged: list[str] = []
    for p in [*extra, *cur_parts]:
        if p and p not in merged:
            merged.append(p)
    os.environ["PATH"] = ":".join(merged)


def _ensure_stdio() -> None:
    """Under Windows pythonw.exe, sys.stdout/sys.stderr are None; bind them to a log file."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    log_path = APP_DATA_DIR / "desktop.log"
    fh = open(log_path, "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = fh
    if sys.stderr is None:
        sys.stderr = fh


def _find_port(preferred: int = 47890) -> int:
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return int(s.getsockname()[1])
            except OSError:
                continue
    return preferred


# ---------------------------------------------------------------------------
# Win32 Frameless Dark Chrome Helpers (Cursor / VS Code style)
# ---------------------------------------------------------------------------

def _dwm_set(hwnd: int, attr: int, value: int) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    try:
        dwm = ctypes.windll.dwmapi.DwmSetWindowAttribute
        dwm.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        val = ctypes.c_int(value)
        dwm(hwnd, attr, ctypes.byref(val), 4)
    except Exception:
        pass


def _windows_prefers_light() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return bool(int(val) == 1)
    except Exception:
        return False


def _macos_prefers_dark() -> bool:
    if sys.platform != "darwin":
        return True
    try:
        cp = subprocess.run(
            ["defaults", "read", "-g", "AppleInterfaceStyle"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        return cp.returncode == 0 and "dark" in (cp.stdout or "").lower()
    except Exception:
        return False


def _resolve_initial_dark() -> bool:
    try:
        from .config import ConfigStore

        pref = str((ConfigStore().load().get("ui") or {}).get("theme") or "system").lower()
        if pref == "light":
            return False
        if pref == "dark":
            return True
    except Exception:
        pass
    if sys.platform == "darwin":
        return _macos_prefers_dark()
    if sys.platform == "win32":
        return not _windows_prefers_light()
    return True


def _ensure_taskbar_minimize_style(hwnd: int) -> None:
    """Restore WS_MINIMIZEBOX | WS_SYSMENU on frameless WinForms HWND so clicking taskbar icon minimizes."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        user32 = _win_user32()
        GWL_STYLE = -16
        WS_MINIMIZEBOX = 0x00020000
        WS_SYSMENU = 0x00080000
        WS_CAPTION = 0x00C00000
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010
        SWP_FRAMECHANGED = 0x0020

        is_64 = ctypes.sizeof(ctypes.c_void_p) == 8
        get_wl = user32.GetWindowLongPtrW if is_64 and hasattr(user32, "GetWindowLongPtrW") else user32.GetWindowLongW
        set_wl = user32.SetWindowLongPtrW if is_64 and hasattr(user32, "SetWindowLongPtrW") else user32.SetWindowLongW
        get_wl.argtypes = [wintypes.HWND, ctypes.c_int]
        get_wl.restype = ctypes.c_ssize_t
        set_wl.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        set_wl.restype = ctypes.c_ssize_t

        cur = int(get_wl(hwnd, GWL_STYLE))
        desired = (cur | WS_MINIMIZEBOX | WS_SYSMENU) & ~WS_CAPTION
        if desired != cur:
            set_wl(hwnd, GWL_STYLE, desired)
            user32.SetWindowPos(
                hwnd,
                0,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
            )
    except Exception:
        pass


def _style_dark_frameless(hwnd: int, *, maximized: bool = False, dark: bool = True) -> None:
    """Apply Windows 11 light/dark mode, rounded corners, subtle 1px DWM border, and taskbar minimize support."""
    _ensure_taskbar_minimize_style(hwnd)
    _dwm_set(hwnd, 20, 1 if dark else 0)  # DWMWA_USE_IMMERSIVE_DARK_MODE
    _dwm_set(hwnd, 33, 1 if maximized else 2)  # DWMWA_WINDOW_CORNER_PREFERENCE: DONOTROUND / ROUND
    _dwm_set(hwnd, 34, 0x002E2A26 if dark else 0x00DFDCD8)  # subtle charcoal or warm stone border


class _DesktopWindowApi:
    """JS-callable native window controls for the integrated dark title bar."""

    def __init__(self) -> None:
        self._window: Any = None
        self._maximized = False
        self._saved_rect: tuple[int, int, int, int] | None = None
        self._resizing = False
        self._reveal_lock = threading.Lock()
        self._revealed = False
        self._on_reveal: Any = None
        self._dark = True

    def set_theme(self, is_dark: bool) -> bool:
        self._dark = bool(is_dark)
        hwnd = self._hwnd()
        if hwnd:
            self._invoke_ui(lambda: _style_dark_frameless(hwnd, maximized=self._maximized, dark=self._dark))
        return self._dark

    def signal_ready(self) -> bool:
        """Called by frontend after first paint (or fallback) to reveal the window without black flash."""
        with self._reveal_lock:
            if self._revealed:
                return True
            # Never lock _revealed=True before the native WinForms handle exists (prevents permanent invisible window on slow cold start!)
            if sys.platform == "win32" and (not self._window or getattr(self._window, "native", None) is None):
                return False
            self._revealed = True
        if callable(self._on_reveal):
            try:
                self._invoke_ui(self._on_reveal)
            except Exception:
                pass
        return True

    def _hwnd(self) -> int:
        if not self._window or not getattr(self._window, "native", None):
            return 0
        try:
            handle = self._window.native.Handle
            return int(handle.ToInt64()) if hasattr(handle, "ToInt64") else int(handle.ToInt32())
        except Exception:
            return 0

    def _invoke_ui(self, fn) -> None:
        form = getattr(self._window, "native", None) if self._window else None
        if form is None:
            return
        try:
            from System import Action  # type: ignore

            if form.InvokeRequired:
                form.Invoke(Action(fn))
            else:
                fn()
        except Exception:
            try:
                fn()
            except Exception:
                pass

    def is_desktop(self) -> bool:
        return True

    def is_frameless(self) -> bool:
        return sys.platform == "win32"

    def get_platform(self) -> str:
        return sys.platform

    def is_maximized(self) -> bool:
        return self._maximized

    def minimize(self) -> None:
        if self._window:
            self._window.minimize()

    def close(self) -> None:
        if self._window:
            self._window.destroy()

    def toggle_maximize(self) -> bool:
        if sys.platform != "win32":
            if self._window:
                try:
                    self._window.toggle_fullscreen()
                    self._maximized = not self._maximized
                except Exception:
                    pass
            return self._maximized
        hwnd = self._hwnd()
        if not hwnd:
            return self._maximized

        user32 = _win_user32()

        if not self._maximized:
            rect = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            self._saved_rect = (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)

            def _do_max():
                try:
                    import System.Windows.Forms as WinForms  # type: ignore

                    wa = WinForms.Screen.FromControl(self._window.native).WorkingArea
                    user32.SetWindowPos(hwnd, 0, wa.X, wa.Y, wa.Width, wa.Height, 0x0004 | 0x0040)
                except Exception:
                    self._window.maximize()
                _style_dark_frameless(hwnd, maximized=True, dark=self._dark)

            self._invoke_ui(_do_max)
            self._maximized = True
        else:
            saved = self._saved_rect or (120, 70, 1460, 900)

            def _do_restore():
                user32.SetWindowPos(hwnd, 0, saved[0], saved[1], saved[2], saved[3], 0x0004 | 0x0040)
                _style_dark_frameless(hwnd, maximized=False, dark=self._dark)

            self._invoke_ui(_do_restore)
            self._maximized = False

        return self._maximized

    def start_drag(self) -> None:
        """Trigger native Win32 caption drag (supports smooth move & snap)."""
        hwnd = self._hwnd()
        if not hwnd or sys.platform != "win32":
            return

        # If currently maximized, smoothly restore around cursor first like Chrome/Cursor
        if self._maximized:
            user32 = _win_user32()
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            saved = self._saved_rect or (120, 70, 1460, 900)
            w, h = saved[2], saved[3]
            nx = pt.x - w // 2
            ny = pt.y - 18
            try:
                import System.Drawing as Drawing  # type: ignore
                import System.Windows.Forms as WinForms  # type: ignore

                wa = WinForms.Screen.FromPoint(Drawing.Point(int(pt.x), int(pt.y))).WorkingArea
                nx = max(int(wa.X), min(int(wa.X + wa.Width - w), nx))
                ny = max(int(wa.Y), min(int(wa.Y + wa.Height - 40), ny))
            except Exception:
                pass

            def _unmax():
                user32.SetWindowPos(hwnd, 0, nx, ny, w, h, 0x0004 | 0x0040)
                _style_dark_frameless(hwnd, maximized=False, dark=self._dark)

            self._invoke_ui(_unmax)
            self._maximized = False

        def _do_drag():
            user32 = _win_user32()
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            lparam = ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF)
            user32.ReleaseCapture()
            user32.PostMessageW(hwnd, 0x00A1, 2, lparam)  # WM_NCLBUTTONDOWN, HTCAPTION

        self._invoke_ui(_do_drag)

    def start_resize(self, edge: str) -> None:
        """Silky 120Hz Win32 8-direction border resize for frameless window."""
        hwnd = self._hwnd()
        if not hwnd or sys.platform != "win32" or self._maximized or self._resizing:
            return
        self._resizing = True

        def _loop():
            user32 = _win_user32()
            try:
                start_pt = wintypes.POINT()
                rect = wintypes.RECT()
                user32.GetCursorPos(ctypes.byref(start_pt))
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                sl, st, sr, sb = rect.left, rect.top, rect.right, rect.bottom
                min_w, min_h = 980, 620

                while user32.GetAsyncKeyState(0x01) & 0x8000:
                    pt = wintypes.POINT()
                    user32.GetCursorPos(ctypes.byref(pt))
                    dx = pt.x - start_pt.x
                    dy = pt.y - start_pt.y

                    nl, nt, nr, nb = sl, st, sr, sb
                    if "w" in edge:
                        nl = min(sr - min_w, sl + dx)
                    if "e" in edge:
                        nr = max(sl + min_w, sr + dx)
                    if "n" in edge:
                        nt = min(sb - min_h, st + dy)
                    if "s" in edge:
                        nb = max(st + min_h, sb + dy)

                    user32.SetWindowPos(hwnd, 0, nl, nt, nr - nl, nb - nt, 0x0004 | 0x0010)
                    time.sleep(0.008)
            finally:
                self._resizing = False

        threading.Thread(target=_loop, daemon=True, name="GAS-Resize").start()


def _set_windows_app_id(app_id: str = "DreamcraftStudio.Desktop.App.1") -> None:
    """Give Dreamcraft Studio (造梦工坊) its own Windows taskbar group & crisp icon."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except Exception:
        pass


def main(argv: list[str] | None = None) -> None:
    _ensure_stdio()
    _ensure_macos_path()
    try:
        from .config import ConfigStore
        from .engines.proxy import apply_system_proxy_to_env

        apply_system_proxy_to_env(ConfigStore().load().get("network"))
    except Exception:
        pass
    _set_windows_app_id()
    parser = argparse.ArgumentParser(prog="game-agent-studio")
    parser.add_argument("--port", type=int, default=47890)
    parser.add_argument("--server-only", action="store_true", help="Run HTTP/WS server without opening desktop window")
    parser.add_argument("--browser", action="store_true", help="Open in default browser instead of WebView2 window")
    args = parser.parse_args(argv)

    port = _find_port(args.port)
    app = create_app()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_config=None,
        access_log=False,
        timeout_keep_alive=120,
    )
    server = uvicorn.Server(config)

    import json as _json
    import os as _os

    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    _my_pid = _os.getpid()
    try:
        SERVER_INFO_PATH.write_text(
            _json.dumps({"url": f"http://127.0.0.1:{port}", "port": port, "pid": _my_pid, "startedAt": int(time.time())}),
            encoding="utf-8",
        )
    except OSError:
        pass

    def _cleanup_server_info() -> None:
        try:
            if SERVER_INFO_PATH.is_file():
                info = _json.loads(SERVER_INFO_PATH.read_text(encoding="utf-8"))
                if info.get("pid") == _my_pid:
                    SERVER_INFO_PATH.unlink(missing_ok=True)
        except Exception:
            pass

    if args.server_only:
        print(f"Dreamcraft Studio (造梦工坊) running at http://127.0.0.1:{port}", flush=True)
        try:
            server.run()
        finally:
            _cleanup_server_info()
        return

    t = threading.Thread(target=server.run, daemon=True, name="GAS-Server")
    t.start()

    url = f"http://127.0.0.1:{port}/"
    for _ in range(50):
        if not t.is_alive():
            break
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.1)

    if args.browser:
        webbrowser.open(url)
        try:
            t.join()
        except KeyboardInterrupt:
            server.should_exit = True
        finally:
            _cleanup_server_info()
        return

    try:
        import webview  # type: ignore

        is_win = sys.platform == "win32"
        init_dark = _resolve_initial_dark()
        win_api = _DesktopWindowApi()
        win_api._dark = init_dark
        win = webview.create_window(
            title="造梦工坊 · Dreamcraft Studio",
            url=url,
            width=1480,
            height=920,
            min_size=(980, 620),
            resizable=True,
            frameless=is_win,
            easy_drag=False,
            shadow=True,
            hidden=is_win,
            background_color="#14161a" if init_dark else "#f5f5f7",
            js_api=win_api,
        )
        win_api._window = win

        assets_root = bundle_root() / "assets"
        icon_file = assets_root / "dreamcraft_prism_v2.ico"
        if not icon_file.is_file():
            icon_file = assets_root / "dreamcraft.ico"
        if not icon_file.is_file():
            icon_file = assets_root / "app.ico"

        icon_handles: list[int] = [0, 0]

        def _apply_chrome():
            if not is_win:
                return
            hwnd = win_api._hwnd()
            if hwnd:
                _style_dark_frameless(hwnd, maximized=False, dark=win_api._dark)
                if icon_file.is_file():
                    try:
                        user32 = _win_user32()
                        user32.LoadImageW.argtypes = [
                            wintypes.HINSTANCE,
                            wintypes.LPCWSTR,
                            wintypes.UINT,
                            ctypes.c_int,
                            ctypes.c_int,
                            wintypes.UINT,
                        ]
                        user32.LoadImageW.restype = wintypes.HANDLE
                        user32.SendMessageW.argtypes = [
                            wintypes.HWND,
                            wintypes.UINT,
                            wintypes.WPARAM,
                            wintypes.LPARAM,
                        ]
                        user32.SendMessageW.restype = ctypes.c_ssize_t
                        IMAGE_ICON = 1
                        LR_LOADFROMFILE = 0x0010
                        WM_SETICON = 0x0080
                        if not icon_handles[0]:
                            icon_handles[0] = int(user32.LoadImageW(None, str(icon_file), IMAGE_ICON, 48, 48, LR_LOADFROMFILE) or 0)
                        if not icon_handles[1]:
                            icon_handles[1] = int(user32.LoadImageW(None, str(icon_file), IMAGE_ICON, 16, 16, LR_LOADFROMFILE) or 0)
                        if icon_handles[0]:
                            user32.SendMessageW(hwnd, WM_SETICON, 1, icon_handles[0])
                        if icon_handles[1]:
                            user32.SendMessageW(hwnd, WM_SETICON, 0, icon_handles[1])
                    except Exception:
                        pass

        def _reveal():
            if not is_win:
                return
            _apply_chrome()
            try:
                win.show()
            except Exception:
                pass
            _apply_chrome()

        win_api._on_reveal = _reveal

        def _on_loaded():
            if not is_win:
                return
            # Fallback if React signal_ready hasn't triggered yet
            def _delayed():
                time.sleep(0.18)
                win_api.signal_ready()
            threading.Thread(target=_delayed, daemon=True).start()

        def _watchdog():
            if not is_win:
                return
            time.sleep(1.8)
            for _ in range(40):
                if win_api.signal_ready():
                    return
                time.sleep(0.35)

        win.events.loaded += _on_loaded
        if is_win:
            threading.Thread(target=_watchdog, daemon=True).start()

        wv_profile = APP_DATA_DIR / "webview_profile"
        wv_profile.mkdir(parents=True, exist_ok=True)
        start_kwargs: dict[str, Any] = {
            "gui": "edgechromium" if is_win else None,
            "private_mode": False,
            "storage_path": str(wv_profile),
        }
        if is_win and icon_file.is_file():
            start_kwargs["icon"] = str(icon_file)
        webview.start(**start_kwargs)
    except Exception:
        traceback.print_exc()
        webbrowser.open(url)
        t.join()
    finally:
        server.should_exit = True
        try:
            t.join(timeout=2.5)
            if t.is_alive():
                server.force_exit = True
                t.join(timeout=1.5)
        except Exception:
            pass
        _cleanup_server_info()


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        _ensure_stdio()
        traceback.print_exc()
        raise
