"""Standalone libadwaita window showing a plugin's settings.

[`core.settings_dialog`][core.settings_dialog] starts it in its own process and
writes it one JSON message per line: the window's title, a description, the
controls as they are now and, optionally, the labels of a `button` and a
`cancel` button, which both close the window in place of the usual close
button; or `{"picture": ...}`, a base64 JPEG image to show above the controls;
or `{"notice": ...}`, a text to show in the picture's place; or `{"present":
true}`, to come to the front. Started with `--picture`, it keeps room for the
picture from the start: a frame with a spinner and the message's `waiting`
text, in which the first picture then fades in. Once showing, the window writes
back `{"ready": true}`, then a line `{"key": ..., "value": ...}` for each
change the user makes, a choice's value being the position of the option
picked, and a switch's true or false, and `{"cancelled": true}` if the cancel
button closed it. It quits when told to, when closed, or when EasySpeak is
gone.

Everything GUI is imported inside [`main`][core.settings_window.main], so the
module stays importable without PyGObject or a display. Like the About dialog it
runs in the system's Python, which can be as old as 3.10; `just
check-system-python` keeps it loading there.
"""

import base64
import contextlib
import json
import math
import sys

APP_ID = "io.github.ctsdownloads.EasySpeak.Settings"
PICTURE_SIZE = 320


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
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk

    app = Adw.Application.new(APP_ID, Gio.ApplicationFlags.NON_UNIQUE)
    state = {}

    def build(message):
        window = state["window"]
        window.set_title(message.get("title", ""))
        button = message.get("button", "")
        state["button"].set_label(button)
        state["button"].set_visible(bool(button))
        cancel = message.get("cancel", "")
        state["cancel"].set_label(cancel)
        state["cancel"].set_visible(bool(cancel))
        state["header"].set_show_end_title_buttons(not (button or cancel))
        state["waiting_text"].set_label(message.get("waiting", ""))
        group = Adw.PreferencesGroup.new()
        group.set_description(message.get("description", ""))
        for control in message.get("controls", []):
            group.add(row(control))
        page = Adw.PreferencesPage.new()
        page.add(group)
        state["box"].remove(state["page"])
        state["box"].append(page)
        state["page"] = page

    def show(picture):
        data = GLib.Bytes.new(base64.b64decode(picture, validate=True))
        state["picture"].set_from_paintable(Gdk.Texture.new_from_bytes(data))
        state["frame"].set_visible_child(state["picture"])
        state["frame"].set_visible(True)
        state["notice"].set_visible(False)

    def notify(text):
        state["notice_text"].set_label(text)
        state["notice"].set_visible(True)
        state["frame"].set_visible(False)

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
        if "active" in control:
            return switch_row(control)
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

    def switch_row(control):
        key, note_off = control["key"], control.get("note_off", "")
        action = Adw.ActionRow.new()
        action.set_title(control["label"])
        toggle = Gtk.Switch.new()
        toggle.set_valign(Gtk.Align.CENTER)
        toggle.set_active(control["active"])
        action.set_subtitle("" if control["active"] else note_off)

        def toggled(button, _param):
            action.set_subtitle("" if button.get_active() else note_off)
            report(key, button.get_active())

        toggle.connect("notify::active", toggled)
        action.add_suffix(toggle)
        action.set_activatable_widget(toggle)
        return action

    def read(channel, condition):
        line = channel.readline() if condition & GLib.IOCondition.IN else ""
        if not line:
            app.quit()
            return False
        with contextlib.suppress(ValueError, KeyError, TypeError, GLib.Error):
            message = json.loads(line)
            if "present" in message:
                state["window"].present()
            elif "picture" in message:
                show(message["picture"])
            elif "notice" in message:
                notify(message["notice"])
            else:
                build(message)
        return True

    def activate(app):
        window = Adw.ApplicationWindow.new(app)
        window.set_default_size(480, -1)
        box = Gtk.Box.new(Gtk.Orientation.VERTICAL, 0)
        header = Adw.HeaderBar.new()
        button = Gtk.Button.new()
        button.add_css_class("suggested-action")
        button.set_visible(False)
        button.connect("clicked", lambda _b: app.quit())
        header.pack_end(button)
        cancel = Gtk.Button.new()
        cancel.set_visible(False)

        def cancelled(_button):
            send({"cancelled": True})
            app.quit()

        cancel.connect("clicked", cancelled)
        header.pack_start(cancel)
        box.append(header)
        frame = Gtk.Stack.new()
        frame.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        frame.set_transition_duration(300)
        frame.set_size_request(PICTURE_SIZE, PICTURE_SIZE)
        frame.set_halign(Gtk.Align.CENTER)
        frame.set_margin_top(12)
        frame.set_overflow(Gtk.Overflow.HIDDEN)
        frame.add_css_class("card")
        frame.set_visible("--picture" in sys.argv)
        box.append(frame)
        waiting = Gtk.Box.new(Gtk.Orientation.VERTICAL, 12)
        spinner = Adw.Spinner.new() if hasattr(Adw, "Spinner") else Gtk.Spinner()
        spinner.set_size_request(48, 48)
        spinner.set_vexpand(True)
        spinner.set_valign(Gtk.Align.END)
        if isinstance(spinner, Gtk.Spinner):
            spinner.start()
        waiting.append(spinner)
        waiting_text = Gtk.Label.new("")
        waiting_text.set_vexpand(True)
        waiting_text.set_valign(Gtk.Align.START)
        waiting_text.add_css_class("dim-label")
        waiting.append(waiting_text)
        frame.add_child(waiting)
        picture = Gtk.Image.new()
        picture.set_pixel_size(PICTURE_SIZE)
        frame.add_child(picture)
        notice = Gtk.Box.new(Gtk.Orientation.VERTICAL, 12)
        notice.set_size_request(-1, PICTURE_SIZE)
        notice.set_valign(Gtk.Align.CENTER)
        notice.set_margin_top(12)
        notice.set_margin_start(24)
        notice.set_margin_end(24)
        notice.set_visible(False)
        icon = Gtk.Image.new_from_icon_name("camera-disabled-symbolic")
        icon.set_pixel_size(64)
        icon.set_vexpand(True)
        icon.set_valign(Gtk.Align.END)
        notice.append(icon)
        notice_text = Gtk.Label.new("")
        notice_text.set_wrap(True)
        notice_text.set_justify(Gtk.Justification.CENTER)
        notice_text.set_vexpand(True)
        notice_text.set_valign(Gtk.Align.START)
        notice_text.add_css_class("title-4")
        notice.append(notice_text)
        box.append(notice)
        page = Adw.PreferencesPage.new()
        box.append(page)
        window.set_content(box)
        state.update(
            window=window,
            box=box,
            page=page,
            header=header,
            button=button,
            cancel=cancel,
            frame=frame,
            picture=picture,
            notice=notice,
            notice_text=notice_text,
            waiting_text=waiting_text,
        )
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
