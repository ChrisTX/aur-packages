"""The tray icon and its regular checks: tray install, remove and run. Everyone's is pkgkiln status
(pkgkiln-status.timer), the system's updates and what the system repository has for the user; pkgkiln-dev's install adds the
update check of the checkout's packages (pkgkiln-updates.timer)."""

import importlib.util
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from pkgkiln import state
from pkgkiln.repo import Checkout
from pkgkiln.updates import RETRY_UNIT

SERVICE = "pkgkiln-updates.service"
TIMER = "pkgkiln-updates.timer"
STATUS_SERVICE = "pkgkiln-status.service"
STATUS_TIMER = "pkgkiln-status.timer"
AUTOSTART = "pkgkiln-tray.desktop"
# The application ID of the tray icon, its name on the session bus
APP_ID = "info.rev_crew.PkgkilnTray"
# The same of aur-packages, pkgkiln's name before, which install replaces
OLD = ("aur-packages-updates.service", "aur-packages-updates.timer", "aur-packages-tray.desktop",
       "aur-packages-updates-retry", "info.rev_crew.AurPackagesTray")  # fmt: skip


def config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def systemctl(*arguments: str, check: bool = True) -> None:
    subprocess.run(["systemctl", "--user", *arguments], check=check, capture_output=not check)


def unit_value(value: str) -> str:
    """A value for a quoted unit setting: systemd unquotes it and expands specifiers (%)."""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")


def exec_argument(value: str) -> str:
    """An argument of a desktop entry's Exec key, quoted, then escaped once more as a string value."""
    quoted = value.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$")
    return '"' + quoted.replace("\\", "\\\\") + '"'


def remove_units(service: str, timer: str, autostart: str, retry: str, app_id: str) -> None:
    """Remove the units of an update check, its tray icon's autostart, and quit the tray icon."""
    units = config_home() / "systemd" / "user"
    systemctl("disable", "--now", timer, check=False)
    systemctl("stop", service, f"{retry}-*.timer", check=False)
    # disable removes the links of systemctl link as well, these are what might be left
    for leftover in (units / service, units / timer):
        leftover.unlink(missing_ok=True)
    shutil.rmtree(units / f"{service}.d", ignore_errors=True)
    systemctl("daemon-reload")
    (config_home() / "autostart" / autostart).unlink(missing_ok=True)
    quit_tray(app_id)


def quit_tray(app_id: str) -> bool:
    """Quit the tray icon by its action, if it's running; whether it was."""
    path = "/" + app_id.replace(".", "/")
    return not subprocess.run(
        ["gdbus", "call", "--session", "--dest", app_id, "--object-path", path,
         "--method", "org.freedesktop.Application.ActivateAction", "quit", "[]", "{}"],
        capture_output=True,
        check=False,
    ).returncode  # fmt: skip


def replace_old() -> None:
    """Remove the update check of aur-packages, if it's installed, and take over its state."""
    units = config_home() / "systemd" / "user"
    if (
        (units / OLD[0]).exists()
        or (units / OLD[1]).exists()
        or (config_home() / "autostart" / OLD[2]).exists()
    ):
        remove_units(*OLD)
        print("Removed the update check of aur-packages, which this replaces")
    new = state.state_file().parent
    old = new.parent / "aur-packages"
    if old.is_dir() and not new.exists():
        old.rename(new)
        print(f"Moved {old} to {new}")


def link_units(root: Path, service: str, timer: str, what: str) -> Path:
    """Link a service and its timer of the checkout's systemd/, with a drop-in naming the checkout."""
    units = config_home() / "systemd" / "user"
    # --force replaces the links of another checkout
    systemctl("link", "--force", str(root / "systemd" / service), str(root / "systemd" / timer))
    dropin = units / f"{service}.d" / "checkout.conf"
    dropin.parent.mkdir(parents=True, exist_ok=True)
    dropin.write_text(
        f"# Installed by tray install: the checkout {what}\n"
        f'[Service]\nEnvironment="PKGKILN_HOME={unit_value(str(root))}"\n'
    )
    return dropin


def run_install(checkout: Checkout, dev: bool) -> int:
    """Install the tray icon's autostart and its regular status of the system repository, and with dev
    (pkgkiln-dev's) the update check of this checkout's packages."""
    root = checkout.root
    replace_old()
    if importlib.util.find_spec("gi") is None:
        print("The tray icon needs python-gobject, the checks are installed anyway", file=sys.stderr)
    if shutil.which("wl-copy") is None:
        print("Copying the commands of its menu needs wl-clipboard", file=sys.stderr)
    dropins = [link_units(root, STATUS_SERVICE, STATUS_TIMER, "pkgkiln status runs in")]
    if dev:
        dropins.append(link_units(root, SERVICE, TIMER, "whose packages are checked"))
    systemctl("daemon-reload")
    systemctl("enable", "--now", STATUS_TIMER, *([TIMER] if dev else []))
    autostart, other = config_home() / "autostart" / AUTOSTART, "arch-update-tray.desktop"
    autostart.parent.mkdir(parents=True, exist_ok=True)
    autostart.write_text(
        "[Desktop Entry]\nType=Application\nName=pkgkiln\n"
        "Comment=Tray icon of pkgkiln's daily checks, installed by tray install\n"
        "Icon=system-software-update\n"
        f"Exec={exec_argument(str(root / 'pkgkiln-dev'))} tray run\n"
        "NoDisplay=true\nX-GNOME-Autostart-enabled=true\n"
    )
    if any(
        path.exists() for path in (config_home() / "autostart" / other, Path("/etc/xdg/autostart") / other)
    ):
        print(
            "arch-update's icon starts as well, which this one replaces: remove arch-update, or its autostart"
        )
    print(f"Installed the units of {root / 'systemd'}, {', '.join(map(str, dropins))} and {autostart}")
    # A first result for the tray, and the tray itself in a graphical session
    systemctl("start", "--no-block", STATUS_SERVICE, *([SERVICE] if dev else []))
    if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"):
        # A running one quits, so the new one runs this checkout's code: a second start just exits
        if quit_tray(APP_ID):
            time.sleep(1)
        subprocess.Popen(
            [str(root / "pkgkiln-dev"), "tray", "run"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        print("Started the tray icon")
    return 0


def run_remove(checkout: Checkout) -> int:
    """Remove the checks and the tray icon again; their last results stay."""
    remove_units(SERVICE, TIMER, AUTOSTART, RETRY_UNIT, APP_ID)
    remove_units(STATUS_SERVICE, STATUS_TIMER, AUTOSTART, STATUS_SERVICE.removesuffix(".service"), APP_ID)
    print(f"Removed the checks and the tray icon; their last results stay in {state.state_file().parent}")
    return 0


def run_icon(checkout: Checkout) -> int:
    """Show the tray icon, which needs python-gobject, until it quits."""
    if importlib.util.find_spec("gi") is None:
        print("The tray icon needs python-gobject", file=sys.stderr)
        return 1
    from pkgkiln import tray_icon

    return tray_icon.run()
