"""The tray icon: tray run (installed by tray install).

What pkgkiln status --state says (pkgkiln-status.service, every few hours and after each of pacman's
transactions, which the icon watches for): the system's updates, the rebuilds to do before them, what
the preparation has ready and what waits for a review. The menu runs what each needs in a terminal or
copies it, and has the build user prepare the rebuilds; the icon itself never builds or installs anything. For
pkgkiln-dev, the update check of the AUR packages as well:

Shows the state file of `pkgkiln-dev updates --state`, which the user unit pkgkiln-updates.service
writes daily: hidden in the tray's overflow (passive) while every package is up to date, shown while
packages are outdated, or while the check has notes on the maintainers on the AUR (maintainers --aur) or
on upstream pull requests the packages refer to (upstream: merged ones in the packaged version, closed ones
not merged) or of the watches of watches.toml whose package exists, until they're dismissed. The menu
lists them and checks again on request. A desktop notification announces each new upstream version and
each new note on upstream or of a watch once.

The icon is a StatusNotifierItem with a com.canonical.dbusmenu menu, the protocol of Plasma's tray,
spoken over D-Bus with Gio: libayatana-appindicator is deprecated, and its successor exports menus as
org.gtk.Menus, which Plasma doesn't read (AyatanaIndicators/libayatana-appindicator-glib#89).
"""

import json
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from gi.repository import Gio, GLib

from pkgkiln import syncdb
from pkgkiln.restart import replaced_kernel
from pkgkiln.state import update_name
from pkgkiln.status import failing, plural
from pkgkiln.system import STAGING, summary_file, system_repository

APP_ID = "info.rev_crew.PkgkilnTray"
SERVICE = "pkgkiln-updates.service"
# The status icons of Breeze that Discover's update notifier uses as well
ICON_UP_TO_DATE = "update-none"
ICON_UPDATES = "update-low"
STATE_DIR = Path(GLib.get_user_state_dir()) / "pkgkiln"
STATE_FILE = STATE_DIR / "updates.json"
# What the system repository has for the user (pkgkiln status --state, its daily timer)
STATUS_FILE = STATE_DIR / "status.json"
STATUS_SERVICE = "pkgkiln-status.service"
# The package versions announced so far, so each one is announced once, across restarts as well
NOTIFIED_FILE = STATE_DIR / "tray-notified.json"
# The same for the notes on upstream pull requests, and the notes dismissed in the menu
NOTIFIED_UPSTREAM_FILE = STATE_DIR / "tray-notified-upstream.json"
# The same for the notes of the watches (watches.toml): something the packages wait for exists
NOTIFIED_WATCHES_FILE = STATE_DIR / "tray-notified-watches.json"
NOTIFIED_AUR_FILE = STATE_DIR / "tray-notified-aur.json"
DISMISSED_FILE = STATE_DIR / "tray-dismissed.json"
# The same for the system's updates, announced when there are some again, and the rebuilds before them
NOTIFIED_SYSTEM_FILE = STATE_DIR / "tray-notified-system.json"
# Seconds without a change of the installed packages after which a transaction counts as over
SETTLED = 5
# How many updates the menu lists
LISTED = 40
# What upgrades the system: sync's builds first, then the reinstalls with the upgrade, in one transaction
UPGRADE = "pkgkiln up"
# Said once an upgrade has replaced the running kernel
RESTART = "Restart the computer for the new kernel"
# Terminals to look for, and what comes before the command they run
TERMINALS = {
    "xdg-terminal-exec": [],
    "konsole": ["-e"],
    "kitty": [],
    "alacritty": ["-e"],
    "foot": [],
    "ghostty": ["-e"],
    "gnome-terminal": ["--"],
    "xterm": ["-e"],
}

WATCHER = "org.kde.StatusNotifierWatcher"
ITEM = "org.kde.StatusNotifierItem"
ITEM_PATH = "/StatusNotifierItem"
MENU = "com.canonical.dbusmenu"
MENU_PATH = "/MenuBar"
INTERFACES = Gio.DBusNodeInfo.new_for_xml("""
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="WindowId" type="i" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="OverlayIconName" type="s" access="read"/>
    <property name="OverlayIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionIconName" type="s" access="read"/>
    <property name="AttentionIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionMovieName" type="s" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <method name="ContextMenu"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="Activate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="SecondaryActivate">
      <arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/>
    </method>
    <method name="Scroll">
      <arg name="delta" type="i" direction="in"/><arg name="orientation" type="s" direction="in"/>
    </method>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus"><arg name="status" type="s"/></signal>
  </interface>
  <interface name="com.canonical.dbusmenu">
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
    <method name="GetLayout">
      <arg name="parentId" type="i" direction="in"/>
      <arg name="recursionDepth" type="i" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="revision" type="u" direction="out"/>
      <arg name="layout" type="(ia{sv}av)" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="properties" type="a(ia{sv})" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg name="id" type="i" direction="in"/>
      <arg name="name" type="s" direction="in"/>
      <arg name="value" type="v" direction="out"/>
    </method>
    <method name="Event">
      <arg name="id" type="i" direction="in"/>
      <arg name="eventId" type="s" direction="in"/>
      <arg name="data" type="v" direction="in"/>
      <arg name="timestamp" type="u" direction="in"/>
    </method>
    <method name="EventGroup">
      <arg name="events" type="a(isvu)" direction="in"/>
      <arg name="idErrors" type="ai" direction="out"/>
    </method>
    <method name="AboutToShow">
      <arg name="id" type="i" direction="in"/>
      <arg name="needUpdate" type="b" direction="out"/>
    </method>
    <method name="AboutToShowGroup">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="updatesNeeded" type="ai" direction="out"/>
      <arg name="idErrors" type="ai" direction="out"/>
    </method>
    <signal name="ItemsPropertiesUpdated">
      <arg name="updatedProps" type="a(ia{sv})"/>
      <arg name="removedProps" type="a(ias)"/>
    </signal>
    <signal name="LayoutUpdated"><arg name="revision" type="u"/><arg name="parent" type="i"/></signal>
    <signal name="ItemActivationRequested"><arg name="id" type="i"/><arg name="timestamp" type="u"/></signal>
  </interface>
</node>
""")


