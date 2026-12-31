"""Shared fixtures for the unit suite."""

import logging
import os

import pytest


class CapturedLog:
    """A capsys-style view over captured log text.

    EasySpeak's terminal output goes through ``logging`` rather than ``print``,
    so ``.out`` and ``.err`` both return the captured log text and existing
    output assertions can keep reading from a single place.
    """

    def __init__(self, text):
        self.out = text
        self.err = text


@pytest.fixture(autouse=True)
def _no_custom_config_home(monkeypatch):
    """Keep tests from following the user's `XDG_CONFIG_HOME` into a real config.

    Autostart entries are found there when it's set; tests that point `HOME` at a
    throwaway directory rely on the default `~/.config` below it instead.
    """
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)


@pytest.fixture(autouse=True)
def _throwaway_settings(tmp_path, monkeypatch):
    """Keep the settings tests change out of the user's real settings file.

    The list of settings windows the daemon offers the menus goes there, too.
    """
    from easyspeak.core import control, settings

    monkeypatch.setattr(settings, "settings_file", lambda: tmp_path / "easyspeak.conf")
    monkeypatch.setattr(control, "SETTINGS_PAGES", tmp_path / "settings-pages.json")


@pytest.fixture(autouse=True)
def _no_preset_log_level(monkeypatch):
    """Keep tests from following a log level the developer's environment sets.

    A developer may export `EASYSPEAK_LOG_LEVEL`, e.g. `DEBUG`; tests that need
    a level set it themselves.
    """
    monkeypatch.delenv("EASYSPEAK_LOG_LEVEL", raising=False)


@pytest.fixture(autouse=True)
def _restore_easyspeak_loggers():
    """Snapshot and restore the package loggers around each test.

    ``log.configure`` mutates the ``easyspeak`` and ``plugins`` loggers
    (handlers, level, ``propagate``) and passes the level on through
    ``EASYSPEAK_LOG_LEVEL``; restoring both keeps a test that calls it from
    leaking that state into later tests. The messages it collects for the
    desktop, and whether it delivers them, are reset for the same reason.
    """
    from easyspeak.core import log as core_log

    names = ("easyspeak", "plugins")
    saved = [
        (
            logging.getLogger(n),
            logging.getLogger(n).handlers[:],
            logging.getLogger(n).level,
            logging.getLogger(n).propagate,
        )
        for n in names
    ]
    saved_level = os.environ.get("EASYSPEAK_LOG_LEVEL")
    yield
    core_log.recent.clear()
    core_log.pending.clear()
    core_log._settings["verbose"] = False
    if saved_level is None:
        os.environ.pop("EASYSPEAK_LOG_LEVEL", None)
    else:
        os.environ["EASYSPEAK_LOG_LEVEL"] = saved_level
    for log, handlers, level, propagate in saved:
        log.handlers[:] = handlers
        log.setLevel(level)
        log.propagate = propagate


@pytest.fixture
def readlog(caplog):
    """Return a reader yielding captured log output, capsys-style.

    Mirrors ``capsys.readouterr()``: each call returns the text logged since the
    previous call, then clears the buffer.
    """
    caplog.set_level(logging.DEBUG)

    def _read():
        captured = CapturedLog(caplog.text)
        caplog.clear()
        return captured

    return _read
