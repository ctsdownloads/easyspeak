"""Tests for the settings the user chooses (core.settings)."""

from easyspeak.core import settings
from easyspeak.core.settings import Settings

settings_file = settings.settings_file


def test_the_file_lives_in_the_user_config_directory(tmp_path, monkeypatch):
    """Without `XDG_CONFIG_HOME`, the settings go below `~/.config`."""
    monkeypatch.setenv("HOME", str(tmp_path))

    assert settings_file() == tmp_path / ".config" / "easyspeak" / "easyspeak.conf"


def test_the_config_directory_follows_xdg_config_home(tmp_path, monkeypatch):
    """An absolute `XDG_CONFIG_HOME` moves the config directory."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    assert settings.config_home() == tmp_path / "config"


def test_a_relative_xdg_config_home_is_ignored(tmp_path, monkeypatch):
    """The XDG specification says to ignore a relative `XDG_CONFIG_HOME`."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative/config")

    assert settings.config_home() == tmp_path / ".config"


def test_a_missing_setting_gives_the_default(tmp_path):
    """Nothing is set before the user chooses anything."""
    section = Settings("headtrack", tmp_path / "easyspeak.conf")

    assert section.get("camera") is None
    assert section.get("camera", "default") == "default"
    assert section.get_float("speed", 1.0) == 1.0


def test_a_setting_is_kept_for_the_next_session(tmp_path):
    """What one session sets, the next one reads from the file."""
    file = tmp_path / "config" / "easyspeak.conf"
    Settings("headtrack", file).set("speed", 1.5)

    assert Settings("headtrack", file).get_float("speed", 1.0) == 1.5
    assert "[headtrack]" in file.read_text()


def test_sections_keep_each_plugin_apart(tmp_path):
    """Two plugins may use the same key without overwriting each other."""
    file = tmp_path / "easyspeak.conf"
    Settings("headtrack", file).set("speed", 2)
    Settings("mousegrid", file).set("speed", 3)

    assert Settings("headtrack", file).get("speed") == "2"
    assert Settings("mousegrid", file).get("speed") == "3"


def test_a_change_made_elsewhere_is_seen(tmp_path):
    """A dialog writing the file is noticed by the daemon's next lookup."""
    file = tmp_path / "easyspeak.conf"
    daemon = Settings("headtrack", file)
    assert daemon.get("speed") is None

    Settings("headtrack", file).set("speed", 0.5)

    assert daemon.get_float("speed", 1.0) == 0.5


def test_a_value_that_isnt_a_number_gives_the_default(tmp_path):
    """A hand-edited typo doesn't break the plugin reading the number."""
    file = tmp_path / "easyspeak.conf"
    file.write_text("[headtrack]\nspeed = fast\n")

    assert Settings("headtrack", file).get_float("speed", 1.0) == 1.0


def test_an_unreadable_file_is_ignored(tmp_path, caplog):
    """A broken file means default settings, with a warning, not a crash."""
    file = tmp_path / "easyspeak.conf"
    file.write_text("speed = 1\n")

    assert Settings("headtrack", file).get("speed") is None
    assert "unreadable settings" in caplog.text


def test_values_are_kept_verbatim(tmp_path):
    """A camera's identity may contain characters INI files treat specially."""
    file = tmp_path / "easyspeak.conf"
    Settings("headtrack", file).set("camera", "usb-Cam_100%-video-index0")

    assert Settings("headtrack", file).get("camera") == "usb-Cam_100%-video-index0"


def test_the_default_file_is_the_users_settings_file():
    """Without a path, a section reads the user's settings file."""
    assert Settings("headtrack").file() == settings.settings_file()


def test_a_yes_or_no_setting(tmp_path):
    """Yes or no is read back as it was set; a typo gives the default."""
    file = tmp_path / "easyspeak.conf"
    section = Settings("headtrack", file)
    assert section.get_bool("always_show", default=True) is True

    section.set("always_show", value=False)
    assert Settings("headtrack", file).get_bool("always_show", default=True) is False

    file.write_text("[headtrack]\nalways_show = sometimes\n")
    assert Settings("headtrack", file).get_bool("always_show", default=True) is True
