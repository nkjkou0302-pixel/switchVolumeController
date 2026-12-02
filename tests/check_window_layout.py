"""Move only disposable test windows across real displays; never user windows."""
import ctypes as ct
from ctypes import wintypes as wt
import json
from pathlib import Path
import sys
import time
import tkinter as tk

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from controller import enable_dpi_awareness
from window_layout import DesktopWindows, WindowPlacement, WindowLayoutSession


def main():
    enable_dpi_awareness()
    api = DesktopWindows()
    primary, info = api.primary_monitor()
    others = []

    @api._monitor_proc
    def visit(handle, dc, rect, data):
        if handle != primary:
            others.append(api.monitor_info(handle))
        return True

    api.user32.EnumDisplayMonitors(None, None, visit, 0)
    assert others, "A secondary monitor is required"
    source = api.rect(others[0].rcWork)
    root = tk.Tk()
    root.withdraw()
    api.user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
    api.user32.GetAncestor.restype = wt.HWND

    def pump(seconds=0.25):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)

    results = []
    try:
        for kind in ("normal", "maximized", "minimized", "minimized_maximized"):
            window = tk.Toplevel(root)
            window.title("Switch window layout test — " + kind)
            window.geometry("500x300")
            pump()
            hwnd = api.user32.GetAncestor(window.winfo_id(), 2)
            assert api.user32.SetWindowPos(hwnd, None, source.left + 80, source.top + 60, 500, 300, 0x14)
            pump()
            if "maximized" in kind:
                window.state("zoomed")
                pump()
            if "minimized" in kind:
                window.iconify()
                pump()
            before = WindowPlacement(length=ct.sizeof(WindowPlacement))
            api.user32.GetWindowPlacement(hwnd, ct.byref(before))
            assert api.user32.MonitorFromWindow(hwnd, 2) != primary, kind
            original = api.capture_window(hwnd)
            session = WindowLayoutSession()
            moved = session.gather([hwnd], api=api)
            pump()
            after = WindowPlacement(length=ct.sizeof(WindowPlacement))
            api.user32.GetWindowPlacement(hwnd, ct.byref(after))
            assert moved.moved == 1 and moved.failed == 0, (kind, moved)
            assert api.user32.MonitorFromWindow(hwnd, 2) == primary, (kind, "wrong monitor", api.rect(after.rcNormalPosition))
            assert after.showCmd == before.showCmd, (kind, before.showCmd, after.showCmd)
            if kind == "minimized_maximized":
                assert after.flags & 2, "Lost restore-to-maximized state"
            # Simulate changing the window while playing before returning to the saved layout.
            window.deiconify()
            window.state("normal")
            pump()
            api.user32.SetWindowPos(hwnd, None, 200, 200, 700, 400, 0x14)
            pump()
            restored = session.restore(api=api)
            pump()
            returned = api.capture_window(hwnd)
            returned_placement = WindowPlacement.from_buffer_copy(returned.placement)
            assert restored.moved == 1 and restored.failed == 0, (kind, restored)
            assert returned.monitor_name == original.monitor_name, (kind, "restore wrong monitor")
            assert returned_placement.showCmd == before.showCmd, (kind, "restore wrong state", returned_placement.showCmd)
            assert api.rect(returned_placement.rcNormalPosition) == api.rect(before.rcNormalPosition), (
                kind, "restore wrong normal bounds", api.rect(returned_placement.rcNormalPosition), api.rect(before.rcNormalPosition))
            if "minimized" not in kind:
                assert returned.bounds == original.bounds, (kind, "restore wrong live bounds", returned.bounds, original.bounds)
            if kind == "minimized_maximized":
                assert returned_placement.flags & 2, "Restore lost maximize flag"
            if "minimized" in kind:
                window.deiconify()
                pump()
                assert api.user32.MonitorFromWindow(hwnd, 2) != primary
            if "maximized" in kind:
                window.state("normal")
                pump()
                assert api.user32.MonitorFromWindow(hwnd, 2) != primary, "Restore returned to primary"
            # Start another cycle from this new position to check the snapshot is refreshed.
            next_original = api.capture_window(hwnd)
            session.gather([hwnd], api=api)
            pump()
            session.restore(api=api)
            pump()
            assert api.capture_window(hwnd).bounds == next_original.bounds, (kind, "second cycle")
            results.append({"kind": kind, "state_preserved": True, "moved_to_primary": True, "restored_twice": True})
            window.destroy()
            pump()
    finally:
        root.destroy()
    print(json.dumps(results))


if __name__ == "__main__":
    main()
