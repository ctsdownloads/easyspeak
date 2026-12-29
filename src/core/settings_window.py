"""Standalone libadwaita window showing a plugin's settings.

[`core.settings_dialog`][core.settings_dialog] starts it in its own process and
writes it one JSON message per line: the window's title, a description and the
controls as they are now. Once showing, the window writes back
`{"ready": true}`, then a line `{"key": ..., "value": ...}` for each change the
user makes, a choice's value being the position of the option picked. It quits
when told to, when closed, or when EasySpeak is gone.

Everything GUI is imported inside [`main`][core.settings_window.main], so the
module stays importable without PyGObject or a display. Like the About dialog it
runs in the system's Python, which can be as old as 3.10; `just
check-system-python` keeps it loading there.
"""

import contextlib
import json
import math
import sys

APP_ID = "io.github.ctsdownloads.EasySpeak.Settings"


def slider_position(value, low, high):
    """Where `value` sits on a slider from `low` to `high`, from 0 to 1.

    The scale is logarithmic, so doubling a value moves the slider equally far
    wherever it is.
    """
    value = min(high, max(low, value))
    return math.log(value / low) / math.log(high / low)


def slider_value(position, low, high):
    """The value at `position`, from 0 to 1, on a slider from `low` to `high`."""
    return round(low * (high / low) ** position, 3)


def send(message, out=sys.stdout):
    """Write `message` to EasySpeak as one line of JSON."""
    out.write(json.dumps(message) + "\n")
    out.flush()


def report(key, value, out=sys.stdout):
    """Tell EasySpeak the user changed `key` to `value`."""
    send({"key": key, "value": value}, out)


def main():  # pragma: no cover - needs libadwaita and a display; run live
    """Show the window and keep it in step with EasySpeak until it closes."""
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, GLib, Gtk

    app = Adw.Application.new(APP_ID, Gio.ApplicationFlags.NON_UNIQUE)
    state = {}

    def build(message):
        window = state["window"]
        window.set_title(message.get("title", ""))
        group = Adw.PreferencesGroup.new()
        group.set_description(message.get("description", ""))
        for control in message.get("controls", []):
            group.add(row(control))
        page = Adw.PreferencesPage.new()
        page.add(group)
        state["box"].remove(state["page"])
        state["box"].append(page)
        state["page"] = page

    def row(control):
        key = control["key"]
        if "options" in control:
            combo = Adw.ComboRow.new()
            combo.set_title(control["label"])
            combo.set_model(Gtk.StringList.new(control["options"]))
            combo.set_selected(control["value"])
            combo.connect(
                "notify::selected", lambda r, _p: report(key, r.get_selected())
            )
            return combo
        low, high = control["min"], control["max"]
        action = Adw.ActionRow.new()
        action.set_title(control["label"])
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 0.01)
        scale.set_hexpand(True)
        scale.set_draw_value(False)
        scale.set_value(slider_position(control["value"], low, high))
        scale.connect(
            "value-changed",
            lambda s: report(key, slider_value(s.get_value(), low, high)),
        )
        action.add_suffix(scale)
        return action

    def read(channel, condition):
        line = channel.readline() if condition & GLib.IOCondition.IN else ""
        if not line:
            app.quit()
            return False
        with contextlib.suppress(ValueError, KeyError, TypeError):
            build(json.loads(line))
        return True

    def activate(app):
        window = Adw.ApplicationWindow.new(app)
        window.set_default_size(480, -1)
        box = Gtk.Box.new(Gtk.Orientation.VERTICAL, 0)
        box.append(Adw.HeaderBar.new())
        page = Adw.PreferencesPage.new()
        box.append(page)
        window.set_content(box)
        state.update(window=window, box=box, page=page)
        channel = GLib.IOChannel.unix_new(sys.stdin.fileno())
        GLib.io_add_watch(
            channel,
            GLib.PRIORITY_DEFAULT,
            GLib.IOCondition.IN | GLib.IOCondition.HUP,
            read,
        )
        window.present()
        send({"ready": True})

    app.connect("activate", activate)
    return app.run(None)


if __name__ == "__main__":
    main()
