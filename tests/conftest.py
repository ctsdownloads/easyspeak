"""Shared fixtures for every test suite."""

import pytest


@pytest.fixture(autouse=True)
def _throwaway_settings(tmp_path, monkeypatch):
    """Keep the settings tests change out of the user's real settings file.

    The list of settings windows the daemon offers the menus goes there, too,
    and the acceptance tests start the whole daemon, which writes it.
    """
    from easyspeak.core import control, settings

    monkeypatch.setattr(settings, "settings_file", lambda: tmp_path / "easyspeak.conf")
    monkeypatch.setattr(control, "SETTINGS_PAGES", tmp_path / "settings-pages.json")
