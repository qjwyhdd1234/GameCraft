"""True single-window native Chrome/Chromium host for Gemini Web inside Dreamcraft Studio.

Instead of an embedded Electron container (which can trigger Google's strict
``bg3/boq-bard-web`` CSP restriction), this module embeds a genuine, unmodified
Google Chrome ``--app`` window (or attaches the user's already-logged-in Gemini
browser window) pixel-locked directly inside Dreamcraft Studio's left-pane slot:

- Single window & single taskbar icon (``GWLP_HWNDPARENT`` owner + ``WS_EX_TOOLWINDOW``)
- Exact viewport cropping via ``SetWindowRgn`` (zero double titlebar / zero double shadow)
- 60Hz lockstep tracking when dragging, resizing, maximizing, or minimizing Dreamcraft Studio
- Instant hide/restore when modals/popovers open or when switching to Unified Chat
- Clean detach/restore on exit (never kills a user's pre-existing browser window)
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from typing import Any

from urllib.parse import urlparse

DEFAULT_GEMINI_URL = "https://gemini.google.com/app"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

_LOCK = threading.RLock()
_STATE: dict[str, Any] = {
    "embedded": False,
    "visible": False,
    "attached_existing": False,  # True if we attached a pre-existing browser window (must restore, never close!)
    "is_tabbed_browser": False,
    "url": DEFAULT_GEMINI_URL,
    "gemini_hwnd": 0,
    "dreamcraft_hwnd": 0,
    "orig_style": 0,
    "orig_exstyle": 0,
    "orig_owner": 0,
    "orig_rect": None,  # (x, y, w, h)
    "slot_css": None,  # (x, y, w, h, dpr)
    "last_applied_screen": None,  # (sx, sy, sw, sh)
    "browser_path": "",
    "browser_name": "",
    "sync_thread": None,
    "sync_stop": threading.Event(),
    # Legacy side-by-side fallback (macOS / Linux)
    "docked": False,
    "ratio": 0.38,
    "prev_dreamcraft_rect": None,
}


def find_native_browser() -> tuple[str, str]:
    """Locate the user's genuine installed Google Chrome (preferred) or Microsoft Edge."""
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "")
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pfx86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        candidates = [
            ("Google Chrome", Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe"),
            ("Google Chrome", Path(pfx86) / "Google" / "Chrome" / "Application" / "chrome.exe"),
            ("Google Chrome", Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe"),
            ("Microsoft Edge", Path(pfx86) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
            ("Microsoft Edge", Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
        ]
        for label, p in candidates:
            try:
                if p.is_file():
                    return label, str(p)
            except OSError:
                continue
        for label, name in (("Google Chrome", "chrome"), ("Microsoft Edge", "msedge")):
            found = shutil.which(name)
            if found:
                return label, found
        return "", ""

    if sys.platform == "darwin":
        for label, p in (
            ("Google Chrome", Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")),
            ("Microsoft Edge", Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")),
        ):
            try:
                if p.is_file():
                    return label, str(p)
            except OSError:
                continue
        return "", ""

    for label, name in (("Google Chrome", "google-chrome"), ("Chromium", "chromium"), ("Microsoft Edge", "microsoft-edge")):
        found = shutil.which(name)
        if found:
            return label, found
    return "", ""


def compute_split_rects(
    work_x: int,
    work_y: int,
    work_w: int,
    work_h: int,
    ratio: float = 0.38,
) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    """Compute pixel-exact (left_gemini, right_dreamcraft) rectangles inside work area."""
    r = max(0.28, min(0.55, float(ratio or 0.38)))
    left_w = max(440, min(int(work_w * 0.55), int(round(work_w * r))))
    if work_w - left_w < 640:
        left_w = max(360, work_w - 640)
    right_w = max(480, work_w - left_w)
    return (work_x, work_y, left_w, work_h), (work_x + left_w, work_y, right_w, work_h)


def compute_embed_window_geometry(
    screen_x: int,
    screen_y: int,
    slot_w: int,
    slot_h: int,
    *,
    dpi: int = 96,
    pad_left: int = 8,
    pad_right: int = 8,
    pad_bottom: int = 8,
    is_tabbed: bool = False,
    top_crop_override: int | None = None,
) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    """Compute outer Chrome window rect and inner SetWindowRgn crop rect for pixel-exact slot fit.

    Returns ``(outer_rect, rgn_rect)`` where:
    - ``outer_rect = (win_x, win_y, win_w, win_h)`` in screen pixels
    - ``rgn_rect   = (rgn_l, rgn_t, rgn_r, rgn_b)`` in Chrome window-local coordinates
    """
    scale = max(1.0, float(dpi or 96) / 96.0)
    if top_crop_override is not None and int(top_crop_override) >= 24:
        top_crop = int(top_crop_override)
    else:
        # Fallback before Chrome_RenderWidgetHostHWND mounts: --app ~31px, tabbed ~87px @ 96 DPI
        top_crop = int(round((87 if is_tabbed else 31) * scale))
    pl = max(0, int(pad_left))
    pr = max(0, int(pad_right))
    pb = max(0, int(pad_bottom))
    sw = max(240, int(slot_w))
    sh = max(200, int(slot_h))
    outer = (int(screen_x) - pl, int(screen_y) - top_crop, sw + pl + pr, sh + top_crop + pb)
    rgn = (pl, top_crop, pl + sw, top_crop + sh)
    return outer, rgn


# ---------------------------------------------------------------------------
# Windows Win32 Helpers (64-bit safe ctypes)
# ---------------------------------------------------------------------------

if sys.platform == "win32":
    _user32 = ctypes.windll.user32
    _gdi32 = ctypes.windll.gdi32
    _dwmapi = ctypes.windll.dwmapi
    _IS_64 = ctypes.sizeof(ctypes.c_void_p) == 8

    class _RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    class _POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", _RECT),
            ("rcWork", _RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    _GetWindowLongPtr = _user32.GetWindowLongPtrW if _IS_64 else _user32.GetWindowLongW
    _SetWindowLongPtr = _user32.SetWindowLongPtrW if _IS_64 else _user32.SetWindowLongW
    _GetWindowLongPtr.argtypes = [wintypes.HWND, ctypes.c_int]
    _GetWindowLongPtr.restype = ctypes.c_ssize_t
    _SetWindowLongPtr.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    _SetWindowLongPtr.restype = ctypes.c_ssize_t

    _user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(_POINT)]
    _user32.ClientToScreen.restype = wintypes.BOOL
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL
    _user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
    _user32.GetClientRect.restype = wintypes.BOOL
    _user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
    _user32.SetWindowRgn.restype = ctypes.c_int
    _user32.GetWindowRgnBox.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
    _user32.GetWindowRgnBox.restype = ctypes.c_int
    _user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    _user32.SetWindowPos.restype = wintypes.BOOL
    _gdi32.CreateRectRgn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    _gdi32.CreateRectRgn.restype = wintypes.HRGN
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteObject.restype = wintypes.BOOL
    _dwmapi.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    _dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

    _DWMWA_NCRENDERING_POLICY = 2
    _DWMNCRP_USEWINDOWSTYLE = 0
    _DWMNCRP_DISABLED = 1

    def _win32_set_dwm_nc_disabled(hwnd: int, disabled: bool) -> None:
        try:
            val = ctypes.c_int(_DWMNCRP_DISABLED if disabled else _DWMNCRP_USEWINDOWSTYLE)
            _dwmapi.DwmSetWindowAttribute(hwnd, _DWMWA_NCRENDERING_POLICY, ctypes.byref(val), 4)
        except Exception:
            pass

    _GWLP_HWNDPARENT = -8
    _GWL_STYLE = -16
    _GWL_EXSTYLE = -20
    _WS_SYSMENU = 0x00080000
    _WS_MINIMIZEBOX = 0x00020000
    _WS_MAXIMIZEBOX = 0x00010000
    _WS_EX_TOOLWINDOW = 0x00000080
    _WS_EX_APPWINDOW = 0x00040000
    _SW_HIDE = 0
    _SW_SHOWNA = 8
    _SW_RESTORE = 9
    _SWP_NOACTIVATE = 0x0010
    _SWP_NOZORDER = 0x0004
    _SWP_FRAMECHANGED = 0x0020
    _SWP_SHOWWINDOW = 0x0040
    _WM_CLOSE = 0x0010

    def _win32_get_text(hwnd: int) -> str:
        n = _user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 2)
        _user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value or ""

    def _win32_get_class(hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(128)
        _user32.GetClassNameW(hwnd, buf, 127)
        return buf.value or ""

    def _win32_enum_windows(*, visible_only: bool = True) -> list[tuple[int, str, str]]:
        out: list[tuple[int, str, str]] = []

        @_WNDENUMPROC
        def _cb(hwnd, _lparam):
            if (not visible_only) or _user32.IsWindowVisible(hwnd):
                title = _win32_get_text(hwnd)
                if title:
                    out.append((int(hwnd), title, _win32_get_class(hwnd)))
            return True

        _user32.EnumWindows(_cb, 0)
        return out

    def _win32_get_rect(hwnd: int) -> tuple[int, int, int, int] | None:
        r = _RECT()
        if not _user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return None
        return (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))

    def _win32_get_client_origin(hwnd: int) -> tuple[int, int] | None:
        pt = _POINT(0, 0)
        if not _user32.ClientToScreen(hwnd, ctypes.byref(pt)):
            return None
        return (int(pt.x), int(pt.y))

    def _win32_get_dpi(hwnd: int) -> int:
        try:
            d = int(_user32.GetDpiForWindow(hwnd))
            return d if d >= 72 else 96
        except Exception:
            return 96

    def _win32_measure_frame_pads(hwnd: int) -> tuple[int, int, int]:
        wr, cr = _RECT(), _RECT()
        if _user32.GetWindowRect(hwnd, ctypes.byref(wr)) and _user32.GetClientRect(hwnd, ctypes.byref(cr)):
            ww = max(0, int(wr.right - wr.left))
            wh = max(0, int(wr.bottom - wr.top))
            cw = max(0, int(cr.right - cr.left))
            ch = max(0, int(cr.bottom - cr.top))
            if ww >= cw and wh >= ch and (ww - cw) <= 32 and (wh - ch) <= 32:
                lr = (ww - cw) // 2
                bt = wh - ch
                return (lr, lr, bt)
        return (8, 8, 8)

    def _win32_measure_render_insets(hwnd: int) -> tuple[int, int, int, int | None]:
        """Measure exact Chrome web-viewport insets (left, right, bottom, top) via Chrome_RenderWidgetHostHWND.

        Dynamically captures tab bar + address bar + bookmarks bar + any Chrome infobar height
        so zero browser chrome bars or close 'X' buttons ever leak above the Gemini webpage.
        """
        wr = _RECT()
        if not _user32.GetWindowRect(hwnd, ctypes.byref(wr)):
            return (8, 8, 8, None)

        pl, pr, pb = _win32_measure_frame_pads(hwnd)
        top_hits: list[tuple[int, int, int, int, int]] = []

        @_WNDENUMPROC
        def _cb_child(ch_hwnd, _lparam):
            if _user32.IsWindowVisible(ch_hwnd) and _win32_get_class(ch_hwnd) == "Chrome_RenderWidgetHostHWND":
                cr = _RECT()
                if _user32.GetWindowRect(ch_hwnd, ctypes.byref(cr)):
                    cw = int(cr.right - cr.left)
                    ch = int(cr.bottom - cr.top)
                    if cw >= 160 and ch >= 120:
                        top_in = int(cr.top - wr.top)
                        left_in = int(cr.left - wr.left)
                        right_in = int(wr.right - cr.right)
                        bot_in = int(wr.bottom - cr.bottom)
                        top_hits.append((cw * ch, left_in, right_in, bot_in, top_in))
            return True

        _user32.EnumChildWindows(hwnd, _cb_child, 0)
        if top_hits:
            top_hits.sort(key=lambda x: x[0], reverse=True)
            _, li, ri, bi, ti = top_hits[0]
            if 24 <= ti <= 280 and 0 <= li <= 24 and 0 <= ri <= 24 and 0 <= bi <= 24:
                return (li, ri, bi, ti)
        return (pl, pr, pb, None)

    def _win32_find_dreamcraft_hwnd() -> int:
        for hwnd, title, _cls in _win32_enum_windows(visible_only=False):
            if "GameCraft" in title or "Dreamcraft" in title or "造梦工坊" in title:
                if _user32.IsWindow(hwnd):
                    return hwnd
        return 0

    def _is_tabbed_title(title: str) -> bool:
        tl = title.lower()
        return (
            tl.endswith(" - google chrome")
            or tl.endswith(" - chromium")
            or tl.endswith(" - microsoft edge")
            or " - google chrome" in tl
            or " - chromium" in tl
            or " - microsoft edge" in tl
        )

    def _win32_find_existing_gemini_browser(exclude_hwnd: int = 0) -> tuple[int, str, bool]:
        """Find a user's already-open Gemini browser window (Chrome/Chromium/Edge)."""
        best: list[tuple[int, int, str, bool]] = []
        for hwnd, title, cls in _win32_enum_windows(visible_only=True):
            if hwnd == exclude_hwnd or cls != "Chrome_WidgetWin_1":
                continue
            tl = title.lower()
            if "造梦工坊" in title or "dreamcraft" in tl or "gamecraft" in tl or "antigravity" in tl:
                continue
            if "gemini" not in tl:
                continue
            tabbed = _is_tabbed_title(title)
            score = 5 if tabbed else 12
            if "google gemini" in tl or tl.startswith("gemini"):
                score += 4
            best.append((score, hwnd, title, tabbed))
        if not best:
            return 0, "", False
        best.sort(key=lambda x: x[0], reverse=True)
        _, h, t, tab = best[0]
        return h, t, tab

    def _win32_attach_owner_and_toolstyle(chrome_hwnd: int, owner_hwnd: int) -> None:
        if not chrome_hwnd or not _user32.IsWindow(chrome_hwnd):
            return
        if not _STATE.get("orig_style"):
            _STATE["orig_style"] = int(_GetWindowLongPtr(chrome_hwnd, _GWL_STYLE))
        if not _STATE.get("orig_exstyle"):
            _STATE["orig_exstyle"] = int(_GetWindowLongPtr(chrome_hwnd, _GWL_EXSTYLE))
        if not _STATE.get("orig_owner"):
            _STATE["orig_owner"] = int(_GetWindowLongPtr(chrome_hwnd, _GWLP_HWNDPARENT))
        if not _STATE.get("orig_rect"):
            _STATE["orig_rect"] = _win32_get_rect(chrome_hwnd)

        # Hide briefly so taskbar icon disappears cleanly; strip WS_SYSMENU/MIN/MAX so Windows DWM
        # NEVER composites the floating WS_EX_TOOLWINDOW [x] caption button above SetWindowRgn!
        _user32.ShowWindow(chrome_hwnd, _SW_HIDE)
        new_style = int(_STATE["orig_style"]) & ~(_WS_SYSMENU | _WS_MINIMIZEBOX | _WS_MAXIMIZEBOX)
        _SetWindowLongPtr(chrome_hwnd, _GWL_STYLE, new_style)
        new_ex = (int(_STATE["orig_exstyle"]) | _WS_EX_TOOLWINDOW) & ~_WS_EX_APPWINDOW
        _SetWindowLongPtr(chrome_hwnd, _GWL_EXSTYLE, new_ex)
        # Disable DWM non-client border/drop-shadow so clipped top chrome area NEVER draws a protruding transparent frame!
        _win32_set_dwm_nc_disabled(chrome_hwnd, True)
        if owner_hwnd and _user32.IsWindow(owner_hwnd):
            _SetWindowLongPtr(chrome_hwnd, _GWLP_HWNDPARENT, owner_hwnd)
        _user32.SetWindowPos(
            chrome_hwnd,
            0,
            0,
            0,
            0,
            0,
            0x0001 | 0x0002 | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED,
        )

    def _win32_restore_detached_window(chrome_hwnd: int) -> None:
        if not chrome_hwnd or not _user32.IsWindow(chrome_hwnd):
            return
        try:
            _user32.SetWindowRgn(chrome_hwnd, None, True)
            _user32.ShowWindow(chrome_hwnd, _SW_HIDE)
            orig_style = int(_STATE.get("orig_style") or 0)
            orig_ex = int(_STATE.get("orig_exstyle") or 0)
            orig_owner = int(_STATE.get("orig_owner") or 0)
            if orig_style:
                _SetWindowLongPtr(chrome_hwnd, _GWL_STYLE, orig_style)
            if orig_ex:
                _SetWindowLongPtr(chrome_hwnd, _GWL_EXSTYLE, orig_ex)
            _SetWindowLongPtr(chrome_hwnd, _GWLP_HWNDPARENT, orig_owner)
            _win32_set_dwm_nc_disabled(chrome_hwnd, False)
            rect = _STATE.get("orig_rect")
            if isinstance(rect, tuple) and len(rect) == 4 and rect[2] >= 400 and rect[3] >= 300:
                _user32.SetWindowPos(
                    chrome_hwnd,
                    0,
                    int(rect[0]),
                    int(rect[1]),
                    int(rect[2]),
                    int(rect[3]),
                    _SWP_FRAMECHANGED | _SWP_SHOWWINDOW,
                )
            else:
                _user32.ShowWindow(chrome_hwnd, _SW_RESTORE)
        except Exception:
            pass

    def _win32_position_embedded_locked() -> bool:
        """Apply current slot CSS rect + Dreamcraft client origin to the embedded Chrome window."""
        chrome_hwnd = int(_STATE.get("gemini_hwnd") or 0)
        dc_hwnd = int(_STATE.get("dreamcraft_hwnd") or 0) or _win32_find_dreamcraft_hwnd()
        slot = _STATE.get("slot_css")
        if not chrome_hwnd or not _user32.IsWindow(chrome_hwnd):
            _STATE["embedded"] = False
            _STATE["visible"] = False
            _STATE["gemini_hwnd"] = 0
            return False
        if not dc_hwnd or not _user32.IsWindow(dc_hwnd):
            return False
        _STATE["dreamcraft_hwnd"] = dc_hwnd

        # Hide immediately if user switched away, modal is open, or Dreamcraft is minimized/hidden
        want_vis = (
            bool(_STATE.get("visible"))
            and bool(slot)
            and bool(_user32.IsWindowVisible(dc_hwnd))
            and not bool(_user32.IsIconic(dc_hwnd))
        )
        if not want_vis:
            if _user32.IsWindowVisible(chrome_hwnd):
                _user32.ShowWindow(chrome_hwnd, _SW_HIDE)
            _STATE["last_applied_screen"] = None
            return True

        origin = _win32_get_client_origin(dc_hwnd)
        if not origin:
            return False
        cx, cy = origin
        css_x, css_y, css_w, css_h, dpr = slot
        scale = float(dpr) if float(dpr or 0) >= 0.75 else (_win32_get_dpi(dc_hwnd) / 96.0)
        sx = int(round(cx + css_x * scale))
        sy = int(round(cy + css_y * scale))
        sw = max(240, int(round(css_w * scale)))
        sh = max(200, int(round(css_h * scale)))
        dpi = _win32_get_dpi(chrome_hwnd)
        pl, pr, pb, top_override = _win32_measure_render_insets(chrome_hwnd)
        outer, rgn_rect = compute_embed_window_geometry(
            sx,
            sy,
            sw,
            sh,
            dpi=dpi,
            pad_left=pl,
            pad_right=pr,
            pad_bottom=pb,
            is_tabbed=bool(_STATE.get("is_tabbed_browser")),
            top_crop_override=top_override,
        )
        screen_key = (sx, sy, sw, sh, pl, pr, pb, top_override, bool(_STATE.get("is_tabbed_browser")))

        rgn_ok = False
        if screen_key == _STATE.get("last_applied_screen") and _user32.IsWindowVisible(chrome_hwnd):
            cur_rgn = _RECT()
            if _user32.GetWindowRgnBox(chrome_hwnd, ctypes.byref(cur_rgn)) > 0:
                if (cur_rgn.left, cur_rgn.top, cur_rgn.right, cur_rgn.bottom) == rgn_rect:
                    cur_style = int(_GetWindowLongPtr(chrome_hwnd, _GWL_STYLE))
                    if (cur_style & (_WS_SYSMENU | _WS_MINIMIZEBOX | _WS_MAXIMIZEBOX)) == 0:
                        rgn_ok = True
        if rgn_ok:
            return True

        cur_style = int(_GetWindowLongPtr(chrome_hwnd, _GWL_STYLE))
        stripped_style = cur_style & ~(_WS_SYSMENU | _WS_MINIMIZEBOX | _WS_MAXIMIZEBOX)
        swp_flags = _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_SHOWWINDOW
        if stripped_style != cur_style:
            _SetWindowLongPtr(chrome_hwnd, _GWL_STYLE, stripped_style)
            swp_flags |= _SWP_FRAMECHANGED

        # Ensure restored (not maximized/minimized) before applying exact SetWindowPos + SetWindowRgn
        if _user32.IsIconic(chrome_hwnd) or _user32.IsZoomed(chrome_hwnd):
            _user32.ShowWindow(chrome_hwnd, _SW_RESTORE)
            pl, pr, pb, top_override = _win32_measure_render_insets(chrome_hwnd)
            outer, rgn_rect = compute_embed_window_geometry(
                sx,
                sy,
                sw,
                sh,
                dpi=dpi,
                pad_left=pl,
                pad_right=pr,
                pad_bottom=pb,
                is_tabbed=bool(_STATE.get("is_tabbed_browser")),
                top_crop_override=top_override,
            )

        ox, oy, ow, oh = outer
        rl, rt, rr, rb = rgn_rect

        _user32.SetWindowPos(
            chrome_hwnd,
            0,
            ox,
            oy,
            ow,
            oh,
            swp_flags,
        )
        hrgn = _gdi32.CreateRectRgn(rl, rt, rr, rb)
        if hrgn:
            if not _user32.SetWindowRgn(chrome_hwnd, hrgn, True):
                _gdi32.DeleteObject(hrgn)
        if not _user32.IsWindowVisible(chrome_hwnd):
            _user32.ShowWindow(chrome_hwnd, _SW_SHOWNA)

        _STATE["last_applied_screen"] = screen_key
        return True

    def _win32_focus(hwnd: int) -> bool:
        if not hwnd or not _user32.IsWindow(hwnd):
            return False
        if _user32.IsIconic(hwnd):
            _user32.ShowWindow(hwnd, _SW_RESTORE)
        elif not _user32.IsWindowVisible(hwnd):
            _user32.ShowWindow(hwnd, _SW_SHOWNA)
        try:
            _user32.keybd_event(0x12, 0, 0, 0)
            _user32.keybd_event(0x12, 0, 2, 0)
        except Exception:
            pass
        return bool(_user32.SetForegroundWindow(hwnd))

    def _ensure_sync_thread() -> None:
        t = _STATE.get("sync_thread")
        if t is not None and t.is_alive():
            return
        ev: threading.Event = _STATE["sync_stop"]
        ev.clear()

        def _loop() -> None:
            while not ev.is_set():
                with _LOCK:
                    if not _STATE.get("embedded"):
                        break
                    active_vis = bool(_STATE.get("visible"))
                    if active_vis:
                        _win32_position_embedded_locked()
                # 60Hz when visible so dragging Dreamcraft titlebar moves Chrome in lockstep; 5Hz when hidden
                ev.wait(0.016 if active_vis else 0.20)

        th = threading.Thread(target=_loop, daemon=True, name="GAS-GeminiEmbedSync")
        _STATE["sync_thread"] = th
        th.start()


# ---------------------------------------------------------------------------
# macOS Native Cocoa Single-Window WKWebView Embed Host
# ---------------------------------------------------------------------------

_MAC_HOST_PYWEBVIEW_WIN: Any = None
_MAC_COCOA_OK = False

if sys.platform == "darwin":
    try:
        import AppKit  # type: ignore
        import Foundation  # type: ignore
        import WebKit  # type: ignore
        import objc  # type: ignore
        from PyObjCTools import AppHelper  # type: ignore

        _MAC_COCOA_OK = True
    except Exception:
        _MAC_COCOA_OK = False

_MAC_SAFARI_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.3 Safari/605.1.15"
)
_MAC_GEMINI_STORE_UUID = "9B5A8E34-6A4B-4E91-9D3E-1C6F2E7B8A10"
_MAC_STATE: dict[str, Any] = {
    "container": None,
    "main_webview": None,
    "webview": None,
    "datastore": None,
    "delegate": None,
    "popup_windows": [],
    "proxy_refs": [],
    "applied_proxy": None,
    "embedded": False,
    "visible": False,
    "title": "",
    "url": DEFAULT_GEMINI_URL,
    "last_error": "",
    "slot_css": None,
}


def register_host_window(win: Any) -> None:
    """Register the pywebview Window object so macOS can natively embed Gemini inside its NSWindow."""
    global _MAC_HOST_PYWEBVIEW_WIN
    _MAC_HOST_PYWEBVIEW_WIN = win


if sys.platform == "darwin" and _MAC_COCOA_OK:
    _MAC_IN_APP_POPUP_HOSTS = (
        "google.com",
        "googleusercontent.com",
        "gstatic.com",
        "googleapis.com",
        "127.0.0.1",
        "localhost",
        "trycloudflare.com",
    )

    def _mac_is_in_app_popup_url(url_str: str) -> bool:
        raw = (url_str or "").strip()
        if not raw or raw == "about:blank":
            return True
        try:
            host = (urlparse(raw).hostname or "").lower()
        except Exception:
            return False
        if not host:
            return True
        return any(host == h or host.endswith("." + h) for h in _MAC_IN_APP_POPUP_HOSTS)

    def _mac_cocoa_loop_active() -> bool:
        try:
            app = AppKit.NSApplication.sharedApplication()
            return bool(app is not None and app.isRunning())
        except Exception:
            return False

    def _mac_run_on_main(fn, timeout: float = 5.0):
        if Foundation.NSThread.isMainThread():
            return fn()
        if not _mac_cocoa_loop_active():
            return None
        ev = threading.Event()
        box: list[Any] = [None, None]

        def _trampoline() -> None:
            try:
                box[0] = fn()
            except BaseException as exc:
                box[1] = exc
            finally:
                ev.set()

        AppHelper.callAfter(_trampoline)
        if not ev.wait(timeout):
            raise TimeoutError("macOS AppKit 主线程调度超时")
        if box[1] is not None:
            raise box[1]
        return box[0]

    def _mac_find_host_window_main():
        if _MAC_HOST_PYWEBVIEW_WIN is not None:
            native = getattr(_MAC_HOST_PYWEBVIEW_WIN, "native", None)
            if native is not None and isinstance(native, AppKit.NSWindow):
                return native
        app = AppKit.NSApplication.sharedApplication()
        if app is None:
            return None
        popups = set(_MAC_STATE.get("popup_windows") or [])
        for w in list(app.windows() or []):
            if w in popups:
                continue
            try:
                title = str(w.title() or "")
            except Exception:
                title = ""
            if "造梦工坊" in title or "Dreamcraft" in title or "GameCraft" in title:
                return w
        main_w = app.mainWindow() or app.keyWindow()
        if main_w is not None and main_w not in popups:
            return main_w
        return None

    def _mac_ensure_container_main(nswin):
        existing = _MAC_STATE.get("container")
        if existing is not None and nswin.contentView() is existing:
            return existing
        cur = nswin.contentView()
        if cur is None:
            return None
        bounds = cur.bounds()
        container = AppKit.NSView.alloc().initWithFrame_(bounds)
        container.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
        container.setWantsLayer_(True)
        cur.setFrame_(bounds)
        cur.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
        nswin.setContentView_(container)
        container.addSubview_(cur)
        _MAC_STATE["container"] = container
        _MAC_STATE["main_webview"] = cur
        return container

    def _mac_apply_proxy_main(datastore) -> str:
        """Apply resolved local/system proxy to Gemini's isolated WKWebsiteDataStore (macOS 14+)."""
        effective = ""
        try:
            from .proxy import resolve_proxy_settings

            effective = str((resolve_proxy_settings() or {}).get("effectiveProxy") or "").strip()
        except Exception:
            effective = ""
        if _MAC_STATE.get("applied_proxy") == effective:
            return effective
        if not hasattr(datastore, "setProxyConfigurations_"):
            _MAC_STATE["applied_proxy"] = effective
            return effective
        if not effective:
            try:
                datastore.setProxyConfigurations_([])
            except Exception:
                pass
            _MAC_STATE["applied_proxy"] = ""
            return ""
        try:
            parsed = urlparse(effective)
            scheme = (parsed.scheme or "http").lower()
            host = (parsed.hostname or "").strip()
            port = parsed.port
            if not host or not port:
                return ""
            nw = ctypes.CDLL("/usr/lib/libnetwork.dylib")
            nw.nw_endpoint_create_host.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
            nw.nw_endpoint_create_host.restype = ctypes.c_void_p
            ep = nw.nw_endpoint_create_host(host.encode("utf-8"), str(port).encode("utf-8"))
            if not ep:
                return ""
            if scheme.startswith("socks") and hasattr(nw, "nw_proxy_config_create_socksv5"):
                nw.nw_proxy_config_create_socksv5.argtypes = [ctypes.c_void_p]
                nw.nw_proxy_config_create_socksv5.restype = ctypes.c_void_p
                pc = nw.nw_proxy_config_create_socksv5(ep)
            else:
                nw.nw_proxy_config_create_http_connect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
                nw.nw_proxy_config_create_http_connect.restype = ctypes.c_void_p
                pc = nw.nw_proxy_config_create_http_connect(ep, None)
            if not pc:
                return ""
            if parsed.username and hasattr(nw, "nw_proxy_config_set_username_and_password"):
                nw.nw_proxy_config_set_username_and_password.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_char_p,
                    ctypes.c_char_p,
                ]
                nw.nw_proxy_config_set_username_and_password(
                    pc,
                    parsed.username.encode("utf-8"),
                    (parsed.password or "").encode("utf-8"),
                )
            proxy_obj = objc.objc_object(c_void_p=pc)
            _MAC_STATE["proxy_refs"].append((ep, pc, proxy_obj))
            datastore.setProxyConfigurations_([proxy_obj])
            _MAC_STATE["applied_proxy"] = effective
            return effective
        except Exception:
            return ""

    class _MacGeminiWebView(WebKit.WKWebView):
        def performKeyEquivalent_(self, event):
            try:
                win = self.window()
                resp = win.firstResponder() if win is not None else None
                is_ours = resp is self or (isinstance(resp, AppKit.NSView) and resp.isDescendantOf_(self))
                if is_ours:
                    flags = int(event.modifierFlags()) & int(AppKit.NSEventModifierFlagDeviceIndependentFlagsMask)
                    cmd_only = int(AppKit.NSEventModifierFlagCommand)
                    cmd_shift = cmd_only | int(AppKit.NSEventModifierFlagShift)
                    chars = str(event.charactersIgnoringModifiers() or "").lower()
                    app = AppKit.NSApplication.sharedApplication()
                    if flags == cmd_only:
                        if chars == "c":
                            app.sendAction_to_from_("copy:", None, self)
                            return True
                        if chars == "v":
                            app.sendAction_to_from_("paste:", None, self)
                            return True
                        if chars == "x":
                            app.sendAction_to_from_("cut:", None, self)
                            return True
                        if chars == "a":
                            app.sendAction_to_from_("selectAll:", None, self)
                            return True
                        if chars == "z":
                            app.sendAction_to_from_("undo:", None, self)
                            return True
                        if chars == "r":
                            self.reload_(None)
                            return True
                    elif flags == cmd_shift and chars == "z":
                        app.sendAction_to_from_("redo:", None, self)
                        return True
            except Exception:
                pass
            return objc.super(_MacGeminiWebView, self).performKeyEquivalent_(event)

    class _MacGeminiDelegate(AppKit.NSObject):
        def webView_didStartProvisionalNavigation_(self, webview, navigation):
            if webview is _MAC_STATE.get("webview"):
                _MAC_STATE["last_error"] = ""

        def webView_didCommitNavigation_(self, webview, navigation):
            if webview is _MAC_STATE.get("webview"):
                try:
                    u = str(webview.URL().absoluteString()) if webview.URL() else ""
                    if u:
                        _MAC_STATE["url"] = u
                except Exception:
                    pass

        def webView_didFinishNavigation_(self, webview, navigation):
            if webview is _MAC_STATE.get("webview"):
                try:
                    u = str(webview.URL().absoluteString()) if webview.URL() else ""
                    t = str(webview.title() or "")
                    if u:
                        _MAC_STATE["url"] = u
                    if t:
                        _MAC_STATE["title"] = t
                    _MAC_STATE["last_error"] = ""
                except Exception:
                    pass

        def webView_didFailProvisionalNavigation_withError_(self, webview, navigation, error):
            if webview is _MAC_STATE.get("webview"):
                try:
                    code = int(error.code())
                    if code != -999:  # Ignore benign NSURLErrorCancelled
                        _MAC_STATE["last_error"] = str(error.localizedDescription() or error)
                except Exception:
                    pass

        def webView_decidePolicyForNavigationAction_decisionHandler_(self, webview, navigationAction, decisionHandler):
            try:
                if hasattr(navigationAction, "shouldPerformDownload") and navigationAction.shouldPerformDownload():
                    decisionHandler(getattr(WebKit, "WKNavigationActionPolicyDownload", 2))
                    return
            except Exception:
                pass
            decisionHandler(getattr(WebKit, "WKNavigationActionPolicyAllow", 1))

        def webView_decidePolicyForNavigationResponse_decisionHandler_(self, webview, navigationResponse, decisionHandler):
            try:
                if not navigationResponse.canShowMIMEType():
                    decisionHandler(getattr(WebKit, "WKNavigationResponsePolicyDownload", 2))
                    return
            except Exception:
                pass
            decisionHandler(getattr(WebKit, "WKNavigationResponsePolicyAllow", 1))

        def webView_navigationAction_didBecomeDownload_(self, webview, navigationAction, download):
            download.setDelegate_(self)

        def webView_navigationResponse_didBecomeDownload_(self, webview, navigationResponse, download):
            download.setDelegate_(self)

        def download_decideDestinationUsingResponse_suggestedFilename_completionHandler_(
            self, download, response, suggestedFilename, completionHandler
        ):
            try:
                dl_dir = Path.home() / "Downloads"
                dl_dir.mkdir(parents=True, exist_ok=True)
                raw_name = str(suggestedFilename or f"gemini_download_{int(time.time())}.png")
                safe_name = Path(raw_name).name or f"gemini_download_{int(time.time())}.png"
                dst = dl_dir / safe_name
                if dst.exists():
                    dst = dl_dir / f"{dst.stem}_{int(time.time() * 1000)}{dst.suffix}"
                completionHandler(Foundation.NSURL.fileURLWithPath_(str(dst)))
            except Exception:
                completionHandler(None)

        def webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_(
            self, webview, configuration, navigationAction, windowFeatures
        ):
            try:
                req_url = navigationAction.request().URL()
                url_str = str(req_url.absoluteString()) if req_url else ""
            except Exception:
                req_url = None
                url_str = ""

            if url_str and not _mac_is_in_app_popup_url(url_str):
                try:
                    AppKit.NSWorkspace.sharedWorkspace().openURL_(req_url)
                except Exception:
                    pass
                return None

            try:
                frame = Foundation.NSMakeRect(0.0, 0.0, 620.0, 760.0)
                mask = (
                    AppKit.NSWindowStyleMaskTitled
                    | AppKit.NSWindowStyleMaskClosable
                    | AppKit.NSWindowStyleMaskMiniaturizable
                    | AppKit.NSWindowStyleMaskResizable
                )
                popup_win = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                    frame, mask, AppKit.NSBackingStoreBuffered, False
                )
                popup_win.setReleasedWhenClosed_(False)
                popup_win.setTitle_("Gemini 账号验证 / 弹窗")
                popup_win.center()
                popup_wv = _MacGeminiWebView.alloc().initWithFrame_configuration_(frame, configuration)
                popup_wv.setCustomUserAgent_(_MAC_SAFARI_UA)
                popup_wv.setUIDelegate_(self)
                popup_wv.setNavigationDelegate_(self)
                popup_win.setContentView_(popup_wv)
                popup_win.makeKeyAndOrderFront_(None)
                _MAC_STATE["popup_windows"].append(popup_win)
                return popup_wv
            except Exception:
                return None

        def webViewDidClose_(self, webview):
            try:
                win = webview.window()
                if win is not None and win in _MAC_STATE["popup_windows"]:
                    _MAC_STATE["popup_windows"].remove(win)
                    win.close()
            except Exception:
                pass

        def webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(
            self, webview, parameters, frame, completionHandler
        ):
            try:
                panel = AppKit.NSOpenPanel.openPanel()
                panel.setCanChooseFiles_(True)
                panel.setCanChooseDirectories_(bool(parameters.allowsDirectories()))
                panel.setAllowsMultipleSelection_(bool(parameters.allowsMultipleSelection()))
                if panel.runModal() == AppKit.NSModalResponseOK:
                    completionHandler(panel.URLs())
                else:
                    completionHandler(None)
            except Exception:
                completionHandler(None)

        def webView_runJavaScriptAlertPanelWithMessage_initiatedByFrame_completionHandler_(
            self, webview, message, frame, completionHandler
        ):
            try:
                alert = AppKit.NSAlert.alloc().init()
                alert.setInformativeText_(str(message or ""))
                alert.runModal()
            except Exception:
                pass
            completionHandler()

        def webView_runJavaScriptConfirmPanelWithMessage_initiatedByFrame_completionHandler_(
            self, webview, message, frame, completionHandler
        ):
            ok = False
            try:
                alert = AppKit.NSAlert.alloc().init()
                alert.setInformativeText_(str(message or ""))
                alert.addButtonWithTitle_("确定")
                alert.addButtonWithTitle_("取消")
                ok = alert.runModal() == AppKit.NSAlertFirstButtonReturn
            except Exception:
                ok = False
            completionHandler(ok)

    def _mac_ensure_webview_main(nswin, target_url: str):
        container = _mac_ensure_container_main(nswin)
        if container is None:
            raise RuntimeError("GameCraft 主窗口视图尚未就绪")
        wv = _MAC_STATE.get("webview")
        if wv is not None:
            if wv.superview() is not container:
                container.addSubview_positioned_relativeTo_(wv, AppKit.NSWindowAbove, _MAC_STATE.get("main_webview"))
            ds = _MAC_STATE.get("datastore")
            if ds is not None:
                _mac_apply_proxy_main(ds)
            return wv

        ds = _MAC_STATE.get("datastore")
        if ds is None:
            if hasattr(WebKit.WKWebsiteDataStore, "dataStoreForIdentifier_"):
                uid = Foundation.NSUUID.alloc().initWithUUIDString_(_MAC_GEMINI_STORE_UUID)
                ds = WebKit.WKWebsiteDataStore.dataStoreForIdentifier_(uid)
            else:
                ds = WebKit.WKWebsiteDataStore.defaultDataStore()
            _MAC_STATE["datastore"] = ds
        _mac_apply_proxy_main(ds)

        cfg = WebKit.WKWebViewConfiguration.alloc().init()
        cfg.setWebsiteDataStore_(ds)
        try:
            cfg.preferences().setJavaScriptCanOpenWindowsAutomatically_(True)
        except Exception:
            pass
        try:
            cfg.preferences().setValue_forKey_(True, "developerExtrasEnabled")
        except Exception:
            pass

        delegate = _MAC_STATE.get("delegate")
        if delegate is None:
            delegate = _MacGeminiDelegate.alloc().init()
            _MAC_STATE["delegate"] = delegate

        init_rect = Foundation.NSMakeRect(0.0, 0.0, 480.0, 680.0)
        wv = _MacGeminiWebView.alloc().initWithFrame_configuration_(init_rect, cfg)
        wv.setCustomUserAgent_(_MAC_SAFARI_UA)
        wv.setNavigationDelegate_(delegate)
        wv.setUIDelegate_(delegate)
        wv.setAutoresizingMask_(AppKit.NSViewHeightSizable | AppKit.NSViewMaxXMargin)
        wv.setHidden_(True)
        container.addSubview_positioned_relativeTo_(wv, AppKit.NSWindowAbove, _MAC_STATE.get("main_webview"))

        _MAC_STATE["webview"] = wv
        _MAC_STATE["embedded"] = True
        _MAC_STATE["url"] = target_url
        _MAC_STATE["title"] = "Gemini"
        req = Foundation.NSURLRequest.requestWithURL_(Foundation.NSURL.URLWithString_(target_url))
        wv.loadRequest_(req)
        return wv

    def _mac_apply_bounds_main(
        visible: bool,
        x: float,
        y: float,
        width: float,
        height: float,
        target_url: str,
        auto_launch: bool,
    ) -> dict[str, Any]:
        nswin = _mac_find_host_window_main()
        if nswin is None:
            return _mac_status_main()

        wv = _MAC_STATE.get("webview")
        if not visible or width < 80 or height < 80:
            _MAC_STATE["visible"] = False
            if wv is not None:
                wv.setHidden_(True)
            return _mac_status_main()

        if wv is None and auto_launch:
            wv = _mac_ensure_webview_main(nswin, target_url)
        elif wv is not None:
            container = _mac_ensure_container_main(nswin)
            if container is not None and wv.superview() is not container:
                container.addSubview_positioned_relativeTo_(wv, AppKit.NSWindowAbove, _MAC_STATE.get("main_webview"))
            ds = _MAC_STATE.get("datastore")
            if ds is not None:
                _mac_apply_proxy_main(ds)
            if target_url and target_url != _MAC_STATE.get("url") and target_url != DEFAULT_GEMINI_URL:
                _MAC_STATE["url"] = target_url
                req = Foundation.NSURLRequest.requestWithURL_(Foundation.NSURL.URLWithString_(target_url))
                wv.loadRequest_(req)

        if wv is not None:
            container = _MAC_STATE.get("container") or nswin.contentView()
            if container is not None:
                cbounds = container.bounds()
                cv_h = float(cbounds.size.height)
                fw = max(80.0, float(width))
                fh = max(80.0, float(height))
                fx = max(0.0, float(x))
                fy = float(y) if container.isFlipped() else max(0.0, cv_h - float(y) - fh)
                wv.setFrame_(Foundation.NSMakeRect(fx, fy, fw, fh))
                wv.setHidden_(False)
                _MAC_STATE["embedded"] = True
                _MAC_STATE["visible"] = True
                _MAC_STATE["slot_css"] = (fx, float(y), fw, fh)
        return _mac_status_main()

    def _mac_detach_main() -> dict[str, Any]:
        for pw in list(_MAC_STATE.get("popup_windows") or []):
            try:
                pw.close()
            except Exception:
                pass
        _MAC_STATE["popup_windows"] = []
        wv = _MAC_STATE.get("webview")
        if wv is not None:
            try:
                wv.setNavigationDelegate_(None)
                wv.setUIDelegate_(None)
                wv.loadHTMLString_baseURL_("", None)
                wv.removeFromSuperview()
            except Exception:
                pass
        _MAC_STATE["webview"] = None
        _MAC_STATE["embedded"] = False
        _MAC_STATE["visible"] = False
        _MAC_STATE["title"] = ""
        _MAC_STATE["last_error"] = ""
        return _mac_status_main()

    def _mac_focus_main() -> dict[str, Any]:
        nswin = _mac_find_host_window_main()
        wv = _MAC_STATE.get("webview")
        if nswin is not None and wv is not None and _MAC_STATE.get("visible"):
            try:
                AppKit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
                nswin.makeKeyAndOrderFront_(None)
                nswin.makeFirstResponder_(wv)
                return {"ok": True, "focused": True, "title": str(_MAC_STATE.get("title") or "Gemini")}
            except Exception:
                pass
        return {"ok": False, "focused": False, "title": ""}

    def _mac_reload_main() -> dict[str, Any]:
        wv = _MAC_STATE.get("webview")
        ds = _MAC_STATE.get("datastore")
        if ds is not None:
            _MAC_STATE["applied_proxy"] = None
            _mac_apply_proxy_main(ds)
        if wv is not None:
            try:
                if wv.URL() is not None and str(wv.URL().absoluteString() or "").startswith("http"):
                    wv.reload_(None)
                else:
                    u = str(_MAC_STATE.get("url") or DEFAULT_GEMINI_URL)
                    wv.loadRequest_(Foundation.NSURLRequest.requestWithURL_(Foundation.NSURL.URLWithString_(u)))
            except Exception:
                pass
        return _mac_status_main()

    def _mac_status_main() -> dict[str, Any]:
        nswin = _mac_find_host_window_main()
        wv = _MAC_STATE.get("webview")
        is_emb = bool(wv is not None and wv.superview() is not None)
        is_vis = bool(is_emb and _MAC_STATE.get("visible") and not wv.isHidden())
        title = str(_MAC_STATE.get("title") or "")
        cur_url = str(_MAC_STATE.get("url") or DEFAULT_GEMINI_URL)
        if is_emb and wv is not None:
            try:
                t = str(wv.title() or "")
                if t:
                    title = t
                    _MAC_STATE["title"] = t
                u = str(wv.URL().absoluteString()) if wv.URL() else ""
                if u.startswith("http"):
                    cur_url = u
                    _MAC_STATE["url"] = u
            except Exception:
                pass
        _, bpath = find_native_browser()
        return {
            "available": True,
            "platformSupported": nswin is not None,
            "embedMode": "wkwebview",
            "browserName": "macOS 原生 WebKit",
            "browserPath": bpath,
            "embedded": is_emb,
            "visible": is_vis,
            "attachedExisting": False,
            "geminiTitle": title,
            "existingCandidateTitle": "",
            "url": cur_url,
            "proxyUsed": str(_MAC_STATE.get("applied_proxy") or ""),
            "lastError": str(_MAC_STATE.get("last_error") or ""),
            "docked": bool(is_emb or _STATE.get("docked")),
            "geminiWindowFound": is_emb,
        }


# ---------------------------------------------------------------------------
# Public Single-Window Native Chrome / macOS WKWebView Embed API
# ---------------------------------------------------------------------------

def embed_status() -> dict[str, Any]:
    if sys.platform == "darwin" and _MAC_COCOA_OK and _mac_cocoa_loop_active():
        try:
            st = _mac_run_on_main(_mac_status_main)
            if isinstance(st, dict):
                return st
        except Exception:
            pass
    with _LOCK:
        bname, bpath = find_native_browser()
        g_hwnd = int(_STATE.get("gemini_hwnd") or 0)
        g_title = ""
        existing_title = ""
        if sys.platform == "win32":
            if g_hwnd and not _user32.IsWindow(g_hwnd):
                _STATE["gemini_hwnd"] = 0
                _STATE["embedded"] = False
                _STATE["visible"] = False
                g_hwnd = 0
            if g_hwnd:
                g_title = _win32_get_text(g_hwnd)
            _, existing_title, _ = _win32_find_existing_gemini_browser(exclude_hwnd=g_hwnd)
        return {
            "available": bool(bpath),
            "platformSupported": sys.platform == "win32",
            "embedMode": "win32_chrome" if sys.platform == "win32" else "external",
            "browserName": bname,
            "browserPath": bpath,
            "embedded": bool(_STATE.get("embedded") and g_hwnd),
            "visible": bool(_STATE.get("visible") and g_hwnd),
            "attachedExisting": bool(_STATE.get("attached_existing")),
            "geminiTitle": g_title,
            "existingCandidateTitle": existing_title,
            "url": str(_STATE.get("url") or DEFAULT_GEMINI_URL),
            # Backwards-compatible keys
            "docked": bool(_STATE.get("embedded") or _STATE.get("docked")),
            "geminiWindowFound": bool(g_hwnd or existing_title),
        }


def _launch_fresh_chrome_app_locked(target_url: str, init_rect: tuple[int, int, int, int] = (80, 80, 560, 760)) -> int:
    bname, bpath = find_native_browser()
    if not bpath:
        raise RuntimeError("未找到本机 Google Chrome 或 Microsoft Edge，请先安装 Chrome。")
    _STATE["browser_name"] = bname
    _STATE["browser_path"] = bpath

    existing_before = {h for h, _t, c in _win32_enum_windows(visible_only=True) if c == "Chrome_WidgetWin_1"}
    lx, ly, lw, lh = init_rect
    # Launch genuine Google Chrome --app using the user's real Chrome profile (zero login blocks, zero CSP issues)
    cmd = [
        bpath,
        f"--app={target_url}",
        "--new-window",
        f"--window-position={lx},{ly}",
        f"--window-size={lw},{lh}",
    ]
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=_NO_WINDOW,
    )

    deadline = time.monotonic() + 6.5
    found = 0
    while time.monotonic() < deadline:
        time.sleep(0.18)
        for h, t, c in _win32_enum_windows(visible_only=True):
            if c == "Chrome_WidgetWin_1" and h not in existing_before:
                tl = t.lower()
                if "造梦工坊" not in t and "dreamcraft" not in tl and "gamecraft" not in tl:
                    found = h
                    break
        if found:
            break
    if not found:
        raise RuntimeError("等待原生 Chrome --app 窗口出现超时，请确认 Chrome 可正常启动。")
    return found


def sync_embed_bounds(
    *,
    visible: bool,
    x: float = 0,
    y: float = 0,
    width: float = 0,
    height: float = 0,
    dpr: float = 1.0,
    url: str = "",
    auto_launch: bool = False,
) -> dict[str, Any]:
    """Pixel-lock the embedded genuine Chrome window onto Dreamcraft Studio's left-pane div."""
    if sys.platform == "darwin" and _MAC_COCOA_OK and _mac_cocoa_loop_active():
        target_url = (url or "").strip() or str(_MAC_STATE.get("url") or DEFAULT_GEMINI_URL)
        if not target_url.startswith("https://"):
            target_url = DEFAULT_GEMINI_URL
        st = _mac_run_on_main(
            lambda: _mac_apply_bounds_main(
                bool(visible), float(x), float(y), float(width), float(height), target_url, bool(auto_launch)
            )
        )
        return {"ok": True, **(st if isinstance(st, dict) else embed_status())}

    if sys.platform != "win32":
        if visible and auto_launch:
            return open_and_dock_gemini(url=url)
        return {"ok": True, **embed_status()}

    with _LOCK:
        target_url = (url or "").strip() or str(_STATE.get("url") or DEFAULT_GEMINI_URL)
        if not target_url.startswith("https://"):
            target_url = DEFAULT_GEMINI_URL
        _STATE["url"] = target_url

        if not visible or width < 80 or height < 80:
            _STATE["visible"] = False
            g_hwnd = int(_STATE.get("gemini_hwnd") or 0)
            if g_hwnd and _user32.IsWindow(g_hwnd) and _user32.IsWindowVisible(g_hwnd):
                _user32.ShowWindow(g_hwnd, _SW_HIDE)
            _STATE["last_applied_screen"] = None
            return {"ok": True, **embed_status()}

        dc_hwnd = _win32_find_dreamcraft_hwnd()
        if dc_hwnd:
            _STATE["dreamcraft_hwnd"] = dc_hwnd

        _STATE["slot_css"] = (float(x), float(y), float(width), float(height), float(dpr or 1.0))

        g_hwnd = int(_STATE.get("gemini_hwnd") or 0)
        if g_hwnd and not _user32.IsWindow(g_hwnd):
            g_hwnd = 0
            _STATE["gemini_hwnd"] = 0
            _STATE["embedded"] = False

        if not g_hwnd and auto_launch:
            # Compute rough initial screen rect for clean first paint
            ox, oy = _win32_get_client_origin(dc_hwnd) if dc_hwnd else (60, 60)
            scale = float(dpr or 1.0)
            init_r = (
                int(round(ox + x * scale)),
                int(round(oy + y * scale)),
                max(420, int(round(width * scale))),
                max(480, int(round(height * scale))),
            )
            g_hwnd = _launch_fresh_chrome_app_locked(target_url, init_rect=init_r)
            _STATE["gemini_hwnd"] = g_hwnd
            _STATE["attached_existing"] = False
            _STATE["is_tabbed_browser"] = False
            _STATE["orig_style"] = 0
            _STATE["orig_exstyle"] = 0
            _STATE["orig_owner"] = 0
            _STATE["orig_rect"] = None
            _win32_attach_owner_and_toolstyle(g_hwnd, dc_hwnd)
            _STATE["embedded"] = True
            _ensure_sync_thread()

        if g_hwnd:
            _STATE["embedded"] = True
            _STATE["visible"] = True
            _STATE["last_applied_screen"] = None
            _win32_position_embedded_locked()
            _ensure_sync_thread()

        return {"ok": True, **embed_status()}


def attach_existing_gemini_window(
    *,
    x: float = 0,
    y: float = 0,
    width: float = 0,
    height: float = 0,
    dpr: float = 1.0,
) -> dict[str, Any]:
    """Attach the user's already-open, already-logged-in Gemini Chrome/Chromium window into the left slot."""
    if sys.platform != "win32":
        raise RuntimeError("吸附已有浏览器窗口仅支持 Windows 端。")

    with _LOCK:
        cur_hwnd = int(_STATE.get("gemini_hwnd") or 0)
        cand_hwnd, cand_title, is_tabbed = _win32_find_existing_gemini_browser(exclude_hwnd=cur_hwnd)
        if not cand_hwnd:
            raise RuntimeError("未检测到已打开的 Gemini 浏览器窗口，请先在 Chrome/Chromium 打开 gemini.google.com 或直接点「启动内嵌 Chrome」。")

        # Cleanly release any previous embedded window first
        if cur_hwnd and _user32.IsWindow(cur_hwnd):
            if _STATE.get("attached_existing"):
                _win32_restore_detached_window(cur_hwnd)
            else:
                _user32.PostMessageW(cur_hwnd, _WM_CLOSE, 0, 0)

        dc_hwnd = _win32_find_dreamcraft_hwnd()
        _STATE["dreamcraft_hwnd"] = dc_hwnd
        _STATE["gemini_hwnd"] = cand_hwnd
        _STATE["attached_existing"] = True
        _STATE["is_tabbed_browser"] = is_tabbed
        _STATE["orig_style"] = 0
        _STATE["orig_exstyle"] = 0
        _STATE["orig_owner"] = 0
        _STATE["orig_rect"] = None
        if width >= 80 and height >= 80:
            _STATE["slot_css"] = (float(x), float(y), float(width), float(height), float(dpr or 1.0))

        _win32_attach_owner_and_toolstyle(cand_hwnd, dc_hwnd)
        _STATE["embedded"] = True
        _STATE["visible"] = True
        _STATE["last_applied_screen"] = None
        _win32_position_embedded_locked()
        _ensure_sync_thread()
        return {"ok": True, "attachedTitle": cand_title, "isTabbed": is_tabbed, **embed_status()}


def detach_gemini_embed(*, close_spawned: bool = True) -> dict[str, Any]:
    """Cleanly restore an attached user window (or close our spawned Chrome --app / macOS WKWebView)."""
    if sys.platform == "darwin" and _MAC_COCOA_OK and _mac_cocoa_loop_active():
        st = _mac_run_on_main(_mac_detach_main)
        return {"ok": True, **(st if isinstance(st, dict) else embed_status())}
    with _LOCK:
        _STATE["sync_stop"].set()
        g_hwnd = int(_STATE.get("gemini_hwnd") or 0)
        was_attached = bool(_STATE.get("attached_existing"))
        if sys.platform == "win32" and g_hwnd and _user32.IsWindow(g_hwnd):
            if was_attached or not close_spawned:
                _win32_restore_detached_window(g_hwnd)
            else:
                _user32.SetWindowRgn(g_hwnd, None, True)
                _user32.PostMessageW(g_hwnd, _WM_CLOSE, 0, 0)
        _STATE["gemini_hwnd"] = 0
        _STATE["embedded"] = False
        _STATE["visible"] = False
        _STATE["attached_existing"] = False
        _STATE["is_tabbed_browser"] = False
        _STATE["orig_style"] = 0
        _STATE["orig_exstyle"] = 0
        _STATE["orig_owner"] = 0
        _STATE["orig_rect"] = None
        _STATE["last_applied_screen"] = None
        return {"ok": True, **embed_status()}


def shutdown_gemini_embed() -> None:
    """Safe teardown on Dreamcraft Studio exit: restore attached browser, close spawned --app."""
    try:
        detach_gemini_embed(close_spawned=True)
    except Exception:
        pass


def reload_gemini_embed() -> dict[str, Any]:
    """Reload the embedded Gemini WebView (macOS) and refresh proxy config."""
    if sys.platform == "darwin" and _MAC_COCOA_OK and _mac_cocoa_loop_active():
        st = _mac_run_on_main(_mac_reload_main)
        return {"ok": True, **(st if isinstance(st, dict) else embed_status())}
    return {"ok": True, **embed_status()}


def focus_gemini_window() -> dict[str, Any]:
    """Bring the embedded (or open) Gemini window into keyboard focus so Cmd/Ctrl+V lands right in it."""
    if sys.platform == "darwin" and _MAC_COCOA_OK and _mac_cocoa_loop_active():
        try:
            res = _mac_run_on_main(_mac_focus_main)
            if isinstance(res, dict) and res.get("focused"):
                return res
        except Exception:
            pass
    with _LOCK:
        if sys.platform == "win32":
            g_hwnd = int(_STATE.get("gemini_hwnd") or 0)
            if not (g_hwnd and _user32.IsWindow(g_hwnd)):
                g_hwnd, _, _ = _win32_find_existing_gemini_browser(0)
            if g_hwnd and _user32.IsWindow(g_hwnd):
                if _STATE.get("embedded") and g_hwnd == int(_STATE.get("gemini_hwnd") or 0):
                    _STATE["visible"] = True
                    _win32_position_embedded_locked()
                ok = _win32_focus(g_hwnd)
                return {"ok": ok, "focused": ok, "title": _win32_get_text(g_hwnd)}
            return {"ok": False, "focused": False, "title": ""}
        if sys.platform == "darwin":
            bname = str(_STATE.get("browser_name") or "Google Chrome")
            try:
                subprocess.run(["osascript", "-e", f'tell application "{bname}" to activate'], capture_output=True, timeout=3)
                return {"ok": True, "focused": True, "title": bname}
            except Exception:
                return {"ok": False, "focused": False, "title": ""}
        return {"ok": False, "focused": False, "title": ""}


def paste_to_gemini_window(delay_ms: int = 90) -> dict[str, Any]:
    """Focus the embedded (or open) Gemini Chrome window and send native Ctrl+V / Cmd+V so clipboard media drops straight in."""
    if sys.platform == "win32":
        with _LOCK:
            g_hwnd = int(_STATE.get("gemini_hwnd") or 0)
            if not (g_hwnd and _user32.IsWindow(g_hwnd)):
                g_hwnd, _, _ = _win32_find_existing_gemini_browser(0)
            if not (g_hwnd and _user32.IsWindow(g_hwnd)):
                return {"ok": False, "pasted": False, "focused": False, "title": ""}
            if _STATE.get("embedded") and g_hwnd == int(_STATE.get("gemini_hwnd") or 0):
                _STATE["visible"] = True
                _win32_position_embedded_locked()
            ok_focus = _win32_focus(g_hwnd)
            title = _win32_get_text(g_hwnd)

        time.sleep(max(0.05, min(0.35, delay_ms / 1000.0)))
        if _user32.GetForegroundWindow() != g_hwnd:
            with _LOCK:
                ok_focus = _win32_focus(g_hwnd)
            time.sleep(0.06)
        if _user32.GetForegroundWindow() != g_hwnd:
            return {"ok": False, "pasted": False, "focused": bool(ok_focus), "title": title}

        try:
            # Ensure Alt/Shift aren't held down before sending Ctrl+V
            _user32.keybd_event(0x11, 0, 0, 0)  # VK_CONTROL down
            _user32.keybd_event(0x56, 0, 0, 0)  # 'V' down
            time.sleep(0.03)
            _user32.keybd_event(0x56, 0, 2, 0)  # 'V' up
            _user32.keybd_event(0x11, 0, 2, 0)  # VK_CONTROL up
            return {"ok": True, "pasted": True, "focused": True, "title": title}
        except Exception:
            return {"ok": False, "pasted": False, "focused": True, "title": title}

    if sys.platform == "darwin":
        bname = str(_STATE.get("browser_name") or "Google Chrome")
        try:
            script = (
                f'tell application "{bname}" to activate\n'
                f'delay {max(0.08, delay_ms / 1000.0):.2f}\n'
                'tell application "System Events" to keystroke "v" using command down'
            )
            cp = subprocess.run(["osascript", "-e", script], capture_output=True, timeout=4)
            ok = cp.returncode == 0
            return {"ok": ok, "pasted": ok, "focused": ok, "title": bname}
        except Exception:
            return {"ok": False, "pasted": False, "focused": False, "title": ""}

    return {"ok": False, "pasted": False, "focused": False, "title": ""}


# ---------------------------------------------------------------------------
# Backwards-Compatible Side-by-Side Fallback (macOS / Linux)
# ---------------------------------------------------------------------------

def dock_status() -> dict[str, Any]:
    return embed_status()


def open_and_dock_gemini(url: str = "", ratio: float = 0.38) -> dict[str, Any]:
    target_url = (url or "").strip() or DEFAULT_GEMINI_URL
    if not target_url.startswith("https://"):
        target_url = DEFAULT_GEMINI_URL
    bname, bpath = find_native_browser()
    if not bpath:
        raise RuntimeError("未找到本机 Google Chrome 或 Microsoft Edge。")
    r = max(0.28, min(0.55, float(ratio or 0.38)))
    if sys.platform == "darwin":
        app_name = "Google Chrome" if "Chrome" in bname else "Microsoft Edge"
        # Check if Chrome already has a Gemini window open; otherwise launch --app cleanly
        launched_new = False
        has_gemini_as = f'''
        tell application "System Events"
          if exists (process "{app_name}") then
            tell process "{app_name}"
              repeat with w in windows
                if (name of w) contains "Gemini" then return "YES"
              end repeat
            end tell
          end if
        end tell
        return "NO"
        '''
        has_win = False
        try:
            cp = subprocess.run(["osascript", "-e", has_gemini_as], capture_output=True, text=True, timeout=3)
            has_win = cp.stdout.strip() == "YES"
        except Exception:
            has_win = False

        if not has_win:
            subprocess.Popen(
                ["open", "-na", app_name, "--args", f"--app={target_url}"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            launched_new = True
            time.sleep(0.95)

        # Snap Chrome Gemini left + Dreamcraft right inside macOS visible screen work area
        snap_as = f'''
        tell application "Finder" to set dBounds to bounds of window of desktop
        set sx to item 1 of dBounds
        set sw to item 3 of dBounds
        set sh to item 4 of dBounds
        set menuTop to 25
        set lw to round (sw * {r:.2f})
        try
          tell application "{app_name}"
            activate
            set bounds of front window to {{sx, menuTop, lw, sh}}
          end tell
        end try
        try
          tell application "System Events"
            repeat with p in (every process whose visible is true)
              if (name of p) contains "GameCraft" or (name of p) contains "造梦工坊" or (name of p) contains "Dreamcraft" then
                tell p
                  if (count of windows) > 0 then
                    set position of window 1 to {{lw, menuTop}}
                    set size of window 1 to {{sw - lw, sh - menuTop}}
                  end if
                end tell
              end if
            end repeat
          end tell
        end try
        '''
        try:
            subprocess.run(["osascript", "-e", snap_as], capture_output=True, timeout=5)
        except Exception:
            pass
        _STATE["docked"] = True
        _STATE["ratio"] = r
        return {"ok": True, "launchedNew": launched_new, "docked": True, **embed_status()}
    if sys.platform != "win32":
        subprocess.Popen([bpath, f"--app={target_url}"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _STATE["docked"] = True
        return {"ok": True, "launchedNew": True, **embed_status()}
    # On Windows, prefer single-window embed via sync_embed_bounds
    return {"ok": True, **embed_status()}


def undock_gemini() -> dict[str, Any]:
    if sys.platform == "win32":
        return sync_embed_bounds(visible=False)
    if sys.platform == "darwin":
        restore_as = '''
        tell application "Finder" to set dBounds to bounds of window of desktop
        set sw to item 3 of dBounds
        set sh to item 4 of dBounds
        try
          tell application "System Events"
            repeat with p in (every process whose visible is true)
              if (name of p) contains "GameCraft" or (name of p) contains "造梦工坊" or (name of p) contains "Dreamcraft" then
                tell p
                  if (count of windows) > 0 then
                    set position of window 1 to {round (sw * 0.05), 36}
                    set size of window 1 to {round (sw * 0.9), sh - 56}
                  end if
                end tell
              end if
            end repeat
          end tell
        end try
        '''
        try:
            subprocess.run(["osascript", "-e", restore_as], capture_output=True, timeout=4)
        except Exception:
            pass
    _STATE["docked"] = False
    return {"ok": True, **embed_status()}
