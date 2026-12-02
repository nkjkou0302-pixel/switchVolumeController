"""Switch the configured secondary monitor from DisplayPort to HDMI 1 via DDC/CI."""
from __future__ import annotations

from contextlib import contextmanager
import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import dataclass
import json
import re
import time


HDMI1 = 0x11
DISPLAYPORT = {0x0F, 0x10}


class MonitorInfo(ct.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT),
                ("dwFlags", wt.DWORD), ("szDevice", wt.WCHAR * 32)]


class DisplayDevice(ct.Structure):
    _fields_ = [("cb", wt.DWORD), ("DeviceName", wt.WCHAR * 32), ("DeviceString", wt.WCHAR * 128),
                ("StateFlags", wt.DWORD), ("DeviceID", wt.WCHAR * 128), ("DeviceKey", wt.WCHAR * 128)]


class PhysicalMonitor(ct.Structure):
    _fields_ = [("handle", wt.HANDLE), ("description", wt.WCHAR * 128)]


@dataclass(frozen=True)
class Display:
    handle: int
    device_id: str
    name: str
    primary: bool


@dataclass(frozen=True)
class InputSwitchResult:
    state: str

    @property
    def message(self):
        return {
            "switched": "サブをHDMI1へ切り替えました",
            "already": "サブはHDMI1です",
            "requested": "サブへHDMI1切替を送信しました（画面をご確認ください）",
            "other_input": "サブはDP以外の入力のため切り替えませんでした",
        }[self.state]


class MonitorInputs:
    def __init__(self):
        self.user32 = ct.WinDLL("user32", use_last_error=True)
        self.dxva2 = ct.WinDLL("dxva2", use_last_error=True)
        self._monitor_proc = ct.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ct.POINTER(wt.RECT), wt.LPARAM)
        signatures = {
            "EnumDisplayMonitors": [wt.HDC, ct.POINTER(wt.RECT), self._monitor_proc, wt.LPARAM],
            "GetMonitorInfoW": [wt.HMONITOR, ct.POINTER(MonitorInfo)],
            "EnumDisplayDevicesW": [wt.LPCWSTR, wt.DWORD, ct.POINTER(DisplayDevice), wt.DWORD],
        }
        for name, args in signatures.items():
            function = getattr(self.user32, name)
            function.argtypes, function.restype = args, wt.BOOL
        signatures = {
            "GetNumberOfPhysicalMonitorsFromHMONITOR": [wt.HMONITOR, ct.POINTER(wt.DWORD)],
            "GetPhysicalMonitorsFromHMONITOR": [wt.HMONITOR, wt.DWORD, ct.POINTER(PhysicalMonitor)],
            "DestroyPhysicalMonitors": [wt.DWORD, ct.POINTER(PhysicalMonitor)],
            "GetVCPFeatureAndVCPFeatureReply": [wt.HANDLE, wt.BYTE, ct.POINTER(wt.DWORD),
                                                ct.POINTER(wt.DWORD), ct.POINTER(wt.DWORD)],
            "SetVCPFeature": [wt.HANDLE, wt.BYTE, wt.DWORD],
            "GetCapabilitiesStringLength": [wt.HANDLE, ct.POINTER(wt.DWORD)],
            "CapabilitiesRequestAndCapabilitiesReply": [wt.HANDLE, ct.c_char_p, wt.DWORD],
        }
        for name, args in signatures.items():
            function = getattr(self.dxva2, name)
            function.argtypes, function.restype = args, wt.BOOL

    def displays(self):
        handles = []

        @self._monitor_proc
        def visit(handle, dc, rect, data):
            handles.append(handle)
            return True

        if not self.user32.EnumDisplayMonitors(None, None, visit, 0):
            raise ct.WinError(ct.get_last_error())
        displays = []
        for handle in handles:
            info = MonitorInfo(cbSize=ct.sizeof(MonitorInfo))
            if not self.user32.GetMonitorInfoW(handle, ct.byref(info)):
                continue
            device = DisplayDevice(cb=ct.sizeof(DisplayDevice))
            if not self.user32.EnumDisplayDevicesW(info.szDevice, 0, ct.byref(device), 1):
                continue
            displays.append(Display(handle, device.DeviceID, device.DeviceString, bool(info.dwFlags & 1)))
        return displays

    @contextmanager
    def physical(self, display):
        count = wt.DWORD()
        if not self.dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR(display.handle, ct.byref(count)):
            raise OSError("サブモニターに接続できません。DP接続を確認してください。")
        if not 0 < count.value <= 16:
            raise OSError("サブモニターを特定できませんでした。")
        monitors = (PhysicalMonitor * count.value)()
        if not self.dxva2.GetPhysicalMonitorsFromHMONITOR(display.handle, count.value, monitors):
            raise OSError("サブモニターの操作用接続を開けませんでした。")
        try:
            if count.value != 1:
                raise OSError("複数のモニターが同じ接続にあるため、入力は変更しませんでした。")
            yield monitors[0].handle
        finally:
            self.dxva2.DestroyPhysicalMonitors(count.value, monitors)

    def read_input(self, handle):
        current = wt.DWORD()
        if not self.dxva2.GetVCPFeatureAndVCPFeatureReply(handle, 0x60, None, ct.byref(current), None):
            raise OSError("モニターの入力を読み取れません。DP接続とDDC/CI設定を確認してください。")
        # Dell G2422HS repeats the value in both bytes (DP: 0x0F0F).
        return current.value & 0xFF

    def write_input(self, handle, value):
        if not self.dxva2.SetVCPFeature(handle, 0x60, value):
            raise OSError("モニターへ入力切替を送信できませんでした。")

    def capabilities(self, handle):
        size = wt.DWORD()
        if not self.dxva2.GetCapabilitiesStringLength(handle, ct.byref(size)) or not 0 < size.value < 65536:
            raise OSError("モニターの対応機能を取得できませんでした。")
        buffer = ct.create_string_buffer(size.value)
        if not self.dxva2.CapabilitiesRequestAndCapabilitiesReply(handle, buffer, size.value):
            raise OSError("モニターの対応機能を読み取れませんでした。")
        return buffer.value.decode("ascii", errors="replace")


