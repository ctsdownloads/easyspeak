"""Tests for the headtrack plugin module."""

import importlib
import os
import shutil
import subprocess
import sys
import time
from unittest.mock import Mock, call, patch

import numpy as np
import pytest

headtrack = importlib.import_module("easyspeak.plugins.headtrack")
real_is_dark = headtrack.is_dark
real_dialog = headtrack.dialog


@pytest.fixture(autouse=True)
def no_cameras(tmp_path, monkeypatch):
    """Keep tests from seeing the cameras of the machine they run on."""
    monkeypatch.setattr(headtrack, "VIDEO_DEVICES", tmp_path / "no-cameras")
    monkeypatch.setattr(headtrack, "DEVICE_FILES", tmp_path / "no-devices")
    monkeypatch.delenv("EASYSPEAK_CAMERA", raising=False)


REAL_MONITORS = headtrack.monitors
DAMAGED = object()
REAL_DBUS_CALL = headtrack.dbus_call


@pytest.fixture(autouse=True)
def no_desktop_calls(monkeypatch):
    """Keep tests from moving the real cursor or showing popups on the desktop."""
    monkeypatch.setattr(headtrack, "dbus_call", Mock(return_value=True))


@pytest.fixture(autouse=True)
def one_screen(monkeypatch):
    """An extension that doesn't report the layout: the primary screen alone."""
    monkeypatch.setattr(headtrack, "monitors", lambda: None)
    monkeypatch.setattr(headtrack, "pointer_spans_screens", True)


@pytest.fixture(autouse=True)
def window(monkeypatch):
    """Stand in for the settings window, so no test opens a real one."""
    window = Mock(
        **{
            "open.return_value": True,
            "close.return_value": False,
            "is_open.return_value": False,
        }
    )
    monkeypatch.setattr(headtrack, "dialog", window)
    return window


@pytest.fixture(autouse=True)
def bright_pictures(monkeypatch):
    """The stand-in camera pictures aren't images; take them all as well lit."""
    monkeypatch.setattr(headtrack, "is_dark", lambda frame: False)


@pytest.fixture(autouse=True)
def reset_headtrack_state():
    """Reset headtrack plugin global state before and after each test."""
    # Reset to clean state before test
    headtrack.tracking_active = False
    headtrack.frozen = False
    headtrack.stop_event.clear()
    headtrack.preview_stop.clear()
    headtrack.preview_thread = None

    yield

    # Cleanup after test
    headtrack.tracking_active = False
    headtrack.frozen = False
    headtrack.stop_event.set()
    if headtrack.tracking_thread is not None:
        time.sleep(0.1)  # Give thread time to stop


@pytest.mark.parametrize(
    ("available", "tracked", "warms_up"),
    [(True, True, True), (True, False, False), (False, True, False)],
)
def test_setup(mock_core, monkeypatch, available, tracked, warms_up):
    """It stores the core, and warms tracking up where it works and was used."""
    monkeypatch.setattr(headtrack, "settings_available", lambda: available)
    monkeypatch.setattr(headtrack, "known_cameras", lambda: ["cam"] if tracked else [])
    thread = Mock()
    threads = Mock(return_value=thread)
    monkeypatch.setattr(headtrack.threading, "Thread", threads)

    headtrack.setup(mock_core)

    assert headtrack.core is mock_core
    assert thread.start.called is warms_up
    if warms_up:
        threads.assert_called_once_with(target=headtrack.warm_up, daemon=True)


@pytest.mark.parametrize("has_model", [True, False])
def test_warm_up_reads_the_libraries_and_the_model(tmp_path, has_model):
    """The helper runs in a Python of its own, which finds the libraries."""
    for library in ("cv2", "sixdrepnet"):
        (tmp_path / f"{library}.py").write_text("")
    model = tmp_path / "model.pth"
    model.write_bytes(b"weights")

    subprocess.run(
        [sys.executable, "-c", headtrack.WARM_UP, str(model) if has_model else ""],
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
        check=True,
    )


@pytest.mark.parametrize(
    "failure",
    [subprocess.CalledProcessError(1, "python"), OSError("no python")],
)
def test_warm_up_leaves_failures_for_tracking_to_report(monkeypatch, failure):
    """A library that fails to load is reported when tracking starts."""
    run = Mock(side_effect=failure)
    monkeypatch.setattr(headtrack.subprocess, "run", run)

    headtrack.warm_up()

    assert run.call_args.args[0][:2] == [sys.executable, "-c"]


@patch("subprocess.run", return_value=Mock(returncode=0, stdout="", stderr=""))
def test_host_run(mock_subprocess_run):
    """When host_run is called then it executes subprocess with capture_output and text."""
    cmd = ["test", "command"]

    result = headtrack.host_run(cmd)

    assert mock_subprocess_run.call_args.args[0] == cmd
    assert mock_subprocess_run.call_args.kwargs["capture_output"] is True
    assert mock_subprocess_run.call_args.kwargs["text"] is True
    assert result.returncode == 0


@pytest.mark.parametrize(
    ["method", "args", "expected_returncode", "expected_result"],
    [
        ("MoveTo", [100, 200], 0, True),
        ("Click", [100, 200], 0, True),
        ("DoubleClick", [100, 200], 0, True),
        ("RightClick", [100, 200], 0, True),
        ("MoveTo", [100, 200], 1, False),
    ],
)
@patch.object(headtrack, "host_run")
def test_dbus_call(mock_host_run, method, args, expected_returncode, expected_result):
    """When dbus_call is invoked then it constructs gdbus command and returns success status."""
    mock_host_run.return_value = Mock(returncode=expected_returncode)

    result = REAL_DBUS_CALL(method, *args)

    assert result == expected_result
    call_args = mock_host_run.call_args.args[0]
    assert call_args[0] == "gdbus"
    assert call_args[1] == "call"
    assert call_args[2] == "--session"
    assert call_args[3] == "--dest"
    assert call_args[4] == "org.gnome.Shell"
    assert call_args[5] == "--object-path"
    assert call_args[6] == "/org/easyspeak/Desktop"
    assert call_args[7] == "--method"
    assert call_args[8] == f"org.easyspeak.Desktop.{method}"
    assert call_args[9:] == [str(a) for a in args]


@pytest.mark.parametrize(
    ["stdout", "expected_size"],
    [
        ("(1920, 1080)\n", (1920, 1080)),
        ("(2560, 1440)\n", (2560, 1440)),
        ("(3840, 2160)\n", (3840, 2160)),
        ("invalid output", (1920, 1080)),
        ("", (1920, 1080)),
    ],
)
@patch.object(headtrack, "host_run")
def test_get_screen_size(mock_host_run, stdout, expected_size):
    """When get_screen_size is called then it parses screen dimensions from gdbus output."""
    mock_host_run.return_value = Mock(returncode=0, stdout=stdout)

    result = headtrack.get_screen_size()

    assert result == expected_size
    call_args = mock_host_run.call_args.args[0]
    assert call_args[0] == "gdbus"
    assert call_args[4] == "org.gnome.Shell"
    assert call_args[6] == "/org/easyspeak/Desktop"
    assert call_args[8] == "org.easyspeak.Desktop.GetScreenSize"


@patch.object(headtrack, "host_run", return_value=Mock(returncode=1, stdout=""))
def test_get_screen_size_with_failure(mock_host_run):
    """When get_screen_size fails then it returns default dimensions."""
    result = headtrack.get_screen_size()

    assert result == (1920, 1080)


def test_start_tracking_when_already_active():
    """When start_tracking is called while tracking is active then it returns failure."""
    headtrack.tracking_active = True

    success, msg = headtrack.start_tracking()

    assert success is False
    assert msg == "Already tracking"


def test_start_tracking_hands_back_why_it_failed():
    """When the thread gives up then the reason becomes start_tracking's message.

    So the foreground speaks it, after "Starting head tracking." and before
    listening, instead of the thread speaking out of order.
    """
    headtrack.tracking_active = False

    with patch.object(
        headtrack,
        "run_tracking",
        side_effect=lambda: headtrack.give_up("I couldn't open the webcam."),
    ):
        assert headtrack.start_tracking() == (False, "I couldn't open the webcam.")
    assert headtrack.tracking_active is False


def test_start_tracking_waits_for_an_earlier_attempt(monkeypatch):
    """When a timed-out attempt is still busy then no second one starts.

    The old thread would otherwise report into the new attempt, or keep running
    next to it.
    """
    busy = Mock()
    busy.is_alive.return_value = True
    monkeypatch.setattr(headtrack, "tracking_thread", busy)
    monkeypatch.setattr(headtrack, "tracking_active", False)
    headtrack.stop_event.set()

    assert headtrack.start_tracking() == (
        False,
        "Head tracking is still busy. Try again in a moment.",
    )
    busy.join.assert_called_once_with(timeout=1.0)
    assert headtrack.tracking_thread is busy
    assert headtrack.stop_event.is_set()


@patch.object(headtrack, "run_tracking")
def test_start_tracking_gives_up_on_a_thread_that_never_reports(
    mock_run_tracking, monkeypatch
):
    """When the thread neither runs nor fails in time then tracking counts as failed."""
    monkeypatch.setattr(headtrack, "STARTUP_TIMEOUT", 0.01)
    headtrack.tracking_active = False

    assert headtrack.start_tracking() == (
        False,
        "Sorry, head tracking couldn't start.",
    )
    assert headtrack.tracking_active is False
    assert headtrack.stop_event.is_set()


@patch.object(headtrack, "run_tracking", side_effect=headtrack.tracking_started.set)
def test_start_tracking_when_inactive(mock_run_tracking):
    """When start_tracking is called while inactive then it starts tracking thread."""
    headtrack.tracking_active = False
    headtrack.frozen = True

    success, msg = headtrack.start_tracking()

    assert success is True
    assert msg == "Tracking"
    assert headtrack.frozen is False
    assert headtrack.tracking_active is True
    assert headtrack.stop_event.is_set() is False
    assert headtrack.tracking_thread is not None
    assert headtrack.tracking_thread.daemon is True


def test_stop_tracking():
    """When stop_tracking is called then it signals thread to stop and sets tracking_active to False."""
    headtrack.tracking_active = True
    headtrack.stop_event.clear()

    success, msg = headtrack.stop_tracking()

    assert success is True
    assert msg == "Stopped"
    assert headtrack.tracking_active is False
    assert headtrack.stop_event.is_set() is True


@patch.object(headtrack, "start_tracking", return_value=(True, "Tracking"))
@patch.object(headtrack, "stop_tracking", return_value=(True, "Stopped"))
def test_recalibrate_when_tracking(mock_stop, mock_start):
    """When recalibrate is called during tracking then it restarts tracking."""
    headtrack.tracking_active = True

    success, msg = headtrack.recalibrate()

    assert success is True
    assert msg == "Recalibrating"
    assert mock_stop.called
    assert mock_start.called


@patch.object(headtrack, "start_tracking", return_value=(False, "No webcam."))
@patch.object(headtrack, "stop_tracking")
def test_recalibrate_reports_a_failed_restart(mock_stop, mock_start, monkeypatch):
    """When tracking can't restart then the reason comes back, not "Recalibrating"."""
    monkeypatch.setattr(headtrack.time, "sleep", lambda _s: None)
    headtrack.tracking_active = True

    assert headtrack.recalibrate() == (False, "No webcam.")


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
def test_the_mode_ends_when_tracking_is_cancelled(mock_screen_size, mock_core):
    """The settings window's Cancel button ends the mode at once, as "cancel" does."""
    headtrack.tracking_active = True

    def listen_modal(_label, should_continue, **_kwargs):
        headtrack.tracking_active = False
        assert not should_continue()
        yield from ()

    mock_core.listen_modal = listen_modal

    headtrack.listen_for_tracking_commands(mock_core)

    mock_core.speak.assert_called_once_with("Stopped")


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
def test_listen_for_tracking_commands_leaves_when_recalibrating_fails(
    mock_screen_size, mock_core, monkeypatch
):
    """When recalibrating ends tracking then the user hears why and the mode ends
    right away, instead of waiting for another command first.
    """
    headtrack.tracking_active = True

    def failed_recalibration():
        headtrack.tracking_active = False
        return False, "No webcam."

    monkeypatch.setattr(headtrack, "recalibrate", failed_recalibration)
    heard = []

    def listen_modal(_label, **_kwargs):
        for command in ["recalibrate", "click"]:
            heard.append(command)
            yield command

    mock_core.listen_modal = listen_modal

    headtrack.listen_for_tracking_commands(mock_core)

    mock_core.speak.assert_called_once_with("No webcam.")
    assert heard == ["recalibrate"]


