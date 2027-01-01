"""Tests for the system plugin module."""

from unittest.mock import Mock, patch

import pytest
from easyspeak.plugins import system


def test_setup(mock_core):
    """When the system is set up, the core reference is stored globally."""
    system.setup(mock_core)

    assert system.core is mock_core


_STEP_UP = "org.gnome.SettingsDaemon.Power.Screen.StepUp"
_STEP_DOWN = "org.gnome.SettingsDaemon.Power.Screen.StepDown"

# (function, replayed keycode, command it falls back to when injection is unavailable).
MEDIA_KEYS = [
    (
        system.volume_up,
        system.KEY_VOLUME_UP,
        ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "10%+"],
    ),
    (
        system.volume_down,
        system.KEY_VOLUME_DOWN,
        ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "10%-"],
    ),
    (
        system.volume_mute,
        system.KEY_MUTE,
        ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"],
    ),
    (system.brightness_up, system.KEY_BRIGHTNESS_UP, [*system._POWER_SCREEN, _STEP_UP]),
    (
        system.brightness_down,
        system.KEY_BRIGHTNESS_DOWN,
        [*system._POWER_SCREEN, _STEP_DOWN],
    ),
]


@pytest.mark.parametrize(["func", "expected_keycode", "fallback"], MEDIA_KEYS)
def test_replays_media_key(func, expected_keycode, fallback, mock_core):
    """Volume and brightness controls replay the real key for GNOME's native feedback."""
    mock_core.tap_key.return_value = True

    func(mock_core)

    assert mock_core.tap_key.call_args.args[0] == expected_keycode


@pytest.mark.parametrize(["func", "expected_keycode", "fallback"], MEDIA_KEYS)
def test_no_fallback_when_key_injected(func, expected_keycode, fallback, mock_core):
    """When the key injection succeeds, no fallback command is issued."""
    mock_core.tap_key.return_value = True

    func(mock_core)

    assert not mock_core.host_run.called


@pytest.mark.parametrize(["func", "expected_keycode", "fallback"], MEDIA_KEYS)
def test_falls_back_when_key_unavailable(func, expected_keycode, fallback, mock_core):
    """When key injection is unavailable, fall back to the silent command."""
    mock_core.tap_key.return_value = False

    func(mock_core)

    assert mock_core.host_run.call_args.args[0] == fallback


@pytest.mark.parametrize(
    ["func", "expected_command"],
    [
        (
            system.dnd_on,
            [
                "gsettings",
                "set",
                "org.gnome.desktop.notifications",
                "show-banners",
                "false",
            ],
        ),
        (
            system.dnd_off,
            [
                "gsettings",
                "set",
                "org.gnome.desktop.notifications",
                "show-banners",
                "true",
            ],
        ),
    ],
)
def test_dnd_functions(func, expected_command, mock_core):
    """When do not disturb functions are called, host_run is called with correct commands."""
    func(mock_core)

    assert mock_core.host_run.call_args.args[0] == expected_command


@pytest.mark.parametrize(
    ["command", "expected_func"],
    [
        ("volume up", "volume_up"),
        ("volume louder", "volume_up"),
        ("louder", "volume_up"),
        ("make it louder", "volume_up"),
        ("sound up", "volume_up"),
        ("volume down", "volume_down"),
        ("volume quieter", "volume_down"),
        ("volume softer", "volume_down"),
        ("more silent", "volume_down"),
        ("make it quieter", "volume_down"),
        ("sound down", "volume_down"),
        ("volume mute", "volume_mute"),
        ("volume unmute", "volume_mute"),
        ("mute", "volume_mute"),
    ],
)
@patch.object(system, "volume_up")
@patch.object(system, "volume_down")
@patch.object(system, "volume_mute")
def test_handle_volume_commands(
    mock_volume_mute,
    mock_volume_down,
    mock_volume_up,
    command,
    expected_func,
    mock_core,
):
    """Volume commands call the right function and stay silent — GNOME's native
    OSD and chime acknowledge the change."""
    func_map = {
        "volume_up": mock_volume_up,
        "volume_down": mock_volume_down,
        "volume_mute": mock_volume_mute,
    }

    result = system.handle(command, mock_core)

    assert result is True
    assert not mock_core.speak.called
    assert func_map[expected_func].call_args.args[0] == mock_core


@pytest.mark.parametrize(
    ["command", "expected_func"],
    [
        ("very loud", "volume_max"),
        ("make it very loud", "volume_max"),
        ("very louder", "volume_max"),
        ("very silent", "volume_min"),
        ("very quiet", "volume_min"),
        ("very soft", "volume_min"),
    ],
)
@patch.object(system, "volume_max")
@patch.object(system, "volume_min")
def test_handle_extreme_volume_commands(
    mock_volume_min, mock_volume_max, command, expected_func, mock_core
):
    """ "very loud"/"very silent" jump straight to max/min volume, silently."""
    func_map = {"volume_max": mock_volume_max, "volume_min": mock_volume_min}

    result = system.handle(command, mock_core)

    assert result is True
    assert not mock_core.speak.called
    assert func_map[expected_func].call_args.args[0] == mock_core