def read_json(path: Path) -> Any:
    """The content of a JSON file, or None if it's missing or not JSON (yet)."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None


def write_json(path: Path, data: dict[str, Any] | list[Any]) -> None:
    """Write a JSON file atomically, through a temporary file in the same folder."""
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def repository_lines(repo: dict[str, Any], prepared: dict[str, Any]) -> list[str]:
    """What the system repository has for the user, a line each: the system's updates and the
    rebuilds before them, what waits for a review and is ready to publish (pkgkiln sync), to
    reinstall, rebuilds due."""
    found = []
    if pending := repo.get("updates"):
        found.append(f"{plural(len(pending), 'system update')}")
    if first := repo.get("first"):
        found.append(f"{plural(len(first), 'package')} to build before the upgrade")
    if stuck := repo.get("stuck"):
        found.append(f"{plural(len(stuck), 'package')} held at an old version by the PKGBUILD")
    if waiting := prepared.get("waiting"):
        found.append(f"{plural(len(waiting), 'package')} waiting for your review")
    if prepared.get("ready"):
        found.append("Prepared packages ready to publish")
    if failures := prepared.get("failures"):
        found.append(f"{plural(len(failures), 'package')} failed to build")
    elif prepared.get("failed"):
        found.append("The preparation failed")
    if reinstall := repo.get("reinstall"):
        found.append(f"{plural(len(reinstall), 'package')} to reinstall")
    if rebuilds := repo.get("rebuilds"):
        found.append(f"{plural(len(rebuilds), 'rebuild')} due")
    return found


def shorten(text: str, length: int = 100) -> str:
    """The first line of a text, at most length characters long."""
    line = (text.splitlines() or [""])[0]
    return line if len(line) <= length else line[: length - 1] + "…"


def rate_limit_line(rate_limited: dict[str, Any]) -> str:
    """The packages waiting for GitHub's rate limit, and when they're checked again."""
    count = len(rate_limited.get("packages", []))
    try:
        retry = f"{datetime.fromisoformat(rate_limited.get('retry') or '').astimezone():%H:%M}"
    except ValueError:
        retry = "later"
    return (
        f"{count} package{'s' if count != 1 else ''} wait for GitHub's rate limit, checked again at {retry}"
    )


def retry_line(failure: dict[str, Any]) -> str:
    """A package whose check failed once, and when it's checked again."""
    return f"{failure['package']}: checked again at {datetime.fromisoformat(failure['retry']).astimezone():%H:%M}"


def format_time(iso: str | None) -> str:
    """A time of the state file in the local time zone, e.g. Thu 5 Nov 2026, 22:40."""
    try:
        time = datetime.fromisoformat(iso or "").astimezone()
    except ValueError:
        return "never"
    return f"{time:%a} {time.day} {time:%b %Y, %H:%M}"


def note_key(note: dict[str, Any]) -> str:
    """A note on upstream by its package and reference, which dismissing it remembers."""
    return f"{note.get('folder')} {note.get('reference')}"


def note_line(note: dict[str, Any]) -> str:
    """A note on upstream, of a watch or of aur-status as a line: its package, its reference for
    upstream's, its message."""
    plain = str(note.get("reference", "")).startswith(("archpkg ", "aur "))
    reference = "" if plain else f"{note.get('reference')} "
    return f"{note['folder']}: {reference}{note['message']}"


def open_uri(uri: str) -> None:
    """Open a page in the default browser."""
    try:
        Gio.AppInfo.launch_default_for_uri(uri, None)
    except GLib.Error as error:
        print(f"Couldn't open {uri}: {error.message}", file=sys.stderr)