def test_recalibrate_when_not_tracking():
    """When recalibrate is called while not tracking then it returns failure."""
    headtrack.tracking_active = False

    success, msg = headtrack.recalibrate()

    assert success is False
    assert msg == "Not tracking"


@pytest.mark.parametrize(
    ["command"],
    [
        ["start tracking"],
        ["begin tracking"],
        ["enable tracking"],
        ["head tracking"],
        ["Head tracking."],
        ["start head tracking"],
        ["Start hat tracking."],
        ["start had tracking"],
        ["Hat tracking."],
    ],
)
@patch.object(headtrack, "listen_for_tracking_commands")
@patch.object(headtrack, "start_tracking", return_value=(True, "Tracking"))
def test_handle_start_tracking_commands(mock_start, mock_listen, command, mock_core):
    """When handle receives a start tracking command then it starts tracking and listens."""
    result = headtrack.handle(command, mock_core)

    assert result is True
    assert mock_start.called
    assert mock_core.speak.call_args.args[0] == "Tracking"
    assert mock_listen.call_args.args[0] == mock_core


@pytest.mark.parametrize(
    ["command"],
    [
        ["stop tracking"],
        ["end tracking"],
        ["close tracking"],
        ["quit tracking"],
        ["disable tracking"],
        ["tracking off"],
        ["stop track"],
        ["stop head tracking"],
        ["stop hat tracking"],
    ],
)
@patch.object(headtrack, "stop_tracking", return_value=(True, "Stopped"))
def test_handle_stop_tracking_commands(mock_stop, command, mock_core):
    """When handle receives a stop tracking command then it stops tracking."""
    result = headtrack.handle(command, mock_core)

    assert result is True
    assert mock_stop.called
    assert mock_core.speak.call_args.args[0] == "Stopped"


@pytest.mark.parametrize(
    ["command"],
    [
        ["recalibrate"],
        ["calibrate"],
    ],
)
@patch.object(headtrack, "recalibrate", return_value=(True, "Recalibrating"))
def test_handle_recalibrate_commands(mock_recalibrate, command, mock_core):
    """When handle receives a recalibrate command then it recalibrates."""
    result = headtrack.handle(command, mock_core)

    assert result is True
    assert mock_recalibrate.called
    assert mock_core.speak.call_args.args[0] == "Recalibrating"


def test_head_tracking_settings_dont_start_tracking(mock_core):
    assert headtrack.handle("head tracking settings", mock_core) is None


def test_handle_unrecognized_command(mock_core):
    """When handle receives an unrecognized command then it returns None."""
    result = headtrack.handle("unrelated command", mock_core)

    assert result is None
    assert not mock_core.speak.called


@pytest.mark.parametrize(
    ("started", "result", "listens"),
    [
        ((True, "Tracking"), "Tracking", True),
        ((False, "I couldn't open the webcam."), "I couldn't open the webcam.", False),
    ],
)
@patch.object(headtrack, "listen_for_tracking_commands")
def test_handle_announces_the_start_then_the_outcome(
    mock_listen, mock_core, monkeypatch, started, result, listens
):
    """The user hears that tracking starts, then how it went, in that order."""
    monkeypatch.setattr(headtrack, "tracking_active", False)
    monkeypatch.setattr(headtrack, "start_tracking", lambda: started)

    assert headtrack.handle("start tracking", mock_core) is True
    assert [c.args[0] for c in mock_core.speak.call_args_list] == [
        "Starting head tracking.",
        result,
    ]
    assert mock_listen.called is listens


@pytest.mark.parametrize("fails", [False, True])
@patch.object(headtrack, "listen_for_tracking_commands")
def test_a_popup_shows_while_tracking_starts(
    mock_listen, mock_core, monkeypatch, fails
):
    """Loading the libraries and the model may take a while, so it shows.

    Tracking that fails to start, with an error even, takes the popup away too.
    """
    monkeypatch.setattr(headtrack, "tracking_active", False)
    calls = headtrack.dbus_call

    def start():
        assert calls.call_args_list == [
            call("ShowMessage", "camera-web-symbolic", "Starting head tracking…")
        ]
        if fails:
            raise RuntimeError("no camera")
        return True, "Tracking"

    monkeypatch.setattr(headtrack, "start_tracking", start)

    if fails:
        with pytest.raises(RuntimeError):
            headtrack.handle("start tracking", mock_core)
    else:
        headtrack.handle("start tracking", mock_core)

    assert calls.call_args_list[-1] == call("HideMessage")


@patch.object(headtrack, "listen_for_tracking_commands")
@patch.object(headtrack, "start_tracking", return_value=(True, "Tracking"))
def test_the_popup_stays_until_the_settings_window_shows(
    mock_start, mock_listen, mock_core, monkeypatch
):
    """The window takes a moment to open too, which the popup bridges."""
    monkeypatch.setattr(headtrack, "tracking_active", False)
    monkeypatch.setattr(headtrack, "new_setup", lambda: True)
    calls = headtrack.dbus_call

    def show_settings():
        assert call("HideMessage") not in calls.call_args_list
        return True

    monkeypatch.setattr(headtrack, "show_settings", show_settings)

    headtrack.handle("start tracking", mock_core)

    assert calls.call_args_list[-1] == call("HideMessage")


@patch.object(headtrack, "start_tracking", return_value=(False, "Already tracking"))
def test_handle_start_tracking_when_already_active(mock_start, mock_core):
    """When handle receives start tracking while already active then it does not call listen."""
    with patch.object(headtrack, "listen_for_tracking_commands") as mock_listen:
        result = headtrack.handle("start tracking", mock_core)

        assert result is True
        assert mock_start.called
        assert mock_core.speak.call_args.args[0] == "Already tracking"
        assert not mock_listen.called


def test_one_euro_filter_first_call_returns_input():
    """When filter is called first time then it returns input value unchanged."""
    filter_obj = headtrack.OneEuroFilter()

    result = filter_obj(10.0)

    assert result == 10.0
    assert filter_obj.x_prev == 10.0


def test_one_euro_filter_smoothing_with_constant_input():
    """When filter receives constant input then it smooths toward that value."""
    filter_obj = headtrack.OneEuroFilter()

    filter_obj(0.0)
    result = filter_obj(10.0)

    assert result < 10.0
    assert result > 0.0


def test_one_euro_filter_multiple_calls_converge():
    """When filter receives same value repeatedly then output converges to input."""
    filter_obj = headtrack.OneEuroFilter()

    filter_obj(0.0)
    for _ in range(100):
        result = filter_obj(10.0)

    assert abs(result - 10.0) < 0.1


def test_one_euro_filter_alpha_calculation():
    """When _alpha is called then it calculates exponential smoothing factor."""
    filter_obj = headtrack.OneEuroFilter(freq=30.0)

    alpha = filter_obj._alpha(1.0)

    assert 0.0 < alpha < 1.0


def test_one_euro_filter_derivative_tracking():
    """When filter processes values then it tracks derivative for adaptive cutoff."""
    filter_obj = headtrack.OneEuroFilter()

    filter_obj(0.0)
    filter_obj(1.0)

    assert filter_obj.dx_prev != 0.0


def test_one_euro_filter_custom_parameters():
    """When filter is created with custom parameters then they are stored."""
    filter_obj = headtrack.OneEuroFilter(
        freq=60.0, min_cutoff=2.0, beta=0.01, d_cutoff=2.0
    )

    assert filter_obj.freq == 60.0
    assert filter_obj.min_cutoff == 2.0
    assert filter_obj.beta == 0.01
    assert filter_obj.d_cutoff == 2.0


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
def test_listen_for_tracking_commands_stops_on_stop_command(
    mock_dbus, mock_screen_size, mock_core
):
    """When listen_for_tracking_commands receives stop then it exits loop."""
    headtrack.tracking_active = True
    mock_core.wait_for_speech.return_value = b"audio"
    mock_core.record_until_silence.return_value = b"more_audio"
    mock_core.transcribe.return_value = "stop tracking"

    headtrack.listen_for_tracking_commands(mock_core)

    assert mock_core.speak.call_args.args[0] == "Stopped"
    assert headtrack.tracking_active is False


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
def test_listen_for_tracking_commands_freeze(mock_dbus, mock_screen_size, mock_core):
    """When listen_for_tracking_commands receives freeze then it sets frozen flag."""
    headtrack.tracking_active = True
    headtrack.frozen = False
    headtrack.cursor_x = 100
    headtrack.cursor_y = 200

    mock_core.wait_for_speech.side_effect = [b"audio1", b"audio2"]
    mock_core.record_until_silence.return_value = b"more_audio"
    mock_core.transcribe.side_effect = ["freeze", "stop"]

    headtrack.listen_for_tracking_commands(mock_core)

    assert headtrack.frozen is False


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
def test_listen_for_tracking_commands_click(mock_dbus, mock_screen_size, mock_core):
    """When listen_for_tracking_commands receives click then it calls dbus Click."""
    headtrack.tracking_active = True
    headtrack.cursor_x = 100
    headtrack.cursor_y = 200

    mock_core.wait_for_speech.side_effect = [b"audio1", b"audio2"]
    mock_core.record_until_silence.return_value = b"more_audio"
    mock_core.transcribe.side_effect = ["click", "stop"]

    headtrack.listen_for_tracking_commands(mock_core)

    click_calls = [call for call in mock_dbus.call_args_list if call.args[0] == "Click"]
    assert len(click_calls) >= 1


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
def test_listen_for_tracking_commands_nudge_when_frozen(
    mock_dbus, mock_screen_size, mock_core
):
    """When listen_for_tracking_commands receives nudge while frozen then it adjusts cursor."""
    headtrack.tracking_active = True
    headtrack.frozen = True
    headtrack.cursor_x = 500
    headtrack.cursor_y = 500

    mock_core.wait_for_speech.side_effect = [b"audio1", b"audio2"]
    mock_core.record_until_silence.return_value = b"more_audio"
    mock_core.transcribe.side_effect = ["nudge right", "stop"]

    headtrack.listen_for_tracking_commands(mock_core)

    moveto_calls = [
        call for call in mock_dbus.call_args_list if call.args[0] == "MoveTo"
    ]
    assert len(moveto_calls) >= 1


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
def test_listen_for_tracking_commands_go_unfreezes(
    mock_dbus, mock_screen_size, mock_core
):
    """When listen_for_tracking_commands receives go then it unfreezes cursor."""
    headtrack.tracking_active = True
    headtrack.frozen = True

    mock_core.wait_for_speech.side_effect = [b"audio1", b"audio2"]
    mock_core.record_until_silence.return_value = b"more_audio"
    mock_core.transcribe.side_effect = ["go", "stop"]

    headtrack.listen_for_tracking_commands(mock_core)

    assert headtrack.frozen is False


