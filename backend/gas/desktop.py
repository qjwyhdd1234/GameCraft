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
            u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            u32.ShowWindow.restype = wintypes.BOOL
            u32.SetForegroundWindow.argtypes = [wintypes.HWND]
            u32.SetForegroundWindow.restype = wintypes.BOOL
            u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
            u32.FindWindowW.restype = wintypes.HWND
            u32._gas_typed = True
        return u32

    def _win_kernel32():
        k32 = ctypes.windll.kernel32
        if not getattr(k32, "_gas_typed", False):
            k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
            k32.CreateMutexW.restype = wintypes.HANDLE
            k32.GetLastError.argtypes = []
            k32.GetLastError.restype = wintypes.DWORD
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            k32._gas_typed = True
        return k32
else:
    wintypes = None  # type: ignore

    def _win_user32():
        return None

    def _win_kernel32():
        return None

import uvicorn

from .app import create_app
from .config import APP_DATA_DIR, SERVER_INFO_PATH, bundle_root, get_local_auth_token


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


_MAX_DESKTOP_LOG_BYTES = 5 * 1024 * 1024
_SINGLE_INSTANCE_MUTEX_NAME = "Local\\GameCraft_Desktop_SingleInstance"
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_ASYNCWINDOWPOS = 0x4000


def _rotate_log_if_needed(log_path: Path, max_bytes: int = _MAX_DESKTOP_LOG_BYTES) -> bool:
    """Rotate `desktop.log` -> `desktop.log.1` when it exceeds `max_bytes`."""
    try:
        if log_path.is_file() and log_path.stat().st_size >= max_bytes:
            backup = log_path.with_name(f"{log_path.name}.1")
            log_path.replace(backup)
            return True
    except OSError:
        pass
    return False


