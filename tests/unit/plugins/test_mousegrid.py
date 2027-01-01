"""Tests for the mousegrid plugin module."""

import importlib
import json
from unittest.mock import Mock, patch

import pytest
from easyspeak.core.i18n import translator

mousegrid_plugin = importlib.import_module("easyspeak.plugins.mousegrid")


@pytest.fixture(autouse=True)
def reset_mousegrid_state():
    """Reset mousegrid plugin global state before and after each test."""
    # Reset to clean state before test
    mousegrid_plugin.grid_active = False
    mousegrid_plugin.grid_bounds = None
    mousegrid_plugin.screen_size = None
    mousegrid_plugin.monitor = None
    mousegrid_plugin.connector = ""
    mousegrid_plugin.last_bounds = None
    mousegrid_plugin.last_screen = None
    mousegrid_plugin.drag_start = None
    mousegrid_plugin.last_maybe_meant = None
    mousegrid_plugin.declined = False

    yield

    # Cleanup after test
    mousegrid_plugin.grid_active = False
    mousegrid_plugin.grid_bounds = None
    mousegrid_plugin.screen_size = None
    mousegrid_plugin.monitor = None
    mousegrid_plugin.connector = ""
    mousegrid_plugin.last_bounds = None
    mousegrid_plugin.last_screen = None
    mousegrid_plugin.drag_start = None


def test_setup(mock_core):
    """setup() stores the core reference. Installing/refreshing/enabling the
    GNOME extension is core's job now (easyspeak.core.gnome_extension), not
    the plugin's."""
    mousegrid_plugin.setup(mock_core)

    assert mousegrid_plugin.core is mock_core


@patch("subprocess.run", return_value=Mock(returncode=0, stdout="", stderr=""))
def test_host_run(mock_subprocess_run):
    """When host_run is called then it executes subprocess with capture_output and text."""
    cmd = ["test", "command"]

    result = mousegrid_plugin.host_run(cmd)

    assert mock_subprocess_run.call_args.args[0] == cmd
    assert mock_subprocess_run.call_args.kwargs["capture_output"] is True
    assert mock_subprocess_run.call_args.kwargs["text"] is True
    assert result.returncode == 0


@patch("subprocess.run", side_effect=FileNotFoundError(2, "No such file or directory"))
def test_host_run_missing_executable(_mock_subprocess_run):
    """A missing executable (e.g. gdbus on headless WSL) returns a failed result."""
    result = mousegrid_plugin.host_run(["gdbus", "call"])

    assert result.returncode == 1


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_cleanup(mock_dbus_call):
    """When cleanup is called then it hides the grid via dbus."""
    mousegrid_plugin.cleanup()

    assert mock_dbus_call.call_args.args == ("Hide",)


@pytest.mark.parametrize(
    ["method", "args", "expected_returncode", "expected_result"],
    [
        ("Show", [1920, 1080], 0, "()\n"),
        ("Hide", [], 0, "()\n"),
        ("Update", [100, 200, 300, 400], 0, "()\n"),
        ("Click", [500, 600], 0, "()\n"),
        ("GetScreenSize", [], 0, "(1920, 1080)\n"),
        ("Show", [1920, 1080], 1, None),
    ],
)
@patch.object(mousegrid_plugin, "host_run")
def test_dbus_call(mock_host_run, method, args, expected_returncode, expected_result):
    """When dbus_call is invoked then it constructs gdbus command and returns the reply."""
    mock_host_run.return_value = Mock(
        returncode=expected_returncode, stdout=expected_result or ""
    )

    result = mousegrid_plugin.dbus_call(method, *args)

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
        ("((1920, 1080),)\n", (1920, 1080)),
        ("((2560, 1440),)\n", (2560, 1440)),
        ("((3840, 2160),)\n", (3840, 2160)),
        ("invalid output", (1920, 1080)),
        ("", (1920, 1080)),
    ],
)
@patch.object(mousegrid_plugin, "host_run")
def test_get_screen_size(mock_host_run, stdout, expected_size):
    """When get_screen_size is called then it parses screen dimensions from gdbus output."""
    mock_host_run.return_value = Mock(returncode=0, stdout=stdout)

    result = mousegrid_plugin.get_screen_size()

    assert result == expected_size


@patch.object(mousegrid_plugin, "host_run", return_value=Mock(returncode=1, stdout=""))
def test_get_screen_size_with_failure(mock_host_run):
    """When get_screen_size fails then it returns default dimensions."""
    result = mousegrid_plugin.get_screen_size()

    assert result == (1920, 1080)


@patch.object(mousegrid_plugin, "host_run")
def test_get_screen_size_with_fallback_to_drm(mock_host_run):
    """When get_screen_size fails to parse gdbus but finds drm modes then it parses drm output."""
    # First call (gdbus) succeeds but has invalid format, second call (drm) succeeds
    mock_host_run.side_effect = [
        Mock(returncode=0, stdout="invalid"),
        Mock(returncode=0, stdout="2560x1440@60\n1920x1080@60\n"),
    ]

    result = mousegrid_plugin.get_screen_size()

    assert result == (2560, 1440)


@patch.object(mousegrid_plugin, "host_run")
def test_get_screen_size_drm_fallback_when_gdbus_returncode_nonzero(mock_host_run):
    """When gdbus fails outright get_screen_size still parses drm output (PR #48)."""
    mock_host_run.side_effect = [
        Mock(returncode=1, stdout=""),
        Mock(returncode=0, stdout="2560x1440@60\n"),
    ]

    result = mousegrid_plugin.get_screen_size()

    assert result == (2560, 1440)


@pytest.mark.parametrize(
    ["text", "expected"],
    [
        ("3 7 5", [3, 7, 5]),
        ("1", [1]),
        ("9", [9]),
        ("one two three", [1, 2, 3]),
        ("four five six", [4, 5, 6]),
        ("seven eight nine", [7, 8, 9]),
        ("tree for five", [3, 4, 5]),
        ("won tu free", [1, 2, 3]),
        ("ate nein", [8, 9]),
        ("no numbers", []),
        ("0", []),
        ("zero", []),
    ],
)
def test_parse_number_sequence(text, expected):
    """When parse_number_sequence is called then it extracts zone numbers from text."""
    result = mousegrid_plugin.parse_number_sequence(text)

    assert result == expected


@pytest.mark.parametrize(
    ["text", "expected"],
    [
        ("nudge up 5", 5),
        ("scroll down 3", 3),
        ("up", 1),
        ("down seven", 7),
        ("left three", 3),
        ("no numbers", 1),
        ("twenty five", 5),
    ],
)
def test_parse_count(text, expected):
    """When parse_count is called then it extracts repeat count from text."""
    result = mousegrid_plugin.parse_count(text)

    assert result == expected