@pytest.mark.parametrize(
    ["command", "expected_direction"],
    [
        ["nudge up", "up"],
        ["nudge down", "down"],
        ["nudge left", "left"],
        ["nudge right", "right"],
    ],
)
@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
def test_listen_for_tracking_commands_nudge_directions(
    mock_dbus, mock_screen_size, command, expected_direction, mock_core
):
    """When listen_for_tracking_commands receives nudge commands then it moves cursor in specified direction."""
    headtrack.tracking_active = True
    headtrack.frozen = True
    headtrack.cursor_x = 500
    headtrack.cursor_y = 500

    mock_core.wait_for_speech.side_effect = [b"audio1", b"audio2"]
    mock_core.record_until_silence.return_value = b"more_audio"
    mock_core.transcribe.side_effect = [command, "stop"]

    headtrack.listen_for_tracking_commands(mock_core)

    moveto_calls = [
        call for call in mock_dbus.call_args_list if call.args[0] == "MoveTo"
    ]
    assert len(moveto_calls) >= 1


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
@patch.object(headtrack, "recalibrate", return_value=(True, "Recalibrating"))
def test_listen_for_tracking_commands_recalibrate(
    mock_recalibrate, mock_dbus, mock_screen_size, mock_core
):
    """When listen_for_tracking_commands receives recalibrate then it recalibrates."""
    headtrack.tracking_active = True

    mock_core.wait_for_speech.side_effect = [b"audio1", b"audio2"]
    mock_core.record_until_silence.return_value = b"more_audio"
    mock_core.transcribe.side_effect = ["recalibrate", "stop"]

    headtrack.listen_for_tracking_commands(mock_core)

    assert mock_recalibrate.called
    assert mock_core.speak.call_args_list[0].args[0] == "Recalibrating"


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
def test_listen_for_tracking_commands_double_click(
    mock_dbus, mock_screen_size, mock_core
):
    """When listen_for_tracking_commands receives double click then it calls dbus DoubleClick."""
    headtrack.tracking_active = True
    headtrack.cursor_x = 100
    headtrack.cursor_y = 200

    mock_core.wait_for_speech.side_effect = [b"audio1", b"audio2"]
    mock_core.record_until_silence.return_value = b"more_audio"
    mock_core.transcribe.side_effect = ["double click", "stop"]

    headtrack.listen_for_tracking_commands(mock_core)

    double_click_calls = [
        call for call in mock_dbus.call_args_list if call.args[0] == "DoubleClick"
    ]
    assert len(double_click_calls) >= 1


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
def test_listen_for_tracking_commands_right_click(
    mock_dbus, mock_screen_size, mock_core
):
    """When listen_for_tracking_commands receives right click then it calls dbus RightClick."""
    headtrack.tracking_active = True
    headtrack.cursor_x = 100
    headtrack.cursor_y = 200

    mock_core.wait_for_speech.side_effect = [b"audio1", b"audio2"]
    mock_core.record_until_silence.return_value = b"more_audio"
    mock_core.transcribe.side_effect = ["right click", "stop"]

    headtrack.listen_for_tracking_commands(mock_core)

    right_click_calls = [
        call for call in mock_dbus.call_args_list if call.args[0] == "RightClick"
    ]
    assert len(right_click_calls) >= 1


@pytest.mark.parametrize(
    ["exit_command"],
    [
        ["stop tracking"],
        ["end tracking"],
        ["close tracking"],
        ["stop"],
        ["cancel"],
        ["escape"],
        ["exit"],
        ["quit"],
        ["done"],
        ["Stop Tracking"],
    ],
)
@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
def test_listen_for_tracking_commands_exit_commands(
    mock_dbus, mock_screen_size, exit_command, mock_core
):
    """When listen_for_tracking_commands receives exit commands then it stops tracking."""
    headtrack.tracking_active = True

    mock_core.wait_for_speech.return_value = b"audio"
    mock_core.record_until_silence.return_value = b"more_audio"
    mock_core.transcribe.return_value = exit_command

    headtrack.listen_for_tracking_commands(mock_core)

    assert headtrack.tracking_active is False
    assert mock_core.speak.call_args.args[0] == "Stopped"


@pytest.mark.parametrize(
    ["webcam_opens", "frame_count", "prediction_sequence"],
    [
        # Webcam fails to open - exits immediately
        (False, 0, []),
        # Webcam opens but read fails immediately - loops but continues
        (True, 0, []),
        # Webcam opens, gets 5 frames with empty predictions - continues loop
        (True, 5, []),
        # Webcam opens, gets 15 frames with predictions for calibration
        (True, 15, [[[1.0], [2.0], [0.0]]]),
        # Webcam opens with varying predictions to exceed buffer size (BUFFER_SIZE=15)
        # Use predictions varying by 0.5 per frame (above VELOCITY_THRESHOLD of 0.3)
        (True, 50, [[[i * 0.5], [i * 0.5], [0.0]] for i in range(50)]),
        # Webcam opens with varying predictions: calibration + large positive offsets
        (True, 50, [[[1.0], [2.0], [0.0]]] * 10 + [[[10.0], [12.0], [0.0]]] * 40),
        # Webcam opens with varying predictions: calibration + large negative offsets
        (True, 50, [[[1.0], [2.0], [0.0]]] * 10 + [[[-10.0], [-12.0], [0.0]]] * 40),
    ],
)
@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
def test_run_tracking_scenarios(
    mock_dbus,
    mock_screen_size,
    webcam_opens,
    frame_count,
    prediction_sequence,
):
    """When run_tracking is called with various scenarios then it handles them appropriately."""
    mock_cap = Mock()
    mock_cap.isOpened.return_value = webcam_opens

    # Set up frame reading to return frames for frame_count iterations
    read_counter = [0]

    def read_side_effect():
        read_counter[0] += 1
        if read_counter[0] > frame_count + 20:
            # Safety: force stop after many iterations to prevent infinite loop
            headtrack.stop_event.set()
        if read_counter[0] <= frame_count:
            return (True, Mock())
        return (False, None)

    mock_cap.read.side_effect = read_side_effect
    mock_cap.release = Mock()

    mock_model = Mock()
    if prediction_sequence:
        # Return different predictions per frame
        predict_counter = [0]

        def predict_side_effect(frame):
            idx = predict_counter[0]
            predict_counter[0] += 1
            if idx < len(prediction_sequence):
                pred = prediction_sequence[idx]
                return (pred[0], pred[1], pred[2])
            # Return last prediction for any extra frames
            pred = prediction_sequence[-1]
            return (pred[0], pred[1], pred[2])

        mock_model.predict.side_effect = predict_side_effect
    else:
        mock_model.predict.return_value = ([], [], [])

    mock_sixdrepnet_class = Mock(return_value=mock_model)

    mock_cv2 = Mock()
    mock_cv2.VideoCapture.return_value = mock_cap
    mock_cv2.flip.return_value = Mock()

    with patch.dict(
        "sys.modules",
        {
            "cv2": mock_cv2,
            "sixdrepnet": Mock(SixDRepNet=mock_sixdrepnet_class),
        },
    ):
        headtrack.tracking_active = True
        headtrack.stop_event.clear()

        # read_side_effect already stops the loop deterministically once the
        # frames run out. Stub the real-time pacing sleep so the loop processes
        # every frame at full speed, making coverage of the motion branches
        # stable instead of racing a wall-clock timer.
        with patch("time.sleep"):
            headtrack.run_tracking()

        # After run_tracking completes, tracking_active should be False
        assert headtrack.tracking_active is False
        if webcam_opens:
            assert mock_cap.release.called


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
def test_run_tracking_reports_a_webcam_that_wont_open(
    mock_screen_size, mock_core, monkeypatch, two_cameras
):
    """When the webcam won't open then tracking ends and the reason is handed back."""
    mock_cv2 = Mock()
    mock_cv2.VideoCapture.return_value.isOpened.return_value = False
    monkeypatch.setattr(headtrack, "core", mock_core)
    headtrack.tracking_active = True

    with patch.dict("sys.modules", {"cv2": mock_cv2, "sixdrepnet": Mock()}):
        headtrack.run_tracking()

    assert headtrack.tracking_active is False
    assert headtrack.start_failure == "I couldn't open the webcam."
    assert headtrack.tracking_started.is_set()
    mock_core.speak.assert_not_called()


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
def test_run_tracking_without_any_camera(mock_screen_size, monkeypatch):
    """With no camera connected, the user hears what to do."""
    mock_cv2 = Mock()
    mock_cv2.VideoCapture.return_value.isOpened.return_value = False
    headtrack.tracking_active = True

    with patch.dict("sys.modules", {"cv2": mock_cv2, "sixdrepnet": Mock()}):
        headtrack.run_tracking()

    assert headtrack.start_failure == (
        "I can't find a camera. Connect one, then start tracking again."
    )


def test_run_tracking_reports_when_it_isnt_installed(mock_core, readlog, monkeypatch):
    """When the head-tracking libraries are missing then tracking ends, not hangs."""
    monkeypatch.setattr(headtrack, "core", mock_core)
    headtrack.tracking_active = True

    with patch.dict("sys.modules", {"cv2": None}):
        headtrack.run_tracking()

    assert headtrack.tracking_active is False
    assert headtrack.start_failure == "Head tracking isn't installed."
    assert headtrack.tracking_started.is_set()
    mock_core.speak.assert_not_called()
    assert "head-tracking extra" in readlog().err


def test_run_tracking_reports_a_model_that_fails_to_load(mock_core, monkeypatch):
    """When the model can't be loaded then tracking ends and the reason is handed back."""
    monkeypatch.setattr(headtrack, "core", mock_core)
    headtrack.tracking_active = True
    broken = Mock(SixDRepNet=Mock(side_effect=RuntimeError("download failed")))

    with patch.dict("sys.modules", {"cv2": Mock(), "sixdrepnet": broken}):
        headtrack.run_tracking()

    assert headtrack.tracking_active is False
    assert headtrack.start_failure == "Sorry, head tracking couldn't start."
    assert headtrack.tracking_started.is_set()
    mock_core.speak.assert_not_called()


def test_run_tracking_loads_the_model_of_the_head_tracking_pack(
    mock_core, tmp_path, monkeypatch
):
    """With the head tracking pack installed, the model comes from it, not the web."""
    monkeypatch.setattr(headtrack, "core", mock_core)
    monkeypatch.setattr(headtrack, "MODELS_DIR", tmp_path)
    (tmp_path / "headtrack").mkdir()
    (tmp_path / "headtrack" / "model.pth").touch()
    headtrack.tracking_active = True
    loader = Mock(SixDRepNet=Mock(side_effect=RuntimeError("stop here")))

    with patch.dict("sys.modules", {"cv2": Mock(), "sixdrepnet": loader}):
        headtrack.run_tracking()

    loader.SixDRepNet.assert_called_once_with(
        gpu_id=-1, dict_path=str(tmp_path / "headtrack" / "model.pth")
    )


def test_without_the_head_tracking_pack_the_model_is_downloaded(tmp_path, monkeypatch):
    """An empty model path tells SixDRepNet to download its model."""
    monkeypatch.setattr(headtrack, "MODELS_DIR", tmp_path)

    assert headtrack.model_file() == ""


def test_run_tracking_reports_a_library_whose_own_import_fails(
    mock_core, readlog, monkeypatch
):
    """An installed library that can't import its dependencies is broken, not missing.

    So it's reported as a failed start, with the stack trace in the log, and the
    user isn't told to install what is already there.
    """
    import builtins

    real_import = builtins.__import__

    def broken_sixdrepnet(name, *args, **kwargs):
        if name == "sixdrepnet":
            raise ModuleNotFoundError("No module named 'torch'", name="torch")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(headtrack, "core", mock_core)
    monkeypatch.setattr(builtins, "__import__", broken_sixdrepnet)
    headtrack.tracking_active = True

    with patch.dict("sys.modules", {"cv2": Mock()}):
        headtrack.run_tracking()

    assert headtrack.start_failure == "Sorry, head tracking couldn't start."
    assert "Traceback" in readlog().err


def test_run_tracking_reports_an_incompatible_library(mock_core, monkeypatch):
    """A `sixdrepnet` without `SixDRepNet` is installed but incompatible, not missing.

    Python reports that as a plain `ImportError` naming `sixdrepnet`, unlike the
    `ModuleNotFoundError` of a module that isn't there at all.
    """
    import builtins

    real_import = builtins.__import__

    def incompatible_sixdrepnet(name, *args, **kwargs):
        if name == "sixdrepnet":
            msg = "cannot import name 'SixDRepNet' from 'sixdrepnet'"
            raise ImportError(msg, name="sixdrepnet")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(headtrack, "core", mock_core)
    monkeypatch.setattr(builtins, "__import__", incompatible_sixdrepnet)
    headtrack.tracking_active = True

    with patch.dict("sys.modules", {"cv2": Mock()}):
        headtrack.run_tracking()

    assert headtrack.start_failure == "Sorry, head tracking couldn't start."


