"""A forced app exit must not leave the capture device recording in an orphan."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import sys
from unittest import TestCase, main, skipUnless


@skipUnless(os.name == "nt", "Windows process lifetime integration")
class ProcessJobTests(TestCase):
    def test_child_stops_when_owner_is_terminated(self):
        code = """
import subprocess, sys, time
from process_job import ProcessJob
job = ProcessJob()
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
job.add(child)
print(child.pid, flush=True)
time.sleep(30)
"""
        parent = subprocess.Popen([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = None
        try:
            line = parent.stdout.readline()
            self.assertTrue(line.strip().isdigit(), "Child process did not start")
            handle = kernel.OpenProcess(0x00100000, False, int(line))  # SYNCHRONIZE
            self.assertTrue(handle)
            parent.kill()
            parent.wait(timeout=5)
            self.assertEqual(kernel.WaitForSingleObject(handle, 5000), 0, "Orphan process is still running")
        finally:
            if parent.poll() is None:
                parent.kill()
            parent.communicate(timeout=5)
            if handle:
                kernel.CloseHandle(handle)


if __name__ == "__main__":
    main()
