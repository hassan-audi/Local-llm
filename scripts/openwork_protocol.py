"""Return Windows OpenWork links to the running repository profile."""

from contextlib import contextmanager
import ctypes
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit
import winreg

import psutil


PROTOCOL_KEY = r"Software\Classes\openwork"
COMMAND_KEY = PROTOCOL_KEY + r"\shell\open\command"
BACKUP = "LocalQwenPreviousCommand"
SHCNE_ASSOCCHANGED = 0x08000000


def launcher_command():
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    return f'"{pythonw}" "{Path(__file__).resolve()}" "%1"'


def restore():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, COMMAND_KEY, access=winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
            if winreg.QueryValueEx(key, "")[0] != launcher_command():
                return False
            previous, kind = winreg.QueryValueEx(key, BACKUP)
            winreg.SetValueEx(key, "", 0, kind, previous)
            winreg.DeleteValue(key, BACKUP)
            ctypes.windll.shell32.SHChangeNotify(SHCNE_ASSOCCHANGED, 0, None, None)
            return True
    except FileNotFoundError:
        return False


@contextmanager
def registration(executable):
    command = launcher_command()
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, COMMAND_KEY, access=winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        try:
            previous, kind = winreg.QueryValueEx(key, "")
        except FileNotFoundError:
            # A fresh install may rely on Electron's first run to register the scheme.
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, PROTOCOL_KEY, access=winreg.KEY_SET_VALUE) as protocol:
                winreg.SetValueEx(protocol, "", 0, winreg.REG_SZ, "URL:OpenWork Protocol")
                winreg.SetValueEx(protocol, "URL Protocol", 0, winreg.REG_SZ, "")
            previous, kind = f'"{executable}" "%1"', winreg.REG_SZ
        if previous != command:
            if "openwork_protocol.py" in previous.casefold():
                raise RuntimeError("Another Local Qwen clone owns the Windows OpenWork protocol handler")
            winreg.SetValueEx(key, BACKUP, 0, kind, previous)
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, command)
    ctypes.windll.shell32.SHChangeNotify(SHCNE_ASSOCCHANGED, 0, None, None)
    try:
        yield
    finally:
        restore()


def forward(url):
    from stack import PROFILE_DIR, ROOT, STATE, load, process_for

    if urlsplit(url).scheme != "openwork":
        return
    state = load(STATE)
    supervisor = process_for(state)
    if not supervisor:
        if restore():
            os.startfile(url)
        return
    if state.get("status") != "ready":
        return
    try:
        desktop = psutil.Process(state["desktop_pid"])
        env = desktop.environ()
        if desktop.ppid() != supervisor.pid or env.get("OPENWORK_ELECTRON_USERDATA") != str(PROFILE_DIR):
            return
        subprocess.Popen([desktop.exe(), "--disable-gpu", url], cwd=ROOT, env=env)
    except psutil.Error:
        return


if __name__ == "__main__" and len(sys.argv) == 2:
    forward(sys.argv[1])