@pytest.mark.parametrize(
    ["text", "expected"],
    [
        ("nudge up", "up"),
        ("scroll down", "down"),
        ("move left", "left"),
        ("go right", "right"),
        ("north", "up"),
        ("south", "down"),
        ("west", "left"),
        ("east", "right"),
        ("no direction", None),
    ],
)
def test_parse_direction(text, expected):
    """When parse_direction is called then it extracts direction from text."""
    result = mousegrid_plugin.parse_direction(text)

    assert result == expected


def test_get_center_with_bounds():
    """When get_center is called with grid_bounds set then it returns center coordinates."""
    mousegrid_plugin.grid_bounds = (100, 200, 300, 400)

    result = mousegrid_plugin.get_center()

    assert result == (250, 400)


def test_get_center_without_bounds():
    """When get_center is called without grid_bounds then it returns None."""
    mousegrid_plugin.grid_bounds = None

    result = mousegrid_plugin.get_center()

    assert result is None


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
@patch.object(mousegrid_plugin, "get_screen_size", return_value=(1920, 1080))
def test_show_grid(mock_screen_size, mock_dbus_call, mock_core):
    """When show_grid is called then it initializes grid state and shows grid."""
    mousegrid_plugin.core = mock_core
    mousegrid_plugin.grid_active = False

    mousegrid_plugin.show_grid()

    assert mousegrid_plugin.grid_active is True
    assert mousegrid_plugin.grid_bounds == (0, 0, 1920, 1080)
    assert mousegrid_plugin.screen_size == (1920, 1080)
    assert mock_dbus_call.call_args.args == ("Show", 1920, 1080)
    assert mock_core.speak.call_args.args[0] == "Grid"


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
@patch.object(mousegrid_plugin, "get_screen_size", return_value=(1920, 1080))
def test_show_grid_when_already_active(mock_screen_size, mock_dbus_call, mock_core):
    """When show_grid is called while grid is active then it does nothing."""
    mousegrid_plugin.core = mock_core
    mousegrid_plugin.grid_active = True

    mousegrid_plugin.show_grid()

    assert not mock_dbus_call.called
    assert not mock_core.speak.called


@patch.object(mousegrid_plugin, "dbus_call", return_value=None)
@patch.object(mousegrid_plugin, "get_screen_size", return_value=(1920, 1080))
@pytest.mark.parametrize(
    ("desktop", "reply"),
    [
        ("GNOME", "I couldn't show the grid. Is the EasySpeak extension enabled?"),
        ("KDE", "The mouse grid only works on GNOME so far."),
    ],
)
def test_show_grid_with_failure(
    mock_screen_size, mock_dbus_call, mock_core, monkeypatch, desktop, reply
):
    """When show_grid fails to show grid then it says why and stays inactive."""
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", desktop)
    mousegrid_plugin.core = mock_core
    mousegrid_plugin.grid_active = False

    mousegrid_plugin.show_grid()

    assert mousegrid_plugin.grid_active is False
    mock_core.speak.assert_called_once_with(reply)


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_close_grid(mock_dbus_call):
    """When close_grid is called then it hides grid and resets state."""
    mousegrid_plugin.grid_active = True
    mousegrid_plugin.grid_bounds = (0, 0, 1920, 1080)

    mousegrid_plugin.close_grid()

    assert mousegrid_plugin.grid_active is False
    assert mousegrid_plugin.grid_bounds is None
    assert mock_dbus_call.call_args.args == ("Hide",)


@pytest.mark.parametrize(
    ["zone", "initial_bounds", "expected_bounds"],
    [
        (1, (0, 0, 1920, 1080), (0, 0, 640, 360)),
        (2, (0, 0, 1920, 1080), (640, 0, 640, 360)),
        (3, (0, 0, 1920, 1080), (1280, 0, 640, 360)),
        (4, (0, 0, 1920, 1080), (0, 360, 640, 360)),
        (5, (0, 0, 1920, 1080), (640, 360, 640, 360)),
        (6, (0, 0, 1920, 1080), (1280, 360, 640, 360)),
        (7, (0, 0, 1920, 1080), (0, 720, 640, 360)),
        (8, (0, 0, 1920, 1080), (640, 720, 640, 360)),
        (9, (0, 0, 1920, 1080), (1280, 720, 640, 360)),
    ],
)
@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_update_grid(mock_dbus_call, zone, initial_bounds, expected_bounds):
    """When update_grid is called with a zone then it zooms to that zone."""
    mousegrid_plugin.grid_active = True
    mousegrid_plugin.grid_bounds = initial_bounds
    mousegrid_plugin.screen_size = (1920, 1080)

    result = mousegrid_plugin.update_grid(zone)

    assert result is True
    assert mousegrid_plugin.grid_bounds == expected_bounds
    assert mock_dbus_call.call_args.args[0] == "Update"
    assert mock_dbus_call.call_args.args[1:] == expected_bounds


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_update_grid_with_invalid_zone(mock_dbus_call):
    """When update_grid is called with invalid zone then it returns False."""
    mousegrid_plugin.grid_active = True
    mousegrid_plugin.grid_bounds = (0, 0, 1920, 1080)

    result = mousegrid_plugin.update_grid(0)

    assert result is False
    assert not mock_dbus_call.called


@pytest.mark.parametrize(
    ["zone", "initial_bounds", "screen_size", "expected_bounds"],
    [
        # Zone would go negative X, should clamp to 0
        (1, (-50, 0, 150, 150), (1920, 1080), (0, 0, 50, 50)),
        # Zone would go negative Y, should clamp to 0
        (1, (0, -50, 150, 150), (1920, 1080), (0, 0, 50, 50)),
        # Zone would exceed screen width, should clamp
        (3, (1800, 0, 300, 300), (1920, 1080), (1820, 0, 100, 100)),
        # Zone would exceed screen height, should clamp
        (7, (0, 980, 300, 300), (1920, 1080), (0, 980, 100, 100)),
    ],
)
@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_update_grid_with_clamping(
    mock_dbus_call, zone, initial_bounds, screen_size, expected_bounds
):
    """When update_grid creates bounds that go off-screen then it clamps them to screen edges."""
    mousegrid_plugin.grid_active = True
    mousegrid_plugin.grid_bounds = initial_bounds
    mousegrid_plugin.screen_size = screen_size

    result = mousegrid_plugin.update_grid(zone)

    assert result is True
    assert mousegrid_plugin.grid_bounds == expected_bounds


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_update_grid_without_grid_active(mock_dbus_call):
    """When update_grid is called while grid is not active then it returns False."""
    mousegrid_plugin.grid_active = False

    result = mousegrid_plugin.update_grid(5)

    assert result is False
    assert not mock_dbus_call.called


@patch.object(mousegrid_plugin, "update_grid", return_value=True)
def test_process_zones(mock_update_grid):
    """When process_zones is called with multiple zones then it updates grid for each zone."""
    zones = [3, 7, 5]

    mousegrid_plugin.process_zones(zones)

    assert mock_update_grid.call_count == 3
    assert mock_update_grid.call_args_list[0].args == (3,)
    assert mock_update_grid.call_args_list[1].args == (7,)
    assert mock_update_grid.call_args_list[2].args == (5,)