def test_run_tracking_reports_a_model_whose_own_import_fails(mock_core, monkeypatch):
    """A model that fails importing its own dependencies is broken, not missing."""
    monkeypatch.setattr(headtrack, "core", mock_core)
    headtrack.tracking_active = True
    broken = Mock(SixDRepNet=Mock(side_effect=ImportError("incompatible torch")))

    with patch.dict("sys.modules", {"cv2": Mock(), "sixdrepnet": broken}):
        headtrack.run_tracking()

    assert headtrack.tracking_active is False
    assert headtrack.start_failure == "Sorry, head tracking couldn't start."
    assert headtrack.tracking_started.is_set()
    mock_core.speak.assert_not_called()


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
def test_listen_for_tracking_commands_thread_gone(mock_screen_size, mock_core):
    """When tracking has stopped then the mode ends on the next command."""
    headtrack.tracking_active = False
    mock_core.transcribe.return_value = "click"

    headtrack.listen_for_tracking_commands(mock_core)

    assert mock_core.listen_modal.called


@pytest.mark.parametrize(
    ["command", "expected"],
    [("freeze", "Frozen"), ("go", "Following")],
)
@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
def test_tracking_announces_its_state(
    mock_dbus, mock_screen, command, expected, mock_core_factory
):
    """Whether the cursor is following the head is otherwise a guess."""
    mock_core = mock_core_factory(transcribe_values=[command, "stop tracking"])
    headtrack.tracking_active = True

    headtrack.listen_for_tracking_commands(mock_core)

    assert expected in [call.args[0] for call in mock_core.speak.call_args_list]


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
def test_tracking_replies_cannot_re_trigger_themselves(
    mock_dbus, mock_screen, mock_core_factory
):
    """Tracking keeps listening, so a reply that repeats its own trigger loops.

    "Frozen" and "Following" are chosen to contain none of the words that reach
    the branch which spoke them.
    """
    mock_core = mock_core_factory(transcribe_values=["freeze", "go", "stop tracking"])
    headtrack.tracking_active = True

    headtrack.listen_for_tracking_commands(mock_core)

    spoken = [call.args[0].lower() for call in mock_core.speak.call_args_list]
    freeze_words = ("freeze", "free", "rees", "frees")
    assert not any(word in phrase for phrase in spoken for word in freeze_words)
    assert "following" not in ("go", "go go", "unfreeze", "resume", "track")


def write_video_devices(root, nodes):
    """Build a sysfs tree of `video<N>: (node index, name)` entries."""
    for device, (node, name) in nodes.items():
        (root / device).mkdir(parents=True)
        (root / device / "index").write_text(f"{node}\n")
        (root / device / "name").write_text(f"{name}\n")
    return root


def test_cameras_keeps_one_node_per_device(tmp_path, monkeypatch):
    """A camera owns several nodes and only node 0 streams video."""
    monkeypatch.setattr(
        headtrack,
        "VIDEO_DEVICES",
        write_video_devices(
            tmp_path,
            {
                "video0": (0, "Logitech BRIO"),
                "video1": (1, "Logitech BRIO"),
                "video2": (2, "Logitech BRIO"),
                "video3": (3, "Logitech BRIO"),
                "video4": (0, "UGREEN 15389"),
                "video5": (1, "UGREEN 15389"),
            },
        ),
    )

    assert headtrack.cameras() == [(0, "Logitech BRIO"), (4, "UGREEN 15389")]


def test_cameras_leaves_out_infrared_ones(tmp_path, monkeypatch):
    """A laptop's infrared camera, for face login, can't track a head."""
    sysfs = write_video_devices(
        tmp_path / "sys",
        {"video0": (0, "Integrated Camera: Integrated C"), "video2": (0, "IR")},
    )
    monkeypatch.setattr(headtrack, "VIDEO_DEVICES", sysfs)
    offered = {0: ["MJPG", "YUYV"], 2: ["GREY"]}
    monkeypatch.setattr(headtrack, "picture_formats", offered.get)

    assert [index for index, _name in headtrack.cameras()] == [0]


def test_a_camera_whose_formats_are_unknown_is_offered(tmp_path, monkeypatch):
    sysfs = write_video_devices(tmp_path / "sys", {"video0": (0, "Webcam")})
    monkeypatch.setattr(headtrack, "VIDEO_DEVICES", sysfs)

    assert headtrack.cameras() == [(0, "Webcam")]


def test_a_usb_camera_is_called_by_its_own_full_name(tmp_path, monkeypatch):
    """The kernel cuts names short; the camera's own name for itself is whole."""
    sysfs = write_video_devices(
        tmp_path / "sys", {"video0": (0, "Integrated Camera: Integrated C")}
    )
    plug_in_usb(sysfs, "video0", "00")
    (sysfs / "video0" / "device" / "interface").write_text("Integrated Camera\n")
    monkeypatch.setattr(headtrack, "VIDEO_DEVICES", sysfs)

    assert headtrack.cameras() == [(0, "Integrated Camera")]


def test_the_picture_formats_a_camera_offers(tmp_path, monkeypatch):
    """The camera is asked for one format after the other, until it has no more."""
    (tmp_path / "video2").touch()
    monkeypatch.setattr(headtrack, "DEVICE_FILES", tmp_path)

    def ioctl(_device, request, query):
        assert request == headtrack.LIST_FORMAT
        number, kind = headtrack.struct.unpack_from("II", query)
        if number > 1:
            raise OSError(22, "Invalid argument")
        assert kind == headtrack.VIDEO_CAPTURE
        query[44:48] = [b"GREY", b"Y10 "][number]

    monkeypatch.setattr(headtrack.fcntl, "ioctl", ioctl)

    assert headtrack.picture_formats(2) == ["GREY", "Y10 "]
    assert headtrack.is_infrared(2) is True


def test_cameras_skips_unreadable_devices(tmp_path, monkeypatch):
    """A node without the kernel's files is not a camera to offer."""
    (tmp_path / "video9").mkdir()
    monkeypatch.setattr(headtrack, "VIDEO_DEVICES", tmp_path)

    assert headtrack.cameras() == []


def plug_in_usb(root, device, interface, vendor="046d", product="085e", serial=None):
    """Make the sysfs `device` a camera on USB `interface` of a USB device."""
    usb = root / "usb" / f"{vendor}-{product}-{serial}"
    (usb / interface).mkdir(parents=True, exist_ok=True)
    (usb / "idVendor").write_text(f"{vendor}\n")
    (usb / "idProduct").write_text(f"{product}\n")
    if serial:
        (usb / "serial").write_text(f"{serial}\n")
    (usb / interface / "bInterfaceNumber").write_text(f"{interface}\n")
    (root / device / "device").symlink_to(usb / interface)


@pytest.fixture
def two_cameras(tmp_path, monkeypatch):
    """A laptop's own camera, known by name, and a webcam on the dock, on USB."""
    sysfs = write_video_devices(
        tmp_path / "sys",
        {"video0": (0, "Integrated Camera"), "video4": (0, "Logitech BRIO")},
    )
    plug_in_usb(sysfs, "video4", "00", serial="1234")
    monkeypatch.setattr(headtrack, "VIDEO_DEVICES", sysfs)


BRIO = "usb-046d:085e-1234-00"


def test_choose_camera_takes_the_only_camera(tmp_path, monkeypatch):
    """The laptop case: one camera, nothing to choose between."""
    monkeypatch.setattr(
        headtrack,
        "VIDEO_DEVICES",
        write_video_devices(tmp_path / "sys", {"video0": (0, "Integrated Camera")}),
    )

    assert headtrack.choose_camera() == (0, "Integrated Camera")


def test_choose_camera_without_any_camera(tmp_path, monkeypatch):
    monkeypatch.setattr(headtrack, "VIDEO_DEVICES", tmp_path)

    assert headtrack.choose_camera() == (0, None)


def test_a_camera_is_known_by_its_id_not_its_number(two_cameras):
    """Device numbers change between boots and docks; the id doesn't."""
    assert headtrack.camera_id(4, "Logitech BRIO") == BRIO
    assert headtrack.camera_id(0, "Integrated Camera") == "Integrated Camera"


def test_two_cameras_in_one_device_are_told_apart(tmp_path, monkeypatch):
    """A laptop's normal and infrared cameras share one USB serial number."""
    sysfs = write_video_devices(
        tmp_path / "sys", {"video0": (0, "Camera C"), "video2": (0, "Camera I")}
    )
    plug_in_usb(sysfs, "video0", "00", serial="0001")
    plug_in_usb(sysfs, "video2", "02", serial="0001")
    monkeypatch.setattr(headtrack, "VIDEO_DEVICES", sysfs)

    assert headtrack.camera_id(0, "Camera C") == "usb-046d:085e-0001-00"
    assert headtrack.camera_id(2, "Camera I") == "usb-046d:085e-0001-02"


def test_a_camera_without_serial_number(tmp_path, monkeypatch):
    sysfs = write_video_devices(tmp_path / "sys", {"video0": (0, "Webcam")})
    plug_in_usb(sysfs, "video0", "00")
    monkeypatch.setattr(headtrack, "VIDEO_DEVICES", sysfs)

    assert headtrack.camera_id(0, "Webcam") == "usb-046d:085e--00"


def test_choose_camera_prefers_the_one_used_before(two_cameras):
    """Back at the dock, tracking picks the webcam it used there last time."""
    headtrack.remember_camera(BRIO)

    assert headtrack.choose_camera() == (4, BRIO)


def test_choose_camera_skips_cameras_that_are_gone(two_cameras):
    """A camera used elsewhere doesn't stand in the way of one connected here."""
    headtrack.remember_camera("Integrated Camera")
    headtrack.remember_camera("usb-Other_Webcam-video-index0")

    assert headtrack.choose_camera() == (0, "Integrated Camera")
    assert headtrack.known_cameras() == [
        "usb-Other_Webcam-video-index0",
        "Integrated Camera",
    ]


def test_choose_camera_honours_the_override(two_cameras, monkeypatch):
    monkeypatch.setenv("EASYSPEAK_CAMERA", "4")

    assert headtrack.choose_camera() == (4, BRIO)


def test_choose_camera_ignores_an_unusable_override(two_cameras, monkeypatch, readlog):
    """A typo in the variable falls back rather than refusing to start."""
    monkeypatch.setenv("EASYSPEAK_CAMERA", "banana")

    assert headtrack.choose_camera() == (0, "Integrated Camera")
    assert "banana" in readlog().out


def test_remember_camera_leaves_the_file_alone_when_nothing_changes(monkeypatch):
    headtrack.remember_camera("Integrated Camera")
    write = Mock()
    monkeypatch.setattr(headtrack.settings, "set", write)

    headtrack.remember_camera("Integrated Camera")

    write.assert_not_called()


def test_next_camera_switches_round(two_cameras):
    assert headtrack.switch_camera() == "Switched to Logitech BRIO."
    assert headtrack.choose_camera()[0] == 4
    assert headtrack.switch_camera() == "Switched to Integrated Camera."
    assert headtrack.choose_camera()[0] == 0


def test_a_camera_is_chosen_by_its_number(two_cameras):
    assert headtrack.switch_camera(2) == "Switched to Logitech BRIO."
    assert headtrack.known_cameras() == [BRIO]


def test_a_camera_number_that_isnt_there(two_cameras):
    assert headtrack.switch_camera(3) == "There's no camera 3."
    assert headtrack.known_cameras() == []


def test_next_camera_with_only_one(tmp_path, monkeypatch):
    monkeypatch.setattr(
        headtrack,
        "VIDEO_DEVICES",
        write_video_devices(tmp_path / "sys", {"video0": (0, "Integrated Camera")}),
    )

    assert headtrack.switch_camera() == "There's only one camera."


def test_speed_is_kept_between_sessions():
    assert headtrack.speed() == 1.0
    assert headtrack.change_speed(headtrack.SPEED_STEP) == "Speed increased."
    assert headtrack.speed() == 1.25
    assert headtrack.change_speed(1 / headtrack.BIG_SPEED_STEP) == "Speed reduced."
    assert headtrack.speed() == 0.625
    assert headtrack.settings.file().read_text().count("speed = 0.625") == 1


