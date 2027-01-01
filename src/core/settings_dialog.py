"""A window a plugin shows its settings in, kept in step with the voice commands.

The window is drawn by [`core.settings_window`][core.settings_window] in its
own process, for the same reasons as the About dialog. A plugin describes its
controls, a choice from a list, a number on a slider or a switch, and gets told of every
change the user makes in the window; changes made by voice it sends with
`update`, so the window always shows what is in effect. A picture above the
controls, such as a camera's view, it sends with `show_picture`, and a notice
in its place, such as what's wrong with the camera, with `show_notice`. Storing
the values is up to the plugin, through [`core.settings`][core.settings].
"""

import base64
import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

from .settings_window import APP_ID
from .tray import on_gnome

logger = logging.getLogger(__name__)

WINDOW_HELPER = str(Path(__file__).with_name("settings_window.py"))
STARTUP_TIMEOUT = 10.0


def choice(key, label, options, value):
    """A control to pick one of `options`, by its position in the list."""
    return {"key": key, "label": label, "options": options, "value": value}


def slider(key, label, low, high, value):
    """A control to set a number from `low` to `high`, in even ratios."""
    return {"key": key, "label": label, "min": low, "max": high, "value": value}


def switch(key, label, value, note_off=""):
    """A control to turn something on or off; `note_off` is shown while it's off."""
    return {"key": key, "label": label, "active": value, "note_off": note_off}


def focus_window(app_id):
    """Have the EasySpeak extension raise the window of `app_id`; False if it can't.

    The extension runs only in GNOME Shell, so elsewhere it isn't asked.
    """
    if not on_gnome():
        return False
    call = [
        "gdbus",
        "call",
        "--session",
        "--dest",
        "org.gnome.Shell",
        "--object-path",
        "/org/easyspeak/Desktop",
        "--method",
        "org.easyspeak.Desktop.FocusWindow",
        app_id,
    ]
    try:
        result = subprocess.run(call, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and "true" in result.stdout


class SettingsDialog:
    """A settings window titled `title`; `on_change(key, value)` hears its changes.

    `description` is shown above the controls, e.g. to name the voice commands.
    `button` and `cancel`, if set, label buttons in the title bar that close the
    window, in place of the usual close button; `on_cancel()` hears that the
    cancel button closed it. Changing these shows with the next `open` or
    `update`.
    With `picture`, a text such as "Starting camera…", the window keeps room
    above them for `show_picture` and shows the text there, with a spinner,
    until the first picture comes. The controls thus stay in view, and it's
    clear the picture is on its way.
    """

    def __init__(self, title, on_change, description="", *, picture="", on_cancel=None):
        """Prepare the window, which opens only when asked to."""
        self.title = title
        self.on_change = on_change
        self.on_cancel = on_cancel
        self.description = description
        self.button = ""
        self.cancel = ""
        self.picture = picture
        self._window = None
        self._writing = threading.Lock()

    def is_open(self):
        """Whether the window is showing."""
        return self._window is not None and self._window.poll() is None

    def open(self, controls):
        """Show the window with `controls`; False if it can't be shown.

        The window needs GTK 4 and libadwaita, found in the Python the About
        dialog uses too. It tells when it's showing; one that quits instead, or
        stays silent for `STARTUP_TIMEOUT` seconds, is reported, so the plugin
        can tell the user.
        """
        if self.is_open():
            self.update(controls)
            self.bring_forward()
            return True
        python = os.environ.get("EASYSPEAK_ATSPI_PYTHON", sys.executable)
        try:
            window = subprocess.Popen(
                [python, WINDOW_HELPER, *(["--picture"] if self.picture else [])],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
        except OSError:
            logger.warning("Couldn't open the settings window.", exc_info=True)
            return False
        self._window = window
        shown = threading.Event()
        threading.Thread(target=self._listen, args=(window, shown), daemon=True).start()
        self.update(controls)
        if shown.wait(STARTUP_TIMEOUT) and window.poll() is None:
            return True
        window.terminate()
        logger.warning(
            "The settings window couldn't open (exit code %s).", window.wait()
        )
        self._window = None
        return False

    def bring_forward(self):
        """Raise the window above the others, e.g. when asked for while open.

        GNOME lets only its Shell raise a window, which the EasySpeak extension
        does; elsewhere, the window asks the desktop itself.
        """
        if not focus_window(APP_ID):
            self._send({"present": True})

    def update(self, controls):
        """Show `controls` as they are now, e.g. after a change made by voice."""
        self._send(
            {
                "title": self.title,
                "description": self.description,
                "controls": controls,
                "button": self.button,
                "cancel": self.cancel,
                "waiting": self.picture,
            }
        )

    def show_picture(self, jpeg):
        """Show the JPEG image `jpeg` above the controls, e.g. a camera's view."""
        self._send({"picture": base64.b64encode(jpeg).decode("ascii")})

    def show_notice(self, text):
        """Show `text` where the picture goes, until the next picture."""
        self._send({"notice": text})

    def _send(self, message):
        """Write `message` to the window, if it's showing, as one whole line.

        Plugins send from more than one thread, e.g. pictures from a camera loop
        and controls after a voice command.
        """
        window = self._window
        if window is None or window.poll() is not None:
            return
        try:
            with self._writing:
                window.stdin.write(json.dumps(message) + "\n")
                window.stdin.flush()
        except OSError:
            logger.debug("The settings window is gone.")

    def close(self):
        """Close the window; False if it wasn't showing."""
        if not self.is_open():
            return False
        self._window.terminate()
        self._window = None
        return True

    def _cancelled(self):
        """Tell the plugin that the cancel button closed the window."""
        if self.on_cancel is None:
            return
        try:
            self.on_cancel()
        except Exception:
            logger.exception("Couldn't cancel from the settings window")

    def _listen(self, window, shown):
        """Pass each change the user makes in `window` on, until it closes.

        `shown` is set once the window is showing, or once it's gone.
        """
        for line in window.stdout:
            try:
                change = json.loads(line)
                if change == {"ready": True}:
                    shown.set()
                    continue
                if change == {"cancelled": True}:
                    self._cancelled()
                    continue
                key, value = change["key"], change["value"]
            except (ValueError, KeyError, TypeError):
                logger.debug("Ignoring a message from the settings window: %r", line)
                continue
            try:
                self.on_change(key, value)
            except Exception:
                logger.exception("Couldn't apply the setting %s", key)
        window.wait()
        shown.set()