@pytest.mark.parametrize(
    ["click_type", "expected_method"],
    [
        ("click", "Click"),
        ("double", "DoubleClick"),
        ("right", "RightClick"),
        ("middle", "MiddleClick"),
    ],
)
@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_do_click(mock_dbus_call, click_type, expected_method):
    """When do_click is called then it performs click at center and closes grid."""
    mousegrid_plugin.grid_active = True
    mousegrid_plugin.grid_bounds = (100, 200, 300, 400)

    result = mousegrid_plugin.do_click(click_type)

    assert result is True
    assert mousegrid_plugin.grid_active is False
    assert mousegrid_plugin.grid_bounds is None
    assert mousegrid_plugin.last_bounds == (100, 200, 300, 400)
    assert mock_dbus_call.call_args.args == (expected_method, 250, 400)


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_do_click_without_bounds(mock_dbus_call):
    """When do_click is called without grid_bounds then it returns False."""
    mousegrid_plugin.grid_bounds = None

    result = mousegrid_plugin.do_click("click")

    assert result is False
    assert not mock_dbus_call.called


@pytest.mark.parametrize(
    ["direction", "count"],
    [
        ("up", 1),
        ("down", 3),
        ("left", 5),
        ("right", 2),
    ],
)
@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_do_scroll(mock_dbus_call, direction, count):
    """When do_scroll is called then it scrolls at center and closes grid."""
    mousegrid_plugin.grid_active = True
    mousegrid_plugin.grid_bounds = (100, 200, 300, 400)

    result = mousegrid_plugin.do_scroll(direction, count)

    assert result is True
    assert mousegrid_plugin.grid_active is False
    assert mousegrid_plugin.grid_bounds is None
    assert mousegrid_plugin.last_bounds == (100, 200, 300, 400)
    assert mock_dbus_call.call_args.args == ("Scroll", 250, 400, direction, count)


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_do_scroll_without_bounds(mock_dbus_call):
    """When do_scroll is called without grid_bounds then it returns False."""
    mousegrid_plugin.grid_bounds = None

    result = mousegrid_plugin.do_scroll("down", 1)

    assert result is False
    assert not mock_dbus_call.called


@pytest.mark.parametrize(
    ["direction", "count", "initial_bounds", "expected_bounds"],
    [
        ("up", 1, (100, 100, 300, 400), (100, 80, 300, 400)),
        ("down", 1, (100, 100, 300, 400), (100, 120, 300, 400)),
        ("left", 1, (100, 100, 300, 400), (80, 100, 300, 400)),
        ("right", 1, (100, 100, 300, 400), (120, 100, 300, 400)),
        ("up", 3, (100, 100, 300, 400), (100, 40, 300, 400)),
        ("down", 2, (100, 100, 300, 400), (100, 140, 300, 400)),
    ],
)
@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_nudge_grid(mock_dbus_call, direction, count, initial_bounds, expected_bounds):
    """When nudge_grid is called then it moves grid in specified direction."""
    mousegrid_plugin.grid_bounds = initial_bounds
    mousegrid_plugin.screen_size = (1920, 1080)

    result = mousegrid_plugin.nudge_grid(direction, count)

    assert result is True
    assert mousegrid_plugin.grid_bounds == expected_bounds
    assert mock_dbus_call.call_args.args[0] == "Update"
    assert mock_dbus_call.call_args.args[1:] == expected_bounds


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_nudge_grid_clamping_at_edges(mock_dbus_call):
    """When nudge_grid moves beyond screen edges then it clamps to screen bounds."""
    mousegrid_plugin.grid_bounds = (10, 10, 300, 400)
    mousegrid_plugin.screen_size = (1920, 1080)

    mousegrid_plugin.nudge_grid("up", 1)
    assert mousegrid_plugin.grid_bounds == (10, 0, 300, 400)

    mousegrid_plugin.grid_bounds = (10, 10, 300, 400)
    mousegrid_plugin.nudge_grid("left", 1)
    assert mousegrid_plugin.grid_bounds == (0, 10, 300, 400)


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_nudge_grid_without_bounds(mock_dbus_call):
    """When nudge_grid is called without grid_bounds then it returns False."""
    mousegrid_plugin.grid_bounds = None

    result = mousegrid_plugin.nudge_grid("up", 1)

    assert result is False
    assert not mock_dbus_call.called


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_start_drag(mock_dbus_call):
    """When start_drag is called then it marks drag start and resets grid to full screen."""
    mousegrid_plugin.grid_bounds = (100, 200, 300, 400)
    mousegrid_plugin.screen_size = (1920, 1080)

    result = mousegrid_plugin.start_drag()

    assert result is True
    assert mousegrid_plugin.drag_start == (250, 400)
    assert mousegrid_plugin.grid_bounds == (0, 0, 1920, 1080)
    assert mock_dbus_call.call_count == 2
    assert mock_dbus_call.call_args_list[0].args == ("StartDrag", 250, 400)
    assert mock_dbus_call.call_args_list[1].args == ("Update", 0, 0, 1920, 1080)


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_start_drag_without_bounds(mock_dbus_call):
    """When start_drag is called without grid_bounds then it returns False."""
    mousegrid_plugin.grid_bounds = None

    result = mousegrid_plugin.start_drag()

    assert result is False
    assert not mock_dbus_call.called


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_end_drag(mock_dbus_call):
    """When end_drag is called then it completes drag and closes grid."""
    mousegrid_plugin.drag_start = (100, 200)
    mousegrid_plugin.grid_active = True
    mousegrid_plugin.grid_bounds = (300, 400, 500, 600)

    result = mousegrid_plugin.end_drag()

    assert result is True
    assert mousegrid_plugin.drag_start is None
    assert mousegrid_plugin.grid_active is False
    assert mousegrid_plugin.grid_bounds is None
    assert mousegrid_plugin.last_bounds == (300, 400, 500, 600)
    assert mock_dbus_call.call_args.args == ("EndDrag", 550, 700)


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_end_drag_without_drag_start(mock_dbus_call):
    """When end_drag is called without drag_start then it returns False."""
    mousegrid_plugin.drag_start = None
    mousegrid_plugin.grid_bounds = (300, 400, 500, 600)

    result = mousegrid_plugin.end_drag()

    assert result is False
    assert not mock_dbus_call.called


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_end_drag_without_bounds(mock_dbus_call):
    """When end_drag is called without grid_bounds then it returns False."""
    mousegrid_plugin.drag_start = (100, 200)
    mousegrid_plugin.grid_bounds = None

    result = mousegrid_plugin.end_drag()

    assert result is False
    assert not mock_dbus_call.called