def test_speed_stays_within_limits():
    headtrack.settings.set("speed", headtrack.MAX_SPEED)
    assert headtrack.change_speed(2) == "That's the highest speed."
    headtrack.settings.set("speed", headtrack.MIN_SPEED)
    assert headtrack.change_speed(0.5) == "That's the lowest speed."


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("faster", 1.25),
        ("much faster", 2.0),
        ("slower", 0.8),
        ("much slower", 0.5),
    ],
)
@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
def test_speed_is_changed_by_voice(mock_screen, command, expected, mock_core_factory):
    mock_core = mock_core_factory(transcribe_values=[command, "stop tracking"])
    headtrack.tracking_active = True

    headtrack.listen_for_tracking_commands(mock_core)

    assert headtrack.speed() == expected


@pytest.mark.parametrize(
    ("command", "camera"),
    [("camera two", 4), ("camera 2", 4), ("next camera", 4), ("camera one", 0)],
)
@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
def test_camera_is_chosen_by_voice(
    mock_screen, command, camera, two_cameras, mock_core_factory
):
    mock_core = mock_core_factory(transcribe_values=[command, "stop tracking"])
    headtrack.tracking_active = True

    headtrack.listen_for_tracking_commands(mock_core)

    assert headtrack.choose_camera()[0] == camera


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
def test_settings_replies_cannot_re_trigger_themselves(
    mock_dbus, mock_screen, two_cameras, mock_core_factory
):
    """Tracking keeps listening, so it may hear its own replies, frozen or not."""
    commands = [
        "faster",
        "slower",
        "next camera",
        "camera two",
        "camera five",
        "tracking settings",
        "close",
        "close settings",
    ]
    mock_core = mock_core_factory(transcribe_values=[*commands, "stop tracking"])
    headtrack.tracking_active = True
    headtrack.listen_for_tracking_commands(mock_core)
    replies = [call.args[0] for call in mock_core.speak.call_args_list[:-1]]
    before = (headtrack.speed(), headtrack.known_cameras())

    heard = [reply.lower().strip(".") for reply in replies]
    mock_core = mock_core_factory(transcribe_values=["freeze", *heard, "stop"])
    headtrack.tracking_active = True
    headtrack.listen_for_tracking_commands(mock_core)

    assert (headtrack.speed(), headtrack.known_cameras()) == before
    mock_dbus.assert_not_called()


trail_calls = []


def track(
    predictions, screen, monkeypatch, cameras_seen=None, cv2=None, meanwhile=None
):
    """Run the tracking loop over head poses; return where it moved the cursor.

    `cameras_seen`, when given, collects the device numbers opened, and the user
    switches to camera 2 after the first frame, unless `meanwhile` runs before
    each picture instead. A pose of None is a picture the camera failed to send,
    and `DAMAGED` one that arrived damaged.
    """
    frames = iter(predictions)
    cap = Mock()
    cap.isOpened.return_value = True

    def read():
        if meanwhile:
            meanwhile()
        elif cameras_seen is not None and len(cameras_seen) == 1:
            headtrack.switch_camera(2)
        try:
            pose = next(frames)
        except StopIteration:
            headtrack.stop_event.set()
            return False, None
        if pose is DAMAGED:
            return True, None
        return pose is not None, pose

    cap.read.side_effect = read
    model = Mock()
    model.predict.side_effect = lambda pose: ([pose[0]], [pose[1]], [0.0])
    cv2 = cv2 or Mock()
    cv2.flip.side_effect = lambda frame, _code: frame

    def capture(index):
        if cameras_seen is not None:
            cameras_seen.append(index)
        return cap

    cv2.VideoCapture.side_effect = capture
    moves = []
    monkeypatch.setattr(headtrack, "get_screen_size", lambda: screen)
    monkeypatch.setattr(
        headtrack,
        "dbus_call",
        lambda *call: (moves if call[0] == "MoveTo" else trail_calls).append(call),
    )
    headtrack.tracking_active = True
    headtrack.stop_event.clear()
    modules = {"cv2": cv2, "sixdrepnet": Mock(SixDRepNet=Mock(return_value=model))}
    with patch.dict("sys.modules", modules), patch("time.sleep"):
        headtrack.run_tracking()
    return moves


# Calibrate looking ahead, then turn right step by step to 19 degrees.
TURN_RIGHT = [(0.0, 0.0)] * 10 + [(0.0, -float(turn)) for turn in range(1, 20)]


def test_damaged_pictures_are_left_out_of_tracking(monkeypatch):
    """They'd throw the cursor off; most of them damaged, the user is told."""
    reported = Mock()
    monkeypatch.setattr(headtrack, "report_damage", reported)
    clean = track(TURN_RIGHT, (1920, 1080), monkeypatch)
    damaged = [pose for turn in TURN_RIGHT for pose in (DAMAGED, turn)]

    assert track(damaged, (1920, 1080), monkeypatch) == clean
    assert reported.call_count == len(TURN_RIGHT)


def test_the_cursor_travels_the_same_share_of_any_screen(monkeypatch):
    """A head turn moves the cursor as far across a 4K screen as a laptop's."""
    small = track(TURN_RIGHT, (1920, 1080), monkeypatch)[-1]
    large = track(TURN_RIGHT, (3840, 2160), monkeypatch)[-1]

    assert small[0] == "MoveTo"
    assert small[1] > 1200
    assert large[1] / 3840 == pytest.approx(small[1] / 1920, abs=0.01)


def test_a_higher_speed_moves_the_cursor_further(monkeypatch):
    normal = track(TURN_RIGHT, (1920, 1080), monkeypatch)[-1][1]
    headtrack.settings.set("speed", 2.0)
    fast = track(TURN_RIGHT, (1920, 1080), monkeypatch)[-1][1]

    assert fast - 960 > 1.5 * (normal - 960)


def test_tracking_switches_to_the_camera_the_user_picks(two_cameras, monkeypatch):
    """Picking a camera while tracking opens it, without restarting by hand."""
    opened = []

    track([(0.0, 0.0)] * 5, (1920, 1080), monkeypatch, cameras_seen=opened)

    assert opened == [0, 4]
    assert headtrack.known_cameras()[0] == BRIO


def controls_while_tracking():
    tracking, headtrack.tracking_active = headtrack.tracking_active, True
    try:
        return headtrack.setting_controls()
    finally:
        headtrack.tracking_active = tracking


def test_the_settings_window_shows_what_is_in_effect(two_cameras):
    headtrack.switch_camera(2)
    headtrack.settings.set("speed", 1.5)

    camera, speed, _trail, always = headtrack.setting_controls()

    assert camera["options"] == ["1. Integrated Camera", "2. Logitech BRIO"]
    assert camera["value"] == 1
    assert (speed["key"], speed["value"]) == ("speed", 1.5)
    assert (always["key"], always["active"]) == ("always_show", True)


def test_only_starting_tracking_tells_where_to_change_the_switch(monkeypatch):
    """Opened from the Settings, the window doesn't send the user there."""
    *_, always = headtrack.setting_controls()
    assert always["note_off"] == ""

    monkeypatch.setattr(headtrack, "tracking_active", True)
    *_, always = headtrack.setting_controls()
    assert always["note_off"] == "Change this in the Settings anytime"


def test_the_settings_window_without_a_camera(tmp_path, monkeypatch):
    monkeypatch.setattr(headtrack, "VIDEO_DEVICES", tmp_path)

    keys = [control["key"] for control in headtrack.setting_controls()]

    assert keys == ["speed", "trail", "always_show"]


def test_changes_made_in_the_settings_window_are_kept(two_cameras):
    headtrack.change_setting("camera", 1)
    headtrack.change_setting("speed", 3.333)

    assert headtrack.choose_camera()[0] == 4
    assert headtrack.speed() == 3.333


def test_the_settings_window_cannot_go_past_the_limits():
    headtrack.change_setting("speed", 99)
    assert headtrack.speed() == headtrack.MAX_SPEED
    headtrack.change_setting("unknown", 1)
    assert headtrack.speed() == headtrack.MAX_SPEED


def test_always_showing_the_window_is_kept():
    """The window opens on every start until the user turns that off."""
    assert headtrack.always_show() is True

    headtrack.change_setting("always_show", value=False)
    assert headtrack.always_show() is False
    assert headtrack.setting_controls()[-1]["active"] is False

    headtrack.change_setting("always_show", value=True)
    assert headtrack.always_show() is True


def test_a_new_setup_is_one_without_a_known_camera(two_cameras):
    assert headtrack.new_setup() is True
    headtrack.remember_camera("usb-Other_Webcam-video-index0")
    assert headtrack.new_setup() is True
    headtrack.remember_camera("Integrated Camera")
    assert headtrack.new_setup() is False


@pytest.mark.parametrize(("known", "opened"), [(False, True), (True, False)])
@patch.object(headtrack, "listen_for_tracking_commands")
@patch.object(headtrack, "start_tracking", return_value=(True, "Tracking"))
def test_the_settings_window_opens_on_a_new_setup(
    mock_start, mock_listen, known, opened, two_cameras, window, mock_core
):
    """With "always show" off, the window opens where tracking can't tell which
    camera to use, and says so.
    """
    headtrack.settings.set("always_show", value=False)
    if known:
        headtrack.remember_camera("Integrated Camera")

    headtrack.handle("start tracking", mock_core)

    assert window.open.called is opened
    replies = [call.args[0] for call in mock_core.speak.call_args_list]
    shown = "The settings window shows the camera and speed."
    assert (shown in replies) is opened


@patch.object(headtrack, "listen_for_tracking_commands")
@patch.object(headtrack, "start_tracking", return_value=(True, "Tracking"))
def test_the_settings_window_opens_on_every_start(
    mock_start, mock_listen, two_cameras, window, mock_core
):
    """With a known camera it opens without a word, as the user wants it to."""
    headtrack.remember_camera("Integrated Camera")

    headtrack.handle("start tracking", mock_core)

    window.open.assert_called_once()
    replies = [call.args[0] for call in mock_core.speak.call_args_list]
    assert replies == ["Starting head tracking.", "Tracking"]


@pytest.mark.parametrize(
    ("command", "always"),
    [
        ("always show", True),
        ("Always show.", True),
        ("don't always show", False),
        ("do not always show", False),
        ("never always show", False),
    ],
)
@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
def test_always_showing_the_window_is_set_by_voice(
    mock_screen, command, always, window, mock_core_factory
):
    headtrack.settings.set("always_show", not always)
    mock_core = mock_core_factory(transcribe_values=[command, "stop tracking"])
    headtrack.tracking_active = True

    headtrack.listen_for_tracking_commands(mock_core)

    assert headtrack.always_show() is always
    window.update.assert_called_once_with(controls_while_tracking())
    reply = mock_core.speak.call_args_list[0].args[0]
    assert "always show" not in reply.lower()


def test_settings_are_offered_only_where_head_tracking_is_installed(monkeypatch):
    installed = {"cv2", "sixdrepnet"}
    monkeypatch.setattr(headtrack, "on_gnome", lambda: True)
    monkeypatch.setattr(
        headtrack.importlib.util, "find_spec", lambda name: name in installed or None
    )
    assert headtrack.settings_available() is True

    installed.discard("sixdrepnet")
    assert headtrack.settings_available() is False


def test_settings_arent_offered_outside_gnome(monkeypatch):
    """Head tracking can't move the cursor there yet, e.g. on KDE Plasma."""
    monkeypatch.setattr(headtrack, "on_gnome", lambda: False)
    monkeypatch.setattr(headtrack.importlib.util, "find_spec", lambda name: True)

    assert headtrack.settings_available() is False


@pytest.mark.parametrize(
    ("opened", "tracking", "previewed", "replies"),
    [
        (True, False, True, []),
        (True, True, False, []),
        (False, False, False, ["Sorry, the settings window couldn't open."]),
    ],
)
def test_the_settings_window_opens_from_the_settings(
    opened, tracking, previewed, replies, window, mock_core, monkeypatch
):
    """Before tracking, the window shows the camera itself; while tracking, tracking does."""
    window.open.return_value = opened
    run_preview = Mock()
    monkeypatch.setattr(headtrack, "run_preview", run_preview)
    headtrack.setup(mock_core)
    headtrack.tracking_active = tracking

    headtrack.open_settings()
    if headtrack.preview_thread:
        headtrack.preview_thread.join()

    window.open.assert_called_once_with(headtrack.setting_controls())
    assert [call.args[0] for call in mock_core.speak.call_args_list] == replies
    assert run_preview.called is previewed


