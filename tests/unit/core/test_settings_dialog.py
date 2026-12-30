"""Tests for the settings window's daemon side (core.settings_dialog)."""

import json
import sys
import time
from unittest.mock import Mock

import pytest
from easyspeak.core import settings_dialog
from easyspeak.core.settings_dialog import SettingsDialog, choice, slider

# Stands in for the window: reports what it was shown, then the user's change.
WINDOW = """
import json, sys
shown = json.loads(sys.stdin.readline())
print(json.dumps({"ready": True}), flush=True)
print(json.dumps({"shown": shown}), flush=True)
print("not a message", flush=True)
print(json.dumps({"key": "speed", "value": 2.5}), flush=True)
for line in sys.stdin:
    message = json.loads(line)
    print(json.dumps({"key": "update", "value": message.get("controls", message)}), flush=True)
"""


@pytest.fixture
def window(tmp_path, monkeypatch):
    """Make the settings window a script that plays the user."""
    script = tmp_path / "window.py"
    script.write_text(WINDOW)
    monkeypatch.setattr(settings_dialog, "WINDOW_HELPER", str(script))
    monkeypatch.setenv("EASYSPEAK_ATSPI_PYTHON", sys.executable)
    return script


def wait_for(changes, count):
    deadline = time.monotonic() + 5
    while len(changes) < count and time.monotonic() < deadline:
        time.sleep(0.01)


def test_the_window_shows_the_controls_and_reports_changes(window):
    """What the user changes in the window reaches the plugin."""
    changes = []
    dialog = SettingsDialog("Head tracking", lambda *c: changes.append(c), "Say it")
    controls = [choice("camera", "Camera", ["1. Webcam"], 0)]

    assert dialog.open(controls) is True
    wait_for(changes, 1)

    assert changes == [("speed", 2.5)]
    assert dialog.is_open()
    dialog.close()


def test_a_change_made_by_voice_is_shown(window):
    changes = []
    dialog = SettingsDialog("Head tracking", lambda *c: changes.append(c))
    dialog.open([])
    wait_for(changes, 1)

    dialog.update([slider("speed", "Cursor speed", 0.1, 10, 4.0)])
    wait_for(changes, 2)

    assert changes[1] == ("update", [slider("speed", "Cursor speed", 0.1, 10, 4.0)])
    dialog.close()


def test_opening_an_open_window_updates_it(window):
    changes = []
    dialog = SettingsDialog("Head tracking", lambda *c: changes.append(c))
    dialog.open([])
    wait_for(changes, 1)

    assert dialog.open([choice("camera", "Camera", ["1. Webcam"], 0)]) is True
    wait_for(changes, 2)

    assert changes[1][0] == "update"
    dialog.close()


def test_a_window_with_room_for_a_picture(tmp_path, monkeypatch):
    """The window is told to keep the room before it first draws itself."""
    script = tmp_path / "window.py"
    script.write_text(
        "import json, sys\n"
        "sys.stdin.readline()\n"
        'print(json.dumps({"ready": True}), flush=True)\n'
        'print(json.dumps({"key": "argv", "value": sys.argv[1:]}), flush=True)\n'
        "sys.stdin.readline()\n"
    )
    monkeypatch.setattr(settings_dialog, "WINDOW_HELPER", str(script))
    monkeypatch.setenv("EASYSPEAK_ATSPI_PYTHON", sys.executable)
    changes = []
    dialog = SettingsDialog("Head tracking", lambda *c: changes.append(c), picture=True)

    dialog.open([])
    wait_for(changes, 1)

    assert changes == [("argv", ["--picture"])]
    dialog.close()


def test_closing_the_window(window):
    dialog = SettingsDialog("Head tracking", lambda *c: None)
    dialog.open([])

    assert dialog.close() is True
    assert dialog.is_open() is False
    assert dialog.close() is False