@pytest.mark.parametrize(
    ["command"],
    [
        ["grid"],
        ["mouse"],
        ["pointer"],
        ["grit"],
        ["grip"],
        ["show the grid"],
        ["mouse grid"],
        ["mouse great"],
    ],
)
@patch.object(mousegrid_plugin, "listen_for_grid_commands")
@patch.object(mousegrid_plugin, "show_grid")
def test_handle_show_grid_commands(mock_show_grid, mock_listen, command, mock_core):
    """When handle receives a grid trigger command then it shows grid and listens."""
    result = mousegrid_plugin.handle(command, mock_core)

    assert result is True
    assert mock_show_grid.called
    assert mock_listen.call_args.args[0] == mock_core


@pytest.mark.parametrize(
    ["command"],
    [
        ["upgrade"],
        ["degrade the image"],
        ["congratulations"],
    ],
)
@patch.object(mousegrid_plugin, "listen_for_grid_commands")
@patch.object(mousegrid_plugin, "show_grid")
def test_handle_ignores_words_merely_containing_a_trigger(
    mock_show_grid, mock_listen, command, mock_core
):
    """When a trigger only appears inside a longer word then the grid stays closed."""
    result = mousegrid_plugin.handle(command, mock_core)

    assert result is None
    assert not mock_show_grid.called


@pytest.mark.parametrize(
    "command",
    [
        "bigger cursor",
        "make the pointer smaller",
        "cursor más grande",
        "giant cursor",
        "giant pointer",
        "tiny cursor",
        "tiny pointer",
        "cursor gigante",
        "medium cursor",
        "large pointer",
        "small pointer",
        "big cursor",
        "cursor grande",
        "großer cursor",
        "cursor kleiner",
    ],
)
@patch.object(mousegrid_plugin, "show_grid")
def test_handle_leaves_the_cursor_size_to_the_system_plugin(
    mock_show_grid, command, mock_core
):
    assert mousegrid_plugin.handle(command, mock_core) is None
    assert not mock_show_grid.called


@patch.object(mousegrid_plugin, "listen_for_grid_commands")
@patch.object(mousegrid_plugin, "show_grid")
def test_handle_again_ignores_words_containing_a_trigger(
    mock_show_grid, mock_listen, mock_core
):
    """When "again" only appears inside a longer word then the grid is not reopened."""
    mousegrid_plugin.last_bounds = (100, 200, 300, 400)

    result = mousegrid_plugin.handle("against the wall", mock_core)

    assert result is None
    assert not mock_show_grid.called
    assert not mock_listen.called


@pytest.mark.parametrize(
    ["command"],
    [
        ["grid close"],
        ["grid hide"],
    ],
)
@patch.object(mousegrid_plugin, "listen_for_grid_commands")
@patch.object(mousegrid_plugin, "show_grid")
def test_handle_grid_close_commands(mock_show_grid, mock_listen, command, mock_core):
    """Closing the grid while it isn't open takes the command and does nothing."""
    result = mousegrid_plugin.handle(command, mock_core)

    assert result is True
    assert not mock_show_grid.called


@patch.object(mousegrid_plugin, "listen_for_grid_commands")
@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
@patch.object(mousegrid_plugin, "get_screen_size", return_value=(1920, 1080))
def test_handle_again_command(mock_screen_size, mock_dbus_call, mock_listen, mock_core):
    """When handle receives again command then it reopens grid at last position."""
    mousegrid_plugin.last_bounds = (100, 200, 300, 400)
    mousegrid_plugin.last_screen = (None, (1920, 1080), "")

    result = mousegrid_plugin.handle("again", mock_core)

    assert result is True
    assert mousegrid_plugin.grid_active is True
    assert mousegrid_plugin.grid_bounds == (100, 200, 300, 400)
    assert mock_core.speak.call_args.args[0] == "Grid"
    assert mock_listen.call_args.args[0] == mock_core


@patch.object(mousegrid_plugin, "listen_for_grid_commands")
@patch.object(mousegrid_plugin, "dbus_call", return_value=None)
@patch.object(mousegrid_plugin, "get_screen_size", return_value=(1920, 1080))
def test_handle_again_command_when_the_grid_cant_show(
    mock_screen_size, mock_dbus_call, mock_listen, mock_core, monkeypatch
):
    """When the grid can't be reopened then it says so instead of "Grid"."""
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    mousegrid_plugin.grid_active = False
    mousegrid_plugin.last_bounds = (100, 200, 300, 400)
    mousegrid_plugin.last_screen = (None, (1920, 1080), "")

    assert mousegrid_plugin.handle("again", mock_core) is True
    assert mousegrid_plugin.grid_active is False
    mock_core.speak.assert_called_once_with(
        "The mouse grid only works on GNOME so far."
    )
    assert not mock_listen.called


@patch.object(mousegrid_plugin, "listen_for_grid_commands")
@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
@patch.object(mousegrid_plugin, "get_screen_size", return_value=(1920, 1080))
def test_handle_again_command_without_last_bounds(
    mock_screen_size, mock_dbus_call, mock_listen, mock_core
):
    """When handle receives again command without last_bounds then it returns None."""
    mousegrid_plugin.last_bounds = None

    result = mousegrid_plugin.handle("again", mock_core)

    assert result is None
    assert not mock_listen.called


def test_handle_unrecognized_command(mock_core):
    """When handle receives an unrecognized command then it returns None."""
    result = mousegrid_plugin.handle("unrelated command", mock_core)

    assert result is None


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_listen_for_grid_commands_close(mock_dbus_call, mock_core_factory):
    """When listen_for_grid_commands receives close command then it closes grid."""
    mock_core = mock_core_factory(
        wait_for_speech_values=[b"audio"], transcribe_values=["close"]
    )
    mousegrid_plugin.grid_active = True

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    assert mousegrid_plugin.grid_active is False


@patch.object(mousegrid_plugin, "do_click", return_value=True)
def test_listen_for_grid_commands_click(mock_do_click, mock_core_factory):
    """When listen_for_grid_commands receives click then it performs click."""
    mock_core = mock_core_factory(
        wait_for_speech_values=[b"audio1", b"audio2"],
        transcribe_values=["click", "close"],
    )
    mousegrid_plugin.grid_active = True

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    assert mock_do_click.call_args.args == ("click",)


@patch.object(mousegrid_plugin, "do_click", return_value=True)
def test_listen_for_grid_commands_double_click(mock_do_click, mock_core_factory):
    """When listen_for_grid_commands receives double click then it performs double click."""
    mock_core = mock_core_factory(
        wait_for_speech_values=[b"audio1", b"audio2"],
        transcribe_values=["double click", "close"],
    )
    mousegrid_plugin.grid_active = True

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    assert mock_do_click.call_args.args == ("double",)


@patch.object(mousegrid_plugin, "do_click", return_value=True)
def test_listen_for_grid_commands_right_click(mock_do_click, mock_core_factory):
    """When listen_for_grid_commands receives right click then it performs right click."""
    mock_core = mock_core_factory(
        wait_for_speech_values=[b"audio1", b"audio2"],
        transcribe_values=["right click", "close"],
    )
    mousegrid_plugin.grid_active = True

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    assert mock_do_click.call_args.args == ("right",)