def test_opening_the_settings_twice_shows_the_camera_once(window, mock_core):
    headtrack.setup(mock_core)
    headtrack.preview_thread = Mock(**{"is_alive.return_value": True})

    headtrack.open_settings()

    assert isinstance(headtrack.preview_thread, Mock)


def show_camera(monkeypatch, window, frames, meanwhile=None, sleep=None):
    """Run the camera picture shown before tracking; return the cameras opened.

    The window stays open for `frames` pictures, None being one the camera
    failed to send. `meanwhile` runs once, after the first picture, and `sleep`
    stands in for waiting.
    """
    pictures = list(frames)
    window.is_open.side_effect = lambda: bool(pictures)
    opened = []
    monkeypatch.setattr(headtrack, "CAMERA_LOOK_INTERVAL", 0)

    def read():
        if meanwhile and len(pictures) == len(frames) - 1:
            meanwhile()
        frame = pictures.pop(0)
        if frame is DAMAGED:
            return True, None
        return frame is not None, frame

    cv2 = Mock()
    cv2.VideoCapture.side_effect = lambda index: opened.append(index) or cap
    cv2.flip.side_effect = lambda frame, _code: frame
    cap = Mock(**{"read.side_effect": read})
    monkeypatch.setattr(headtrack, "preview", lambda _cv2, frame: b"jpeg")
    with (
        patch.dict("sys.modules", {"cv2": cv2}),
        patch("time.sleep", side_effect=sleep),
    ):
        headtrack.run_preview()
    return opened


def test_the_camera_shows_until_the_window_closes(monkeypatch, window, two_cameras):
    show_camera(monkeypatch, window, ["frame"] * 5)

    assert window.show_picture.call_count == 5


def test_damaged_pictures_are_not_shown(monkeypatch, window, two_cameras):
    """They'd show as stripes; most of them damaged, the user is told."""
    reported = Mock()
    monkeypatch.setattr(headtrack, "report_damage", reported)

    show_camera(monkeypatch, window, ["frame", DAMAGED, DAMAGED, "frame"])

    assert window.show_picture.call_count == 2
    assert reported.call_count == 2


def test_the_camera_picked_in_the_window_shows(monkeypatch, window, two_cameras):
    def pick_the_webcam():
        headtrack.switch_camera(2)

    assert show_camera(monkeypatch, window, ["frame"] * 3, pick_the_webcam) == [0, 4]


def test_a_camera_pulled_out_gives_way_to_another(monkeypatch, window, two_cameras):
    def pull_out_the_laptop_camera():
        shutil.rmtree(headtrack.VIDEO_DEVICES / "video0")

    opened = show_camera(monkeypatch, window, ["frame"] * 3, pull_out_the_laptop_camera)

    assert opened == [0, 4]
    window.update.assert_called_once_with(headtrack.setting_controls())


def test_the_camera_shown_before_tracking_reports_trouble(
    monkeypatch, window, two_cameras
):
    monkeypatch.setattr(headtrack, "is_dark", lambda frame: True)
    frames = ["frame"] * headtrack.TROUBLE_FRAMES + [None] * headtrack.TROUBLE_FRAMES

    show_camera(monkeypatch, window, frames)

    notices = [call.args[0] for call in window.show_notice.call_args_list]
    assert [notice.split(".")[0] for notice in notices] == [
        "The camera only sees darkness",
        "The camera stopped sending pictures",
    ]
    window.show_picture.assert_not_called()


def test_dark_pictures_among_damaged_ones_are_no_darkness(
    monkeypatch, window, two_cameras
):
    """The few that arrive whole are often the darkest, as they're the smallest.

    A closed lid, though, sends dark pictures in a row.
    """
    monkeypatch.setattr(headtrack, "is_dark", lambda frame: True)
    monkeypatch.setattr(headtrack, "report_damage", Mock())

    show_camera(monkeypatch, window, ["frame", DAMAGED] * headtrack.TROUBLE_FRAMES)

    window.show_notice.assert_not_called()


def test_a_camera_plugged_in_shows_at_once(monkeypatch, window, tmp_path):
    """Without a camera the window says so, and shows one as soon as it's there."""
    sysfs = tmp_path / "sys"
    sysfs.mkdir()
    monkeypatch.setattr(headtrack, "VIDEO_DEVICES", sysfs)

    def plug_in(_seconds):
        write_video_devices(sysfs, {"video0": (0, "Webcam")})

    show_camera(monkeypatch, window, ["frame"] * 3, sleep=plug_in)

    window.show_notice.assert_called_once_with("No camera found. Connect a camera.")
    window.update.assert_called_once_with(headtrack.setting_controls())
    assert window.show_picture.call_count == 3


def test_the_camera_shown_where_head_tracking_isnt_installed(window, readlog):
    with patch.dict("sys.modules", {"cv2": None}):
        headtrack.run_preview()

    assert "no camera picture" in readlog().out
    window.show_notice.assert_not_called()


def test_starting_tracking_takes_over_the_camera(monkeypatch):
    """The picture shown before tracking ends first, so the camera is free."""
    headtrack.preview_thread = headtrack.threading.Thread(
        target=headtrack.preview_stop.wait
    )
    headtrack.preview_thread.start()
    monkeypatch.setattr(headtrack, "run_tracking", headtrack.tracking_started.set)

    headtrack.start_tracking()

    assert not headtrack.preview_thread.is_alive()


def test_the_settings_window_tells_the_camera_is_starting():
    """The camera takes a moment, so an empty spot doesn't look broken."""
    assert real_dialog.picture == "Starting camera…"


@pytest.mark.parametrize(
    ("command", "result", "reply"),
    [
        ("tracking settings", True, "Here are the settings."),
        ("show tracking settings", False, "Sorry, the settings window couldn't open."),
    ],
)
@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
def test_the_settings_window_opens_by_voice(
    mock_screen, command, result, reply, window, mock_core_factory
):
    window.open.return_value = result
    mock_core = mock_core_factory(transcribe_values=[command, "stop tracking"])
    headtrack.tracking_active = True

    headtrack.listen_for_tracking_commands(mock_core)

    window.open.assert_called_once()
    assert mock_core.speak.call_args_list[0].args[0] == reply


CLOSED = "Settings closed. The cursor follows your head."


@pytest.mark.parametrize(
    ("command", "showing", "reply"),
    [
        ("close", True, CLOSED),
        ("hide tracking settings", True, CLOSED),
        ("Done.", True, CLOSED),
        ("start tracking", True, CLOSED),
        ("start head tracking", True, CLOSED),
        ("close settings", False, "The settings window isn't open."),
        ("close", False, None),
        ("start tracking", False, None),
    ],
)
@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
def test_the_settings_window_closes_by_voice(
    mock_screen, command, showing, reply, window, mock_core_factory
):
    """Closing the window leaves tracking running."""
    window.close.return_value = showing
    mock_core = mock_core_factory(transcribe_values=[command])
    headtrack.tracking_active = True

    headtrack.listen_for_tracking_commands(mock_core)

    replies = [call.args[0] for call in mock_core.speak.call_args_list]
    assert replies == ([reply] if reply else [])
    assert headtrack.tracking_active is True


@pytest.mark.parametrize("command", ["faster", "next camera", "camera two"])
@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
def test_the_settings_window_follows_the_voice(
    mock_screen, command, two_cameras, window, mock_core_factory
):
    mock_core = mock_core_factory(transcribe_values=[command, "stop tracking"])
    headtrack.tracking_active = True

    headtrack.listen_for_tracking_commands(mock_core)

    window.update.assert_called_once_with(controls_while_tracking())


def test_the_settings_window_says_how_closing_it_goes_on(window):
    """While tracking, closing lets the cursor follow; before, nothing's to close for."""
    headtrack.tracking_active = True
    headtrack.show_settings()
    tracking = (window.description, window.button, window.cancel)
    headtrack.tracking_active = False
    headtrack.show_settings()

    assert 'say "start tracking"' in tracking[0]
    assert tracking[1] == "Start tracking"
    assert tracking[2] == "Cancel"
    assert window.cancel == ""
    assert (window.description, window.button) == ('Say "start tracking" to begin.', "")
    window.open.assert_called_with(headtrack.setting_controls())


@patch.object(headtrack, "listen_for_tracking_commands")
@patch.object(headtrack, "start_tracking", return_value=(True, "Tracking"))
def test_starting_brings_an_open_window_up_to_date(
    mock_start, mock_listen, window, mock_core
):
    """Opened from the Settings before tracking, it then gets its button."""
    headtrack.settings.set("always_show", value=False)
    window.is_open.return_value = True

    def start():
        headtrack.tracking_active = True
        return True, "Tracking"

    mock_start.side_effect = start

    headtrack.handle("start tracking", mock_core)

    assert window.button == "Start tracking"


@pytest.mark.parametrize("tracking", [True, False])
def test_the_cancel_button_stops_tracking(tracking, monkeypatch):
    stop = Mock()
    monkeypatch.setattr(headtrack, "stop_tracking", stop)
    headtrack.tracking_active = tracking

    headtrack.cancel_tracking()

    assert stop.called is tracking


def test_the_settings_window_cancels_tracking():
    assert real_dialog.on_cancel is headtrack.cancel_tracking


def test_stopping_tracking_closes_the_settings_window(window):
    headtrack.stop_tracking()

    window.close.assert_called_once()


def test_without_a_camera_there_is_nothing_to_choose():
    assert headtrack.new_setup() is False


def test_the_preview_is_the_square_tracking_looks_at():
    """The middle of the picture, as the model crops it."""
    cv2 = Mock()
    cv2.resize.side_effect = lambda square, size: np.zeros((*size, 3))
    cv2.imencode.return_value = (True, np.frombuffer(b"jpeg", dtype=np.uint8))
    frame = np.zeros((480, 640, 3))
    frame[:, 80:560] = 1

    jpeg = headtrack.preview(cv2, frame)

    square = cv2.resize.call_args.args[0]
    assert square.shape == (480, 480, 3)
    assert square.min() == 1
    assert jpeg == b"jpeg"


def test_a_preview_that_fails_to_encode():
    cv2 = Mock()
    cv2.imencode.return_value = (False, None)

    assert headtrack.preview(cv2, np.zeros((480, 640, 3))) is None


def test_a_dark_picture():
    """A covered camera's picture is nearly black; a dim room's isn't."""
    dim_room = np.full((480, 640, 3), 75, dtype=np.uint8)
    covered = np.full((480, 640, 3), 2, dtype=np.uint8)

    assert real_is_dark(covered) is True
    assert real_is_dark(dim_room) is False


def test_the_open_window_shows_what_the_camera_sees(monkeypatch, window):
    window.is_open.return_value = True
    monkeypatch.setattr(headtrack, "preview", lambda *args: b"jpeg")

    track(TURN_RIGHT, (1920, 1080), monkeypatch)

    window.show_picture.assert_called_with(b"jpeg")
    assert window.show_picture.call_count < len(TURN_RIGHT)


def test_the_cursor_stays_put_while_the_window_is_open(monkeypatch, window):
    """Showing the camera is all the loop does then, so the picture runs smoothly."""
    window.is_open.return_value = True
    monkeypatch.setattr(headtrack, "preview", lambda *args: b"jpeg")

    assert track(TURN_RIGHT, (1920, 1080), monkeypatch) == []


def test_tracking_calibrates_anew_once_the_window_closes(monkeypatch, window):
    """The head turned right while the window was open is the new straight ahead."""
    window.is_open.side_effect = [False] * 10 + [True] * 5 + [False] * 100
    monkeypatch.setattr(headtrack, "preview", lambda *args: b"jpeg")
    ahead, turned = [(0.0, 0.0)] * 10, [(0.0, -19.0)] * 30

    moves = track(ahead + turned, (1920, 1080), monkeypatch)

    assert moves
    assert {x for _move, x, _y in moves} == {960}


def test_a_closed_window_gets_no_pictures(monkeypatch, window):
    track(TURN_RIGHT, (1920, 1080), monkeypatch)

    window.show_picture.assert_not_called()