def terminal() -> list[str] | None:
    """The command that runs another in the user's terminal, None without one: the desktop's choice
    (xdg-terminal-exec, $TERMINAL, Plasma's), else the first of TERMINALS."""
    wanted = [["xdg-terminal-exec"], shlex.split(os.environ.get("TERMINAL", ""))]
    if shutil.which("kreadconfig6"):
        plasma = subprocess.run(
            ["kreadconfig6", "--group", "General", "--key", "TerminalApplication"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
        wanted.append(shlex.split(plasma))
    wanted += [[name] for name in TERMINALS]
    for command in wanted:
        if command and shutil.which(command[0]):
            return [*command, *TERMINALS.get(Path(command[0]).name, ["-e"])]
    return None


def in_terminal(prefix: list[str], checkout: str, command: str, confirm: bool = False) -> list[str]:
    """A shell command run in a checkout in a terminal, which stays open to read its output. In a
    scope of its own: the icon's service takes its processes with it when it ends, and pacman must
    not be among them. With confirm, it shows the command first and waits for Enter."""
    if confirm:
        question = f"Runs in {checkout}:\n\n  {command}\n\nPress Enter to run it, Ctrl-C to leave it. "
        command = f"printf %s {shlex.quote(question)} && read -r _ && {command}"
    script = (
        f"if cd {shlex.quote(checkout)} && {command}; then end=Finished; else end='Stopped, see above'; fi; "
        "printf '\\n\\033[1m─── %s. Press Enter to close this window ───\\033[0m\\n' \"$end\"; read -r _"
    )
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect", *prefix, "sh", "-c", script]


def copy_to_clipboard(text: str) -> str | None:
    """Copy text to the clipboard with wl-copy, or say why it couldn't.

    The tray has no window, so it can't own the clipboard itself: wl-copy (wl-clipboard) does.
    """
    if not shutil.which("wl-copy"):
        return "Copying needs wl-clipboard"
    # wl-copy stays in the background to serve the clipboard, holding on to its output: with pipes,
    # run() would wait for it
    try:
        result = subprocess.run(
            ["wl-copy"],
            input=text,
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "wl-copy didn't finish"
    if result.returncode:
        return f"wl-copy failed with exit code {result.returncode}"
    return None


@dataclass
class MenuItem:
    """An item of the dbusmenu: a command, a label (greyed out), a separator or a submenu."""

    label: str = ""
    command: Callable[[], object] | None = None
    enabled: bool = True
    separator: bool = False
    children: list[MenuItem] = field(default_factory=list)
    id: int = 0

    def properties(self) -> dict[str, GLib.Variant]:
        if self.id == 0:
            return {"children-display": GLib.Variant("s", "submenu")}
        if self.separator:
            return {"type": GLib.Variant("s", "separator")}
        props = {
            # An underscore marks the access key, a double one is an underscore
            "label": GLib.Variant("s", self.label.replace("_", "__")),
            "enabled": GLib.Variant("b", self.enabled and bool(self.command or self.children)),
        }
        if self.children:
            props["children-display"] = GLib.Variant("s", "submenu")
        return props

    def layout(self, depth: int) -> tuple[Any, ...]:
        """The item and its children down to depth levels (-1: all), as GetLayout returns it."""
        children = (
            [GLib.Variant("(ia{sv}av)", child.layout(depth - 1)) for child in self.children] if depth else []
        )
        return (self.id, self.properties(), children)


# GObject has no type stubs here, so mypy takes its classes as Any
class Tray(Gio.Application):  # type: ignore[misc]
    """The tray icon, one per session: a second start just exits."""

    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.connection: Gio.DBusConnection | None = None
        self.monitor: Gio.FileMonitor | None = None
        self.reload_source = 0
        self.checking = False
        self.restart = False
        self.state: dict[str, Any] = {}
        # status.json, and the summary of the build user's preparation of its repository
        self.repo: dict[str, Any] = {}
        self.prepared: dict[str, Any] = {}
        self.staging_monitor: Gio.FileMonitor | None = None
        # pacman's database of the installed packages, which each transaction changes
        self.pacman_monitor: Gio.FileMonitor | None = None
        self.settle_source = 0
        # The name the tray knows the item by, as the specification suggests
        self.bus_name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        self.status = "Passive"
        self.icon = ICON_UP_TO_DATE
        self.title = "pkgkiln"
        self.tooltip = ""
        self.revision = 0
        self.root = MenuItem()
        self.items: dict[int, MenuItem] = {}

    def do_startup(self) -> None:
        Gio.Application.do_startup(self)
        # Runs without a window, until Quit
        self.hold()
        # For pkgkiln-dev tray remove, over D-Bus (org.freedesktop.Application.ActivateAction)
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda _action, _parameter: self.quit())
        self.add_action(quit_action)

        self.connection = self.get_dbus_connection()
        for path, interface in ((ITEM_PATH, ITEM), (MENU_PATH, MENU)):
            self.connection.register_object(
                path,
                INTERFACES.lookup_interface(interface),
                self.on_method_call,
                self.on_get_property,
                None,
            )
        Gio.bus_own_name_on_connection(self.connection, self.bus_name, Gio.BusNameOwnerFlags.NONE, None, None)
        # Registered with the tray whenever it (re)appears, e.g. after a restart of plasmashell
        Gio.bus_watch_name_on_connection(
            self.connection,
            WATCHER,
            Gio.BusNameWatcherFlags.NONE,
            self.on_watcher_appeared,
            None,
        )

        STATE_DIR.mkdir(parents=True, exist_ok=True)
        # The state file is replaced as a whole (a rename), so the folder is watched rather than the file
        self.monitor = Gio.File.new_for_path(str(STATE_DIR)).monitor_directory(
            Gio.FileMonitorFlags.WATCH_MOVES, None
        )
        self.monitor.connect("changed", self.on_changed)
        # The preparation (sync --prepare) writes its summary there, for a repository of root
        if STAGING.is_dir():
            self.staging_monitor = Gio.File.new_for_path(str(STAGING)).monitor_directory(
                Gio.FileMonitorFlags.WATCH_MOVES, None
            )
            self.staging_monitor.connect("changed", self.on_changed)
        self.pacman = syncdb.host()
        self.pacman_monitor = Gio.File.new_for_path(str(self.pacman / "local")).monitor_directory(
            Gio.FileMonitorFlags.NONE, None
        )
        self.pacman_monitor.connect("changed", self.on_transaction)
        self.reload()

    def do_activate(self) -> None:
        pass

    def on_watcher_appeared(self, connection: Gio.DBusConnection, _name: str, _owner: str) -> None:
        connection.call(
            WATCHER,
            "/StatusNotifierWatcher",
            WATCHER,
            "RegisterStatusNotifierItem",
            GLib.Variant("(s)", (self.bus_name,)),
            None,
            Gio.DBusCallFlags.NONE,
            -1,
            None,
            None,
        )

    def on_get_property(
        self,
        _connection: Gio.DBusConnection,
        _sender: str,
        path: str,
        _interface: str,
        name: str,
    ) -> GLib.Variant | None:
        if path == MENU_PATH:
            values = {
                "Version": GLib.Variant("u", 3),
                "TextDirection": GLib.Variant("s", "ltr"),
                "Status": GLib.Variant("s", "normal"),
                "IconThemePath": GLib.Variant("as", []),
            }
        else:
            values = {
                "Category": GLib.Variant("s", "ApplicationStatus"),
                "Id": GLib.Variant("s", "pkgkiln-tray"),
                "Title": GLib.Variant("s", self.title),
                "Status": GLib.Variant("s", self.status),
                "WindowId": GLib.Variant("i", 0),
                "IconName": GLib.Variant("s", self.icon),
                "IconPixmap": GLib.Variant("a(iiay)", []),
                "OverlayIconName": GLib.Variant("s", ""),
                "OverlayIconPixmap": GLib.Variant("a(iiay)", []),
                "AttentionIconName": GLib.Variant("s", ""),
                "AttentionIconPixmap": GLib.Variant("a(iiay)", []),
                "AttentionMovieName": GLib.Variant("s", ""),
                "ToolTip": GLib.Variant("(sa(iiay)ss)", (self.icon, [], self.title, self.tooltip)),
                # A click opens the menu as well, there's nothing else to activate
                "ItemIsMenu": GLib.Variant("b", True),
                "Menu": GLib.Variant("o", MENU_PATH),
            }
        return values.get(name)

    def on_method_call(
        self,
        _connection: Gio.DBusConnection,
        _sender: str,
        _path: str,
        _interface: str,
        method: str,
        parameters: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        # Every call gets an answer, else the tray waits for it until a timeout
        try:
            self.handle_method_call(method, parameters.unpack(), invocation)
        except Exception as error:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.Failed", str(error))
            raise

    def handle_method_call(
        self, method: str, args: tuple[Any, ...], invocation: Gio.DBusMethodInvocation
    ) -> None:
        reply = None
        if method == "GetLayout":
            parent, depth, _names = args
            item = self.root if parent == 0 else self.items.get(parent)
            if item is None:
                invocation.return_dbus_error(f"{MENU}.Error.UnknownId", f"No menu item {parent}")
                return
            reply = GLib.Variant("(u(ia{sv}av))", (self.revision, item.layout(depth)))
        elif method == "GetGroupProperties":
            ids, _names = args
            found = [(i, self.items[i].properties()) for i in ids or self.items if i in self.items]
            reply = GLib.Variant("(a(ia{sv}))", (found,))
        elif method == "GetProperty":
            item_id, name = args
            value = self.items[item_id].properties().get(name) if item_id in self.items else None
            if value is None:
                invocation.return_dbus_error(
                    f"{MENU}.Error.UnknownId", f"No property {name} of item {item_id}"
                )
                return
            reply = GLib.Variant("(v)", (value,))
        elif method == "Event":
            self.on_event(args[0], args[1])
        elif method == "EventGroup":
            for item_id, event, _data, _timestamp in args[0]:
                self.on_event(item_id, event)
            reply = GLib.Variant("(ai)", ([event[0] for event in args[0] if event[0] not in self.items],))
        elif method == "AboutToShow":
            reply = GLib.Variant("(b)", (False,))
        elif method == "AboutToShowGroup":
            reply = GLib.Variant("(aiai)", ([], [i for i in args[0] if i not in self.items]))
        # ContextMenu, Activate, SecondaryActivate and Scroll: the tray shows the menu itself
        invocation.return_value(reply)

    def on_event(self, item_id: int, event: str) -> None:
        item = self.items.get(item_id)
        if event == "clicked" and item and item.command and item.enabled:
            command = item.command

            # After the reply: the command may rebuild the menu
            def run() -> bool:
                command()
                return bool(GLib.SOURCE_REMOVE)

            GLib.idle_add(run)

    def emit(
        self,
        path: str,
        interface: str,
        signal: str,
        parameters: GLib.Variant | None = None,
    ) -> None:
        # Before the bus connection, from startup, there's nothing to emit on
        if self.connection is not None:
            self.connection.emit_signal(None, path, interface, signal, parameters)

    def on_changed(
        self,
        _monitor: Gio.FileMonitor,
        file: Gio.File,
        other: Gio.File | None,
        _event: int,
    ) -> None:
        names = {file.get_basename(), other.get_basename() if other else None}
        watched = {STATE_FILE.name, STATUS_FILE.name, f"{self.repo.get('repository')}.json"}
        if names & watched and not self.reload_source:
            # Events come in bursts, read the file once they're over
            self.reload_source = GLib.timeout_add(300, self.reload)

    def on_transaction(self, *_arguments: object) -> None:
        """The installed packages change: look again once pacman is done, its hooks included."""
        if self.settle_source:
            GLib.source_remove(self.settle_source)
        self.settle_source = GLib.timeout_add_seconds(SETTLED, self.on_settled)

    def on_settled(self) -> bool:
        if (self.pacman / "db.lck").exists():
            return bool(GLib.SOURCE_CONTINUE)
        self.settle_source = 0
        self.start([STATUS_SERVICE])
        return bool(GLib.SOURCE_REMOVE)

    def reload(self) -> bool:
        self.reload_source = 0
        self.checking = False
        state = read_json(STATE_FILE)
        self.state = state if isinstance(state, dict) else {}
        repo = read_json(STATUS_FILE)
        self.repo = repo if isinstance(repo, dict) else {}
        # Not status.json's copy without it: publishing takes the summary away
        prepared = read_json(summary_file(self.repo["repository"])) if self.repo.get("repository") else None
        self.prepared = prepared if isinstance(prepared, dict) else {}
        self.notify_new()
        self.notify_system()
        if "upstream" in self.state:
            self.notify_notes(
                "upstream", NOTIFIED_UPSTREAM_FILE, "Upstream fix to look at", "upstream fixes to look at"
            )
        if "watches" in self.state:
            self.notify_notes(
                "watches", NOTIFIED_WATCHES_FILE, "Awaited change has come", "awaited changes have come"
            )
        if "aur" in self.repo:
            self.notify_notes("aur", NOTIFIED_AUR_FILE, "AUR package to look at", "AUR packages to look at")
        self.update()
        return bool(GLib.SOURCE_REMOVE)

    def kept_notes(self, kind: str) -> list[dict[str, Any]]:
        """The notes of a kind (upstream, watches) that weren't dismissed in the menu."""
        dismissed = read_json(DISMISSED_FILE)
        gone = set(dismissed) if isinstance(dismissed, list) else set()
        return [n for n in self.source(kind).get(kind) or [] if note_key(n) not in gone]

    def source(self, kind: str) -> dict[str, Any]:
        """The file a kind of notes comes from: the AUR's from status.json, the rest from updates.json."""
        return self.repo if kind == "aur" else self.state

    def upstream_notes(self) -> list[dict[str, Any]]:
        """The notes on upstream pull requests that weren't dismissed in the menu."""
        return self.kept_notes("upstream")

    def watch_notes(self) -> list[dict[str, Any]]:
        """The notes of the watches that weren't dismissed in the menu."""
        return self.kept_notes("watches")

    def aur_notes(self) -> list[dict[str, Any]]:
        """The notes of aur-status that weren't dismissed in the menu."""
        return self.kept_notes("aur")

    def dismiss(self, note: dict[str, Any]) -> None:
        dismissed = read_json(DISMISSED_FILE)
        keys = set(dismissed) if isinstance(dismissed, list) else set()
        write_json(DISMISSED_FILE, sorted(keys | {note_key(note)}))
        self.update()

    def notify_notes(self, kind: str, notified_file: Path, one: str, many: str) -> None:
        """Announce the notes of a kind (upstream, watches) that are new, once each: one is the title of
        a single note, many follows the count of several."""
        notes = self.kept_notes(kind)
        notified = read_json(notified_file)
        known = set(notified) if isinstance(notified, list) else set()
        new = [n for n in notes if note_key(n) not in known]
        if new:
            notification = Gio.Notification.new(one if len(new) == 1 else f"{len(new)} {many}")
            notification.set_body("\n".join(note_line(n) for n in new))
            notification.set_icon(Gio.ThemedIcon.new(ICON_UPDATES))
            self.send_notification(kind, notification)
        current = {note_key(n) for n in self.source(kind).get(kind) or []}
        if current != known:
            write_json(notified_file, sorted(current))

    def notify_new(self) -> None:
        """Announce the package versions that weren't outdated at the last look, once each."""
        if "updates" not in self.state:
            return
        current = {f"{update_name(u)} {u['new']}" for u in self.state["updates"]}
        notified = read_json(NOTIFIED_FILE)
        known = set(notified) if isinstance(notified, list) else set()
        new = [u for u in self.state["updates"] if f"{update_name(u)} {u['new']}" not in known]
        if new:
            notification = Gio.Notification.new(
                "AUR package update" if len(new) == 1 else f"{len(new)} AUR package updates"
            )
            notification.set_body("\n".join(f"{update_name(u)} {u['current']} → {u['new']}" for u in new))
            notification.set_icon(Gio.ThemedIcon.new(ICON_UPDATES))
            self.send_notification("updates", notification)
        # Only what's outdated now: a version that comes back later is announced again
        if current != known:
            write_json(NOTIFIED_FILE, sorted(current))

    def notify_system(self) -> None:
        """Announce the system's updates when there are some again, not each new one, and each package
        that has to be built before them."""
        if "updates" not in self.repo:
            return
        pending, first = self.repo["updates"], self.repo.get("first") or []
        notified = read_json(NOTIFIED_SYSTEM_FILE)
        known = set(notified) if isinstance(notified, list) else set()
        current = {*(["updates"] if pending else []), *(f"first {base}" for base in first)}
        new = current - known
        if new:
            title = plural(len(pending), "system update") if pending else "Packages to build again"
            notification = Gio.Notification.new(title)
            building = [base for base in first if f"first {base}" in new]
            if building:
                notification.set_body(f"To build before the upgrade: {', '.join(building)}")
            notification.set_icon(Gio.ThemedIcon.new(ICON_UPDATES))
            self.send_notification("system", notification)
        if current != known:
            write_json(NOTIFIED_SYSTEM_FILE, sorted(current))

    def update(self) -> None:
        updates = self.state.get("updates", [])
        error = self.state.get("error")
        count = len({u["package"] for u in updates})
        # Looked up now rather than in status.json, which would still say so after the restart
        self.restart = bool(replaced_kernel())
        repository = repository_lines(self.repo, self.prepared) + ([RESTART] if self.restart else [])
        if count:
            summary = f"{count} package{'s' if count != 1 else ''} outdated"
        elif repository:
            summary = repository[0]
        elif not self.state and not self.repo:
            summary = "Not checked yet"
        else:
            summary = "Everything up to date"
        lines = [f"{update_name(u)} {u['current']} → {u['new']}" for u in updates]
        lines += repository if count else repository[1:]
        if error:
            lines.append(f"Check failed: {error}")
        rate_limited = self.state.get("rate_limited") or {}
        if rate_limited.get("packages"):
            lines.append(rate_limit_line(rate_limited))
        notes = self.state.get("maintainers") or []
        lines += [f"{note['folder']}: {note['message']}" for note in notes]
        upstream = self.upstream_notes()
        lines += [note_line(n) for n in upstream]
        watched = self.watch_notes()
        lines += [note_line(n) for n in watched]
        aur = self.aur_notes()
        lines += [note_line(n) for n in aur]
        self.title = f"pkgkiln: {summary.lower() if count else summary}"
        self.tooltip = "\n".join(lines)
        self.icon = ICON_UPDATES if count or self.repo.get("updates") else ICON_UP_TO_DATE
        for signal in ("NewTitle", "NewIcon", "NewToolTip"):
            self.emit(ITEM_PATH, ITEM, signal)
        # Passive puts the icon into the tray's overflow; never NeedsAttention. Notes on the maintainers
        # want something done as well, e.g. moving a package adopted on the AUR out of local/
        status = "Active" if count or notes or upstream or watched or aur or repository else "Passive"
        if status != self.status:
            self.status = status
            self.emit(ITEM_PATH, ITEM, "NewStatus", GLib.Variant("(s)", (status,)))
        self.build_menu(summary, updates, self.state.get("failures", []), error)

    def repository_items(self) -> list[MenuItem]:
        """The menu's part of the system and its repository: what there is, each with what does it
        in a terminal, and then what does all of it."""
        items = [MenuItem(RESTART)] if self.restart else []
        if not self.repo:
            return items
        name = self.repo.get("repository", "")
        sync = self.command_items("pkgkiln sync", self.repo)
        pending, first = self.repo.get("updates") or [], self.repo.get("first") or []
        if pending:
            listed = [MenuItem(f"{u['name']}  {u['old']} → {u['new']}") for u in pending[:LISTED]]
            if len(pending) > LISTED:
                listed.append(MenuItem(f"… and {len(pending) - LISTED} more"))
            items.append(MenuItem(plural(len(pending), "system update"), children=listed))
        if first:
            reasons = self.repo.get("rebuilds") or {}
            items.append(
                MenuItem(
                    f"{plural(len(first), 'package')} to build before the upgrade",
                    children=[MenuItem(shorten(f"{base}: {reasons.get(base, '')}")) for base in first],
                )
            )
        if waiting := self.prepared.get("waiting"):
            items.append(
                MenuItem(
                    f"{plural(len(waiting), 'package')} waiting for your review",
                    children=[*(MenuItem(base) for base in waiting), MenuItem(separator=True), *sync],
                )
            )
        if self.prepared.get("ready"):
            ready = [MenuItem(Path(file).name) for file in self.prepared["ready"]]
            items.append(
                MenuItem(
                    "Prepared packages ready to publish", children=[*ready, MenuItem(separator=True), *sync]
                )
            )
        failures = failing(self.prepared)
        if failures or self.prepared.get("failed"):
            # Not by the service (-u): the containers' output is in the journal under units of their own
            show_log = self.command_items("journalctl -e -t pkgkiln", self.repo)
            label = f"{plural(len(failures), 'package')} failed to build"
            listed = [*(MenuItem(shorten(line)) for line in failures), MenuItem(separator=True)]
            items.append(
                MenuItem(label, children=[*listed, *show_log])
                if failures
                else MenuItem("The preparation failed", children=show_log)
            )
        if reinstall := self.repo.get("reinstall"):
            run = self.command_items("pkgkiln reinstall", self.repo)
            items.append(
                MenuItem(
                    f"{plural(len(reinstall), 'package')} to reinstall",
                    children=[*(MenuItem(package) for package in reinstall), MenuItem(separator=True), *run],
                )
            )
        if rebuilds := self.repo.get("rebuilds"):
            due = [MenuItem(shorten(f"{base}: {reason}")) for base, reason in sorted(rebuilds.items())]
            items.append(
                MenuItem(
                    f"{plural(len(rebuilds), 'rebuild')} due",
                    children=[*due, MenuItem(separator=True), *sync],
                )
            )
        # Not among the lines that show the icon: a project's every commit would, and the preparation
        # builds them
        if commits := self.repo.get("commits"):
            items.append(
                MenuItem(
                    f"{plural(len(commits), 'package')} with new commits",
                    children=[*(MenuItem(base) for base in commits), MenuItem(separator=True), *sync],
                )
            )
        if stuck := self.repo.get("stuck"):
            items.append(
                MenuItem(
                    f"{plural(len(stuck), 'package')} held at an old version by the PKGBUILD",
                    children=[MenuItem(f"{package}: {needs}") for package, needs in sorted(stuck.items())],
                )
            )
        # pkgkiln up, which reinstalls as well
        reinstall = self.repo.get("reinstall")
        if pending or first or reinstall or self.prepared.get("waiting") or self.prepared.get("ready"):
            items.append(MenuItem("Build and upgrade", children=self.command_items(UPGRADE, self.repo)))
        if self.repo.get("rebuilds") and system_repository(name):
            items.append(MenuItem("Prepare the rebuilds", self.on_prepare))
        return items

    def build_menu(
        self, summary: str, updates: list[dict[str, Any]], failures: list[dict[str, Any]], error: str | None
    ) -> None:
        """Rebuild the menu and tell the tray to read it again: the checkout's outdated packages, the
        system and its repository, the notes and problems, and the checks, with a line between them."""
        outdated = [MenuItem(f"{update_name(u)}  {u['current']} → {u['new']}") for u in updates]
        if updates:
            outdated = [
                MenuItem(summary),
                *outdated,
                self.upgrade_packages_item(updates),
            ]
        repository = self.repository_items()
        items: list[MenuItem] = []
        if error:
            items.append(MenuItem(shorten(f"Check failed: {error}")))
        rate_limited = self.state.get("rate_limited") or {}
        if rate_limited.get("packages"):
            # Not failures: they're checked again on their own
            waiting = [MenuItem(package) for package in rate_limited["packages"]]
            items.append(MenuItem(rate_limit_line(rate_limited), children=waiting))
        # Neither are those that failed once
        items += [MenuItem(retry_line(failure)) for failure in failures if failure.get("retry")]
        failures = [failure for failure in failures if not failure.get("retry")]
        if failures:
            failed = [
                MenuItem(shorten(f"{failure['package']}: {failure.get('message') or 'failed'}"))
                for failure in failures
            ]
            count = len(failures)
            items.append(
                MenuItem(
                    f"{count} package check{'s' if count != 1 else ''} failed",
                    children=failed,
                )
            )
        notes = self.state.get("maintainers") or []
        if notes:
            count = len(notes)
            items.append(
                MenuItem(
                    f"{count} note{'s' if count != 1 else ''} on the AUR's maintainers",
                    children=[self.maintainers_item(note) for note in notes],
                )
            )
        upstream = self.upstream_notes()
        if upstream:
            count = len(upstream)
            items.append(
                MenuItem(
                    f"{count} note{'s' if count != 1 else ''} on upstream fixes",
                    children=[self.upstream_item(note) for note in upstream],
                )
            )
        watched = self.watch_notes()
        if watched:
            count = len(watched)
            items.append(
                MenuItem(
                    f"{count} awaited change{'s' if count != 1 else ''} come",
                    children=[self.upstream_item(note) for note in watched],
                )
            )
        aur = self.aur_notes()
        if aur:
            count = len(aur)
            items.append(
                MenuItem(
                    f"{count} AUR package{'s' if count != 1 else ''} to look at",
                    children=[self.upstream_item(note, "the AUR's page") for note in aur],
                )
            )
        checks = []
        if self.repo:
            checks.append(MenuItem(f"System checked: {format_time(self.repo.get('checked'))}"))
        if self.state:
            checks.append(MenuItem(f"Upstream versions checked: {format_time(self.state.get('checked'))}"))
        checks += [
            MenuItem("Checking…" if self.checking else "Check now", self.on_check, enabled=not self.checking),
            MenuItem("Quit", self.quit),
        ]
        groups = [group for group in (outdated, repository, items) if group] or [[MenuItem(summary)]]
        separated = [item for group in groups for item in (*group, MenuItem(separator=True))]
        self.revision += 1
        self.root = MenuItem(children=[*separated, *checks])
        self.items = {}
        # New IDs for each revision, so a click in a menu that was open during a change does nothing
        # rather than hitting another item
        next_id = self.revision * 1000

        def number(item: MenuItem) -> None:
            nonlocal next_id
            for child in item.children:
                next_id += 1
                child.id = next_id
                self.items[next_id] = child
                number(child)

        number(self.root)
        self.emit(MENU_PATH, MENU, "LayoutUpdated", GLib.Variant("(ui)", (self.revision, 0)))

    def maintainers_item(self, note: dict[str, Any]) -> MenuItem:
        """A note on the AUR's maintainers, with the command that does what it asks,
        which can publish to the AUR: the terminal shows it and asks before running it."""
        label = shorten(f"{note['folder']}: {note['message']}")
        command = str(note.get("command") or "")
        if not command:
            return MenuItem(label, enabled=False)
        return MenuItem(
            label,
            children=self.command_items(command, self.state, confirm=True),
        )

    def upstream_item(self, note: dict[str, Any], page: str = "") -> MenuItem:
        """A note on an upstream pull request, of a watch or of aur-status, with its page (by its
        reference, or page) and dismissing it."""
        url = str(note.get("url", ""))
        return MenuItem(
            shorten(note_line(note)),
            children=[
                MenuItem(f"Open {page or note['reference']}", lambda: open_uri(url), enabled=bool(url)),
                MenuItem("Dismiss", lambda: self.dismiss(note)),
            ],
        )

    def upgrade_packages_item(self, updates: list[dict[str, Any]]) -> MenuItem:
        """Upgrading the checkout's outdated packages, which changes their files and commits nothing."""
        packages = list(dict.fromkeys(update["package"] for update in updates))
        command = f"./pkgkiln-dev upgrade {shlex.join(packages)}"
        return MenuItem("Upgrade the PKGBUILDs", children=self.command_items(command, self.state))

    def command_items(self, command: str, source: dict[str, Any], confirm: bool = False) -> list[MenuItem]:
        """What the menu offers for a command: running it in a terminal, and copying it."""
        name = shorten(command, 60)
        return [
            MenuItem(f"Run {name} in a terminal", lambda: self.run_in_terminal(command, source, confirm)),
            MenuItem(f"Copy {name}", lambda: self.copy_command(command, source)),
        ]

    def run_in_terminal(self, command: str, source: dict[str, Any], confirm: bool = False) -> None:
        """Run a command in a terminal, in the checkout of the check it's from (source); without a
        terminal, copy it instead."""
        checkout = source.get("checkout") or "."
        prefix = terminal()
        if prefix is None:
            if self.copy_command(command, source):
                self.say("No terminal found", "The command is in the clipboard instead")
            return
        subprocess.Popen(
            in_terminal(prefix, checkout, command, confirm),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    def on_prepare(self) -> None:
        """Start the build user's preparation (sync --prepare), a system service: polkit asks for it.
        Its summary says when it's done."""
        unit = f"pkgkiln-prepare@{self.repo.get('registry') or 'ours'}.service"
        process = Gio.Subprocess.new(
            ["systemctl", "start", "--no-block", unit], Gio.SubprocessFlags.STDERR_PIPE
        )

        def done(process: Gio.Subprocess, result: Gio.AsyncResult) -> None:
            _, _, problem = process.communicate_utf8_finish(result)
            if not process.get_successful():
                self.say("The preparation didn't start", (problem or "").strip())

        process.communicate_utf8_async(None, None, done)

    def say(self, title: str, body: str) -> None:
        """A notification about something asked for in the menu."""
        notification = Gio.Notification.new(title)
        notification.set_body(body)
        self.send_notification("answer", notification)

    def start(self, services: list[str]) -> list[str]:
        """Start checks, whose files say when they're done, and return what went wrong."""
        problems = []
        for service in services:
            # --no-block: they take a while
            result = subprocess.run(
                ["systemctl", "--user", "start", "--no-block", service],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode:
                problems.append(result.stderr.strip() or f"systemctl failed with {result.returncode}")
            else:
                self.checking = True
        return problems

    def on_check(self) -> None:
        # The update check of a checkout is pkgkiln-dev's (tray install there), the repository's status
        # everyone's
        problems = self.start([STATUS_SERVICE, SERVICE])
        if not self.checking:
            self.state["error"] = "; ".join(problems)
        self.update()

    def copy_command(self, command: str, source: dict[str, Any]) -> bool:
        """Copy a command, run in the checkout of the check it's from (source); whether it worked."""
        problem = copy_to_clipboard(f"cd {shlex.quote(source.get('checkout') or '.')} && {command}")
        if problem:
            self.say("Couldn't copy the command", problem)
        return problem is None


def run() -> int:
    """Run the tray icon until it quits (tray remove does that over D-Bus)."""
    return int(Tray().run([sys.argv[0]]))