@patch.object(mousegrid_plugin, "do_click", return_value=True)
def test_listen_for_grid_commands_middle_click(mock_do_click, mock_core_factory):
    """When listen_for_grid_commands receives middle click then it performs middle click."""
    mock_core = mock_core_factory(
        wait_for_speech_values=[b"audio1", b"audio2"],
        transcribe_values=["middle click", "close"],
    )
    mousegrid_plugin.grid_active = True

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    assert mock_do_click.call_args.args == ("middle",)


@patch.object(mousegrid_plugin, "do_scroll", return_value=True)
def test_listen_for_grid_commands_scroll(mock_do_scroll, mock_core_factory):
    """When listen_for_grid_commands receives scroll then it performs scroll."""
    mock_core = mock_core_factory(
        wait_for_speech_values=[b"audio1", b"audio2"],
        transcribe_values=["scroll down 3", "close"],
    )
    mousegrid_plugin.grid_active = True

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    assert mock_do_scroll.call_args.args == ("down", 3)


@patch.object(mousegrid_plugin, "process_zones")
def test_listen_for_grid_commands_scroll_without_direction(
    mock_process_zones, mock_core_factory
):
    """When listen_for_grid_commands receives scroll without valid direction then it continues listening."""
    mock_core = mock_core_factory(
        wait_for_speech_values=[b"audio1", b"audio2", b"audio3"],
        transcribe_values=["scroll", "3 5", "close"],
    )
    mousegrid_plugin.grid_active = True

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    # Should have processed zones for "3 5" command after scroll failed
    assert mock_process_zones.call_args.args == ([3, 5],)


@patch.object(mousegrid_plugin, "nudge_grid", return_value=True)
def test_listen_for_grid_commands_nudge(mock_nudge_grid, mock_core_factory):
    """When listen_for_grid_commands receives nudge then it nudges grid."""
    mock_core = mock_core_factory(
        wait_for_speech_values=[b"audio1", b"audio2"],
        transcribe_values=["nudge up 5", "close"],
    )
    mousegrid_plugin.grid_active = True

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    assert mock_nudge_grid.call_args.args == ("up", 5)


@patch.object(mousegrid_plugin, "process_zones")
def test_listen_for_grid_commands_zones(mock_process_zones, mock_core_factory):
    """When listen_for_grid_commands receives zone numbers then it processes zones."""
    mock_core = mock_core_factory(
        wait_for_speech_values=[b"audio1", b"audio2"],
        transcribe_values=["3 7 5", "close"],
    )
    mousegrid_plugin.grid_active = True

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    assert mock_process_zones.call_args.args == ([3, 7, 5],)


@patch.object(mousegrid_plugin, "start_drag", return_value=True)
def test_listen_for_grid_commands_mark(mock_start_drag, mock_core_factory):
    """When listen_for_grid_commands receives mark then it starts drag."""
    mock_core = mock_core_factory(
        wait_for_speech_values=[b"audio1", b"audio2"],
        transcribe_values=["mark", "close"],
    )
    mousegrid_plugin.grid_active = True

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    assert mock_start_drag.called


@patch.object(mousegrid_plugin, "end_drag", return_value=True)
def test_listen_for_grid_commands_drag(mock_end_drag, mock_core_factory):
    """When listen_for_grid_commands receives drag then it ends drag."""
    mock_core = mock_core_factory(
        wait_for_speech_values=[b"audio"], transcribe_values=["drag"]
    )
    mousegrid_plugin.grid_active = True
    mousegrid_plugin.drag_start = (100, 200)

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    assert mock_end_drag.called


@pytest.mark.parametrize(
    ["exit_command"],
    [
        ["close"],
        ["cancel"],
        ["escape"],
        ["exit"],
        ["hide"],
        ["stop"],
        ["done"],
        ["quit"],
        ["Close"],
    ],
)
def test_listen_for_grid_commands_exit_commands(exit_command, mock_core_factory):
    """When listen_for_grid_commands receives exit commands then it closes grid."""
    mock_core = mock_core_factory(
        wait_for_speech_values=[b"audio"], transcribe_values=[exit_command]
    )
    mousegrid_plugin.grid_active = True

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    assert mousegrid_plugin.grid_active is False


def test_listen_for_grid_commands_no_grid(mock_core):
    """When the grid never opened then no listening mode is entered."""
    mousegrid_plugin.grid_active = False

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    mock_core.listen_modal.assert_not_called()


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_listen_for_grid_commands_releases_drag_on_exit(mock_dbus, mock_core_factory):
    """When the mode ends with a drag in progress then the button is released."""
    mock_core = mock_core_factory(transcribe_values=["close"])
    mousegrid_plugin.grid_active = True
    mousegrid_plugin.grid_bounds = (0, 0, 300, 300)
    mousegrid_plugin.drag_start = (10, 20)

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    end_drag = [c for c in mock_dbus.call_args_list if c.args[0] == "EndDrag"]
    assert len(end_drag) == 1
    assert mousegrid_plugin.drag_start is None


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_listen_for_grid_commands_hides_orphaned_overlay(mock_dbus, mock_core):
    """When the mode ends without a closing command then the overlay is hidden."""
    mousegrid_plugin.grid_active = True
    mousegrid_plugin.grid_bounds = (0, 0, 300, 300)
    mock_core.transcribe.side_effect = []  # core ended the mode: idle or tray

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    assert [c.args[0] for c in mock_dbus.call_args_list] == ["Hide"]
    assert mousegrid_plugin.grid_active is False
    assert mousegrid_plugin.grid_bounds is None


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_listen_for_grid_commands_hides_overlay_once(mock_dbus, mock_core_factory):
    """When "close" already hid the grid then the exit path does not hide it again."""
    mock_core = mock_core_factory(transcribe_values=["close"])
    mousegrid_plugin.grid_active = True
    mousegrid_plugin.grid_bounds = (0, 0, 300, 300)

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    assert [c.args[0] for c in mock_dbus.call_args_list].count("Hide") == 1


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_listen_for_grid_commands_releases_drag_before_hiding(mock_dbus, mock_core):
    """When a drag is pending then it is released before the bounds are cleared."""
    mousegrid_plugin.grid_active = True
    mousegrid_plugin.grid_bounds = (0, 0, 300, 300)
    mousegrid_plugin.drag_start = (10, 20)
    mock_core.transcribe.side_effect = []

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    methods = [c.args[0] for c in mock_dbus.call_args_list]
    assert methods == ["EndDrag", "Hide"]
    # Released at the cell centre, which only exists before close_grid() runs.
    end_drag = mock_dbus.call_args_list[0]
    assert end_drag.args[1:] == (150, 150)


# --- Saying what happened -----------------------------------------------------
#
# Every command below ends grid mode. The overlay vanishing is the only cue, and
# it says nothing about what was done — so away from a terminal a click, a scroll
# and a timeout are indistinguishable.