def _target_display(api, target_id):
    if not target_id:
        raise OSError("入力を切り替えるサブモニターが未設定です。")
    displays = api.displays()
    candidates = [display for display in displays if display.device_id.casefold() == target_id.casefold()]
    if not candidates:
        # Windows regenerates the connection-specific portion after GPU/OS changes.
        # Match the saved hardware model only when it identifies one display.
        parts = target_id.split("#")
        if len(parts) >= 3:
            model = parts[1].casefold()
            candidates = [display for display in displays
                          if len(display.device_id.split("#")) >= 3
                          and display.device_id.split("#")[1].casefold() == model]
    if len(candidates) != 1:
        raise OSError("設定したサブモニターが見つかりません。DP接続を確認してください。")
    display = candidates[0]
    if display.primary:
        raise OSError("対象がメインモニターになっているため、入力は変更しませんでした。")
    return display


def switch_secondary_to_hdmi1(target_id: str, *, api=None) -> InputSwitchResult:
    api = api or MonitorInputs()
    # Wake/input negotiation can briefly invalidate a physical handle or DDC
    # reply. Re-enumerate and reopen on each bounded retry; never write without
    # confirming both the configured secondary display and its current DP input.
    for attempt in range(3):
        try:
            display = _target_display(api, target_id)
            with api.physical(display) as handle:
                current = api.read_input(handle)
                if current == HDMI1:
                    return InputSwitchResult("already")
                if current not in DISPLAYPORT:
                    return InputSwitchResult("other_input")
                api.write_input(handle, HDMI1)
            break
        except OSError:
            if attempt == 2:
                raise
            time.sleep(1.0)
    # Switching inputs can invalidate the old connection. Reopen it after the
    # monitor settles; a successful send alone is not verified physical success.
    for _ in range(3):
        time.sleep(1.0)
        try:
            display = _target_display(api, target_id)
            with api.physical(display) as handle:
                if api.read_input(handle) == HDMI1:
                    return InputSwitchResult("switched")
        except OSError:
            continue
    return InputSwitchResult("requested")


def inspect_displays():
    api = MonitorInputs()
    results = []
    for display in api.displays():
        row = {"id": display.device_id, "name": display.name, "primary": display.primary}
        if not display.primary:
            try:
                with api.physical(display) as handle:
                    row["input"] = api.read_input(handle)
                    capabilities = api.capabilities(handle)
                    inputs = re.search(r"\b60\(([^()]*)\)", capabilities, re.IGNORECASE)
                    row["supported_inputs"] = [int(token, 16) for token in inputs.group(1).split()] if inputs else []
            except OSError as exc:
                row["error"] = str(exc)
        results.append(row)
    return results


if __name__ == "__main__":
    print(json.dumps(inspect_displays(), ensure_ascii=False))