def test_volume_max_sets_near_full_volume(mock_core):
    """volume_max sets the default sink to 85% directly (no media key for it)."""
    system.volume_max(mock_core)

    mock_core.host_run.assert_called_once_with(
        ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "85%"]
    )


def test_volume_min_sets_very_low_volume(mock_core):
    """volume_min drops the default sink to 15% — quiet but not muted."""
    system.volume_min(mock_core)

    mock_core.host_run.assert_called_once_with(
        ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "15%"]
    )


@pytest.mark.parametrize(
    ["command", "expected_speech", "expected_func"],
    [
        ("brightness up", "Brighter.", "brightness_up"),
        ("brightness brighter", "Brighter.", "brightness_up"),
        ("screen up", "Brighter.", "brightness_up"),
        ("brightness down", "Dimmer.", "brightness_down"),
        ("brightness dimmer", "Dimmer.", "brightness_down"),
        ("brightness darker", "Dimmer.", "brightness_down"),
        ("screen down", "Dimmer.", "brightness_down"),
    ],
)
@patch.object(system, "brightness_up")
@patch.object(system, "brightness_down")
def test_handle_brightness_commands(
    mock_brightness_down,
    mock_brightness_up,
    command,
    expected_speech,
    expected_func,
    mock_core,
):
    """When brightness commands are handled, the correct function is called and speech is produced."""
    func_map = {
        "brightness_up": mock_brightness_up,
        "brightness_down": mock_brightness_down,
    }

    result = system.handle(command, mock_core)

    assert result is True
    assert mock_core.speak.call_args.args[0] == expected_speech
    assert func_map[expected_func].call_args.args[0] == mock_core


@pytest.mark.parametrize(
    ["command", "expected_speech", "expected_func"],
    [
        ("do not disturb on", "Do not disturb on.", "dnd_on"),
        ("do not disturb enable", "Do not disturb on.", "dnd_on"),
        ("dnd on", "Do not disturb on.", "dnd_on"),
        ("do not disturb off", "Do not disturb off.", "dnd_off"),
        ("do not disturb disable", "Do not disturb off.", "dnd_off"),
        ("dnd off", "Do not disturb off.", "dnd_off"),
    ],
)
@patch.object(system, "dnd_on")
@patch.object(system, "dnd_off")
def test_handle_dnd_commands(
    mock_dnd_off, mock_dnd_on, command, expected_speech, expected_func, mock_core
):
    """When do not disturb commands are handled, the correct function is called and speech is produced."""
    func_map = {
        "dnd_on": mock_dnd_on,
        "dnd_off": mock_dnd_off,
    }

    result = system.handle(command, mock_core)

    assert result is True
    assert mock_core.speak.call_args.args[0] == expected_speech
    assert func_map[expected_func].call_args.args[0] == mock_core


@pytest.mark.parametrize("command", ["wait silently", "the softest blanket"])
def test_handle_volume_word_match_not_substring(command, mock_core):
    """Volume synonyms match whole words, so 'silently'/'softest' don't trigger it."""
    result = system.handle(command, mock_core)

    assert result is None
    assert not mock_core.speak.called


def test_handle_unrecognized_command(mock_core):
    """When an unrecognized command is handled, None is returned and no speech is produced."""
    result = system.handle("something else", mock_core)

    assert result is None
    assert not mock_core.speak.called


@pytest.mark.parametrize(
    ["command", "expected_func"],
    [
        # Silencing notifications IS do-not-disturb on, so the two vocabularies
        # run opposite ways and the direction word has to be read against the noun
        # the user actually spoke.
        ("turn off notifications", "dnd_on"),
        ("notifications off", "dnd_on"),
        ("turn notifications off", "dnd_on"),
        ("disable notifications", "dnd_on"),
        ("turn on notifications", "dnd_off"),
        ("notifications on", "dnd_off"),
        ("enable notifications", "dnd_off"),
    ],
)
@patch.object(system, "dnd_on")
@patch.object(system, "dnd_off")
def test_handle_dnd_direction_on_notifications(
    mock_dnd_off, mock_dnd_on, command, expected_func, mock_core
):
    """When 'notifications' is the noun then the direction is inverted.

    "notifications" also contains the letters "on", which the original substring
    test matched inside the trigger word itself.
    """
    func_map = {"dnd_on": mock_dnd_on, "dnd_off": mock_dnd_off}
    wrong = "dnd_off" if expected_func == "dnd_on" else "dnd_on"

    result = system.handle(command, mock_core)

    assert result is True
    assert func_map[expected_func].called
    assert not func_map[wrong].called


@pytest.mark.parametrize("command", ["notifications", "do not disturb", "dnd"])
def test_handle_dnd_without_a_direction_falls_through(command, mock_core):
    """When no direction is given then nothing is toggled."""
    assert system.handle(command, mock_core) is None


@pytest.mark.parametrize(
    "command",
    ["take a screenshot", "screenshots up", "shut down the upstairs light"],
)
def test_handle_ignores_substring_matches(command, mock_core):
    """When a word merely contains a trigger then no system command fires."""
    assert system.handle(command, mock_core) is None


