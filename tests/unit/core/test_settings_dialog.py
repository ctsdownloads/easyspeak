"""Tests for the settings window's daemon side (core.settings_dialog)."""

import json
import sys
import time
from unittest.mock import Mock

import pytest
from easyspeak.core import settings_dialog, settings_window
from easyspeak.core.settings_dialog import SettingsDialog, choice, slider, switch

real_focus_window = settings_dialog.focus_window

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


@pytest.fixture(autouse=True)
def raised(monkeypatch):
    """Keep tests from raising real windows; collect what they asked to raise."""
    raised = []
    monkeypatch.setattr(
        settings_dialog, "focus_window", lambda app_id: raised.append(app_id) or True
    )
    return raised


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


def test_opening_an_open_window_brings_it_forward(window, raised):
    """Asked for from the Settings while open, e.g. behind them, it comes to the front."""
    dialog = SettingsDialog("Head tracking", lambda *c: None)
    dialog.open([])

    dialog.open([])

    assert raised == [settings_window.APP_ID]
    dialog.close()


def test_the_window_brings_itself_forward_where_the_shell_cant(monkeypatch):
    monkeypatch.setattr(settings_dialog, "focus_window", lambda app_id: False)
    dialog = SettingsDialog("Head tracking", lambda *c: None)
    sent = []
    monkeypatch.setattr(dialog, "_send", sent.append)

    dialog.bring_forward()

    assert sent == [{"present": True}]


@pytest.mark.parametrize(
    ("outcome", "focused"),
    [
        (Mock(returncode=0, stdout="(true,)\n"), True),
        (Mock(returncode=0, stdout="(false,)\n"), False),
        (Mock(returncode=1, stdout=""), False),
        (FileNotFoundError("gdbus"), False),
    ],
)
def test_focusing_a_window_through_the_extension(outcome, focused, monkeypatch):
    monkeypatch.setattr(settings_dialog, "on_gnome", lambda: True)
    run = (
        Mock(side_effect=[outcome])
        if isinstance(outcome, Exception)
        else Mock(return_value=outcome)
    )
    monkeypatch.setattr(settings_dialog.subprocess, "run", run)

    assert real_focus_window("io.example.App") is focused
    assert run.call_args.args[0][-2:] == [
        "org.easyspeak.Desktop.FocusWindow",
        "io.example.App",
    ]


def test_the_extension_isnt_asked_outside_gnome(monkeypatch):
    """Elsewhere, e.g. on KDE Plasma, the window brings itself forward."""
    monkeypatch.setattr(settings_dialog, "on_gnome", lambda: False)
    run = Mock()
    monkeypatch.setattr(settings_dialog.subprocess, "run", run)

    assert real_focus_window("io.example.App") is False
    run.assert_not_called()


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
    dialog = SettingsDialog(
        "Head tracking", lambda *c: changes.append(c), picture="Starting camera…"
    )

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


def test_a_switch_carries_its_note_for_when_it_is_off():
    assert switch("always", "Always", value=False, note_off="Turn it on later") == {
        "key": "always",
        "label": "Always",
        "active": False,
        "note_off": "Turn it on later",
    }


def test_the_window_gets_the_button_that_closes_it(monkeypatch):
    dialog = SettingsDialog("Head tracking", lambda *c: None)
    sent = []
    monkeypatch.setattr(dialog, "_send", sent.append)

    dialog.update([])
    dialog.button = "Start tracking"
    dialog.update([])

    assert [message["button"] for message in sent] == ["", "Start tracking"]


def test_the_window_gets_the_cancel_button(monkeypatch):
    dialog = SettingsDialog("Head tracking", lambda *c: None)
    sent = []
    monkeypatch.setattr(dialog, "_send", sent.append)
    dialog.cancel = "Cancel"

    dialog.update([])

    assert sent[0]["cancel"] == "Cancel"


def test_the_window_tells_the_picture_is_on_its_way(monkeypatch):
    dialog = SettingsDialog(
        "Head tracking", lambda *c: None, picture="Starting camera…"
    )
    sent = []
    monkeypatch.setattr(dialog, "_send", sent.append)

    dialog.update([])

    assert sent[0]["waiting"] == "Starting camera…"


CANCELLING = """
import json, sys
sys.stdin.readline()
print(json.dumps({"ready": True}), flush=True)
print(json.dumps({"cancelled": True}), flush=True)
"""


@pytest.mark.parametrize("fails", [False, True])
def test_the_cancel_button_reaches_the_plugin(fails, tmp_path, monkeypatch, readlog):
    script = tmp_path / "window.py"
    script.write_text(CANCELLING)
    monkeypatch.setattr(settings_dialog, "WINDOW_HELPER", str(script))
    monkeypatch.setenv("EASYSPEAK_ATSPI_PYTHON", sys.executable)
    cancelled = Mock(side_effect=RuntimeError if fails else None)
    dialog = SettingsDialog("Head tracking", lambda *c: None, on_cancel=cancelled)

    dialog.open([])
    deadline = time.monotonic() + 5
    while dialog.is_open() and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.1)

    cancelled.assert_called_once_with()
    assert ("Couldn't cancel" in readlog().out) is fails


def test_a_cancel_nobody_listens_for(tmp_path, monkeypatch):
    script = tmp_path / "window.py"
    script.write_text(CANCELLING)
    monkeypatch.setattr(settings_dialog, "WINDOW_HELPER", str(script))
    monkeypatch.setenv("EASYSPEAK_ATSPI_PYTHON", sys.executable)
    dialog = SettingsDialog("Head tracking", lambda *c: None)

    assert dialog.open([]) is True
