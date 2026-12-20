"""Hidden subprocess helpers (2.2.2).

The gallery runs under pythonw with no console. On Windows, every
console child (adb, rclone, tasklist, pip, powershell...) otherwise
flashes a black window -- and polling paths made it flash every
second. ALL subprocess launches go through here: CREATE_NO_WINDOW +
hidden STARTUPINFO + DEVNULL stdin on Windows, no-op elsewhere.
"""
from __future__ import annotations

import os
import subprocess


def hidden_kwargs(extra=None):
    kwargs = dict(extra or {})
    kwargs.setdefault("stdin", subprocess.DEVNULL)
    if os.name == "nt":
        kwargs["creationflags"] = (
            kwargs.get("creationflags", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0  # SW_HIDE
        kwargs.setdefault("startupinfo", startup)
    return kwargs


def run_hidden(cmd, **kwargs):
    return subprocess.run(cmd, **hidden_kwargs(kwargs))


def popen_hidden(cmd, **kwargs):
    return subprocess.Popen(cmd, **hidden_kwargs(kwargs))