@pytest.mark.parametrize(
    ["command", "expected"],
    [
        ("click", "Clicked"),
        ("double click", "Double clicked"),
        ("right click", "Right clicked"),
        ("middle click", "Middle clicked"),
        ("scroll down", "Scrolled"),
        ("close", "Grid closed"),
    ],
)
@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_grid_announces_what_it_did(mock_dbus, command, expected, mock_core_factory):
    """The grid disappearing looks the same whatever caused it."""
    mock_core = mock_core_factory(transcribe_values=[command])
    mousegrid_plugin.grid_active = True
    mousegrid_plugin.grid_bounds = (0, 0, 300, 300)

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    assert expected in [call.args[0] for call in mock_core.speak.call_args_list]


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_marking_a_drag_is_announced(mock_dbus, mock_core_factory):
    """Nothing on screen changes when a drag starts."""
    mock_core = mock_core_factory(transcribe_values=["mark", "close"])
    mousegrid_plugin.grid_active = True
    mousegrid_plugin.grid_bounds = (0, 0, 300, 300)
    mousegrid_plugin.screen_size = (1920, 1080)  # start_drag resets to full screen

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    assert "Holding" in [call.args[0] for call in mock_core.speak.call_args_list]


@patch.object(mousegrid_plugin, "dbus_call", return_value=True)
def test_the_drag_reply_cannot_start_another_drag(mock_dbus, mock_core_factory):
    """Grid mode keeps listening after "mark", so the reply must not contain it.

    The microphone hears every spoken reply; "Marked" would come back as a second
    "mark" and press the button again.
    """
    mock_core = mock_core_factory(transcribe_values=["mark", "close"])
    mousegrid_plugin.grid_active = True
    mousegrid_plugin.grid_bounds = (0, 0, 300, 300)
    mousegrid_plugin.screen_size = (1920, 1080)

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    spoken = [call.args[0].lower() for call in mock_core.speak.call_args_list]
    assert not any("mark" in phrase for phrase in spoken)


# --- More than one screen -----------------------------------------------------


def screen(index, connector, *, primary=False, size=(1920, 1080)):
    """One entry of the extension's GetMonitors reply."""
    return {
        "index": index,
        "x": 1920 * index,
        "y": 0,
        "width": size[0],
        "height": size[1],
        "primary": primary,
        "connector": connector,
    }


LAPTOP = screen(0, "eDP-1", primary=True, size=(1728, 1080))
EXTERNAL = screen(1, "DP-1", size=(2560, 1440))


@pytest.fixture
def desktop(monkeypatch):
    """A fake extension answering gdbus calls; set `screens`, read `calls`."""
    desktop = Mock(screens=[LAPTOP, EXTERNAL], calls=[])

    def answer(cmd):
        method = cmd[8].rpartition(".")[2]
        args = [int(a) if a.isdigit() else a for a in cmd[9:]]
        desktop.calls.append((method, *args))
        reply = "()"
        if method == "GetMonitors":
            reply = f"('{json.dumps(desktop.screens)}',)"
        elif method == "GetScreenSize":
            reply = next(
                f"({s['width']}, {s['height']})"
                for s in desktop.screens
                if s["primary"]
            )
        elif method == "ShowOnMonitor":
            sizes = {s["index"]: (s["width"], s["height"]) for s in desktop.screens}
            reply = str(sizes.get(args[0], (0, 0)))
        return Mock(returncode=0, stdout=reply + "\n")

    monkeypatch.setattr(mousegrid_plugin, "host_run", answer)
    return desktop


def replies(core):
    """Everything spoken so far."""
    return [call.args[0] for call in core.speak.call_args_list]


def grid_state():
    """What the plugin believes about the grid."""
    return (
        mousegrid_plugin.grid_active,
        mousegrid_plugin.grid_bounds,
        mousegrid_plugin.screen_size,
        mousegrid_plugin.monitor,
        mousegrid_plugin.drag_start,
    )


@pytest.mark.parametrize(
    ("command", "connectors", "shown", "reply"),
    [
        ("grid on laptop", ["DP-1", "eDP-1"], 1, "Grid"),
        ("grid on laptop", ["DP-1", "LVDS-1"], 1, "Grid"),
        ("grid on laptop", ["DP-1", "DSI-1"], 1, "Grid"),
        ("grid on the laptop", ["eDP-1"], 0, "Grid"),
        ("grid on laptop", ["DP-1", "HDMI-1 eDP-1"], 1, "Grid"),
        ("grid on external", ["HDMI-1 eDP-1", "DP-2"], 1, "Grid on DP"),
        ("grid on external", ["eDP-1", "HDMI-A-1 DP-3"], 1, "Grid on HDMI-A"),
        ("grid on external", ["eDP-1", "DP-1", "DP-2"], 1, "Grid on DP"),
        ("grid on external", ["", "DP-1"], 1, "Grid on DP"),
        ("grid on external", ["eDP-1"], None, "I only see a single screen."),
        ("grid on external", ["HDMI-1 eDP-1"], None, "I only see a single screen."),
        ("grid on laptop", [""], None, "I only see a single screen."),
        ("grid on laptop", ["", ""], None, "I can't tell the screens apart."),
        ("grid on external", ["eDP-1", ""], None, "I can't tell the screens apart."),
        ("grid on laptop", ["DP-1", "DP-2"], None, "I can't find that screen."),
        ("next monitor", ["", ""], 1, "Grid"),
        ("next monitor", ["eDP-1"], None, "I only see a single screen."),
    ],
)
def test_grid_on_a_named_screen(desktop, mock_core, command, connectors, shown, reply):
    """The grid opens on the screen asked for, or the reply says why not."""
    desktop.screens = [
        screen(i, connector, primary=i == 0) for i, connector in enumerate(connectors)
    ]

    assert mousegrid_plugin.handle(command, mock_core) is True

    opened = [call[1] for call in desktop.calls if call[0] == "ShowOnMonitor"]
    assert opened == ([] if shown is None else [shown])
    assert mock_core.listen_modal.called is (shown is not None)
    assert replies(mock_core) == [reply]


def test_screens_are_read_when_gdbus_switches_quotes(monkeypatch, mock_core):
    """gdbus double-quotes a string that holds a single quote, escaping the rest."""
    quoted = r"""("[{\"index\":0,\"primary\":true,\"connector\":\"a'b\"}]",)""" + "\n"
    monkeypatch.setattr(mousegrid_plugin, "dbus_call", Mock(return_value=quoted))

    mousegrid_plugin.show_on_screen("next", mock_core)

    assert replies(mock_core) == ["I only see a single screen."]