def cursor_core(mock_core, size="24"):
    """A core whose desktop has the cursor at `size`, keeping the sizes set."""
    sizes = [size]

    def host_run(cmd):
        if cmd[:2] == ["gsettings", "set"]:
            sizes.append(cmd[-1])
        return Mock(stdout=f"{sizes[-1]}\n")

    mock_core.host_run.side_effect = host_run
    return sizes


@pytest.mark.parametrize(
    ("command", "before", "after", "reply"),
    [
        ("bigger cursor", "24", "32", "Cursor enlarged."),
        ("make the pointer larger", "32", "48", "Cursor enlarged."),
        ("smaller cursor", "48", "32", "Cursor reduced."),
        ("normal cursor", "96", "24", "Cursor size restored."),
        ("bigger cursor", "40", "48", "Cursor enlarged."),
        ("giant cursor", "24", "96", "Cursor enlarged."),
        ("make the pointer huge", "32", "96", "Cursor enlarged."),
        ("tiny cursor", "64", "24", "Cursor reduced."),
        ("smallest pointer", "48", "24", "Cursor reduced."),
        ("medium cursor", "24", "48", "Cursor enlarged."),
        ("medium pointer", "96", "48", "Cursor reduced."),
        ("large pointer", "24", "32", "Cursor enlarged."),
        ("big cursor", "32", "48", "Cursor enlarged."),
        ("small pointer", "48", "32", "Cursor reduced."),
    ],
)
def test_the_cursor_size_changes_by_voice(command, before, after, reply, mock_core):
    sizes = cursor_core(mock_core, before)

    assert system.handle(command, mock_core) is True

    assert sizes == [before, after]
    mock_core.speak.assert_called_once_with(reply)


@pytest.mark.parametrize(
    ("command", "size", "reply"),
    [
        ("bigger cursor", "96", "That's the largest size."),
        ("smaller cursor", "24", "That's the smallest size."),
        ("giant cursor", "96", "That's the largest size."),
        ("tiny cursor", "24", "That's the smallest size."),
        ("medium cursor", "48", "The cursor is that size already."),
    ],
)
def test_the_cursor_size_stops_at_the_ends(command, size, reply, mock_core):
    sizes = cursor_core(mock_core, size)

    system.handle(command, mock_core)

    assert sizes == [size]
    mock_core.speak.assert_called_once_with(reply)


@pytest.fixture(autouse=True)
def cursor_untouched(monkeypatch):
    """Start each test as if EasySpeak hadn't changed the cursor size yet."""
    monkeypatch.setattr(system, "cursor_before", None)
    monkeypatch.setattr(system, "cursor_set", None)


@pytest.mark.parametrize(
    ("commands", "before", "restored"),
    [
        (["bigger cursor", "giant cursor"], "32", "32"),
        (["giant cursor", "normal cursor"], "32", "32"),
        (["bigger cursor", "smaller cursor"], "32", None),
        ([], "32", None),
    ],
)
def test_the_cursor_gets_its_size_back_on_exit(
    commands, before, restored, mock_core, monkeypatch
):
    """Whatever the cursor's size before EasySpeak changed it, it's put back."""
    sizes = cursor_core(mock_core, before)
    monkeypatch.setattr(system, "core", mock_core)
    for command in commands:
        system.handle(command, mock_core)
    changed = sizes[:]

    system.restore_cursor_size()

    assert sizes == changed + ([restored] if restored else [])


def test_a_cursor_size_set_elsewhere_since_stays_on_exit(mock_core, monkeypatch):
    sizes = cursor_core(mock_core, "24")
    monkeypatch.setattr(system, "core", mock_core)
    system.handle("giant cursor", mock_core)
    sizes.append("48")

    system.restore_cursor_size()

    assert sizes == ["24", "96", "48"]


def test_a_cursor_size_that_cant_be_read_counts_as_normal(mock_core):
    mock_core.host_run.return_value = Mock(stdout="")

    system.change_cursor_size(mock_core, "bigger")

    mock_core.host_run.assert_called_with(
        ["gsettings", "set", "org.gnome.desktop.interface", "cursor-size", "32"]
    )


def test_the_cursor_size_on_cinnamon(monkeypatch):
    """Linux Mint's desktop keeps it in its own settings."""
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "X-Cinnamon")

    assert system.cursor_setting() == ["org.cinnamon.desktop.interface", "cursor-size"]


@pytest.mark.parametrize("command", ["cursor", "bigger", "show the pointer"])
def test_the_cursor_size_needs_both_words(command, mock_core):
    assert system.handle(command, mock_core) is None


@pytest.mark.parametrize(
    "reply",
    [
        "Cursor enlarged.",
        "Cursor reduced.",
        "Cursor size restored.",
        "That's the largest size.",
        "That's the smallest size.",
        "The cursor is that size already.",
    ],
)
def test_cursor_size_replies_cannot_re_trigger_themselves(reply, mock_core):
    assert system.handle(reply.lower(), mock_core) is None
