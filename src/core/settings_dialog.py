"""A window a plugin shows its settings in, kept in step with the voice commands.

The window is drawn by [`core.settings_window`][core.settings_window] in its
own process, for the same reasons as the About dialog. A plugin describes its
controls, a choice from a list or a number on a slider, and gets told of every
change the user makes in the window; changes made by voice it sends with
`update`, so the window always shows what is in effect. Storing the values is
up to the plugin, through [`core.settings`][core.settings].
"""

import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

WINDOW_HELPER = str(Path(__file__).with_name("settings_window.py"))
STARTUP_TIMEOUT = 10.0


def choice(key, label, options, value):
    """A control to pick one of `options`, by its position in the list."""
    return {"key": key, "label": label, "options": options, "value": value}


def slider(key, label, low, high, value):
    """A control to set a number from `low` to `high`, in even ratios."""
    return {"key": key, "label": label, "min": low, "max": high, "value": value}


class SettingsDialog:
    """A settings window titled `title`; `on_change(key, value)` hears its changes.

    `description` is shown above the controls, e.g. to name the voice commands.
    """

    def __init__(self, title, on_change, description=""):
        """Prepare the window, which opens only when asked to."""
        self.title = title
        self.on_change = on_change
        self.description = description
        self._window = None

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
            return True
        python = os.environ.get("EASYSPEAK_ATSPI_PYTHON", sys.executable)
        try:
            window = subprocess.Popen(
                [python, WINDOW_HELPER],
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

    def update(self, controls):
        """Show `controls` as they are now, e.g. after a change made by voice."""
        if not self.is_open():
            return
        message = {
            "title": self.title,
            "description": self.description,
            "controls": controls,
        }
        try:
            self._window.stdin.write(json.dumps(message) + "\n")
            self._window.stdin.flush()
        except OSError:
            logger.debug("The settings window is gone.")

    def close(self):
        """Close the window; False if it wasn't showing."""
        if not self.is_open():
            return False
        self._window.terminate()
        self._window = None
        return True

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
