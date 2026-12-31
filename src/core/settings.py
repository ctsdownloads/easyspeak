"""The settings a user chooses, kept between sessions for all of EasySpeak.

They live in one file, `easyspeak/easyspeak.conf` in the XDG user config
directory, with a section per plugin. `Settings(NAME)` at the top of a plugin
binds its own section. A change is written at once, and a change another
program made to the file, e.g. a settings dialog, is seen on the next lookup.
"""

import configparser
import logging
import os
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

FILE_NAME = "easyspeak.conf"


def config_home():
    """The XDG user config directory: `~/.config` unless `XDG_CONFIG_HOME` is set.

    As the XDG specification demands, a relative `XDG_CONFIG_HOME` is ignored.
    """
    config = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    return config if config.is_absolute() else Path.home() / ".config"


def settings_file():
    """The file EasySpeak keeps the user's settings in."""
    return config_home() / "easyspeak" / FILE_NAME


class Settings:
    """One section of the settings file, read and written by key."""

    def __init__(self, section, path=None):
        """Bind `section`, in `path` or else the user's settings file."""
        self.section = section
        self.path = path
        self._parser = None
        self._stamp = None

    def file(self):
        """The settings file this section is kept in."""
        return self.path or settings_file()

    def _load(self):
        """The file's contents, read again only when the file has changed."""
        file = self.file()
        try:
            stamp = (file, file.stat().st_mtime_ns)
        except OSError:
            stamp = (file, None)
        if self._parser is None or stamp != self._stamp:
            parser = configparser.ConfigParser(interpolation=None)
            try:
                parser.read(file, encoding="utf-8")
            except configparser.Error:
                logger.warning("Ignoring the unreadable settings in %s", file)
            self._parser, self._stamp = parser, stamp
        return self._parser

    def get(self, key, default=None):
        """The value of `key`, or `default` when it isn't set."""
        return self._load().get(self.section, key, fallback=default)

    def get_float(self, key, default):
        """The value of `key` as a number, or `default` when it isn't one."""
        try:
            return float(self.get(key))
        except (TypeError, ValueError):
            return default

    def get_bool(self, key, *, default):
        """The value of `key` as yes or no, or `default` when it isn't one."""
        try:
            return self._load().getboolean(self.section, key, fallback=default)
        except ValueError:
            return default

    def set(self, key, value):
        """Set `key` to `value` and write the file at once.

        The file is replaced in one step, so a program reading it at the same
        moment never sees it half written.
        """
        parser = self._load()
        if not parser.has_section(self.section):
            parser.add_section(self.section)
        parser.set(self.section, key, str(value))
        file = self.file()
        file.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=file.parent, delete=False
        ) as out:
            parser.write(out)
        Path(out.name).replace(file)
        self._stamp = (file, file.stat().st_mtime_ns)
