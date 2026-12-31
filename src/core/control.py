"""The one-shot control file through which EasySpeak is handed commands.

The tray menu (the GNOME Shell extension or the StatusNotifierItem helper) and a
second launch of EasySpeak write a single command into it; the running daemon's
[`Tray`][core.tray.Tray] reads and deletes it. Only the standard library is used
here, so a second launch can write its request without loading the speech stack.

Next to it the daemon lists the plugins' settings windows, which the Settings and
the tray menu offer to open.
"""

import json
from pathlib import Path

# Shared with the extension's ScreenshotManager, which creates ~/.cache/easyspeak.
CONTROL_FILE = Path.home() / ".cache" / "easyspeak" / "control"

# Menu commands the extension writes into the control file for the daemon.
COMMAND_QUIT = "quit"
COMMAND_MUTE = "mute"
COMMAND_UNMUTE = "unmute"
COMMAND_HELP = "help"  # open the documentation page in the default browser
COMMAND_ABOUT = "about"  # open the libadwaita About dialog
# Written by a second launch of EasySpeak (see core.instance), with or without -v.
COMMAND_PRESENT = "present"
COMMAND_PRESENT_VERBOSE = "present verbose"
# Written by the Settings or the tray menu: "settings <plugin>" opens that plugin's
# settings window.
COMMAND_SETTINGS = "settings"

# The settings windows the Settings and the tray menu offer, as the daemon found
# them when it started.
SETTINGS_PAGES = CONTROL_FILE.with_name("settings-pages.json")


def write_settings_pages(pages, file=None):
    """Offer `pages` in the Settings and the tray menu.

    Each page is a dict: its `label`, and the `command` that opens it.
    """
    file = file or SETTINGS_PAGES
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(pages, ensure_ascii=False), encoding="utf-8")


def read_settings_pages(file=None):
    """The pages [`write_settings_pages`][core.control.write_settings_pages] wrote.

    Empty when there are none yet or the file can't be read.
    """
    try:
        pages = json.loads((file or SETTINGS_PAGES).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(pages, list):
        return []
    return [
        page
        for page in pages
        if isinstance(page, dict)
        and isinstance(page.get("command"), str)
        and isinstance(page.get("label"), str)
    ]