def test_a_window_that_cannot_open(tmp_path, monkeypatch, readlog):
    """Without GTK the window quits at once, and the plugin hears about it."""
    script = tmp_path / "window.py"
    script.write_text("raise SystemExit(1)\n")
    monkeypatch.setattr(settings_dialog, "WINDOW_HELPER", str(script))
    monkeypatch.setenv("EASYSPEAK_ATSPI_PYTHON", sys.executable)

    assert SettingsDialog("Head tracking", lambda *c: None).open([]) is False
    assert "couldn't open (exit code 1)" in readlog().out


def test_a_window_that_fails_after_a_while(tmp_path, monkeypatch, readlog):
    """A slow start that ends in a crash doesn't count as showing."""
    script = tmp_path / "window.py"
    script.write_text("import time\ntime.sleep(0.3)\nraise SystemExit(1)\n")
    monkeypatch.setattr(settings_dialog, "WINDOW_HELPER", str(script))
    monkeypatch.setenv("EASYSPEAK_ATSPI_PYTHON", sys.executable)

    assert SettingsDialog("Head tracking", lambda *c: None).open([]) is False
    assert "couldn't open (exit code 1)" in readlog().out


def test_a_window_that_never_shows(tmp_path, monkeypatch, readlog):
    """One that hangs instead of showing is stopped and reported."""
    script = tmp_path / "window.py"
    script.write_text("import time\ntime.sleep(30)\n")
    monkeypatch.setattr(settings_dialog, "WINDOW_HELPER", str(script))
    monkeypatch.setattr(settings_dialog, "STARTUP_TIMEOUT", 0.2)
    monkeypatch.setenv("EASYSPEAK_ATSPI_PYTHON", sys.executable)
    dialog = SettingsDialog("Head tracking", lambda *c: None)

    assert dialog.open([]) is False
    assert "couldn't open" in readlog().out
    assert dialog.is_open() is False


def test_a_missing_python(monkeypatch, readlog):
    monkeypatch.setenv("EASYSPEAK_ATSPI_PYTHON", "/nonexistent/python3")

    assert SettingsDialog("Head tracking", lambda *c: None).open([]) is False
    assert "Couldn't open the settings window" in readlog().out


def test_updating_a_closed_window_does_nothing():
    SettingsDialog("Head tracking", lambda *c: None).update([])


def test_a_window_gone_before_an_update():
    """A window closed by the user may not have been noticed yet."""
    dialog = SettingsDialog("Head tracking", lambda *c: None)
    dialog._window = Mock(**{"poll.return_value": None})
    dialog._window.stdin.write.side_effect = BrokenPipeError

    dialog.update([])


def test_a_plugin_failing_on_a_change_keeps_the_window(window, readlog):
    changes = []

    def fail(key, value):
        changes.append(key)
        raise ValueError(key)

    dialog = SettingsDialog("Head tracking", fail)
    dialog.open([])
    wait_for(changes, 1)
    time.sleep(0.1)

    assert "Couldn't apply the setting speed" in readlog().out
    assert dialog.is_open()
    dialog.close()


def test_controls_are_plain_data():
    """They go to the window as JSON."""
    controls = [choice("camera", "Camera", ["1. A"], 0), slider("s", "S", 1, 2, 1.5)]

    assert json.loads(json.dumps(controls)) == controls


def test_a_picture_and_a_notice_reach_the_window(window):
    changes = []
    dialog = SettingsDialog("Head tracking", lambda *c: changes.append(c))
    dialog.open([])
    wait_for(changes, 1)

    dialog.show_picture(b"jpeg")
    dialog.show_notice("No camera")
    wait_for(changes, 3)

    assert changes[1:] == [
        ("update", {"picture": "anBlZw=="}),
        ("update", {"notice": "No camera"}),
    ]
    dialog.close()


def test_a_picture_for_a_closed_window_is_dropped():
    SettingsDialog("Head tracking", lambda *c: None).show_picture(b"jpeg")