def test_a_covered_camera_is_reported(monkeypatch, window, two_cameras):
    """The window opens to say what's wrong, and the cursor stays put."""
    monkeypatch.setattr(headtrack, "is_dark", lambda frame: True)
    frames = TURN_RIGHT + [(0.0, -19.0)] * headtrack.TROUBLE_FRAMES

    moves = track(frames, (1920, 1080), monkeypatch)

    assert moves == []
    window.open.assert_called_once()
    window.show_notice.assert_called_once_with(
        "The camera only sees darkness. Open its cover or the laptop lid. "
        "Or pick another camera below."
    )


def test_a_camera_sending_damaged_pictures_is_not_dark(
    monkeypatch, window, two_cameras
):
    """Dark pictures among damaged ones don't say that the camera is covered."""
    monkeypatch.setattr(headtrack, "is_dark", lambda frame: True)
    monkeypatch.setattr(headtrack, "report_damage", Mock())
    frames = [pose for turn in TURN_RIGHT for pose in (turn, DAMAGED)]

    track(frames * 2, (1920, 1080), monkeypatch)

    window.show_notice.assert_not_called()


def test_a_camera_that_stops_sending_pictures(
    monkeypatch, window, readlog, two_cameras
):
    """It's reported once, and opened again in the hope it comes back."""
    window.is_open.return_value = True
    cv2 = Mock()
    track([None] * (2 * headtrack.TROUBLE_FRAMES), (1920, 1080), monkeypatch, cv2=cv2)

    window.show_notice.assert_called_once_with(
        "The camera stopped sending pictures. Check that it's connected. "
        "Or pick another camera below."
    )
    assert cv2.VideoCapture.call_count == 3
    assert "stopped sending pictures" in readlog().out


def test_a_camera_unplugged_comes_back_under_another_number(
    monkeypatch, window, two_cameras
):
    """A privacy shutter unplugs the camera; once open again, tracking finds it."""
    headtrack.remember_camera(BRIO)
    sysfs = headtrack.VIDEO_DEVICES
    opened = []
    reads = []
    gone = [None] * headtrack.TROUBLE_FRAMES

    def unplug_and_back():
        reads.append(None)
        if len(reads) == 2:
            (sysfs / "video4").rename(sysfs.parent / "unplugged")
        if len(reads) == len(gone) + 2:
            (sysfs.parent / "unplugged").rename(sysfs / "video6")

    cv2 = Mock()
    track(
        [(0.0, 0.0)] + gone + [(0.0, 0.0)] * 3,
        (1920, 1080),
        monkeypatch,
        cameras_seen=opened,
        cv2=cv2,
        meanwhile=unplug_and_back,
    )

    assert opened == [4, 0, 6]
    meanwhile, now = (call.args[0][0] for call in window.update.call_args_list)
    assert (meanwhile["options"], meanwhile["value"]) == (["1. Integrated Camera"], 0)
    assert now["options"][now["value"]] == "2. Logitech BRIO"


def test_without_any_camera_left_none_is_opened(monkeypatch, window):
    cv2 = Mock()
    track([None] * (2 * headtrack.TROUBLE_FRAMES), (1920, 1080), monkeypatch, cv2=cv2)

    assert cv2.VideoCapture.call_count == 1


def test_trouble_with_the_window_unable_to_open(monkeypatch, window):
    """Then the log is the only place it's told."""
    window.open.return_value = False

    headtrack.report_trouble("Something's wrong.", "Fix it.")

    window.show_notice.assert_not_called()


@pytest.mark.parametrize("compressed", [True, False])
def test_the_camera_sends_compressed_pictures(compressed):
    """Uncompressed ones can overwhelm a USB 2 hub and arrive scrambled.

    Compressed ones are checked, unless the camera can't send them.
    """
    cv2 = Mock()
    cap = cv2.VideoCapture.return_value
    cap.get.return_value = cv2.VideoWriter_fourcc.return_value if compressed else 0

    camera = headtrack.open_camera(cv2, 4)

    cv2.VideoCapture.assert_called_once_with(4)
    cv2.VideoWriter_fourcc.assert_called_once_with("M", "J", "P", "G")
    first = cap.set.call_args_list[0].args
    assert first == (cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc.return_value)
    assert bool(camera.compressed) is compressed


# A quantization table that holds what looks like a restart marker, and a scan.
TABLE = b"\xff\xdb\x00\x06\x00\xff\xd1\x10"
SCAN = b"\xff\xda\x00\x04\x01\x02"


def jpeg(*markers, header=TABLE + SCAN, end=b"\xff\xd9"):
    """A JPEG image with restart markers `markers`, as a camera might send it."""
    intervals = b"".join(b"data\xff\x00" + bytes([0xFF, 0xD0 + m]) for m in markers)
    return b"\xff\xd8" + header + intervals + b"data" + end


@pytest.mark.parametrize(
    ("data", "whole"),
    [
        (jpeg(0, 1, 2), True),
        (jpeg(*range(8), 0, 1), True),
        (jpeg(), True),
        (jpeg(0, 1, end=b"\xff\xd9\0\0"), True),
        (jpeg(0, 2, 3), False),
        (jpeg(1, 2), False),
        (jpeg(0, 1, end=b""), False),
        (jpeg(0, 1)[2:], False),
        (jpeg(0, 1, header=b"\xff" + TABLE + SCAN), True),
        (jpeg(0, 1, header=TABLE), False),
        (jpeg(0, 1, header=b"\xff\xdb\x00\x00" + SCAN), False),
    ],
    ids=[
        "whole",
        "markers wrap",
        "no markers",
        "padded",
        "gap",
        "start lost",
        "cut short",
        "no start",
        "filled",
        "no scan",
        "bad length",
    ],
)
def test_whole_jpeg(data, whole):
    """A piece lost on the way leaves a gap in the markers, or an end missing."""
    assert headtrack.whole_jpeg(data) is whole


def camera_sending(*pictures, compressed=True):
    """A camera whose pictures come as JPEG bytes in `pictures`, None failing."""
    frames = [
        (False, None) if data is None else (True, np.frombuffer(data, np.uint8))
        for data in pictures
    ]
    cv2 = Mock(**{"imdecode.return_value": "picture"})
    cap = Mock(**{"read.side_effect": frames, "set.return_value": True})
    return headtrack.Camera(cv2, cap, compressed)


def test_a_whole_picture_is_unpacked():
    camera = camera_sending(jpeg(0, 1))

    assert camera.read() == (True, "picture")


def test_a_damaged_picture_is_left_out():
    """OpenCV would unpack what's there and fill in the rest, as stripes."""
    camera = camera_sending(jpeg(0, 2))

    assert camera.read() == (True, None)
    assert not camera.cv2.imdecode.called


def test_a_picture_that_fails_to_unpack_is_damaged():
    camera = camera_sending(jpeg(0, 1))
    camera.cv2.imdecode.return_value = None

    assert camera.read() == (True, None)
    assert camera.damaged == 1


def test_a_failed_read_stays_one():
    assert camera_sending(None).read() == (False, None)


def test_uncompressed_pictures_pass_as_they_are():
    camera = camera_sending(b"raw", compressed=False)

    ret, frame = camera.read()

    assert ret
    assert frame.tobytes() == b"raw"


def test_the_camera_delegates_to_opencv():
    camera = camera_sending()

    assert camera.isOpened() is camera.cap.isOpened.return_value
    camera.release()
    camera.cap.release.assert_called_once_with()