@pytest.mark.parametrize(
    ("primary", "last_shown", "expected"),
    [
        (0, None, 1),
        (1, None, 2),
        (2, None, 0),
        (0, 1, 2),
        (0, 2, 0),
        (0, 3, 1),  # unplugged since
    ],
)
def test_next_screen_follows_the_last_one_shown(
    desktop, mock_core, primary, last_shown, expected
):
    """Plain "grid" counts as the primary screen, and the last wraps to the first."""
    desktop.screens = [screen(i, "", primary=i == primary) for i in range(3)]
    mousegrid_plugin.monitor = last_shown

    mousegrid_plugin.show_on_screen("next", mock_core)

    assert mousegrid_plugin.monitor == expected


def test_screen_commands_need_the_extension(monkeypatch, mock_core):
    """When the extension doesn't answer then the user hears about it."""
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
    monkeypatch.setattr(mousegrid_plugin, "dbus_call", Mock(return_value=None))

    assert mousegrid_plugin.handle("next monitor", mock_core) is True

    assert replies(mock_core) == [
        "I couldn't show the grid. Is the EasySpeak extension enabled?"
    ]
    assert not mock_core.listen_modal.called


def test_changing_screen_in_grid_mode(desktop, mock_core_factory):
    """ "laptop" holds "top", and "to" is heard as 2, yet neither moves the cell."""
    mock_core = mock_core_factory(
        transcribe_values=[
            "external",
            "3",
            "grid on laptop",
            "switch to the next screen",
        ]
    )
    mousegrid_plugin.core = mock_core

    mousegrid_plugin.handle("grid", mock_core)

    assert desktop.calls == [
        ("GetScreenSize",),
        ("Show", 1728, 1080),
        ("GetMonitors",),
        ("ShowOnMonitor", 1),
        ("Update", 1706, 0, 853, 480),
        ("GetMonitors",),
        ("ShowOnMonitor", 0),
        ("GetMonitors",),
        ("ShowOnMonitor", 1),
        ("Hide",),
    ]
    assert mousegrid_plugin.screen_size == (2560, 1440)


def test_a_vanished_screen_leaves_the_open_grid_alone(desktop, mock_core):
    """When the screen is unplugged before the grid moves then nothing changes."""
    mousegrid_plugin.open_grid(mock_core, 1)
    mousegrid_plugin.update_grid(5)
    mousegrid_plugin.drag_start = (10, 20)
    before = grid_state()

    assert mousegrid_plugin.open_grid(mock_core, 7) is False

    assert grid_state() == before
    assert replies(mock_core) == ["I can't find that screen."]


def test_a_screen_unplugged_while_switching(monkeypatch, mock_core):
    """When a listed screen is gone by the time it is asked for then only that is said."""
    listed = f"('{json.dumps([LAPTOP, EXTERNAL])}',)"
    monkeypatch.setattr(
        mousegrid_plugin, "dbus_call", Mock(side_effect=[listed, "(0, 0)"])
    )

    mousegrid_plugin.show_on_screen("external", mock_core)

    assert mousegrid_plugin.grid_active is False
    assert replies(mock_core) == ["I can't find that screen."]


def test_dragging_to_another_screen(desktop, mock_core_factory):
    """A drag held across a change of screen is dropped on the new screen."""
    mock_core = mock_core_factory(
        transcribe_values=["mark", "next monitor", "9", "drag"]
    )

    mousegrid_plugin.handle("grid on laptop", mock_core)

    assert ("StartDrag", 864, 540) in desktop.calls
    assert desktop.calls[-1] == ("EndDrag", 2132, 1200)
    assert mousegrid_plugin.drag_start is None
    assert mousegrid_plugin.last_screen == (1, (2560, 1440), "DP-1")


def test_closing_after_a_drag_changed_screen_releases_it(desktop, mock_core_factory):
    """With the grid hidden the extension lets go at the press point."""
    mock_core = mock_core_factory(transcribe_values=["mark", "next monitor", "close"])

    mousegrid_plugin.handle("grid on laptop", mock_core)

    assert [call[0] for call in desktop.calls[-2:]] == ["Hide", "EndDrag"]
    assert mousegrid_plugin.drag_start is None


def test_again_returns_to_the_screen_last_used(desktop, mock_core_factory):
    """Opening and closing a grid elsewhere doesn't change what "again" reopens."""
    mock_core = mock_core_factory(transcribe_values=["5", "click", "close"])
    mousegrid_plugin.handle("grid on external", mock_core)
    mousegrid_plugin.handle("grid on laptop", mock_core)
    desktop.calls.clear()

    mousegrid_plugin.handle("again", mock_core)

    assert desktop.calls[:3] == [
        ("GetMonitors",),
        ("ShowOnMonitor", 1),
        ("Update", 853, 480, 853, 480),
    ]


def test_again_shows_the_whole_grid_on_a_screen_of_another_size(
    desktop, mock_core, monkeypatch
):
    """The old cell may not even fit the screen now at that index."""
    monkeypatch.setattr(mousegrid_plugin, "listen_for_grid_commands", Mock())
    mousegrid_plugin.last_bounds = (2000, 1300, 100, 100)
    mousegrid_plugin.last_screen = (0, (2560, 1440), "")

    mousegrid_plugin.handle("again", mock_core)

    assert desktop.calls == [("ShowOnMonitor", 0)]
    assert mousegrid_plugin.grid_bounds == (0, 0, 1728, 1080)


def test_again_on_an_unplugged_screen(desktop, mock_core):
    """When the screen is gone then the user hears so and no grid opens."""
    mousegrid_plugin.last_bounds = (100, 200, 300, 400)
    mousegrid_plugin.last_screen = (2, (1920, 1080), "")

    assert mousegrid_plugin.handle("again", mock_core) is True

    assert mousegrid_plugin.grid_active is False
    assert replies(mock_core) == ["I can't find that screen."]
    assert not mock_core.listen_modal.called


def test_again_follows_the_screen_to_its_new_place(desktop, mock_core, monkeypatch):
    """Unplugged, the laptop moves the external screen up to its index."""
    monkeypatch.setattr(mousegrid_plugin, "listen_for_grid_commands", Mock())
    mousegrid_plugin.last_bounds = (100, 200, 300, 400)
    mousegrid_plugin.last_screen = (1, (2560, 1440), "DP-1")
    desktop.screens = [screen(0, "DP-1", primary=True, size=(2560, 1440))]

    mousegrid_plugin.handle("again", mock_core)

    assert desktop.calls == [
        ("GetMonitors",),
        ("ShowOnMonitor", 0),
        ("Update", 100, 200, 300, 400),
    ]


def test_again_doesnt_take_another_screen_of_the_same_size(desktop, mock_core):
    """With the screen unplugged, a same-sized one in its place isn't reopened."""
    mousegrid_plugin.last_bounds = (100, 200, 300, 400)
    mousegrid_plugin.last_screen = (0, (1920, 1080), "DP-1")
    desktop.screens = [screen(0, "eDP-1", primary=True)]

    assert mousegrid_plugin.handle("again", mock_core) is True

    assert desktop.calls == [("GetMonitors",)]
    assert mousegrid_plugin.grid_active is False
    assert replies(mock_core) == ["I can't find that screen."]


