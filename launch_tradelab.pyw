"""Windowless Windows App Launcher for Groww TradeLab.

Starts the local Python server in the background (if not already running) and opens
the dashboard in a clean standalone app window (Microsoft Edge or Chrome --app mode),
falling back to the default browser.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
URL = "http://127.0.0.1:8765"
HEALTH_URL = f"{URL}/api/meta"
PID_FILE = DATA_DIR / "server.pid"
LOG_FILE = DATA_DIR / "server.log"


def is_server_up() -> bool:
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=1.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def start_server() -> None:
    exe = sys.executable
    # Prefer pythonw.exe so no black console window pops up
    if exe.lower().endswith("python.exe"):
        pw = Path(exe).with_name("pythonw.exe")
        if pw.exists():
            exe = str(pw)

    creation_flags = 0
    if os.name == "nt":
        creation_flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | 0x08000000  # CREATE_NO_WINDOW

    log_fp = open(LOG_FILE, "a", encoding="utf-8")
    proc = subprocess.Popen(
        [exe, str(ROOT / "app.py")],
        cwd=str(ROOT),
        stdout=log_fp,
        stderr=log_fp,
        stdin=subprocess.DEVNULL,
        creationflags=creation_flags,
    )
    PID_FILE.write_text(str(proc.pid), encoding="utf-8")


def open_app_window() -> None:
    candidates = [
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]
    for browser in candidates:
        if browser and Path(browser).exists():
            try:
                subprocess.Popen(
                    [browser, f"--app={URL}", "--window-size=1420,900"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
            except Exception:
                pass
    webbrowser.open(URL)


def main() -> None:
    if not is_server_up():
        start_server()
        for _ in range(30):
            if is_server_up():
                break
            time.sleep(0.25)
    open_app_window()


if __name__ == "__main__":
    main()
