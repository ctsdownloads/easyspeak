"""Tests for the settings window's pure parts (core.settings_window)."""

import io
import json

import pytest
from easyspeak.core import settings_window


@pytest.mark.parametrize(
    ("value", "position"), [(0.1, 0.0), (1.0, 0.5), (10.0, 1.0), (50.0, 1.0)]
)
def test_the_slider_doubles_evenly(value, position):
    """Speed 1 sits in the middle of 0.1 to 10; values outside stay at the ends."""
    assert settings_window.slider_position(value, 0.1, 10.0) == pytest.approx(position)


def test_a_slider_position_gives_back_its_value():
    position = settings_window.slider_position(2.5, 0.1, 10.0)

    assert settings_window.slider_value(position, 0.1, 10.0) == 2.5


def test_a_change_is_reported_as_one_line():
    out = io.StringIO()

    settings_window.report("camera", 1, out)

    assert json.loads(out.getvalue()) == {"key": "camera", "value": 1}
    assert out.getvalue().endswith("\n")