@pytest.mark.parametrize("language", ["en", "de", "es", "fr", "it"])
def test_screen_replies_do_nothing_when_grid_mode_hears_them(
    desktop, mock_core_factory, language
):
    """Like "Holding": a reply picked up by the open mic must not be a command."""
    translate = translator(mousegrid_plugin.__file__, language)
    spoken = [
        translate("Grid on {screen}").format(screen="DP"),
        translate("Grid on {screen}").format(screen="HDMI-A"),
        translate("I only see a single screen."),
        translate("I can't find that screen."),
        translate("I can't tell the screens apart."),
    ]
    mock_core = mock_core_factory(transcribe_values=spoken)
    mousegrid_plugin.open_grid(mock_core, 1)
    desktop.calls.clear()

    mousegrid_plugin.listen_for_grid_commands(mock_core)

    assert language == "en" or "Grid on DP" not in spoken
    assert desktop.calls == [("Hide",)]
    assert not mock_core.speak.called


@pytest.mark.parametrize(
    ("command", "opens"),
    [
        ("next monitor", True),
        ("next screen", True),
        ("switch monitor", True),
        ("next", False),
        ("next track", False),
        ("next tab", False),
        ("switch off the screen", False),
    ],
)
def test_next_screen_is_told_apart_from_other_commands(
    routed_core, desktop, command, opens
):
    """ "next" alone still skips the track."""
    routed_core.route_command(command)

    assert (("GetMonitors",) in desktop.calls) is opens


@pytest.mark.parametrize(
    "command",
    [
        "any cursor",
        "cursor",
        "reset cursor",
        "i like the green one",
        "great",
        "cancel",
        "close",
    ],
)
@patch.object(mousegrid_plugin, "show_grid")
def test_handle_leaves_loose_matches_to_the_second_pass(
    mock_show_grid, command, mock_core
):
    """Only a phrase of grid words opens or closes the grid before other plugins."""
    assert mousegrid_plugin.handle(command, mock_core) is None
    assert not mock_show_grid.called


@pytest.mark.parametrize("command", ["the grit", "green one", "great job"])
@patch.object(mousegrid_plugin, "listen_for_grid_commands")
@patch.object(mousegrid_plugin, "show_grid")
def test_handle_unclaimed_opens_the_grid_on_a_trigger_word(
    mock_show_grid, mock_listen, command, mock_core
):
    assert mousegrid_plugin.handle_unclaimed(command, mock_core) is True
    assert mock_show_grid.called
    assert mock_listen.call_args.args[0] == mock_core


@pytest.mark.parametrize(
    "command",
    [
        "unrelated command",
        "close the grit",
        "any cursor",
        "oh cursor",
        "any pointer",
        "my mouse is slow",
    ],
)
@patch.object(mousegrid_plugin, "show_grid")
def test_handle_unclaimed_leaves_the_rest(mock_show_grid, command, mock_core):
    """No misheard "grid", or one asking to close: not the grid's.

    A name of the pointer in a longer phrase is another command's, as "tiny cursor"
    is the cursor size command's, even when that one didn't take it either.
    """
    assert mousegrid_plugin.handle_unclaimed(command, mock_core) is None
    assert not mock_show_grid.called


@patch("easyspeak.plugins.mousegrid.time.time")
@patch.object(mousegrid_plugin, "listen_for_grid_commands")
@patch.object(mousegrid_plugin, "show_grid")
def test_a_lone_great_said_again_asks_whether_the_grid_was_meant(
    mock_show_grid, mock_listen, mock_time, mock_core
):
    """The first "Great." is small talk, the second within a minute a question."""
    mock_time.side_effect = [100.0, 130.0]

    assert mousegrid_plugin.handle_unclaimed("Great.", mock_core) is None
    assert not mock_core.ask.called
    assert mousegrid_plugin.handle_unclaimed("Great!", mock_core) is True
    question, on_yes, _ = mock_core.ask.call_args.args
    assert question == "Did you mean the mouse grid?"
    assert not mock_show_grid.called

    on_yes()

    assert mock_show_grid.called
    assert mock_listen.call_args.args[0] == mock_core


@patch("easyspeak.plugins.mousegrid.time.time")
def test_a_lone_great_a_minute_later_is_small_talk_again(mock_time, mock_core):
    mock_time.side_effect = [100.0, 161.0, 170.0]

    assert mousegrid_plugin.handle_unclaimed("Great.", mock_core) is None
    assert mousegrid_plugin.handle_unclaimed("Great.", mock_core) is None
    assert not mock_core.ask.called
    assert mousegrid_plugin.handle_unclaimed("Great.", mock_core) is True


@patch("easyspeak.plugins.mousegrid.time.time")
def test_after_a_no_a_lone_great_gets_no_more_questions(mock_time, mock_core):
    mock_time.side_effect = [100.0, 110.0]
    mousegrid_plugin.handle_unclaimed("Great.", mock_core)
    mousegrid_plugin.handle_unclaimed("Great.", mock_core)
    *_, on_no = mock_core.ask.call_args.args
    mock_core.ask.reset_mock()

    on_no()

    for _ in range(3):
        assert mousegrid_plugin.handle_unclaimed("Great.", mock_core) is None
    assert not mock_core.ask.called


def test_grid_mode_passes_other_commands_on(mock_core_factory):
    """ "Tiny cursor" with the grid open is the cursor size command's."""
    mock_core = mock_core_factory(
        wait_for_speech_values=[b"audio1", b"audio2"],
        transcribe_values=["tiny cursor", "close"],
    )
    mousegrid_plugin.grid_active = True

    with patch.object(mousegrid_plugin, "dbus_call", return_value=True):
        mousegrid_plugin.listen_for_grid_commands(mock_core)

    mock_core.route_command.assert_called_once_with("tiny cursor", skip="mousegrid")
    assert mousegrid_plugin.grid_active is False


@pytest.mark.parametrize(("carry_on", "exit_requested"), [(False, False), (True, True)])
def test_grid_mode_ends_when_a_passed_on_command_exits(
    mock_core_factory, carry_on, exit_requested
):
    """The command says to exit, or it asked the core to."""
    mock_core = mock_core_factory(
        wait_for_speech_values=[b"audio1", b"audio2"],
        transcribe_values=["goodbye", "three"],
    )
    mock_core.route_command.return_value = carry_on
    mock_core.exit_requested = exit_requested
    mousegrid_plugin.grid_active = True

    with (
        patch.object(mousegrid_plugin, "dbus_call", return_value=True),
        patch.object(mousegrid_plugin, "process_zones") as mock_process_zones,
    ):
        mousegrid_plugin.listen_for_grid_commands(mock_core)

    mock_core.route_command.assert_called_once_with("goodbye", skip="mousegrid")
    assert not mock_process_zones.called
    assert mousegrid_plugin.grid_active is False
