"""Gather desktop windows on console wake and restore their saved placements."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import dataclass


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self):
        return self.right - self.left

    @property
    def height(self):
        return self.bottom - self.top

    def offset(self, x, y):
        return Rect(self.left + x, self.top + y, self.right + x, self.bottom + y)

    def contains(self, other):
        return (self.left <= other.left < other.right <= self.right
                and self.top <= other.top < other.bottom <= self.bottom)


def fit_window(rect: Rect, source: Rect, target: Rect) -> Rect:
    """Keep size where possible, and retain relative position on the work area."""
    width, height = min(max(1, rect.width), target.width), min(max(1, rect.height), target.height)
    rx = max(0, min(1, (rect.left - source.left) / max(1, source.width - rect.width)))
    ry = max(0, min(1, (rect.top - source.top) / max(1, source.height - rect.height)))
    left = target.left + round(rx * (target.width - width))
    top = target.top + round(ry * (target.height - height))
    return Rect(left, top, left + width, top + height)


class MonitorInfo(ct.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD),
                ("szDevice", wt.WCHAR * 32)]


class WindowPlacement(ct.Structure):
    _fields_ = [("length", wt.UINT), ("flags", wt.UINT), ("showCmd", wt.UINT),
                ("ptMinPosition", wt.POINT), ("ptMaxPosition", wt.POINT), ("rcNormalPosition", wt.RECT)]


@dataclass(frozen=True)
class MoveResult:
    moved: int = 0
    failed: int = 0


@dataclass(frozen=True)
class SavedWindow:
    hwnd: int
    identity: tuple[int, int, str]
    placement: bytes
    bounds: Rect
    monitor_name: str
    monitor_screen: Rect
    monitor_work: Rect
    screen_coordinates: bool


class DesktopWindows:
    def __init__(self):
        self.user32 = ct.WinDLL("user32", use_last_error=True)
        self.dwmapi = ct.WinDLL("dwmapi")
        self._enum_proc = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        self._monitor_proc = ct.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ct.POINTER(wt.RECT), wt.LPARAM)
        signatures = {
            "EnumWindows": ([self._enum_proc, wt.LPARAM], wt.BOOL),
            "EnumDisplayMonitors": ([wt.HDC, ct.POINTER(wt.RECT), self._monitor_proc, wt.LPARAM], wt.BOOL),
            "GetMonitorInfoW": ([wt.HMONITOR, ct.POINTER(MonitorInfo)], wt.BOOL),
            "MonitorFromWindow": ([wt.HWND, wt.DWORD], wt.HMONITOR),
            "GetWindowRect": ([wt.HWND, ct.POINTER(wt.RECT)], wt.BOOL),
            "GetWindowPlacement": ([wt.HWND, ct.POINTER(WindowPlacement)], wt.BOOL),
            "SetWindowPlacement": ([wt.HWND, ct.POINTER(WindowPlacement)], wt.BOOL),
            "SetWindowPos": ([wt.HWND, wt.HWND, ct.c_int, ct.c_int, ct.c_int, ct.c_int, wt.UINT], wt.BOOL),
            "IsWindowVisible": ([wt.HWND], wt.BOOL),
            "IsWindow": ([wt.HWND], wt.BOOL),
            "GetWindowThreadProcessId": ([wt.HWND, ct.POINTER(wt.DWORD)], wt.DWORD),
            "GetWindowTextLengthW": ([wt.HWND], ct.c_int),
            "GetClassNameW": ([wt.HWND, wt.LPWSTR, ct.c_int], ct.c_int),
            "GetWindowLongW": ([wt.HWND, ct.c_int], wt.LONG),
        }
        for name, (args, result) in signatures.items():
            function = getattr(self.user32, name)
            function.argtypes, function.restype = args, result
        self.dwmapi.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ct.c_void_p, wt.DWORD]
        self.dwmapi.DwmGetWindowAttribute.restype = wt.LONG

    @staticmethod
    def rect(value):
        return Rect(value.left, value.top, value.right, value.bottom)

    def monitor_info(self, monitor):
        info = MonitorInfo(cbSize=ct.sizeof(MonitorInfo))
        if not self.user32.GetMonitorInfoW(monitor, ct.byref(info)):
            raise ct.WinError(ct.get_last_error())
        return info

    def monitors(self):
        monitors = []

        @self._monitor_proc
        def visit(handle, dc, rect, data):
            monitors.append(handle)
            return True

        if not self.user32.EnumDisplayMonitors(None, None, visit, 0):
            raise ct.WinError(ct.get_last_error())
        return [(handle, self.monitor_info(handle)) for handle in monitors]

    def primary_monitor(self):
        for handle, info in self.monitors():
            if info.dwFlags & 1:
                return handle, info
        raise OSError("メインモニターが見つかりません。")

    def windows(self):
        handles = []

        @self._enum_proc
        def visit(hwnd, data):
            handles.append(hwnd)
            return True

        if not self.user32.EnumWindows(visit, 0):
            raise ct.WinError(ct.get_last_error())
        return handles

    def is_application_window(self, hwnd):
        if not self.user32.IsWindowVisible(hwnd) or not self.user32.GetWindowTextLengthW(hwnd):
            return False
        style = self.user32.GetWindowLongW(hwnd, -20)
        if style & 0x80 and not style & 0x40000:  # Skip floating tooltips/tool windows.
            return False
        name = ct.create_unicode_buffer(256)
        self.user32.GetClassNameW(hwnd, name, len(name))
        if name.value in {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}:
            return False
        cloaked = wt.DWORD()
        if self.dwmapi.DwmGetWindowAttribute(hwnd, 14, ct.byref(cloaked), ct.sizeof(cloaked)) == 0 and cloaked.value:
            return False  # Preserve other virtual desktops and hidden system windows.
        return True

    def identity(self, hwnd):
        if not self.user32.IsWindow(hwnd):
            return None
        pid = wt.DWORD()
        thread = self.user32.GetWindowThreadProcessId(hwnd, ct.byref(pid))
        name = ct.create_unicode_buffer(256)
        if not thread or not self.user32.GetClassNameW(hwnd, name, len(name)):
            return None
        return pid.value, thread, name.value

    def capture_window(self, hwnd):
        identity = self.identity(hwnd)
        if identity is None:
            raise OSError("ウィンドウはすでに閉じられています。")
        info = self.monitor_info(self.user32.MonitorFromWindow(hwnd, 2))
        placement = WindowPlacement(length=ct.sizeof(WindowPlacement))
        bounds = wt.RECT()
        if (not self.user32.GetWindowPlacement(hwnd, ct.byref(placement))
                or not self.user32.GetWindowRect(hwnd, ct.byref(bounds))):
            raise ct.WinError(ct.get_last_error())
        return SavedWindow(hwnd, identity, bytes(placement), self.rect(bounds), info.szDevice,
                           self.rect(info.rcMonitor), self.rect(info.rcWork),
                           bool(self.user32.GetWindowLongW(hwnd, -20) & 0x80))

    def restore_window(self, saved, monitors):
        hwnd = saved.hwnd
        if self.identity(hwnd) != saved.identity or not self.is_application_window(hwnd):
            return False  # Do not reopen closed windows or move their replacement/other desktop.
        target_info = next((info for _, info in monitors if info.szDevice == saved.monitor_name), None)
        if target_info is None:
            raise OSError("元のモニターが見つかりません。")
        target, screen = self.rect(target_info.rcWork), self.rect(target_info.rcMonitor)
        placement = WindowPlacement.from_buffer_copy(saved.placement)
        normal = self.rect(placement.rcNormalPosition)
        sx, sy = ((0, 0) if saved.screen_coordinates else
                  (saved.monitor_work.left - saved.monitor_screen.left,
                   saved.monitor_work.top - saved.monitor_screen.top))
        tx, ty = ((0, 0) if saved.screen_coordinates else
                  (target.left - screen.left, target.top - screen.top))
        bounds = saved.bounds
        if target != saved.monitor_work or screen != saved.monitor_screen:
            # Keep windows reachable if resolution/taskbar placement changed meanwhile.
            normal = fit_window(normal.offset(sx, sy), saved.monitor_work, target).offset(-tx, -ty)
            placement.rcNormalPosition = wt.RECT(normal.left, normal.top, normal.right, normal.bottom)
            placement.ptMinPosition = placement.ptMaxPosition = wt.POINT(-1, -1)
            if placement.showCmd == 3:
                bounds = Rect(target.left - max(0, saved.monitor_work.left - bounds.left),
                              target.top - max(0, saved.monitor_work.top - bounds.top),
                              target.right + max(0, bounds.right - saved.monitor_work.right),
                              target.bottom + max(0, bounds.bottom - saved.monitor_work.bottom))
            else:
                bounds = fit_window(bounds, saved.monitor_work, target)
        minimized = placement.showCmd in (2, 6, 7, 11)
        placement.flags = (placement.flags & 2) | 4
        if minimized:
            placement.showCmd = 7
        elif placement.showCmd != 3:
            placement.showCmd = 4  # Restore without activating a normal window.
        if not self.user32.SetWindowPlacement(hwnd, ct.byref(placement)):
            raise ct.WinError(ct.get_last_error())
        # A maximized window also needs its live bounds moved to the saved monitor.
        if not minimized and not self.user32.SetWindowPos(
                hwnd, None, bounds.left, bounds.top, bounds.width, bounds.height,
                0x0004 | 0x0010 | 0x0200 | 0x4000):
            raise ct.WinError(ct.get_last_error())
        return True

    def move_window(self, hwnd, target_handle, target_info):
        source_handle = self.user32.MonitorFromWindow(hwnd, 2)
        source_info = self.monitor_info(source_handle)
        placement = WindowPlacement(length=ct.sizeof(WindowPlacement))
        if not self.user32.GetWindowPlacement(hwnd, ct.byref(placement)):
            raise ct.WinError(ct.get_last_error())
        source, target = self.rect(source_info.rcWork), self.rect(target_info.rcWork)
        source_screen, target_screen = self.rect(source_info.rcMonitor), self.rect(target_info.rcMonitor)
        # GetWindowPlacement uses workspace coordinates for regular top-level windows.
        screen_coordinates = bool(self.user32.GetWindowLongW(hwnd, -20) & 0x80)
        sx, sy = (0, 0) if screen_coordinates else (source.left - source_screen.left, source.top - source_screen.top)
        tx, ty = (0, 0) if screen_coordinates else (target.left - target_screen.left, target.top - target_screen.top)
        normal = self.rect(placement.rcNormalPosition).offset(sx, sy)
        if placement.showCmd in (2, 3, 6, 7, 11):
            if source_handle == target_handle and target.contains(normal):
                return False
            moved = fit_window(normal, source, target).offset(-tx, -ty)
            placement.rcNormalPosition = wt.RECT(moved.left, moved.top, moved.right, moved.bottom)
            placement.ptMaxPosition = wt.POINT(-1, -1)
            placement.ptMinPosition = wt.POINT(-1, -1)
            placement.flags = (placement.flags & 2) | 4  # Keep restore-to-maximized; apply asynchronously.
            if placement.showCmd in (2, 6, 7, 11):
                placement.showCmd = 7  # Keep minimized without activating it.
            current = wt.RECT()
            if placement.showCmd == 3 and not self.user32.GetWindowRect(hwnd, ct.byref(current)):
                raise ct.WinError(ct.get_last_error())
            success = self.user32.SetWindowPlacement(hwnd, ct.byref(placement))
            if success and placement.showCmd == 3:
                # Updating the restore rectangle alone does not move an already
                # maximized window. Move its live bounds too, keeping frame margins.
                left_margin = max(0, source.left - current.left)
                top_margin = max(0, source.top - current.top)
                right_margin = max(0, current.right - source.right)
                bottom_margin = max(0, current.bottom - source.bottom)
                success = self.user32.SetWindowPos(
                    hwnd, None, target.left - left_margin, target.top - top_margin,
                    target.width + left_margin + right_margin, target.height + top_margin + bottom_margin,
                    0x0004 | 0x0010 | 0x0200 | 0x4000,
                )
        else:
            current = wt.RECT()
            if not self.user32.GetWindowRect(hwnd, ct.byref(current)):
                raise ct.WinError(ct.get_last_error())
            current = self.rect(current)
            if target.contains(current):
                return False
            moved = fit_window(current, source, target)
            success = self.user32.SetWindowPos(hwnd, None, moved.left, moved.top, moved.width, moved.height,
                                               0x0004 | 0x0010 | 0x0200 | 0x4000)
        if not success:
            raise ct.WinError(ct.get_last_error())
        return True

    def gather(self, handles=None):
        target_handle, target_info = self.primary_monitor()
        moved = failed = 0
        # Reverse Z order so already-frontmost windows stay above the others.
        for hwnd in reversed(self.windows() if handles is None else handles):
            if not self.is_application_window(hwnd):
                continue
            try:
                moved += bool(self.move_window(hwnd, target_handle, target_info))
            except OSError:
                failed += 1  # A closed/protected window must not prevent the rest.
        return MoveResult(moved, failed)


def gather_windows():
    return DesktopWindows().gather()


class WindowLayoutSession:
    """A single wake/sleep cycle; save the layout before moving any window."""

    def __init__(self):
        self._saved = None

    @property
    def has_snapshot(self):
        return self._saved is not None

    def gather(self, handles=None, *, api=None):
        if self.has_snapshot:
            return MoveResult()  # A duplicate wake must not replace the original layout.
        api = api or DesktopWindows()
        target_handle, target_info = api.primary_monitor()
        saved = []
        failed = moved = 0
        for hwnd in reversed(api.windows() if handles is None else handles):
            if not api.is_application_window(hwnd):
                continue
            try:
                saved.append(api.capture_window(hwnd))
            except OSError:
                failed += 1  # Never move a window whose original placement is unknown.
        self._saved = saved
        for window in saved:
            try:
                moved += bool(api.move_window(window.hwnd, target_handle, target_info))
            except OSError:
                failed += 1
        return MoveResult(moved, failed)

    def restore(self, *, api=None):
        if not self.has_snapshot:
            return MoveResult()
        api = api or DesktopWindows()
        monitors = api.monitors()
        saved, self._saved = self._saved, None
        restored = failed = 0
        for window in saved:
            try:
                restored += bool(api.restore_window(window, monitors))
            except OSError:
                failed += 1
        return MoveResult(restored, failed)
