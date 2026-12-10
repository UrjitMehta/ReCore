"""
Demonstration view: open a live terminal on every VM's desktop and arrange
the windows - VMs on the left half of the screen, the web app on the right.

Terminals are started inside the logged-in desktop session and then left
alone, so no guestcontrol session stays open.
"""

import base64
import ctypes
import subprocess
from ctypes import wintypes

from scripts.run_experiment import NO_WINDOW, SECRETS, VBOX, VMS

TARGETS = [(f"User{n}", f"user{n}") for n in VMS] + [("Root", "rootvm")]

_SESSION = "export XDG_RUNTIME_DIR=/run/user/$(id -u) DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u)/bus; "

_OPEN = _SESSION + r"""
found=no
for s in $(loginctl list-sessions --no-legend | awk '{print $1}'); do
  [ "$(loginctl show-session $s -p Class --value)" = user ] || continue
  [ "$(loginctl show-session $s -p Name --value)" = "$(whoami)" ] || continue
  case "$(loginctl show-session $s -p Type --value)" in wayland|x11) found=yes;; esac
done
[ $found = no ] && { echo NOLOGIN; exit; }
pgrep -f "[v]m_view.sh" >/dev/null && { echo ALREADY; exit; }
[ -f /tmp/recore-scale ] || gsettings get org.gnome.desktop.interface text-scaling-factor > /tmp/recore-scale
gsettings set org.gnome.desktop.interface text-scaling-factor 0.85
systemd-run --user --collect --quiet ptyxis --new-window --fullscreen -- bash /mnt/recore/scripts/vm_view.sh VMNAME && echo OPENED
"""

_CLOSE = _SESSION + r"""
pkill -f "[v]m_view.sh"
[ -f /tmp/recore-scale ] && gsettings set org.gnome.desktop.interface text-scaling-factor "$(cat /tmp/recore-scale)" && rm /tmp/recore-scale
echo CLOSED
"""


def _guest(vm: str, user: str, script: str) -> str:
    encoded = base64.b64encode(script.encode()).decode()
    result = subprocess.run(
        [VBOX, "guestcontrol", vm, "run", "--username", user, "--passwordfile", str(SECRETS / f"{user}.txt"),
         "--exe", "/bin/sh", "--wait-stdout", "--wait-stderr", "--", "-c", f"echo {encoded} | base64 -d | sh"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90, creationflags=NO_WINDOW)
    return (result.stdout or result.stderr).strip()


def open_vm_views() -> dict[str, str]:
    """{vm: OPENED | ALREADY | NOLOGIN | error text}"""

    return {vm: _guest(vm, user, _OPEN.replace("VMNAME", vm)) for vm, user in TARGETS}


def close_vm_views():
    for vm, user in TARGETS:
        _guest(vm, user, _CLOSE)


def _windows() -> list[tuple[int, str]]:
    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def collect(handle, _):
        if user32.IsWindowVisible(handle):
            title = ctypes.create_unicode_buffer(300)
            user32.GetWindowTextW(handle, title, 300)
            if title.value:
                found.append((handle, title.value))
        return True

    user32.EnumWindows(collect, 0)
    return found


def arrange_windows() -> int:
    """
    The nine VMs in a 3 x 3 grid on the left half, the web app on the right.

    Shorter windows leave the VM's desktop too small to draw a terminal.
    """

    user32 = ctypes.windll.user32
    area = wintypes.RECT()
    user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(area), 0)  # work area without the taskbar
    half = (area.right - area.left) // 2
    width, height = half // 3, (area.bottom - area.top) // 3

    def place(handle, x, y, w, h):
        user32.ShowWindow(handle, 9)  # restore if minimised or maximised
        user32.MoveWindow(handle, x, y, w, h, True)
        user32.SetWindowPos(handle, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040)  # bring to the front

    windows = _windows()
    placed = 0

    for index, (vm, _) in enumerate(TARGETS):
        handle = next((h for h, title in windows if title.startswith(f"{vm} [") and "VirtualBox" in title), None)
        if handle:
            place(handle, area.left + (index % 3) * width, area.top + (index // 3) * height, width, height)
            placed += 1

    app = next((h for h, title in windows if "ReCore Console" in title), None)
    if app:
        place(app, area.left + half, area.top, half, area.bottom - area.top)

    return placed