@pytest.mark.parametrize(
    ("damaged", "reported"),
    [(headtrack.TROUBLE_FRAMES // 2 + 1, True), (headtrack.TROUBLE_FRAMES // 2, False)],
)
def test_mostly_damaged_pictures_are_reported_while_they_last(damaged, reported):
    """A few damaged pictures happen; most of them point to a bad connection."""
    whole = headtrack.TROUBLE_FRAMES - damaged
    pictures = [jpeg(0, 2)] * damaged + [jpeg(0, 1)] * whole
    camera = camera_sending(*pictures * 2)

    for _ in range(headtrack.TROUBLE_FRAMES - 1):
        camera.read()
        assert not camera.mostly_damaged()
    camera.read()
    first = camera.mostly_damaged()
    for _ in range(headtrack.TROUBLE_FRAMES):
        camera.read()

    assert first is reported
    assert camera.mostly_damaged() is reported


@pytest.mark.parametrize("mostly", [True, False])
def test_damage_is_reported_with_a_remedy(monkeypatch, mostly):
    trouble = Mock()
    monkeypatch.setattr(headtrack, "report_trouble", trouble)
    camera = Mock(reported=False, **{"mostly_damaged.return_value": mostly})

    headtrack.report_damage(camera)

    if mostly:
        trouble.assert_called_once_with(
            "The camera's pictures arrive damaged.", "Try another cable or USB port."
        )
    else:
        trouble.assert_not_called()


@pytest.mark.parametrize("window_open", [True, False])
def test_the_damage_notice_shows_again_while_it_lasts(
    monkeypatch, window, two_cameras, window_open
):
    """A whole picture takes it away; the log and a closed window hear it once."""
    trouble = Mock()
    monkeypatch.setattr(headtrack, "report_trouble", trouble)
    window.is_open.return_value = window_open
    camera = Mock(reported=False, **{"mostly_damaged.return_value": True})

    headtrack.report_damage(camera)
    headtrack.report_damage(camera)

    trouble.assert_called_once()
    notice = (
        "The camera's pictures arrive damaged. Try another cable or USB port. "
        "Or pick another camera below."
    )
    shown = [call.args[0] for call in window.show_notice.call_args_list]
    assert shown == ([notice] if window_open else [])


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
def test_other_commands_go_on_to_the_other_plugins(mock_screen, mock_core_factory):
    """E.g. a bigger cursor, which helps most while the head moves it."""
    mock_core = mock_core_factory(transcribe_values=["bigger cursor", "stop tracking"])
    held = []
    mock_core.route_command.side_effect = lambda *a, **k: (
        held.append(headtrack.frozen) or True
    )
    headtrack.tracking_active = True

    headtrack.listen_for_tracking_commands(mock_core)

    mock_core.route_command.assert_called_once_with("bigger cursor", skip="headtrack")
    assert held == [True]
    assert headtrack.frozen is False


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
def test_tracking_goes_on_after_another_plugin_s_command(
    mock_screen, mock_core_factory
):
    mock_core = mock_core_factory(transcribe_values=["bigger cursor", "freeze", "stop"])
    headtrack.tracking_active = True

    headtrack.listen_for_tracking_commands(mock_core)

    replies = [call.args[0] for call in mock_core.speak.call_args_list]
    assert replies == ["Frozen", "Stopped"]


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
def test_saying_head_tracking_while_tracking_changes_nothing(
    mock_screen, mock_core_factory
):
    mock_core = mock_core_factory(transcribe_values=["head tracking", "stop tracking"])
    headtrack.tracking_active = True

    headtrack.listen_for_tracking_commands(mock_core)

    mock_core.route_command.assert_not_called()


@pytest.mark.parametrize("asked", ["route", "tray"])
@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
def test_quitting_through_another_plugin_ends_tracking(
    mock_screen, asked, mock_core_factory
):
    mock_core = mock_core_factory(transcribe_values=["goodbye easyspeak", "freeze"])
    if asked == "route":
        mock_core.route_command.return_value = False
    else:
        mock_core.route_command.side_effect = lambda *a, **k: (
            setattr(mock_core, "exit_requested", True) or True
        )
    headtrack.tracking_active = True

    headtrack.listen_for_tracking_commands(mock_core)

    assert headtrack.tracking_active is False
    mock_core.speak.assert_not_called()


@pytest.fixture
def no_trail_calls():
    trail_calls.clear()
    return trail_calls


def test_the_cursor_leaves_a_trail_while_tracking(no_trail_calls, monkeypatch):
    """It shows how the head moves the cursor, which is hard to see otherwise."""
    track(TURN_RIGHT, (1920, 1080), monkeypatch)

    assert no_trail_calls == [("ShowTrail",), ("HideTrail",)]


def test_the_trail_can_be_turned_off(no_trail_calls, monkeypatch):
    headtrack.settings.set("trail", value=False)

    track(TURN_RIGHT, (1920, 1080), monkeypatch)

    assert no_trail_calls == [("HideTrail",)]


@pytest.mark.parametrize(
    ("command", "shown"),
    [("show trail", True), ("hide trail", False), ("no trail", False)],
)
@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
def test_the_trail_is_set_by_voice(
    mock_screen, command, shown, window, mock_core_factory, monkeypatch
):
    calls = []
    monkeypatch.setattr(headtrack, "dbus_call", lambda *call: calls.append(call))
    mock_core = mock_core_factory(transcribe_values=[command, "stop tracking"])
    headtrack.tracking_active = True

    headtrack.listen_for_tracking_commands(mock_core)

    assert headtrack.trail() is shown
    assert calls == [("ShowTrail" if shown else "HideTrail",)]
    window.update.assert_called_once()
    reply = mock_core.speak.call_args_list[0].args[0]
    assert "trail" not in reply.lower()


def test_the_trail_is_set_in_the_window(monkeypatch):
    calls = []
    monkeypatch.setattr(headtrack, "dbus_call", lambda *call: calls.append(call))

    headtrack.change_setting("trail", value=False)
    assert headtrack.trail() is False
    assert calls == []

    headtrack.tracking_active = True
    headtrack.change_setting("trail", value=True)
    assert calls == [("ShowTrail",)]


@pytest.mark.parametrize(("tracking", "hidden"), [(True, True), (False, False)])
def test_exiting_while_tracking_hides_the_trail(tracking, hidden, monkeypatch):
    calls = []
    monkeypatch.setattr(headtrack, "dbus_call", lambda *call: calls.append(call))
    monkeypatch.setattr(headtrack, "stop_event", headtrack.threading.Event())
    headtrack.tracking_active = tracking

    headtrack.cleanup()

    assert calls == ([("HideTrail",)] if hidden else [])
    assert headtrack.stop_event.is_set() is hidden


# An ultrawide monitor, and the laptop's smaller panel to its right, lower down.
WIDE = (0, 0, 3440, 1440)
LAPTOP = (3440, 360, 1728, 1080)


def test_the_desktop_spans_all_screens():
    area = headtrack.Desktop([WIDE, LAPTOP], "MovePointer")

    assert (area.left, area.top, area.width, area.height) == (0, 0, 5168, 1440)


@pytest.mark.parametrize(
    ("point", "nearest"),
    [
        ((100, 100), (100, 100)),
        ((4000, 100), (4000, 365)),
        ((5500, 2000), (5163, 1435)),
        ((-50, 700), (5, 700)),
    ],
)
def test_the_cursor_stays_on_a_screen(point, nearest):
    """A corner beside the smaller screen, or beyond the edges, is on no screen."""
    area = headtrack.Desktop([WIDE, LAPTOP], "MovePointer")

    assert area.nearest(*point) == nearest


@patch.object(headtrack, "dbus_call", return_value=True)
def test_the_cursor_moves_over_the_whole_desktop(mock_dbus, monkeypatch):
    monkeypatch.setattr(headtrack, "monitors", lambda: [WIDE, LAPTOP])

    assert headtrack.desktop().move(4000, 100) == (4000, 365)
    mock_dbus.assert_called_once_with("MovePointer", 4000, 365)


def test_an_extension_not_yet_reloaded_keeps_the_cursor_on_the_primary(monkeypatch):
    """Updated since login, GNOME still runs the old extension, without MovePointer.

    It lists the screens, yet can't move the cursor across them, so head tracking
    goes on with the primary screen alone, until tracking starts again. That
    screen needn't start in the desktop's top left corner: here the laptop is to
    its left, and `MoveTo` counts from the primary screen's own corner.
    """
    primary, laptop = (1920, 0, 3440, 1440), (0, 1001, 1920, 1200)
    monkeypatch.setattr(headtrack, "monitors", lambda: [primary, laptop])
    moves = Mock(side_effect=lambda method, *_: method == "MoveTo")
    monkeypatch.setattr(headtrack, "dbus_call", moves)
    area = headtrack.desktop()

    assert area.move(500, 1500) == (1925, 1435)
    assert area.move(1940, 700) == (1940, 700)
    headtrack.desktop().move(3000, 600)

    assert moves.call_args_list == [
        call("MovePointer", 500, 1500),
        call("MoveTo", 5, 1435),
        call("MoveTo", 20, 700),
        call("MoveTo", 1080, 600),
    ]


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
def test_without_the_layout_the_cursor_stays_on_the_primary(mock_dbus, _size):
    """An extension loaded before `GetMonitors` existed only moves it there."""
    headtrack.desktop().move(2500, 500)

    mock_dbus.assert_called_once_with("MoveTo", 1915, 500)


@pytest.mark.parametrize(
    ("returncode", "stdout", "screens"),
    [
        (
            0,
            (
                '(\'[{"index": 0, "x": 0, "y": 0, "width": 3440, '
                '"height": 1440, "primary": true, "connector": "DP-1"}, '
                '{"index": 1, "x": 3440, "y": 360, "width": 1728, '
                '"height": 1080, "primary": false, "connector": "eDP-1"}]\',)\n'
            ),
            [WIDE, LAPTOP],
        ),
        (
            0,
            (
                '(\'[{"index": 0, "x": 3440, "y": 360, "width": 1728, '
                '"height": 1080, "primary": false, "connector": "eDP-1"}, '
                '{"index": 1, "x": 0, "y": 0, "width": 3440, '
                '"height": 1440, "primary": true, "connector": "DP-1"}]\',)\n'
            ),
            [WIDE, LAPTOP],
        ),
        (1, "", None),
        (0, "('[]',)\n", None),
        (0, "garbage", None),
    ],
)
@patch.object(headtrack, "host_run")
def test_monitors_reads_the_layout(mock_host_run, returncode, stdout, screens):
    mock_host_run.return_value = Mock(returncode=returncode, stdout=stdout)

    assert REAL_MONITORS() == screens
    assert mock_host_run.call_args.args[0][8] == "org.easyspeak.Desktop.GetMonitors"


@patch.object(headtrack, "dbus_call", return_value=True)
def test_a_nudge_moves_across_the_screens(mock_dbus, mock_core, monkeypatch):
    """Nudged right from the wide screen's edge, the cursor reaches the laptop."""
    monkeypatch.setattr(headtrack, "monitors", lambda: [WIDE, LAPTOP])
    headtrack.tracking_active = True
    headtrack.frozen = True
    headtrack.cursor_x, headtrack.cursor_y = 3430, 700
    mock_core.wait_for_speech.side_effect = [b"audio1", b"audio2"]
    mock_core.record_until_silence.return_value = b"more_audio"
    mock_core.transcribe.side_effect = ["nudge right", "stop"]

    headtrack.listen_for_tracking_commands(mock_core)

    assert call("MovePointer", 3445, 700) in mock_dbus.call_args_list


@patch.object(headtrack, "dbus_call", return_value=True)
def test_tracking_moves_the_cursor_over_all_screens(mock_dbus, monkeypatch):
    """Head turning right, the cursor goes onto the laptop and stays on screens.

    The layout is read again while tracking, for a screen plugged in or out.
    """
    layouts = Mock(return_value=[WIDE, LAPTOP])
    monkeypatch.setattr(headtrack, "monitors", layouts)
    monkeypatch.setattr(headtrack, "LAYOUT_REFRESH", -1)
    frames = [[[0.0], [0.0], [0.0]]] * 10 + [[[0.0], [-i], [0.0]] for i in range(60)]
    mock_cap = Mock(**{"isOpened.return_value": True})
    reads = iter([(True, Mock())] * len(frames))

    def read():
        frame = next(reads, None)
        if frame is None:
            headtrack.stop_event.set()
            return (False, None)
        return frame

    mock_cap.read.side_effect = read
    predictions = iter(frames)
    mock_model = Mock(**{"predict.side_effect": lambda _: tuple(next(predictions))})
    mock_cv2 = Mock(**{"VideoCapture.return_value": mock_cap})
    with (
        patch.dict(
            "sys.modules",
            {
                "cv2": mock_cv2,
                "sixdrepnet": Mock(SixDRepNet=Mock(return_value=mock_model)),
            },
        ),
        patch("time.sleep"),
    ):
        headtrack.tracking_active = True
        headtrack.stop_event.clear()
        headtrack.run_tracking()

    moves = [c.args[1:] for c in mock_dbus.call_args_list if c.args[0] == "MovePointer"]
    area = headtrack.Desktop([WIDE, LAPTOP], "MovePointer")
    assert moves
    assert all(area.nearest(*point) == point for point in moves)
    assert max(x for x, _ in moves) > WIDE[2]
    assert layouts.call_count > 1


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
def test_a_command_after_the_wake_word_goes_on_tracking(_dbus, _size, mock_core):
    """Left after a while without commands, the mode opens again with the next one.

    The camera still steers the cursor, and the user was told to say the wake
    word to go on, so "click" clicks, and the mode takes the commands after it.
    """
    headtrack.tracking_active = True
    headtrack.cursor_x, headtrack.cursor_y = 100, 200
    mock_core.wait_for_speech.return_value = b"audio"
    mock_core.record_until_silence.return_value = b"more_audio"
    mock_core.transcribe.side_effect = ["double click", "stop"]

    assert headtrack.handle("click", mock_core) is True

    clicks = [c.args[0] for c in _dbus.call_args_list if "Click" in c.args[0]]
    assert clicks == ["Click", "DoubleClick"]
    assert headtrack.tracking_active is False
    assert headtrack.in_tracking_mode is False


def test_another_mode_passing_a_command_on_doesnt_nest_tracking(mock_core):
    """Inside the tracking mode, as with the grid opened from it, it stays one."""
    headtrack.tracking_active = True
    headtrack.in_tracking_mode = True
    try:
        assert headtrack.handle("click", mock_core) is None
    finally:
        headtrack.in_tracking_mode = False
    assert not mock_core.transcribe.called


@pytest.mark.parametrize(
    ("heard", "method"),
    [
        ("like", "Click"),
        ("Like.", "Click"),
        ("right? like", "RightClick"),
    ],
)
@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
def test_a_click_heard_as_like(mock_dbus, _size, heard, method, mock_core):
    """Inside tracking, a lone "like" can only be a click, misheard."""
    headtrack.tracking_active = True
    mock_core.wait_for_speech.return_value = b"audio"
    mock_core.record_until_silence.return_value = b"more_audio"
    mock_core.transcribe.side_effect = [heard, "stop"]

    headtrack.listen_for_tracking_commands(mock_core)

    assert [c.args[0] for c in mock_dbus.call_args_list] == [method]


@pytest.mark.parametrize("heard", ["nudge left", "notch left", "nudge, left"])
@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
def test_a_nudge_freezes_the_cursor(mock_dbus, _size, heard, mock_core):
    """Else the head would take the cursor back with the next camera frame."""
    headtrack.tracking_active = True
    headtrack.frozen = False
    headtrack.cursor_x, headtrack.cursor_y = 500, 500
    mock_core.wait_for_speech.return_value = b"audio"
    mock_core.record_until_silence.return_value = b"more_audio"
    mock_core.transcribe.side_effect = [heard, "stop"]

    headtrack.listen_for_tracking_commands(mock_core)

    assert mock_dbus.call_args_list == [call("MoveTo", 485, 500)]
    assert mock_core.speak.call_args_list[0].args[0] == "Frozen"


@patch.object(headtrack, "get_screen_size", return_value=(1920, 1080))
@patch.object(headtrack, "dbus_call", return_value=True)
def test_a_direction_alone_leaves_a_following_cursor_to_others(
    mock_dbus, _size, mock_core
):
    """As "volume up" is for the system plugin while the head steers the cursor."""
    headtrack.tracking_active = True
    headtrack.frozen = False
    mock_core.wait_for_speech.return_value = b"audio"
    mock_core.record_until_silence.return_value = b"more_audio"
    mock_core.transcribe.side_effect = ["volume up", "stop"]
    mock_core.route_command.return_value = True

    headtrack.listen_for_tracking_commands(mock_core)

    mock_core.route_command.assert_called_once_with("volume up", skip="headtrack")
    assert not mock_dbus.called