def _ensure_stdio() -> None:
    """Under Windows pythonw.exe, sys.stdout/sys.stderr are None; bind them to a log file."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    log_path = APP_DATA_DIR / "desktop.log"
    _rotate_log_if_needed(log_path)
    fh = open(log_path, "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = fh
    if sys.stderr is None:
        sys.stderr = fh


def _wake_existing_window(title: str = "GameCraft") -> bool:
    """Bring an already-running GameCraft desktop window to the foreground on Windows."""
    if sys.platform != "win32":
        return False
    try:
        u32 = _win_user32()
        if u32 is None:
            return False
        hwnd = u32.FindWindowW(None, title)
        if not hwnd:
            return False
        u32.ShowWindow(hwnd, 9)  # SW_RESTORE
        u32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _acquire_single_instance_lock(
    *,
    lock_dir: Path | None = None,
    mutex_name: str = _SINGLE_INSTANCE_MUTEX_NAME,
) -> Any | None:
    """Acquire an OS-level single-instance lock. Returns handle on success, None if another instance owns it."""
    if sys.platform == "win32":
        try:
            k32 = _win_kernel32()
            if k32 is None:
                return ("noop", None)
            handle = k32.CreateMutexW(None, False, mutex_name)
            err = int(k32.GetLastError())
            if not handle:
                return ("noop", None)
            if err == 183:  # ERROR_ALREADY_EXISTS
                try:
                    k32.CloseHandle(handle)
                except Exception:
                    pass
                return None
            return ("win32_mutex", handle)
        except Exception:
            return ("noop", None)

    try:
        import fcntl  # type: ignore

        target_dir = lock_dir or APP_DATA_DIR
        target_dir.mkdir(parents=True, exist_ok=True)
        lock_file = target_dir / "desktop.lock"
        fh = open(lock_file, "a+", encoding="utf-8")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            try:
                fh.close()
            except Exception:
                pass
            return None
        try:
            fh.seek(0)
            fh.truncate()
            fh.write(f"{os.getpid()}\n")
            fh.flush()
        except OSError:
            pass
        return ("posix_flock", fh)
    except Exception:
        return ("noop", None)


def _release_single_instance_lock(lock_handle: Any) -> None:
    """Release a lock handle previously acquired by `_acquire_single_instance_lock`."""
    if not lock_handle or not isinstance(lock_handle, tuple) or len(lock_handle) != 2:
        return
    kind, raw = lock_handle
    if kind == "win32_mutex" and raw:
        try:
            k32 = _win_kernel32()
            if k32 is not None:
                k32.CloseHandle(raw)
        except Exception:
            pass
    elif kind == "posix_flock" and raw is not None:
        try:
            import fcntl  # type: ignore

            fcntl.flock(raw.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            raw.close()
        except Exception:
            pass


def _write_server_info(port: int, pid: int, path: Path | None = None) -> None:
    """Atomically publish `server.json` only after uvicorn has bound its port."""
    import json as _json

    target = path or SERVER_INFO_PATH
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        info_payload = {
            "url": f"http://127.0.0.1:{port}",
            "port": port,
            "pid": pid,
            "startedAt": int(time.time()),
            "token": get_local_auth_token(),
        }
        tmp_info = target.with_name(f"{target.name}.{pid}.tmp")
        tmp_info.write_text(_json.dumps(info_payload), encoding="utf-8")
        if os.name != "nt":
            try:
                os.chmod(tmp_info, 0o600)
            except OSError:
                pass
        tmp_info.replace(target)
        if os.name != "nt":
            try:
                os.chmod(target, 0o600)
            except OSError:
                pass
    except OSError:
        pass


def _cleanup_server_info(pid: int, path: Path | None = None) -> None:
    import json as _json

    target = path or SERVER_INFO_PATH
    try:
        if target.is_file():
            info = _json.loads(target.read_text(encoding="utf-8"))
            if info.get("pid") == pid:
                target.unlink(missing_ok=True)
    except Exception:
        pass


def _has_interactive_console() -> bool:
    """Return True only when attached to a live interactive terminal (never in frozen/pythonw windowed apps)."""
    if getattr(sys, "frozen", False):
        return False
    stdin = getattr(sys, "stdin", None)
    if stdin is None:
        return False
    try:
        return bool(stdin.isatty())
    except Exception:
        return False


def _handle_webview_start_failure(
    *,
    url: str,
    server: Any,
    server_thread: threading.Thread,
    interactive: bool | None = None,
) -> bool:
    """Handle `webview.start()` failure cleanly without hanging windowed builds in `t.join()`.

    Returns True when it kept serving in interactive browser fallback mode, False when exiting cleanly.
    """
    is_interactive = _has_interactive_console() if interactive is None else bool(interactive)
    if not is_interactive:
        print(
            f"[GameCraft] Native WebView startup failed in windowed mode; stopping local server cleanly ({url}).",
            file=sys.stderr,
            flush=True,
        )
        try:
            server.should_exit = True
        except Exception:
            pass
        return False

    if getattr(server, "started", False) and server_thread.is_alive():
        webbrowser.open(url)
        try:
            server_thread.join()
        except KeyboardInterrupt:
            server.should_exit = True
        return True
    try:
        server.should_exit = True
    except Exception:
        pass
    return False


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


def _style_macos_unified_titlebar(win: Any, *, dark: bool = True) -> None:
    """Fuse the macOS titlebar transparently into the React topbar (traffic lights inset)."""
    if sys.platform != "darwin":
        return
    nswin = getattr(win, "native", None)
    if nswin is None:
        return
    try:
        import AppKit  # type: ignore
        from PyObjCTools import AppHelper  # type: ignore
    except Exception:
        return

    def _apply() -> None:
        try:
            full_mask = getattr(AppKit, "NSWindowStyleMaskFullSizeContentView", 1 << 15)
            mask = int(nswin.styleMask()) | int(full_mask)
            nswin.setStyleMask_(mask)
            nswin.setTitlebarAppearsTransparent_(True)
            title_hidden = getattr(AppKit, "NSWindowTitleHidden", 1)
            nswin.setTitleVisibility_(title_hidden)
            if not nswin.toolbar():
                tb = AppKit.NSToolbar.alloc().initWithIdentifier_("GameCraftUnifiedToolbar")
                tb.setShowsBaselineSeparator_(False)
                nswin.setToolbar_(tb)
            if hasattr(nswin, "setToolbarStyle_"):
                compact = getattr(AppKit, "NSWindowToolbarStyleUnifiedCompact", 4)
                nswin.setToolbarStyle_(compact)
            app_name = getattr(
                AppKit,
                "NSAppearanceNameDarkAqua" if dark else "NSAppearanceNameAqua",
                "NSAppearanceNameDarkAqua" if dark else "NSAppearanceNameAqua",
            )
            appearance = AppKit.NSAppearance.appearanceNamed_(app_name)
            if appearance is not None:
                nswin.setAppearance_(appearance)
            nswin.setBackgroundColor_(
                AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(
                    0.035 if dark else 0.949,
                    0.039 if dark else 0.957,
                    0.051 if dark else 0.969,
                    1.0,
                )
            )
            # Disable WKWebView two-finger back/forward swipe gestures so canvas/filmstrip trackpad swipes never navigate away.
            def _tune_wkwebview(view: Any) -> None:
                try:
                    if hasattr(view, "setAllowsBackForwardNavigationGestures_"):
                        view.setAllowsBackForwardNavigationGestures_(False)
                    for sub in (view.subviews() if hasattr(view, "subviews") else []):
                        _tune_wkwebview(sub)
                except Exception:
                    pass

            if nswin.contentView() is not None:
                _tune_wkwebview(nswin.contentView())
            # Clear pywebview's opaque NSTitlebarContainerView background so our HTML topbar shows seamlessly.
            cv = nswin.contentView()
            if cv is not None and cv.superview() is not None:
                for sv in cv.superview().subviews():
                    cls_name = str(sv.className()) if hasattr(sv, "className") else ""
                    if "TitlebarContainer" in cls_name:
                        if hasattr(sv, "setBackgroundColor_"):
                            sv.setBackgroundColor_(AppKit.NSColor.clearColor())
                        if hasattr(sv, "setOpaque_"):
                            sv.setOpaque_(False)
            for btn_id in (
                AppKit.NSWindowCloseButton,
                AppKit.NSWindowMiniaturizeButton,
                AppKit.NSWindowZoomButton,
            ):
                btn = nswin.standardWindowButton_(btn_id)
                if btn is not None:
                    btn.setHidden_(False)
        except Exception:
            pass

    try:
        AppHelper.callAfter(_apply)
    except Exception:
        _apply()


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
        self._anim_seq = 0
        self._pop_shift_x = 0
        self._pop_expanded_left = 0
        self._reveal_lock = threading.Lock()
        self._revealed = False
        self._on_reveal: Any = None
        self._dark = True
        self._tray_icon: Any = None
        self._tray_ready = False
        self._mac_last_mouse_down: Any = None

    def set_theme(self, is_dark: bool) -> bool:
        self._dark = bool(is_dark)
        if sys.platform == "darwin" and self._window is not None:
            _style_macos_unified_titlebar(self._window, dark=self._dark)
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

    def read_clipboard_text(self) -> str:
        """Read plain text from the native OS clipboard on the STA UI thread."""
        if sys.platform != "win32":
            return ""
        box = [""]

        def _read() -> None:
            try:
                import System.Windows.Forms as WinForms  # type: ignore

                if WinForms.Clipboard.ContainsText():
                    box[0] = str(WinForms.Clipboard.GetText() or "")
            except Exception:
                pass

        self._invoke_ui(_read)
        return box[0]

    def write_clipboard_text(self, text: str) -> bool:
        """Write plain text to the native OS clipboard on the STA UI thread."""
        if sys.platform != "win32":
            return False
        ok = [False]
        val = str(text or "")

        def _write() -> None:
            try:
                import System.Windows.Forms as WinForms  # type: ignore

                if val:
                    WinForms.Clipboard.SetText(val)
                else:
                    WinForms.Clipboard.Clear()
                ok[0] = True
            except Exception:
                pass

        self._invoke_ui(_write)
        return ok[0]

    def read_clipboard_files(self) -> list[str]:
        """Read copied Explorer file/folder paths from the Windows clipboard."""
        if sys.platform != "win32":
            return []
        paths: list[str] = []

        def _read() -> None:
            try:
                import System.Windows.Forms as WinForms  # type: ignore

                if WinForms.Clipboard.ContainsFileDropList():
                    drop_list = WinForms.Clipboard.GetFileDropList()
                    for item in drop_list:
                        s = str(item or "").strip()
                        if s:
                            paths.append(s)
            except Exception:
                pass

        self._invoke_ui(_read)
        return paths

    def minimize(self) -> None:
        if self._window:
            self._window.minimize()

    def show_from_tray(self) -> bool:
        """Restore and focus the main GameCraft window from the Windows hidden tray."""
        if sys.platform != "win32" or not self._window:
            return False

        def _restore():
            form = getattr(self._window, "native", None)
            if form is not None:
                try:
                    import System.Windows.Forms as WinForms  # type: ignore

                    if not form.Visible:
                        form.Show()
                    if form.WindowState == WinForms.FormWindowState.Minimized:
                        form.WindowState = WinForms.FormWindowState.Normal
                    form.TopMost = True
                    form.Activate()
                    form.TopMost = False
                except Exception:
                    pass
            hwnd = self._hwnd()
            if hwnd:
                try:
                    u32 = _win_user32()
                    u32.ShowWindow(hwnd, 9)  # SW_RESTORE
                    u32.SetForegroundWindow(hwnd)
                    _style_dark_frameless(hwnd, maximized=self._maximized, dark=self._dark)
                except Exception:
                    pass

        self._invoke_ui(_restore)
        return True

    def hide_to_tray(self) -> bool:
        """Hide the main window into the Windows hidden notification tray while keeping backend & MCP alive."""
        if sys.platform != "win32" or not self._window:
            return False

        def _hide():
            form = getattr(self._window, "native", None)
            if form is not None:
                try:
                    form.Hide()
                except Exception:
                    pass

        self._invoke_ui(_hide)
        return True

    def init_tray(self, tray_ico_path: Path) -> None:
        """Register native WinForms NotifyIcon (differentiated Set 3A dark inverted + emerald live dot)."""
        if sys.platform != "win32" or self._tray_ready or not tray_ico_path.is_file():
            return
        self._tray_ready = True

        def _setup():
            try:
                import System.Drawing as Drawing  # type: ignore
                import System.Windows.Forms as WinForms  # type: ignore

                tray = WinForms.NotifyIcon()
                tray.Icon = Drawing.Icon(str(tray_ico_path))
                tray.Text = "GameCraft · 后台运行中"

                menu = WinForms.ContextMenuStrip()
                item_show = WinForms.ToolStripMenuItem("显示 GameCraft 主窗口")
                try:
                    item_show.Font = Drawing.Font(item_show.Font, Drawing.FontStyle.Bold)
                except Exception:
                    pass
                item_hide = WinForms.ToolStripMenuItem("隐藏到后台托盘")
                item_quit = WinForms.ToolStripMenuItem("退出 GameCraft")

                def _on_show(_sender, _args):
                    self.show_from_tray()

                def _on_hide(_sender, _args):
                    self.hide_to_tray()

                def _on_quit(_sender, _args):
                    self.close()

                def _on_click(_sender, args):
                    try:
                        if args.Button == WinForms.MouseButtons.Left:
                            self.show_from_tray()
                    except Exception:
                        self.show_from_tray()

                item_show.Click += _on_show
                item_hide.Click += _on_hide
                item_quit.Click += _on_quit
                menu.Items.Add(item_show)
                menu.Items.Add(item_hide)
                menu.Items.Add(WinForms.ToolStripSeparator())
                menu.Items.Add(item_quit)

                tray.ContextMenuStrip = menu
                tray.MouseClick += _on_click
                tray.Visible = True
                self._tray_icon = tray
            except Exception:
                self._tray_ready = False

        self._invoke_ui(_setup)

    def dispose_tray(self) -> None:
        """Cleanly remove tray icon so Windows never leaves a stale ghost icon after exit."""
        tray = self._tray_icon
        if tray is None:
            return
        self._tray_icon = None

        def _kill():
            try:
                tray.Visible = False
                tray.Dispose()
            except Exception:
                pass

        self._invoke_ui(_kill)

    def close(self) -> None:
        self.dispose_tray()
        if self._window:
            self._window.destroy()

    def toggle_maximize(self) -> bool:
        if sys.platform == "darwin":
            nswin = getattr(self._window, "native", None) if self._window else None
            if nswin is not None:
                try:
                    from PyObjCTools import AppHelper  # type: ignore

                    AppHelper.callAfter(lambda: nswin.zoom_(None))
                    self._maximized = not self._maximized
                except Exception:
                    pass
            return self._maximized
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
        """Trigger native caption drag (Win32 HTCAPTION or macOS performWindowDragWithEvent)."""
        if sys.platform == "darwin":
            nswin = getattr(self._window, "native", None) if self._window else None
            if nswin is None:
                return
            try:
                import AppKit  # type: ignore
                from PyObjCTools import AppHelper  # type: ignore

                def _mac_drag() -> None:
                    try:
                        if not (int(AppKit.NSEvent.pressedMouseButtons()) & 1):
                            return
                        ev = AppKit.NSApp.currentEvent()
                        down_type = getattr(AppKit, "NSEventTypeLeftMouseDown", 1)
                        drag_type = getattr(AppKit, "NSEventTypeLeftMouseDragged", 6)
                        if ev is None or ev.type() not in (down_type, drag_type):
                            ev = self._mac_last_mouse_down
                        if ev is not None:
                            nswin.performWindowDragWithEvent_(ev)
                    except Exception:
                        pass

                AppHelper.callAfter(_mac_drag)
            except Exception:
                pass
            return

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
                min_w, min_h = 480, 560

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

                    user32.SetWindowPos(
                        hwnd,
                        0,
                        nl,
                        nt,
                        nr - nl,
                        nb - nt,
                        _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_ASYNCWINDOWPOS,
                    )
                    time.sleep(0.008)
            finally:
                self._resizing = False

        threading.Thread(target=_loop, daemon=True, name="GAS-Resize").start()

    def animate_window_width(
        self,
        delta_css: float,
        client_css_w: float = 0.0,
        dpr: float = 1.0,
        duration_ms: int = 230,
    ) -> dict[str, Any]:
        """Smoothly expand/shrink the OS desktop window outward from the right edge (keeping chat pane anchored)."""
        if sys.platform != "win32":
            return {"ok": False, "reason": "unsupported"}
        hwnd = self._hwnd()
        if not hwnd:
            return {"ok": False, "reason": "no_hwnd"}
        if self._maximized:
            return {"ok": False, "reason": "maximized"}

        user32 = _win_user32()
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return {"ok": False, "reason": "rect_failed"}

        cur_l, cur_t = int(rect.left), int(rect.top)
        cur_w = int(rect.right - rect.left)
        cur_h = int(rect.bottom - rect.top)
        scale = (cur_w / float(client_css_w)) if client_css_w and float(client_css_w) > 120.0 else float(dpr or 1.0)
        if scale <= 0.2 or scale > 5.0:
            scale = 1.0

        delta_phys = int(round(float(delta_css) * scale))
        min_w_phys = int(round(480.0 * scale))

        # Query current monitor working area so expanding near screen right edge never clips off-monitor
        wa_x, wa_w = 0, 1920
        try:
            import System.Windows.Forms as WinForms  # type: ignore

            wa = WinForms.Screen.FromControl(self._window.native).WorkingArea
            wa_x, wa_w = int(wa.X), int(wa.Width)
        except Exception:
            try:
                wa_w = int(user32.GetSystemMetrics(0) or 1920)
            except Exception:
                pass
        wa_right = wa_x + wa_w

        target_w = max(min_w_phys, min(wa_w, cur_w + delta_phys))
        target_l = cur_l

        if delta_phys > 0:
            if target_l + target_w > wa_right:
                target_l = max(wa_x, wa_right - target_w)
                self._pop_shift_x = target_l - cur_l
                self._pop_expanded_left = target_l
            else:
                self._pop_shift_x = 0
                self._pop_expanded_left = cur_l
        elif delta_phys < 0:
            if self._pop_shift_x < 0 and abs(cur_l - self._pop_expanded_left) <= int(round(16 * scale)):
                target_l = min(wa_right - target_w, cur_l - self._pop_shift_x)
            self._pop_shift_x = 0
            self._pop_expanded_left = target_l

        self._anim_seq += 1
        seq = self._anim_seq
        dur_sec = max(0.08, min(0.45, float(duration_ms) / 1000.0))

        def _animate():
            u32 = _win_user32()
            flags = _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_ASYNCWINDOWPOS
            t0 = time.perf_counter()
            while True:
                if self._anim_seq != seq or self._maximized:
                    return
                elapsed = time.perf_counter() - t0
                u = 1.0 if elapsed >= dur_sec else (elapsed / dur_sec)
                # Ease-out cubic for silky native deceleration
                e = 1.0 - (1.0 - u) ** 3
                nx = int(round(cur_l + (target_l - cur_l) * e))
                nw = int(round(cur_w + (target_w - cur_w) * e))
                u32.SetWindowPos(hwnd, 0, nx, cur_t, nw, cur_h, flags)
                if u >= 1.0:
                    break
                time.sleep(0.008)

        threading.Thread(target=_animate, daemon=True, name="GAS-WinPop").start()
        return {
            "ok": True,
            "actualDeltaCss": round((target_w - cur_w) / scale, 2),
            "targetWinCssW": round(target_w / scale, 2),
            "durationMs": int(round(dur_sec * 1000)),
        }


_EDIT_CONTEXT_MENU_NAMES = frozenset(
    {"undo", "redo", "cut", "copy", "paste", "pasteandmatchstyle", "delete", "selectall", "emoji"}
)
_SELECTION_CONTEXT_MENU_NAMES = frozenset({"copy", "selectall"})
_LINK_CONTEXT_MENU_NAMES = frozenset({"copylinklocation"})
_GAMECRAFT_FILES_DROPPED_TOKEN = "GameCraftFilesDropped"


def _is_context_menu_separator(item: Any) -> bool:
    kind = getattr(item, "Kind", None)
    if kind is None:
        return False
    return str(kind).lower().endswith("separator") or kind == 3


def _filter_webview_context_menu_items(
    menu_items: Any,
    *,
    is_editable: bool,
    has_selection: bool,
    has_link: bool = False,
) -> bool:
    """Filter WebView2 context menu items to native text/editing actions only.

    Returns True if at least one actionable item remains (show menu),
    or False if nothing remains (caller should set args.Handled = True).
    """
    allowed: set[str] = set()
    if is_editable:
        allowed.update(_EDIT_CONTEXT_MENU_NAMES)
    elif has_selection:
        allowed.update(_SELECTION_CONTEXT_MENU_NAMES)
    if has_link:
        allowed.update(_LINK_CONTEXT_MENU_NAMES)

    count = int(getattr(menu_items, "Count", len(menu_items) if hasattr(menu_items, "__len__") else 0))

    def _remove_at(idx: int) -> None:
        if hasattr(menu_items, "RemoveAt"):
            menu_items.RemoveAt(idx)
        else:
            del menu_items[idx]

    if not allowed:
        for i in range(count - 1, -1, -1):
            _remove_at(i)
        return False

    for i in range(count - 1, -1, -1):
        item = menu_items[i]
        if _is_context_menu_separator(item):
            continue
        name = str(getattr(item, "Name", "") or "").strip().lower()
        if name not in allowed:
            _remove_at(i)

    # Collapse redundant leading, trailing, and consecutive separators.
    count = int(getattr(menu_items, "Count", len(menu_items) if hasattr(menu_items, "__len__") else 0))
    prev_sep = True
    keep_flags: list[bool] = []
    for i in range(count):
        is_sep = _is_context_menu_separator(menu_items[i])
        if is_sep and prev_sep:
            keep_flags.append(False)
        else:
            keep_flags.append(True)
            prev_sep = is_sep
    for i in range(count - 1, -1, -1):
        if not keep_flags[i]:
            _remove_at(i)
    count = int(getattr(menu_items, "Count", len(menu_items) if hasattr(menu_items, "__len__") else 0))
    while count > 0 and _is_context_menu_separator(menu_items[count - 1]):
        _remove_at(count - 1)
        count -= 1

    return any(not _is_context_menu_separator(menu_items[i]) for i in range(count))


def _extract_dropped_paths_from_additional_objects(additional_objects: Any) -> list[str]:
    """Extract unique non-empty filesystem paths from WebView2 AdditionalObjects."""
    if additional_objects is None:
        return []
    paths: list[str] = []
    seen: set[str] = set()
    try:
        items = list(additional_objects)
    except Exception:
        return []
    for obj in items:
        raw_path = getattr(obj, "Path", None)
        if not raw_path and hasattr(obj, "get_Path"):
            try:
                raw_path = obj.get_Path()
            except Exception:
                raw_path = None
        if raw_path:
            s = str(raw_path).strip()
            if s and s not in seen:
                seen.add(s)
                paths.append(s)
    return paths


def _set_windows_app_id(app_id: str = "GameCraft.Desktop.App.1") -> None:
    """Give GameCraft its own Windows taskbar group & crisp icon."""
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
    parser = argparse.ArgumentParser(prog="gamecraft-desktop")
    parser.add_argument("--port", type=int, default=47890)
    parser.add_argument("--server-only", action="store_true", help="Run HTTP/WS server without opening desktop window")
    parser.add_argument("--browser", action="store_true", help="Open in default browser instead of WebView2 window")
    args, _unknown = parser.parse_known_args(argv)

    want_single_instance = (
        not args.server_only
        and not args.browser
        and os.environ.get("GAMECRAFT_ALLOW_MULTI_INSTANCE", "").strip() != "1"
    )
    single_instance_lock = _acquire_single_instance_lock() if want_single_instance else None
    if want_single_instance and single_instance_lock is None:
        _wake_existing_window("GameCraft")
        return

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

    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    _my_pid = os.getpid()
    _info_published = threading.Event()
    _info_stop = threading.Event()

    def _publish_server_info_once(*, print_ready: bool = False) -> None:
        if _info_published.is_set():
            return
        _info_published.set()
        _write_server_info(port, _my_pid)
        if print_ready:
            print(f"GameCraft running at http://127.0.0.1:{port}", flush=True)

    def _watch_server_started(*, print_ready: bool = False) -> None:
        while not _info_stop.is_set():
            if getattr(server, "started", False):
                _publish_server_info_once(print_ready=print_ready)
                return
            if getattr(server, "should_exit", False):
                return
            time.sleep(0.05)

    if args.server_only:
        threading.Thread(
            target=_watch_server_started,
            kwargs={"print_ready": True},
            daemon=True,
            name="GAS-ServerInfo",
        ).start()
        try:
            from .engines.updater import get_update_manager

            get_update_manager().set_shutdown_hook(lambda: setattr(server, "should_exit", True))
        except Exception:
            pass
        try:
            server.run()
        finally:
            _info_stop.set()
            try:
                from .engines.updater import get_update_manager

                get_update_manager().set_shutdown_hook(None)
            except Exception:
                pass
            _cleanup_server_info(_my_pid)
            _release_single_instance_lock(single_instance_lock)
        return

    t = threading.Thread(target=server.run, daemon=True, name="GAS-Server")
    t.start()
    threading.Thread(
        target=_watch_server_started,
        kwargs={"print_ready": False},
        daemon=True,
        name="GAS-ServerInfo",
    ).start()

    url = f"http://127.0.0.1:{port}/"
    # On a slow cold start (macOS WebKit or Windows EdgeWebView2) the HTTP listener may
    # come up after the first navigation. Show a lightweight splash and poll readiness
    # rather than leaving a stuck ERR_CONNECTION_REFUSED / blank native window.
    native_mac = sys.platform == "darwin" and not args.browser
    deadline = time.monotonic() + (2.5 if native_mac else 5.0)
    while not server.started and t.is_alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    if server.started:
        _publish_server_info_once(print_ready=False)
    splash = (not args.browser) and not server.started

    if args.browser:
        webbrowser.open(url)
        try:
            t.join()
        except KeyboardInterrupt:
            server.should_exit = True
        finally:
            _info_stop.set()
            _cleanup_server_info(_my_pid)
            _release_single_instance_lock(single_instance_lock)
        return

    def _install_macos_media_capture_permission_handler() -> None:
        """Allow localhost WKWebView origins to capture microphone without WebKit blocking."""
        if sys.platform != "darwin":
            return
        try:
            import objc  # type: ignore
            from webview.platforms import cocoa  # type: ignore

            delegate_cls = getattr(getattr(cocoa, "BrowserView", None), "BrowserDelegate", None)
            if delegate_cls is None or getattr(delegate_cls, "_gas_media_capture_patched", False):
                return

            def _req_media_capture(self, web_view, origin, frame, media_type, decision_handler):
                grant = 0
                try:
                    host = str(origin.host() or "").lower() if origin is not None else ""
                    if host in ("127.0.0.1", "localhost", "::1"):
                        grant = 1
                except Exception:
                    grant = 0
                try:
                    decision_handler(grant)
                except Exception:
                    pass

            sel = objc.selector(
                _req_media_capture,
                selector=b"webView:requestMediaCapturePermissionForOrigin:initiatedByFrame:type:decisionHandler:",
                signature=b"v@:@@@q@?",
            )
            objc.classAddMethod(delegate_cls, sel.selector, sel)
            setattr(delegate_cls, "_gas_media_capture_patched", True)
        except Exception:
            pass

    def _install_windows_media_capture_permission_handler() -> None:
        """Configure Windows EdgeWebView2 permissions, editing context menu, and native file drop bridge."""
        if sys.platform != "win32":
            return
        try:
            import json as _json
            from webview.platforms import edgechromium  # type: ignore
            from Microsoft.Web.WebView2.Core import (  # type: ignore
                CoreWebView2PermissionKind,
                CoreWebView2PermissionState,
            )

            cls = getattr(edgechromium, "EdgeChrome", None)
            if cls is None or getattr(cls, "_gas_media_capture_patched", False):
                return
            orig_ready = getattr(cls, "on_webview_ready", None)
            if orig_ready is None:
                return
            orig_script_notify = getattr(cls, "on_script_notify", None)

            allowed_kinds = [
                CoreWebView2PermissionKind.Microphone,
                CoreWebView2PermissionKind.Camera,
            ]
            clip_kind = getattr(CoreWebView2PermissionKind, "ClipboardRead", None)
            if clip_kind is not None:
                allowed_kinds.append(clip_kind)
            allowed_kinds_tuple = tuple(allowed_kinds)

            def _on_permission_requested(_sender, args):
                try:
                    uri = str(getattr(args, "Uri", "") or "").lower()
                    kind = getattr(args, "PermissionKind", None)
                    if (
                        uri.startswith("http://127.0.0.1")
                        or uri.startswith("http://localhost")
                        or uri.startswith("https://127.0.0.1")
                        or uri.startswith("https://localhost")
                    ) and kind in allowed_kinds_tuple:
                        args.State = CoreWebView2PermissionState.Allow
                except Exception:
                    pass

            def _on_context_menu_requested(_sender, args):
                try:
                    target = getattr(args, "ContextMenuTarget", None)
                    is_editable = bool(getattr(target, "IsEditable", False))
                    has_selection = bool(getattr(target, "HasSelection", False))
                    has_link = bool(getattr(target, "HasLinkUri", False))
                    menu_items = getattr(args, "MenuItems", None)
                    if menu_items is None:
                        return
                    has_items = _filter_webview_context_menu_items(
                        menu_items,
                        is_editable=is_editable,
                        has_selection=has_selection,
                        has_link=has_link,
                    )
                    if not has_items:
                        args.Handled = True
                except Exception:
                    pass

            def _wrapped_script_notify(self, sender, args):
                try:
                    raw = args.get_WebMessageAsJson() if hasattr(args, "get_WebMessageAsJson") else getattr(args, "WebMessageAsJson", "")
                    if raw == f'"{_GAMECRAFT_FILES_DROPPED_TOKEN}"':
                        additional = args.get_AdditionalObjects() if hasattr(args, "get_AdditionalObjects") else getattr(args, "AdditionalObjects", None)
                        paths = _extract_dropped_paths_from_additional_objects(additional)
                        payload = _json.dumps({"paths": paths}, ensure_ascii=False)
                        script = (
                            "window.dispatchEvent(new CustomEvent('gamecraft:native-files-dropped', "
                            f"{{ detail: {payload} }}));"
                        )
                        try:
                            self.webview.ExecuteScriptAsync(script)
                        except Exception:
                            try:
                                sender.ExecuteScriptAsync(script)
                            except Exception:
                                pass
                        return
                except Exception:
                    pass
                if orig_script_notify is not None:
                    return orig_script_notify(self, sender, args)

            def _wrapped_ready(self, sender, args):
                res = orig_ready(self, sender, args)
                try:
                    if hasattr(self, "webview") and hasattr(self.webview, "AllowExternalDrop"):
                        self.webview.AllowExternalDrop = True
                except Exception:
                    pass
                try:
                    settings = sender.CoreWebView2.Settings
                    settings.AreDefaultContextMenusEnabled = True
                except Exception:
                    pass
                try:
                    sender.CoreWebView2.PermissionRequested += _on_permission_requested
                except Exception:
                    pass
                try:
                    sender.CoreWebView2.ContextMenuRequested += _on_context_menu_requested
                except Exception:
                    pass
                return res

            setattr(cls, "on_webview_ready", _wrapped_ready)
            if orig_script_notify is not None:
                setattr(cls, "on_script_notify", _wrapped_script_notify)
            setattr(cls, "_gas_media_capture_patched", True)
        except Exception:
            pass

    win_api: _DesktopWindowApi | None = None
    try:
        import webview  # type: ignore

        if sys.platform == "darwin":
            _install_macos_media_capture_permission_handler()
        elif sys.platform == "win32":
            _install_windows_media_capture_permission_handler()

        is_win = sys.platform == "win32"
        init_dark = _resolve_initial_dark()
        win_api = _DesktopWindowApi()
        win_api._dark = init_dark
        def startup_page(message: str) -> str:
            return (
                '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
                '<style>html{color-scheme:light dark}body{margin:0;display:grid;'
                'place-content:center;text-align:center;height:100vh;'
                'font:15px -apple-system,sans-serif}p{opacity:.72}</style>'
                f'<h1>GameCraft</h1><p>{message}</p></html>'
            )

        win = webview.create_window(
            title="GameCraft",
            url=None if splash else url,
            html=startup_page("正在启动本地服务…") if splash else None,
            width=1480,
            height=920,
            min_size=(760, 560),
            resizable=True,
            frameless=is_win,
            easy_drag=False,
            text_select=True,
            shadow=True,
            hidden=is_win,
            background_color="#090a0d" if init_dark else "#f2f4f7",
            js_api=win_api,
        )
        win_api._window = win

        if splash:
            splash_nav_started = [False]

            def _navigate_when_ready():
                if splash_nav_started[0]:
                    return
                splash_nav_started[0] = True

                def _poll():
                    started = time.monotonic()
                    warned = False
                    while not win.events.closed.is_set():
                        if server.started and t.is_alive():
                            _publish_server_info_once(print_ready=False)
                            try:
                                win.load_url(url)
                            except Exception:
                                pass
                            return
                        if not t.is_alive():
                            try:
                                win.load_html(startup_page("本地服务启动失败，请退出并重新打开 GameCraft。"))
                            except Exception:
                                pass
                            return
                        if not warned and time.monotonic() - started > 45:
                            try:
                                win.load_html(startup_page("本地服务仍在启动，请检查系统是否有待处理的提示。"))
                            except Exception:
                                pass
                            warned = True
                        time.sleep(0.1)

                threading.Thread(target=_poll, daemon=True, name="GAS-SplashNav").start()

            win.events.shown += _navigate_when_ready
            win.events.loaded += _navigate_when_ready

        if sys.platform == "darwin":
            try:
                from .engines.gemini_dock import register_host_window

                register_host_window(win)
            except Exception:
                pass

            def _mac_setup() -> None:
                _style_macos_unified_titlebar(win, dark=win_api._dark)
                if getattr(win_api, "_mac_mouse_monitor_installed", False):
                    return
                try:
                    import AppKit  # type: ignore

                    mask_down = getattr(AppKit, "NSEventMaskLeftMouseDown", 1 << 1)

                    def _on_mouse_down(event):
                        try:
                            nswin = getattr(win, "native", None)
                            if nswin is not None and event.window() == nswin:
                                win_api._mac_last_mouse_down = event
                        except Exception:
                            pass
                        return event

                    AppKit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(mask_down, _on_mouse_down)
                    setattr(win_api, "_mac_mouse_monitor_installed", True)
                except Exception:
                    pass

            win.events.shown += _mac_setup
            win.events.loaded += lambda: _style_macos_unified_titlebar(win, dark=win_api._dark)

        assets_root = bundle_root() / "assets"
        icon_file = assets_root / "gamecraft_app.ico"
        if not icon_file.is_file():
            icon_file = assets_root / "app.ico"
        tray_icon_file = assets_root / "gamecraft_tray.ico"
        if not tray_icon_file.is_file():
            tray_icon_file = icon_file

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
                win_api.init_tray(tray_icon_file)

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
            wd_deadline = time.monotonic() + 300.0
            while not win.events.closed.is_set() and time.monotonic() < wd_deadline:
                if win_api.signal_ready():
                    return
                time.sleep(0.35)

        def _request_graceful_shutdown() -> None:
            try:
                win_api.dispose_tray()
            except Exception:
                pass
            try:
                server.should_exit = True
            except Exception:
                pass
            try:
                win.destroy()
            except Exception:
                pass

        try:
            from .engines.updater import get_update_manager

            get_update_manager().set_shutdown_hook(_request_graceful_shutdown)
        except Exception:
            pass

        win.events.loaded += _on_loaded
        if is_win:
            try:
                win.events.closing += lambda: win_api.dispose_tray()
            except Exception:
                pass
            threading.Thread(target=_watchdog, daemon=True, name="GAS-WinWatchdog").start()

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
        _handle_webview_start_failure(url=url, server=server, server_thread=t)
    finally:
        _info_stop.set()
        try:
            from .engines.updater import get_update_manager

            get_update_manager().set_shutdown_hook(None)
        except Exception:
            pass
        if win_api is not None:
            try:
                win_api.dispose_tray()
            except Exception:
                pass
        try:
            from .engines.gemini_dock import shutdown_gemini_embed

            shutdown_gemini_embed()
        except Exception:
            pass
        server.should_exit = True
        try:
            t.join(timeout=2.5)
            if t.is_alive():
                server.force_exit = True
                t.join(timeout=1.5)
        except Exception:
            pass
        _cleanup_server_info(_my_pid)
        _release_single_instance_lock(single_instance_lock)


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        _ensure_stdio()
        traceback.print_exc()
        raise
