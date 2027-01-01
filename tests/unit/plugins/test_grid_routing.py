"""Tests for phrases the mouse grid and the cursor size command both could take."""

import importlib
from unittest.mock import patch

import pytest
from easyspeak.core.main import EasySpeak

mousegrid = importlib.import_module("easyspeak.plugins.mousegrid")
system = importlib.import_module("easyspeak.plugins.system")


@pytest.fixture
def easy(monkeypatch):
    """EasySpeak with the grid and the system plugin, the grid first."""
    monkeypatch.setattr(mousegrid, "last_maybe_meant", None)
    monkeypatch.setattr(mousegrid, "declined", False)
    easy = EasySpeak()
    easy.plugins = [mousegrid, system]
    with (
        patch.object(mousegrid, "enter_grid") as enter_grid,
        patch.object(system, "change_cursor_size") as change_cursor_size,
        patch.object(easy, "speak"),
    ):
        easy.enter_grid, easy.change_cursor_size = enter_grid, change_cursor_size
        yield easy


@pytest.mark.parametrize(
    ("said", "change"),
    [
        ("Reset cursor.", "normal"),
        ("Bigger cursor.", "bigger"),
        ("Make the pointer smaller.", "smaller"),
        ("Tiny cursor.", "smallest"),
    ],
)
def test_the_cursor_size_command_beats_the_grid(easy, said, change):
    easy.route_command(said)

    easy.change_cursor_size.assert_called_once_with(easy, change)
    easy.enter_grid.assert_not_called()


@pytest.mark.parametrize(
    ("said", "screen"),
    [
        ("Grid.", None),
        ("Mouse.", None),
        ("Pointer.", None),
        ("Mouse grid.", None),
        ("Show me the grit.", None),
        ("Grid on laptop.", "laptop"),
        ("Show the grid on the external.", "external"),
        ("Next monitor.", "next"),
    ],
)
def test_grid_words_open_the_grid(easy, said, screen):
    easy.route_command(said)

    easy.enter_grid.assert_called_once()
    assert easy.enter_grid.call_args.args[0] is easy
    assert easy.enter_grid.call_args.args[1:] in ((), (screen,))
    easy.change_cursor_size.assert_not_called()


@pytest.mark.parametrize("said", ["Any cursor.", "Oh, cursor.", "Any pointer."])
def test_a_name_of_the_pointer_alone_opens_no_grid(easy, said):
    """What is left of "tiny cursor" misheard is no grid command."""
    easy.route_command(said)

    easy.enter_grid.assert_not_called()
    easy.change_cursor_size.assert_not_called()
    easy.speak.assert_called_once_with("Sorry, I didn't understand.")


@patch("time.time", side_effect=[100.0, 100.0, 120.0, 120.0, 126.0])
def test_great_said_twice_asks_and_a_yes_opens_the_grid(_time, easy):
    """The first "Great." is small talk, the second asks, and the yes opens."""
    easy.route_command("Great.")
    easy.enter_grid.assert_not_called()
    easy.speak.assert_not_called()

    easy.route_command("Great!")
    easy.speak.assert_called_once_with("Did you mean the mouse grid?")

    easy.route_command("Yes, please.")
    easy.enter_grid.assert_called_once_with(easy)
