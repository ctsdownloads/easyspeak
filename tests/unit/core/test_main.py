"""Tests for the core main module."""

import logging
import subprocess
from itertools import chain, repeat
from pathlib import Path
from unittest.mock import MagicMock, Mock, call, patch

import numpy as np
import pytest
from easyspeak.core import log
from easyspeak.core.config import MISUNDERSTAND_GRACE, QUESTION_TIMEOUT
from easyspeak.core.control import read_settings_pages
from easyspeak.core.main import EasySpeak
from easyspeak.core.tray import STATE_MUTED, TrayAction


class TestEasySpeakInit:
    """Tests for EasySpeak initialization."""

    def test_init(self):
        """Test that EasySpeak initializes with correct default values."""
        easy = EasySpeak()

        assert easy.plugins == []
        assert easy.whisper is None
        assert easy.wakeword is None
        assert easy.audio is None
        assert easy.stream is None
        assert easy.last_wake_time == 0


class TestEasySpeakUtilities:
    """Tests for EasySpeak utility methods."""

    @patch("subprocess.run")
    def test_host_run_foreground(self, mock_run):
        """Test host_run method in foreground mode."""
        easy = EasySpeak()
        mock_result = Mock(returncode=0, stdout="output", stderr="")
        mock_run.return_value = mock_result

        result = easy.host_run(["echo", "test"], background=False)

        mock_run.assert_called_once_with(
            ["echo", "test"], capture_output=True, text=True, env=None
        )
        assert result == mock_result

    @patch.dict(
        "os.environ",
        {
            "LD_LIBRARY_PATH": "/flake/lib",
            "GI_TYPELIB_PATH": "/flake/gi",
            "PATH": "/bin",
        },
        clear=True,
    )
    @patch("subprocess.Popen")
    def test_host_run_clean_env_strips_injected_paths(self, mock_popen):
        """clean_env drops EasySpeak's library paths so child apps use their own."""
        easy = EasySpeak()

        easy.host_run(["nautilus"], background=True, clean_env=True)

        env = mock_popen.call_args[1]["env"]
        assert "LD_LIBRARY_PATH" not in env
        assert "GI_TYPELIB_PATH" not in env
        assert env["PATH"] == "/bin"

    @patch("subprocess.Popen")
    def test_host_run_background(self, mock_popen):
        """Background programs run detached, in their own session, so Ctrl+C in
        EasySpeak's terminal doesn't close them.
        """
        easy = EasySpeak()
        mock_process = Mock()
        mock_popen.return_value = mock_process

        result = easy.host_run(["echo", "test"], background=True)

        mock_popen.assert_called_once()
        call_args = mock_popen.call_args
        assert call_args[0][0] == ["echo", "test"]
        assert call_args[1]["stdout"] == subprocess.DEVNULL
        assert call_args[1]["stderr"] == subprocess.DEVNULL
        assert call_args[1]["start_new_session"] is True
        assert result == mock_process

    def test_speak_delegates_to_pipeline(self):
        """EasySpeak.speak is a thin delegate to the speech pipeline."""
        easy = EasySpeak()
        easy.speech = Mock()

        easy.speak("hello")

        easy.speech.speak.assert_called_once_with("hello")

    def test_tap_key_returns_true_on_injection(self):
        """tap_key delegates to mediakeys and reports success."""
        easy = EasySpeak()

        with patch("easyspeak.core.mediakeys.tap_key") as mock_tap:
            result = easy.tap_key(115)

        assert result is True
        mock_tap.assert_called_once_with(115)

    def test_tap_key_returns_false_when_unavailable(self):
        """tap_key reports failure when injection raises (e.g. non-GNOME session)."""
        easy = EasySpeak()

        with patch("easyspeak.core.mediakeys.tap_key", side_effect=Exception):
            result = easy.tap_key(115)

        assert result is False

    def test_deactivate_delegates_to_tray(self):
        """EasySpeak.deactivate just queues a sleep on the tray controller."""
        easy = EasySpeak()
        easy.tray = Mock()

        easy.deactivate()

        easy.tray.request_sleep.assert_called_once()


class TestEasySpeakPlugins:
    """Tests for EasySpeak plugin management."""

    @patch("importlib.import_module")
    @patch("sys.path")
    def test_load_plugins_no_directory(self, mock_syspath, mock_import, readlog):
        """Test load_plugins when plugins directory doesn't exist."""
        easy = EasySpeak()

        # Mock plugins directory to not exist
        with patch.object(Path, "exists", return_value=False):
            easy.load_plugins()

        captured = readlog()
        assert "No plugins directory found" in captured.out
        assert easy.plugins == []

    @patch("importlib.import_module")
    @patch("sys.path")
    def test_load_plugins_valid_plugin(
        self, mock_syspath, mock_import, mock_plugin_with_setup, readlog
    ):
        """Test load_plugins with a valid plugin."""
        easy = EasySpeak()

        mock_import.return_value = mock_plugin_with_setup

        # Mock plugins directory
        mock_file = Mock()
        mock_file.name = "test_plugin.py"
        mock_file.stem = "test_plugin"
        mock_file.suffix = ".py"
        mock_file.is_dir.return_value = False

        with (
            patch.object(Path, "exists", return_value=True),
            patch.object(Path, "iterdir", return_value=[mock_file]),
        ):
            easy.load_plugins()

        # Check that plugin was loaded
        assert len(easy.plugins) == 1
        assert easy.plugins[0] == mock_plugin_with_setup
        mock_plugin_with_setup.setup.assert_called_once_with(easy)

        captured = readlog()
        assert "✓ Loaded: TestPlugin" in captured.out

    @patch("importlib.import_module")
    @patch("sys.path")
    def test_load_plugins_skip_underscore_files(
        self, mock_syspath, mock_import, readlog
    ):
        """Test that files starting with underscore are skipped."""
        easy = EasySpeak()

        # Mock plugins directory with underscore file
        mock_file = Mock()
        mock_file.name = "_test_plugin.py"
        mock_file.stem = "_test_plugin"
        mock_file.suffix = ".py"
        mock_file.is_dir.return_value = False

        with (
            patch.object(Path, "exists", return_value=True),
            patch.object(Path, "iterdir", return_value=[mock_file]),
        ):
            easy.load_plugins()

        # Check that no plugins were loaded
        assert easy.plugins == []
        mock_import.assert_not_called()

    @patch("importlib.import_module")
    @patch("sys.path")
    def test_load_plugins_invalid_plugin(self, mock_syspath, mock_import, readlog):
        """Test load_plugins with an invalid plugin (missing NAME or handle)."""
        easy = EasySpeak()

        # Mock plugin module without NAME or handle
        mock_plugin = Mock(spec=[])
        mock_import.return_value = mock_plugin

        # Mock plugins directory
        mock_file = Mock()
        mock_file.name = "invalid_plugin.py"
        mock_file.stem = "invalid_plugin"
        mock_file.suffix = ".py"
        mock_file.is_dir.return_value = False

        with (
            patch.object(Path, "exists", return_value=True),
            patch.object(Path, "iterdir", return_value=[mock_file]),
        ):
            easy.load_plugins()

        # Check that plugin was not loaded
        assert easy.plugins == []

        captured = readlog()
        assert "Invalid plugin: invalid_plugin.py" in captured.out

    @patch("importlib.import_module")
    @patch("sys.path")
    def test_load_plugins_import_error(self, mock_syspath, mock_import, readlog):
        """Test load_plugins when import fails."""
        easy = EasySpeak()

        # Mock import to raise an exception
        mock_import.side_effect = ImportError("Test error")

        # Mock plugins directory
        mock_file = Mock()
        mock_file.name = "broken_plugin.py"
        mock_file.stem = "broken_plugin"
        mock_file.suffix = ".py"
        mock_file.is_dir.return_value = False

        with (
            patch.object(Path, "exists", return_value=True),
            patch.object(Path, "iterdir", return_value=[mock_file]),
        ):
            easy.load_plugins()

        # Check that plugin was not loaded
        assert easy.plugins == []

        captured = readlog()
        assert "Failed to load broken_plugin.py" in captured.out

    @patch("importlib.import_module")
    @patch("sys.path")
    def test_load_plugins_setup_failure(
        self, mock_syspath, mock_import, mock_plugin_with_setup, readlog
    ):
        """A plugin whose setup raises is skipped, not fatal."""
        easy = EasySpeak()
        mock_plugin_with_setup.setup.side_effect = RuntimeError("no display")
        mock_import.return_value = mock_plugin_with_setup
        mock_file = Mock()
        mock_file.name = "test_plugin.py"
        mock_file.stem = "test_plugin"
        mock_file.suffix = ".py"
        mock_file.is_dir.return_value = False

        with (
            patch.object(Path, "exists", return_value=True),
            patch.object(Path, "iterdir", return_value=[mock_file]),
        ):
            easy.load_plugins()

        assert easy.plugins == []
        assert "Failed to load TestPlugin: no display" in readlog().out

    def test_load_plugins_loads_all_shipped_plugins(self):
        """All shipped plugins are discovered against the real filesystem layout."""
        easy = EasySpeak()

        easy.load_plugins()
        loaded = {module.__name__.rsplit(".", 1)[-1] for module in easy.plugins}

        assert loaded == {
            "apps",
            "base",
            "browser",
            "connectivity",
            "dictation",
            "files",
            "headtrack",
            "media",
            "mousegrid",
            "sleep",
            "system",
        }

    def test_load_plugins_routes_by_priority(self):
        """Commands reach the modes first and the help/exit catch-all last."""
        easy = EasySpeak()

        easy.load_plugins()
        names = [module.NAME for module in easy.plugins]

        assert names[:2] == ["headtrack", "mousegrid"]
        assert names[-1] == "base"
        assert names[2:-1] == sorted(names[2:-1])

    @patch("importlib.import_module")
    @patch("sys.path")
    def test_load_plugins_accepts_a_package(
        self, mock_syspath, mock_import, mock_plugin_with_setup
    ):
        """A directory with an `__init__.py` is a plugin like a module is."""
        easy = EasySpeak()
        mock_import.return_value = mock_plugin_with_setup
        package = MagicMock()
        package.name = "packaged"
        package.stem = "packaged"
        package.suffix = ""
        package.is_dir.return_value = True
        package.__truediv__.return_value.is_file.return_value = True

        with (
            patch.object(Path, "exists", return_value=True),
            patch.object(Path, "iterdir", return_value=[package]),
        ):
            easy.load_plugins()

        mock_import.assert_called_once_with("plugins.packaged")
        assert easy.plugins == [mock_plugin_with_setup]

    def test_get_all_commands_empty(self):
        """Test get_all_commands with no plugins."""
        easy = EasySpeak()

        commands = easy.get_all_commands()

        assert commands == []

    def test_get_all_commands_with_plugins(
        self,
        mock_plugin_with_commands_12,
        mock_plugin_with_commands_34,
        mock_plugin_without_commands,
    ):
        """Test get_all_commands with plugins that have commands."""
        easy = EasySpeak()

        easy.plugins = [
            mock_plugin_with_commands_12,
            mock_plugin_with_commands_34,
            mock_plugin_without_commands,
        ]

        commands = easy.get_all_commands()

        assert commands == ["cmd1", "cmd2", "cmd3", "cmd4"]


class TestEasySpeakSettings:
    """Offering the plugins' settings windows in the Settings and the tray menu."""

    @staticmethod
    def _plugin(name, **attributes):
        plugin = Mock(spec=["NAME", "handle", *attributes])
        plugin.NAME = name
        for key, value in attributes.items():
            setattr(plugin, key, value)
        return plugin

    def test_plugins_with_a_usable_window_are_offered(self):
        """Not offered: plugins without a window, or whose window is no use here."""
        easy = EasySpeak()
        easy.plugins = [
            self._plugin("plain"),
            self._plugin("headtrack", SETTINGS="Head tracking settings"),
            self._plugin(
                "missing", SETTINGS="Missing", settings_available=lambda: False
            ),
            self._plugin(
                "ready", SETTINGS="Ready settings", settings_available=lambda: True
            ),
        ]

        easy.publish_settings()

        assert read_settings_pages() == [
            {"label": "Head tracking settings", "command": "settings headtrack"},
            {"label": "Ready settings", "command": "settings ready"},
        ]

    def test_a_plugin_failing_its_check_is_left_out(self, readlog):
        easy = EasySpeak()
        easy.plugins = [
            self._plugin(
                "broken",
                SETTINGS="Broken",
                settings_available=Mock(side_effect=RuntimeError),
            ),
        ]

        easy.publish_settings()

        assert read_settings_pages() == []
        assert "Plugin error (broken)" in readlog().out

    def test_settings_that_cant_be_written_are_logged(self, readlog, monkeypatch):
        monkeypatch.setattr(
            "easyspeak.core.main.write_settings_pages", Mock(side_effect=OSError)
        )

        EasySpeak().publish_settings()

        assert "Couldn't offer the settings windows." in readlog().out

    def test_the_named_plugin_opens_its_window(self, readlog):
        opened = Mock()
        failing = Mock(side_effect=RuntimeError)
        easy = EasySpeak()
        easy.plugins = [
            self._plugin("plain"),
            self._plugin("headtrack", open_settings=opened),
            self._plugin("broken", open_settings=failing),
        ]

        easy.open_settings("headtrack")
        easy.open_settings("broken")
        easy.open_settings("plain")

        opened.assert_called_once_with()
        log = readlog().out
        assert "Plugin error (broken)" in log
        assert "There are no settings for plain." in log


class TestEasySpeakRouteCommand:
    """Tests for EasySpeak command routing."""

    def test_route_command_empty(self):
        """Test route_command with empty command."""
        easy = EasySpeak()

        result = easy.route_command("")

        assert result is True

    def test_route_command_strip_wake_words(self, mock_plugin):
        """Test that route_command strips wake words."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]

        # Test various wake word formats
        easy.route_command("hey jarvis test command")
        mock_plugin.handle.assert_called_with("test command", easy)

        easy.route_command("hey, jarvis, test command")
        mock_plugin.handle.assert_called_with("test command", easy)

        easy.route_command("jarvis test command")
        mock_plugin.handle.assert_called_with("test command", easy)

    def test_route_command_skips_the_plugin_passing_a_command_on(self):
        """A plugin's mode hands on what it doesn't know, without getting it back."""
        tracking = Mock(NAME="headtrack", **{"handle.return_value": True})
        system = Mock(NAME="system", **{"handle.return_value": True})
        easy = EasySpeak()
        easy.plugins = [tracking, system]

        easy.route_command("bigger cursor", skip="headtrack")

        tracking.handle.assert_not_called()
        system.handle.assert_called_once_with("bigger cursor", easy)

    def test_route_command_lowercases_what_whisper_capitalized(self, mock_plugin):
        """Plugins match lowercase words; only dictation wants the case kept."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]

        easy.route_command("Hey Jarvis, Open Documents.")

        mock_plugin.handle.assert_called_with("open documents", easy)

    def test_route_command_strip_punctuation(self, mock_plugin):
        """Test that route_command strips punctuation."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]

        easy.route_command("test command...")
        mock_plugin.handle.assert_called_with("test command", easy)

    def test_route_command_plugin_handles_true(self, mock_plugin):
        """Test route_command when plugin handles command and returns True."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]

        result = easy.route_command("test command")

        assert result is True
        mock_plugin.handle.assert_called_once()

    def test_route_command_plugin_handles_false(self, mock_plugin_exit):
        """Test route_command when plugin handles command and returns False (exit)."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin_exit]

        result = easy.route_command("exit")

        assert result is False
        mock_plugin_exit.handle.assert_called_once()

    @patch.object(EasySpeak, "speak")
    def test_route_command_no_matching_plugin(self, mock_speak, mock_plugin_no_handle):
        """Test route_command when no plugin handles the command."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin_no_handle]

        result = easy.route_command("unknown command")

        assert result is True
        mock_speak.assert_called_once_with("Sorry, I didn't understand.")

    @patch.object(EasySpeak, "speak")
    def test_route_command_plugin_error(
        self, mock_speak, mock_plugin_with_error, readlog
    ):
        """Test route_command when plugin raises an exception."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin_with_error]

        result = easy.route_command("test command")

        captured = readlog()
        assert "Plugin error (TestPlugin)" in captured.out
        assert result is True
        mock_speak.assert_called_once_with(
            "Sorry, something went wrong with that command."
        )

    @patch.object(EasySpeak, "_show_help")
    @patch.object(EasySpeak, "speak")
    def test_route_command_failed_command_ends_the_miss_streak(
        self,
        mock_speak,
        mock_show_help,
        mock_plugin_with_error,
        mock_plugin_no_handle,
    ):
        """A command that was understood, even if it failed, isn't a miss.

        So a miss, a failed command and another miss apologise twice instead of
        showing the help as if the user had been misunderstood twice in a row.
        The second miss is moved out of the grace period by backdating the first,
        rather than by faking `time.time`, which logging calls too.
        """
        easy = EasySpeak()

        easy.plugins = [mock_plugin_no_handle]
        easy.route_command("unknown command")
        easy.plugins = [mock_plugin_with_error]
        easy.route_command("open settings")
        easy.last_misunderstand_time -= MISUNDERSTAND_GRACE
        easy.plugins = [mock_plugin_no_handle]
        easy.route_command("unknown command")

        assert [c.args[0] for c in mock_speak.call_args_list] == [
            "Sorry, I didn't understand.",
            "Sorry, something went wrong with that command.",
            "Sorry, I didn't understand.",
        ]
        mock_show_help.assert_not_called()

    @patch.object(EasySpeak, "speak")
    def test_route_command_plugin_error_lets_another_plugin_handle_it(
        self, mock_speak, mock_plugin_with_error, mock_plugin
    ):
        """A plugin that breaks while checking a command doesn't block the others."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin_with_error, mock_plugin]

        assert easy.route_command("test command") is True
        mock_plugin.handle.assert_called_once()
        mock_speak.assert_not_called()

    def test_route_command_multiple_plugins(self, mock_multiple_plugins):
        """Test route_command with multiple plugins."""
        easy = EasySpeak()
        easy.plugins = mock_multiple_plugins
        result = easy.route_command("test command")

        assert result is True
        mock_multiple_plugins[0].handle.assert_called_once()
        mock_multiple_plugins[1].handle.assert_called_once()

    @patch.object(EasySpeak, "_show_help")
    @patch.object(EasySpeak, "speak")
    @patch("time.time")
    def test_route_command_second_miss_shows_help_and_keeps_listening(
        self, mock_time, mock_speak, mock_show_help, mock_plugin_no_handle
    ):
        """A second miss (spaced past the grace window) escalates to help and
        re-arms listening."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin_no_handle]
        mock_time.side_effect = [100.0, 200.0]

        easy.route_command("first gibberish")
        result = easy.route_command("second gibberish")

        assert result is True
        assert mock_speak.call_args_list == [
            (("Sorry, I didn't understand.",),),
            (("I didn't understand.",),),
        ]
        mock_show_help.assert_called_once_with()
        assert easy.help_shown is True

    @patch.object(EasySpeak, "_show_help")
    @patch.object(EasySpeak, "speak")
    @patch("time.time")
    def test_route_command_does_not_repeat_help_after_first_escalation(
        self, mock_time, mock_speak, mock_show_help, mock_plugin_no_handle
    ):
        """Once help has been shown, further misses only apologise (no repeat)
        but still keep the mic open for another try."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin_no_handle]
        mock_time.side_effect = [100.0, 200.0, 300.0]

        easy.route_command("miss one")
        easy.route_command("miss two")
        easy.route_command("miss three")

        mock_show_help.assert_called_once_with()
        assert mock_speak.call_args_list == [
            (("Sorry, I didn't understand.",),),
            (("I didn't understand.",),),
            (("I didn't understand.",),),
        ]

    @patch.object(EasySpeak, "speak")
    @patch("time.time")
    def test_route_command_drops_misses_inside_the_grace_window(
        self, mock_time, mock_speak, mock_plugin_no_handle
    ):
        """A miss arriving within the grace window of the last one (e.g. the mic
        hearing our own apology) is silently dropped — no feedback, no escalation."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin_no_handle]
        mock_time.side_effect = [100.0, 101.0]  # 1s apart, inside the grace window

        easy.route_command("real miss")
        easy.route_command("sorry i didn't understand")

        mock_speak.assert_called_once_with("Sorry, I didn't understand.")
        assert easy.misunderstand_count == 1
        assert easy.help_shown is False
        assert easy.unrecognized is False

    @patch.object(EasySpeak, "_show_help")
    @patch.object(EasySpeak, "speak")
    @patch("time.time")
    def test_route_command_understood_resets_streak_and_help(
        self, mock_time, mock_speak, mock_show_help, mock_plugin_no_handle, mock_plugin
    ):
        """An understood command clears the streak and re-arms help for next
        time (a successful 'help' command therefore lets it show again)."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin_no_handle]
        mock_time.side_effect = [100.0, 200.0]

        easy.route_command("miss one")
        easy.route_command("miss two")
        assert easy.misunderstand_count == 2
        assert easy.help_shown is True

        easy.plugins = [mock_plugin]  # this one handles it
        easy.route_command("good command")

        assert easy.misunderstand_count == 0
        assert easy.help_shown is False

    @patch.object(EasySpeak, "speak")
    def test_route_command_lets_small_talk_pass_in_silence(
        self, mock_speak, mock_plugin_no_handle
    ):
        """ "Yeah." is no miss: nothing is said and the help never comes up."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin_no_handle]

        for said in ("Yeah.", "Okay.", "Mm-hmm."):
            assert easy.route_command(said) is True

        mock_speak.assert_not_called()
        assert easy.misunderstand_count == 0
        assert easy.unrecognized is False

    @patch.object(EasySpeak, "_report_not_understood")
    def test_route_command_offers_what_no_plugin_takes_to_handle_unclaimed(
        self, mock_not_understood
    ):
        """Every plugin's `handle` comes first, then the plugins' second pass."""
        calls = []
        first = Mock(
            NAME="First",
            handle=Mock(side_effect=lambda cmd, core: calls.append("first handle")),
            handle_unclaimed=Mock(
                side_effect=lambda cmd, core: calls.append("first unclaimed")
            ),
        )
        second = Mock(
            NAME="Second",
            handle=Mock(side_effect=lambda cmd, core: calls.append("second handle")),
            handle_unclaimed=Mock(return_value=True),
        )
        easy = EasySpeak()
        easy.plugins = [first, second]

        assert easy.route_command("any cursor") is True

        assert calls == ["first handle", "second handle", "first unclaimed"]
        second.handle_unclaimed.assert_called_once_with("any cursor", easy)
        mock_not_understood.assert_not_called()

    @patch.object(EasySpeak, "speak")
    def test_route_command_offers_small_talk_to_handle_unclaimed_too(self, mock_speak):
        """A plugin may take "great" before it passes as small talk."""
        plugin = Mock(
            NAME="TestPlugin",
            handle=Mock(return_value=None),
            handle_unclaimed=Mock(return_value=True),
        )
        easy = EasySpeak()
        easy.plugins = [plugin]

        easy.route_command("Great.")

        plugin.handle_unclaimed.assert_called_once_with("great", easy)

    def test_route_command_skips_plugins_without_handle_unclaimed(
        self, mock_plugin_no_handle
    ):
        del mock_plugin_no_handle.handle_unclaimed
        easy = EasySpeak()
        easy.plugins = [mock_plugin_no_handle]

        with patch.object(easy, "_report_not_understood") as mock_not_understood:
            easy.route_command("fly me to the moon")

        mock_not_understood.assert_called_once()

    @pytest.mark.parametrize(
        ("said", "called"), [("Yes, please.", "on_yes"), ("No, thanks.", "on_no")]
    )
    @patch("easyspeak.core.main.time.time")
    @patch.object(EasySpeak, "speak")
    def test_ask_acts_on_the_answer(
        self, mock_speak, mock_time, said, called, mock_plugin
    ):
        """The answer goes to the question, not to the plugins."""
        mock_time.side_effect = [100.0, 106.0]
        actions = {"on_yes": Mock(), "on_no": Mock()}
        easy = EasySpeak()
        easy.plugins = [mock_plugin]

        easy.ask("Did you mean the mouse grid?", **actions)

        mock_speak.assert_called_once_with("Did you mean the mouse grid?")
        assert easy.route_command(said) is True
        actions[called].assert_called_once_with()
        assert not any(a.called for name, a in actions.items() if name != called)
        mock_plugin.handle.assert_not_called()
        assert easy.question is None

    @patch("easyspeak.core.main.time.time")
    @patch.object(EasySpeak, "speak")
    def test_ask_without_on_no_takes_a_no_quietly(self, mock_speak, mock_time):
        mock_time.side_effect = [100.0, 106.0]
        on_yes = Mock()
        easy = EasySpeak()

        easy.ask("Did you mean the mouse grid?", on_yes)

        assert easy.route_command("No.") is True
        on_yes.assert_not_called()
        mock_speak.assert_called_once()

    @patch("easyspeak.core.main.time.time")
    @patch.object(EasySpeak, "speak")
    def test_ask_drops_the_question_for_a_command(
        self, mock_speak, mock_time, mock_plugin
    ):
        """Something else than yes or no is a command, and the question is gone."""
        mock_time.side_effect = [100.0, 106.0]
        on_yes = Mock()
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        easy.ask("Did you mean the mouse grid?", on_yes)

        assert easy.route_command("open files") is True

        mock_plugin.handle.assert_called_once_with("open files", easy)
        on_yes.assert_not_called()
        assert easy.question is None

    @patch("easyspeak.core.main.time.time")
    @patch.object(EasySpeak, "speak")
    def test_ask_ignores_the_question_heard_back(
        self, mock_speak, mock_time, mock_plugin
    ):
        """Right after asking, what's no answer is the mic hearing the question."""
        mock_time.side_effect = [100.0, 101.0, 102.0]
        on_yes = Mock()
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        easy.ask("Did you mean the mouse grid?", on_yes)

        assert easy.route_command("did you mean the mouse grid") is True
        assert easy.route_command("Yes.") is True

        mock_plugin.handle.assert_not_called()
        on_yes.assert_called_once_with()

    @patch("easyspeak.core.main.time.time")
    @patch.object(EasySpeak, "speak")
    def test_ask_takes_no_late_answer(self, mock_speak, mock_time, mock_plugin):
        """A "yes" long after the question is small talk, not an answer."""
        mock_time.side_effect = [100.0, 100.0 + QUESTION_TIMEOUT]
        on_yes = Mock()
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        easy.ask("Did you mean the mouse grid?", on_yes)

        easy.route_command("Yes.")

        on_yes.assert_not_called()
        mock_plugin.handle.assert_called_once_with("yes", easy)

    @patch("easyspeak.core.main.time.time")
    @patch.object(EasySpeak, "speak")
    def test_ask_apologizes_when_acting_on_the_answer_fails(
        self, mock_speak, mock_time
    ):
        """The clock stays at the answer: up to Python 3.12 logging reads it too."""
        mock_time.side_effect = chain([100.0], repeat(106.0))
        easy = EasySpeak()
        easy.ask("Did you mean the mouse grid?", Mock(side_effect=RuntimeError))

        assert easy.route_command("Yes.") is True

        assert mock_speak.call_args.args[0] == (
            "Sorry, something went wrong with that command."
        )

    @patch("time.time")
    @patch.object(EasySpeak, "_show_help")
    @patch.object(EasySpeak, "speak")
    def test_route_command_small_talk_ends_the_miss_streak(
        self, mock_speak, mock_show_help, mock_time, mock_plugin_no_handle
    ):
        """A miss, then "Yeah", then a miss: the second miss is a first one again."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin_no_handle]
        mock_time.side_effect = [100.0, 200.0, 300.0]

        easy.route_command("fly me to the moon")
        easy.route_command("Yeah.")
        easy.route_command("sing me a song")

        assert easy.misunderstand_count == 1
        mock_show_help.assert_not_called()
        assert mock_speak.call_args_list[-1].args[0] == "Sorry, I didn't understand."

    @patch("easyspeak.core.main.time.time")
    @patch.object(EasySpeak, "speak")
    def test_route_command_answers_thanks_greetings_and_how_are_you(
        self, mock_speak, mock_time, mock_plugin_no_handle, first_replies
    ):
        easy = EasySpeak()
        easy.plugins = [mock_plugin_no_handle]
        mock_time.side_effect = [100.0, 200.0, 300.0]

        easy.route_command("Okay, thanks.")
        easy.route_command("Good morning!")
        easy.route_command("How are you?")

        assert [call.args[0] for call in mock_speak.call_args_list] == [
            "You're welcome.",
            "Good morning!",
            "I'm fine, thanks.",
        ]
        assert easy.misunderstand_count == 0

    @patch("easyspeak.core.main.time.time")
    @patch.object(EasySpeak, "speak")
    def test_route_command_leaves_its_own_reply_unanswered(
        self, mock_speak, mock_time, mock_plugin_no_handle, first_replies
    ):
        """The mic hearing "I'm fine, thanks" back doesn't get "You're welcome"."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin_no_handle]
        mock_time.side_effect = [100.0, 101.5, 110.0]

        easy.route_command("How are you?")
        easy.route_command("I'm fine, thanks.")
        easy.route_command("Thank you.")

        assert [call.args[0] for call in mock_speak.call_args_list] == [
            "I'm fine, thanks.",
            "You're welcome.",
        ]

    def test_route_command_tries_a_command_again_without_its_small_talk(self):
        """ "Okay, scroll down, thanks" reaches the plugins as "scroll down" too."""
        scroll = Mock(NAME="scroll")
        scroll.handle.side_effect = lambda cmd, core: cmd == "scroll down" or None
        easy = EasySpeak()
        easy.plugins = [scroll]

        assert easy.route_command("Okay, scroll down, thanks.") is True

        assert [call.args[0] for call in scroll.handle.call_args_list] == [
            "okay, scroll down, thanks",
            "scroll down, thanks",
            "scroll down",
        ]
        assert easy.misunderstand_count == 0

    def test_route_command_keeps_the_end_of_a_command_in_small_talk(self):
        """ "Okay, search how to say thank you" searches for all of it."""
        search = Mock(NAME="browser")
        search.handle.side_effect = lambda cmd, core: cmd.startswith("search") or None
        easy = EasySpeak()
        easy.plugins = [search]

        easy.route_command("Okay, search how to say thank you.")

        search.handle.assert_called_with("search how to say thank you", easy)

    def test_route_command_gives_plugins_the_whole_command_first(self, mock_plugin):
        """A command that starts like small talk, as "right click" might, stays whole."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]

        easy.route_command("Okay Google")

        mock_plugin.handle.assert_called_once_with("okay google", easy)

    @patch.object(EasySpeak, "speak")
    def test_route_command_reports_a_command_in_small_talk_no_plugin_knows(
        self, mock_speak, mock_plugin_no_handle
    ):
        easy = EasySpeak()
        easy.plugins = [mock_plugin_no_handle]

        easy.route_command("okay, fly me to the moon")

        mock_speak.assert_called_once_with("Sorry, I didn't understand.")

    def test_show_help_delegates_to_plugin_that_provides_it(self):
        """_show_help calls show_help on the first plugin that exposes it."""
        easy = EasySpeak()
        without = Mock(spec=[])  # no show_help attribute
        with_help = Mock(spec=["show_help"])
        easy.plugins = [without, with_help]

        easy._show_help()

        with_help.show_help.assert_called_once_with(easy)


class TestEasySpeakAudio:
    """Tests for EasySpeak audio methods."""

    def test_flush_stream_success(self):
        """Test flush_stream successfully flushes audio buffer."""
        easy = EasySpeak()

        # Mock stream
        easy.stream = Mock()
        easy.stream.get_read_available.return_value = 1280
        easy.stream.read.return_value = b"\x00\x00" * 1280

        easy.flush_stream()

        # Verify stream was read
        easy.stream.get_read_available.assert_called_once()
        easy.stream.read.assert_called_once_with(1280, exception_on_overflow=False)

    def test_flush_stream_exception(self):
        """Test flush_stream handles exceptions gracefully."""
        easy = EasySpeak()

        # Mock stream that raises exception
        easy.stream = Mock()
        easy.stream.get_read_available.return_value = 1280
        easy.stream.read.side_effect = Exception("Stream error")

        # Should not raise exception
        easy.flush_stream()

        # Verify read was attempted
        easy.stream.read.assert_called_once()

    def test_close_stream_releases_microphone(self):
        """_close_stream stops and closes the open stream, then clears it so the
        mic (and GNOME's privacy indicator) is freed."""
        easy = EasySpeak()
        stream = Mock()
        easy.stream = stream

        easy._close_stream()

        stream.stop_stream.assert_called_once()
        stream.close.assert_called_once()
        assert easy.stream is None

    def test_close_stream_swallows_oserror(self):
        """A failing stop_stream is ignored, close() still runs to release the
        resources, and the handle is cleared."""
        easy = EasySpeak()
        stream = Mock()
        stream.stop_stream.side_effect = OSError("already closed")
        easy.stream = stream

        easy._close_stream()  # must not raise

        stream.close.assert_called_once()
        assert easy.stream is None

    def test_close_stream_noop_when_already_closed(self):
        """With no stream open, _close_stream is a safe no-op."""
        easy = EasySpeak()
        easy.stream = None

        easy._close_stream()

        assert easy.stream is None

    def test_is_silence_true(self):
        """Test is_silence returns True for quiet audio."""
        easy = EasySpeak()

        # Create quiet audio chunk
        audio_chunk = np.array([10, -10, 5, -5], dtype=np.int16)

        result = easy.is_silence(audio_chunk)

        # Use == instead of is because numpy returns np.bool_ type
        assert result == True  # noqa: E712

    def test_is_silence_false(self):
        """Test is_silence returns False for loud audio."""
        easy = EasySpeak()

        # Create loud audio chunk
        audio_chunk = np.array([1000, -1000, 500, -500], dtype=np.int16)

        result = easy.is_silence(audio_chunk)

        # Use == instead of is because numpy returns np.bool_ type
        assert result == False  # noqa: E712

    def test_record_until_silence(self):
        """Test record_until_silence method."""
        easy = EasySpeak()

        # Mock stream
        easy.stream = Mock()

        # Create audio data - first few chunks are loud, then silent
        loud_audio = np.array([1000] * 1600, dtype=np.int16).tobytes()
        silent_audio = np.array([10] * 1600, dtype=np.int16).tobytes()

        # Return loud audio for first 10 chunks, then silent
        audio_sequence = [loud_audio] * 10 + [silent_audio] * 10
        easy.stream.read = Mock(side_effect=audio_sequence)

        result = easy.record_until_silence()

        assert isinstance(result, bytes)
        assert len(result) > 0

    def test_wait_for_speech_found(self):
        """Test wait_for_speech when speech is detected."""
        easy = EasySpeak()

        # Mock stream
        easy.stream = Mock()

        # First chunk is silent, second is loud
        silent_audio = np.array([10] * 1600, dtype=np.int16).tobytes()
        loud_audio = np.array([1000] * 1600, dtype=np.int16).tobytes()

        easy.stream.read = Mock(side_effect=[silent_audio, loud_audio])

        result = easy.wait_for_speech(timeout=5)

        assert result == loud_audio

    def test_wait_for_speech_timeout(self):
        """Test wait_for_speech when no speech is detected (timeout)."""
        easy = EasySpeak()

        # Mock stream
        easy.stream = Mock()

        # All chunks are silent
        silent_audio = np.array([10] * 1600, dtype=np.int16).tobytes()
        easy.stream.read = Mock(return_value=silent_audio)

        result = easy.wait_for_speech(timeout=0.1)  # Short timeout for testing

        assert result is None


class TestEasySpeakRun:
    """Tests for EasySpeak run method."""

    @pytest.fixture(autouse=True)
    def _whisper_backend(self):
        """Pin the speech backend to Whisper, whatever models this machine has.

        The default depends on whether the Parakeet model is installed; the one
        test that wants Parakeet patches it back.
        """
        with (
            patch("easyspeak.core.main.STT", "whisper"),
            patch("easyspeak.core.main.STT_WARNINGS", []),
        ):
            yield

    @pytest.fixture(autouse=True)
    def _stub_speech_warmup(self):
        """Keep run() from spawning the real piper/player pipeline at startup."""
        with patch("easyspeak.core.speech.SpeechPipeline.ensure") as mock_ensure:
            yield mock_ensure

    @pytest.fixture(autouse=True)
    def _stub_speech_speak(self):
        """Silence the startup greeting (tray.started speaks); the warmup stub
        leaves the pipeline with no process for it to write to."""
        with patch("easyspeak.core.speech.SpeechPipeline.speak") as mock_speak:
            yield mock_speak

    @pytest.fixture(autouse=True)
    def _stub_ensure_extension(self):
        """Keep run() from touching gnome-extensions / systemctl at startup."""
        with patch("easyspeak.core.main.ensure_extension") as mock_ensure_ext:
            yield mock_ensure_ext

    @pytest.fixture(autouse=True)
    def _stub_hotkey(self):
        """Keep run() from reading real /dev/input; hotkey has its own tests.

        take_activation() defaults to False so the loop never enters the
        push-to-talk branch unless a test opts in.
        """
        with patch("easyspeak.core.main.HotkeyListener") as mock_cls:
            listener = mock_cls.return_value
            listener.take_activation.return_value = False
            yield listener

    @patch("subprocess.run")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    @patch.object(EasySpeak, "_reset_detector")
    @patch.object(EasySpeak, "_run_push_to_talk")
    def test_run_hotkey_activation_runs_push_to_talk(
        self,
        mock_ptt,
        mock_reset,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_subprocess_run,
        mock_plugin,
        _stub_hotkey,
    ):
        """A hotkey press runs push-to-talk and skips wake-word detection."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]

        # Fire the hotkey on the first iteration, then fall through to a read
        # that ends the loop on the next iteration.
        _stub_hotkey.take_activation.side_effect = [True, False]

        mock_stream = Mock()
        mock_stream.read.side_effect = KeyboardInterrupt()
        mock_audio = Mock()
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio

        easy.run()

        mock_ptt.assert_called_once_with()
        _stub_hotkey.start.assert_called_once_with()
        _stub_hotkey.stop.assert_called_once_with()

    @patch("subprocess.run")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    def test_run_reports_its_version_and_platform(
        self,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_subprocess_run,
        mock_plugin,
        monkeypatch,
    ):
        """Startup logs the version, desktop and language as a message for the
        desktop, which `-v` shows as a notification."""
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "X-Cinnamon")
        monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
        monkeypatch.setattr("easyspeak.core.main.app_version", lambda: "1.2.3")
        monkeypatch.setattr("easyspeak.core.main.LANGUAGE", "en")
        log.configure(logging.INFO)
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        easy.tray = Mock()
        easy.tray.poll.side_effect = KeyboardInterrupt()

        easy.run()

        assert (
            log.Message(
                logging.INFO,
                "easyspeak.core.main",
                "EasySpeak 1.2.3 on X-Cinnamon (x11), language en",
            )
            in log.recent
        )

    @patch("subprocess.run")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    def test_run_names_an_unknown_desktop(
        self,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_subprocess_run,
        mock_plugin,
        monkeypatch,
    ):
        """Without desktop or session in the environment, the line says so."""
        monkeypatch.delenv("XDG_CURRENT_DESKTOP", raising=False)
        monkeypatch.delenv("XDG_SESSION_TYPE", raising=False)
        log.configure(logging.INFO)
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        easy.tray = Mock()
        easy.tray.poll.side_effect = KeyboardInterrupt()

        easy.run()

        assert any(" on unknown desktop, " in m.text for m in log.recent)

    @patch("subprocess.run")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    def test_run_starts_the_hotkey_before_the_greeting(
        self,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_subprocess_run,
        mock_plugin,
        _stub_hotkey,
    ):
        """The hotkey starts before the greeting, so a warning it logs, such as
        no readable keyboard, is among those the greeting's notification lists."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        order = Mock()
        order.attach_mock(_stub_hotkey.start, "hotkey_start")
        easy.tray = Mock()
        order.attach_mock(easy.tray.started, "greeting")
        easy.tray.poll.side_effect = KeyboardInterrupt()
        mock_pyaudio.PyAudio.return_value = Mock()

        easy.run()

        assert order.mock_calls[:2] == [call.hotkey_start(), call.greeting()]

    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    def test_run_ensures_extension(
        self,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        _stub_ensure_extension,
    ):
        """run() installs/enables the GNOME extension before loading plugins."""
        easy = EasySpeak()
        easy.plugins = []  # exit early after the ensure call

        easy.run()

        _stub_ensure_extension.assert_called_once_with()

    @patch("easyspeak.core.main.STT", "parakeet")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_parakeet_model")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    def test_run_loads_parakeet_when_selected(
        self,
        mock_load_plugins,
        mock_whisper_model,
        mock_parakeet_model,
        mock_wakeword_model,
        _stub_ensure_extension,
        caplog,
    ):
        """EASYSPEAK_STT=parakeet loads that model instead of Whisper."""
        easy = EasySpeak()
        easy.plugins = []

        with caplog.at_level("INFO"):
            easy.run()

        assert easy.parakeet is mock_parakeet_model.return_value
        assert easy.whisper is None
        mock_whisper_model.assert_not_called()
        assert "Loading Parakeet" in caplog.text

    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    def test_run_aborts_when_speech_model_missing(
        self, mock_whisper_model, mock_wakeword_model, caplog
    ):
        """A missing speech model aborts startup cleanly, not mid-run."""
        mock_whisper_model.side_effect = RuntimeError("install a language pack")

        with caplog.at_level("ERROR"), pytest.raises(SystemExit) as excinfo:
            EasySpeak().run()

        assert excinfo.value.code == 1
        assert "language pack" in caplog.text

    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    def test_run_no_plugins(
        self, mock_load_plugins, mock_whisper_model, mock_wakeword_model, readlog
    ):
        """Test run method exits early when no plugins are loaded."""
        easy = EasySpeak()

        # Mock that no plugins were loaded
        mock_load_plugins.return_value = None
        easy.plugins = []

        easy.run()

        # Check that models were initialized
        mock_wakeword_model.assert_called_once()
        mock_whisper_model.assert_called_once()
        mock_load_plugins.assert_called_once()

        # Check output
        captured = readlog()
        assert "No plugins loaded. Exiting." in captured.out

    @patch("subprocess.run")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    def test_run_warms_up_speech(
        self,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_subprocess_run,
        mock_plugin,
        _stub_speech_warmup,
    ):
        """When run starts with plugins then the speech pipeline is warmed up once."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]

        mock_stream = Mock()
        mock_stream.read.side_effect = KeyboardInterrupt()
        mock_audio = Mock()
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio

        easy.run()

        _stub_speech_warmup.assert_called_once()

    @patch(
        "easyspeak.core.main.LANGUAGE_WARNINGS",
        [
            "Dictation in 'ru', replies in English (no 'ru' translation, no 'ru' language pack)"
        ],
    )
    @patch("easyspeak.core.main.ensure_extension")
    @patch("subprocess.run")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    def test_run_reports_the_language_after_loading(
        self,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_subprocess_run,
        mock_ensure_extension,
        mock_plugin,
        _stub_speech_warmup,
        readlog,
    ):
        """What the config noted about the language is said once Whisper has loaded."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        mock_stream = Mock()
        mock_stream.read.side_effect = KeyboardInterrupt()
        mock_audio = Mock()
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio

        easy.run()

        out = readlog().out
        assert "Dictation in 'ru', replies in English" in out
        assert out.index("Loading Whisper") < out.index("Dictation in 'ru'")
        assert out.index("Dictation in 'ru'") < out.index("Loading plugins")
        mock_ensure_extension.assert_called_once()

    @patch("subprocess.run")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    def test_run_survives_speech_warmup_failure(
        self,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_subprocess_run,
        mock_plugin,
        _stub_speech_warmup,
        readlog,
    ):
        """When warmup fails (e.g. piper missing) then run still starts."""
        _stub_speech_warmup.side_effect = OSError("piper quit: exit code 1")
        easy = EasySpeak()
        easy.plugins = [mock_plugin]

        mock_stream = Mock()
        mock_stream.read.side_effect = KeyboardInterrupt()
        mock_audio = Mock()
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio

        easy.run()  # must not raise

        assert "Speech unavailable (piper quit: exit code 1)" in readlog().out

    @patch("subprocess.run")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    def test_run_with_keyboard_interrupt(
        self,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_subprocess_run,
        mock_plugin,
        readlog,
    ):
        """Test run method handles KeyboardInterrupt gracefully."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]

        # Mock PyAudio and stream
        mock_audio = Mock()
        mock_stream = Mock()
        mock_stream.read.side_effect = KeyboardInterrupt()
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio

        easy.run()

        # Check that audio was properly terminated
        mock_stream.stop_stream.assert_called_once()
        mock_stream.close.assert_called_once()
        mock_audio.terminate.assert_called_once()

        # Check output
        captured = readlog()
        assert "Stopped (Ctrl+C)." in captured.out

    @patch("subprocess.run")
    @patch("time.time")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    @patch.object(EasySpeak, "wait_for_speech")
    @patch.object(EasySpeak, "record_until_silence")
    @patch.object(EasySpeak, "transcribe")
    @patch.object(EasySpeak, "route_command")
    @patch.object(EasySpeak, "flush_stream")
    def test_run_wake_word_detected_with_command(
        self,
        mock_flush_stream,
        mock_route_command,
        mock_transcribe,
        mock_record,
        mock_wait,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_time,
        mock_subprocess_run,
        mock_plugin,
        readlog,
    ):
        """Test run method when wake word is detected and command is processed."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]

        # Mock time for cooldown
        mock_time.return_value = 100.0

        # Mock PyAudio and stream
        mock_audio = Mock()
        mock_stream = Mock()

        # Need multiple reads: initial loop read, second loop (interrupt)
        pcm_data = b"\x00\x00" * 1280
        mock_stream.read.side_effect = [
            pcm_data,  # First read in main loop
            KeyboardInterrupt(),  # Second loop iteration
        ]
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio

        # Mock wake word model to detect wake word on first call
        mock_wakeword_instance = Mock()
        mock_wakeword_instance.predict.return_value = 0.8
        mock_wakeword_model.return_value = mock_wakeword_instance

        # Speech once (handled), then silence ends the follow-up window.
        mock_wait.side_effect = [b"audio_data", None, None]
        mock_record.return_value = b"more_audio"
        mock_transcribe.return_value = "test command"
        mock_route_command.return_value = True

        easy.run()

        # Check that wake word was detected
        captured = readlog()
        assert "Wake!" in captured.out
        assert "test command" in captured.out

        # Check that methods were called
        mock_wait.assert_called_with(timeout=5)
        # Commands are decoded in the command language; the modes decide their own.
        assert mock_transcribe.call_args.kwargs["language"] == "en"
        mock_record.assert_called_once()
        mock_transcribe.assert_called_once()
        mock_route_command.assert_called_once()

        # Check that flush_stream was called (3 times: after wake, after beep, after command)
        assert mock_flush_stream.call_count == 3

        # Check cleanup
        mock_stream.stop_stream.assert_called_once()
        mock_stream.close.assert_called_once()
        mock_audio.terminate.assert_called_once()

    @patch("subprocess.run")
    @patch("time.time")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    @patch.object(EasySpeak, "wait_for_speech")
    @patch.object(EasySpeak, "record_until_silence")
    @patch.object(EasySpeak, "transcribe")
    @patch.object(EasySpeak, "route_command")
    @patch.object(EasySpeak, "flush_stream")
    def test_run_keeps_listening_after_a_reply(
        self,
        mock_flush_stream,
        mock_route_command,
        mock_transcribe,
        mock_record,
        mock_wait,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_time,
        mock_subprocess_run,
        mock_plugin,
    ):
        """A miss and then a command that replies out loud both keep the mic
        open, each reply drained first; two silent listens end the session."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        easy.speech = Mock()
        mock_time.return_value = 100.0

        mock_audio = Mock()
        mock_stream = Mock()
        pcm_data = b"\x00\x00" * 1280
        mock_stream.read.side_effect = [pcm_data, KeyboardInterrupt()]
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio

        mock_wakeword_instance = Mock()
        mock_wakeword_instance.predict.return_value = 0.8
        mock_wakeword_model.return_value = mock_wakeword_instance

        mock_wait.side_effect = [b"audio_data", b"audio_data", None, None]
        mock_record.return_value = b"more_audio"
        mock_transcribe.side_effect = ["gibberish", "open documents"]

        def route(_cmd):
            """First a soft-apology miss, then a command with a spoken reply."""
            if mock_route_command.call_count == 1:
                easy.unrecognized = True
                easy.speak("Sorry, I didn't understand.")
            else:
                easy.speak("Opening documents.")
            return True

        mock_route_command.side_effect = route

        easy.run()

        assert mock_route_command.call_count == 2
        assert mock_wait.call_count == 4
        # After each reply, then on shutdown.
        assert easy.speech.drain.call_count == 3

    @patch("subprocess.run")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch("time.time")
    @patch.object(EasySpeak, "wait_for_speech")
    @patch.object(EasySpeak, "record_until_silence")
    @patch.object(EasySpeak, "transcribe")
    @patch.object(EasySpeak, "route_command")
    @patch.object(EasySpeak, "flush_stream")
    @patch.object(EasySpeak, "load_plugins")
    def test_run_asks_for_the_wake_word_after_an_unattended_mode(
        self,
        mock_load_plugins,
        mock_flush_stream,
        mock_route_command,
        mock_transcribe,
        mock_record,
        mock_wait,
        mock_time,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_subprocess_run,
        mock_plugin,
    ):
        """A mode left unattended says so and the session ends with it."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        easy.speech = Mock()
        mock_time.return_value = 100.0

        mock_audio = Mock()
        mock_stream = Mock()
        pcm_data = b"\x00\x00" * 1280
        mock_stream.read.side_effect = [pcm_data, KeyboardInterrupt()]
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio

        mock_wakeword_instance = Mock()
        mock_wakeword_instance.predict.return_value = 0.8
        mock_wakeword_model.return_value = mock_wakeword_instance

        mock_wait.side_effect = [b"audio_data"]
        mock_record.return_value = b"more_audio"
        mock_transcribe.return_value = "grid"

        def route(_cmd):
            """The mode ran and ended idle, as listen_modal reports it."""
            easy._leave_unattended("grid")
            return True

        mock_route_command.side_effect = route

        easy.run()

        mock_wait.assert_called_once()
        # The notice names the wake word: drained before the detector listens
        # again, then the shutdown drain.
        assert easy.speech.drain.call_count == 2

    @patch("subprocess.run")
    @patch("time.time")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    @patch.object(EasySpeak, "wait_for_speech")
    @patch.object(EasySpeak, "record_until_silence")
    @patch.object(EasySpeak, "transcribe")
    @patch.object(EasySpeak, "route_command")
    @patch.object(EasySpeak, "flush_stream")
    def test_run_drains_after_an_unrecognised_command(
        self,
        mock_flush_stream,
        mock_route_command,
        mock_transcribe,
        mock_record,
        mock_wait,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_time,
        mock_subprocess_run,
        mock_plugin,
    ):
        """A single unrecognised command drains speech before resuming the wake
        word, so the still-playing apology can't be misheard into an escalation.
        """
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        easy.speech = Mock()
        mock_time.return_value = 100.0

        mock_audio = Mock()
        mock_stream = Mock()
        pcm_data = b"\x00\x00" * 1280
        mock_stream.read.side_effect = [pcm_data, KeyboardInterrupt()]
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio

        mock_wakeword_instance = Mock()
        mock_wakeword_instance.predict.return_value = 0.8
        mock_wakeword_model.return_value = mock_wakeword_instance

        mock_wait.side_effect = [b"audio_data", None, None]
        mock_record.return_value = b"more_audio"
        mock_transcribe.return_value = "gibberish"

        def route(_cmd):
            """A soft-apology miss, spoken out loud as route_command does."""
            easy.unrecognized = True
            easy.speak("Sorry, I didn't understand.")
            return True

        mock_route_command.side_effect = route

        easy.run()

        # Once after the miss, before listening on, and once on shutdown.
        assert easy.speech.drain.call_count == 2
        assert mock_wait.call_count == 3

    @patch("subprocess.run")
    @patch("time.time")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    @patch.object(EasySpeak, "wait_for_speech")
    @patch.object(EasySpeak, "record_until_silence")
    @patch.object(EasySpeak, "transcribe")
    @patch.object(EasySpeak, "route_command")
    @patch.object(EasySpeak, "flush_stream")
    def test_run_follow_up_pumps_silent_commands_then_idles_out(
        self,
        mock_flush_stream,
        mock_route_command,
        mock_transcribe,
        mock_record,
        mock_wait,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_time,
        mock_subprocess_run,
        mock_plugin,
    ):
        """A silent recognized command keeps the mic open; an empty follow-up
        (e.g. the volume chime) is tolerated, and the session ends once the
        quiet rounds reach the idle limit — no new wake word in between."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        mock_time.return_value = 100.0

        mock_audio = Mock()
        mock_stream = Mock()
        pcm_data = b"\x00\x00" * 1280
        mock_stream.read.side_effect = [pcm_data, KeyboardInterrupt()]
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio

        mock_wakeword_instance = Mock()
        mock_wakeword_instance.predict.return_value = 0.8
        mock_wakeword_model.return_value = mock_wakeword_instance

        # "louder" (handled) then two empty rounds (chime / quiet) end it.
        mock_wait.return_value = b"audio_data"
        mock_record.return_value = b"more_audio"
        mock_transcribe.side_effect = ["louder", "", ""]
        mock_route_command.return_value = True  # silent: never calls speak

        easy.run()

        # The command fired once; the empty rounds drove the idle-out, no wake.
        mock_route_command.assert_called_once()
        assert mock_transcribe.call_count == 3

    @patch("subprocess.run")
    @patch("time.time")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    @patch.object(EasySpeak, "wait_for_speech")
    @patch.object(EasySpeak, "record_until_silence")
    @patch.object(EasySpeak, "transcribe")
    @patch.object(EasySpeak, "route_command")
    @patch.object(EasySpeak, "flush_stream")
    def test_run_releases_the_mic_right_after_a_sleep_command(
        self,
        mock_flush_stream,
        mock_route_command,
        mock_transcribe,
        mock_record,
        mock_wait,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_time,
        mock_subprocess_run,
        mock_plugin,
    ):
        """A command that asks for sleep ends the follow-up window at once: its
        reply is drained, then the mic is released, and nothing is listened for
        until the tray reactivates, which goes back to the wake word. Drives the
        real tray controller, since that is where the queued sleep lives."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        mock_time.return_value = 100.0

        # One parent records the speech and stream calls in order.
        boundary = Mock()
        easy.speech = boundary.speech
        mock_stream = boundary.stream
        pcm_data = b"\x00\x00" * 1280
        mock_stream.read.side_effect = [pcm_data, KeyboardInterrupt()]
        mock_audio = Mock()
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio

        mock_wakeword_instance = Mock()
        mock_wakeword_instance.predict.return_value = 0.8
        mock_wakeword_model.return_value = mock_wakeword_instance

        # One listen only: a session that went on would run out of script.
        mock_wait.side_effect = [b"audio_data"]
        mock_record.return_value = b"more_audio"
        mock_transcribe.return_value = "stop listening"

        def route(_cmd):
            """What the sleep plugin does: confirm out loud, then deactivate."""
            easy.speak("Voice control turned off.")
            easy.deactivate()
            return True

        mock_route_command.side_effect = route
        easy.tray.set_state = Mock(return_value=True)
        # The tray's idle loop finds the reactivation on its first read.
        easy.tray.take_command = Mock(
            side_effect=lambda: (
                "unmute"
                if call(STATE_MUTED) in easy.tray.set_state.call_args_list
                else None
            )
        )

        easy.run()

        mock_route_command.assert_called_once()
        # No second listen: the sleep phrase was the session's last command.
        mock_wait.assert_called_once()
        easy.tray.set_state.assert_any_call(STATE_MUTED)
        # Drained, then released for the sleep; the wake greeting drained before
        # the mic is read again; drained and released on exit.
        lifecycle = [
            c for c in boundary.mock_calls if c[0] in ("speech.drain", "stream.close")
        ]
        drain, close = call.speech.drain(), call.stream.close()
        assert lifecycle == [drain, close, drain, drain, close]
        assert mock_audio.open.call_count == 2  # reopened on reactivation

    @patch("subprocess.run")
    @patch("time.time")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    @patch.object(EasySpeak, "wait_for_speech")
    @patch.object(EasySpeak, "record_until_silence")
    @patch.object(EasySpeak, "transcribe")
    @patch.object(EasySpeak, "route_command")
    @patch.object(EasySpeak, "flush_stream")
    def test_run_follow_up_window_ends_when_the_tray_reactivates(
        self,
        mock_flush_stream,
        mock_route_command,
        mock_transcribe,
        mock_record,
        mock_wait,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_time,
        mock_subprocess_run,
        mock_plugin,
    ):
        """The tray is polled between follow-up listens, so a mute clicked while
        the window is open takes effect, and the reactivation that follows ends
        the session instead of listening on for follow-ups."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        mock_time.return_value = 100.0

        mock_audio = Mock()
        mock_stream = Mock()
        pcm_data = b"\x00\x00" * 1280
        mock_stream.read.side_effect = [pcm_data, KeyboardInterrupt()]
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio

        mock_wakeword_instance = Mock()
        mock_wakeword_instance.predict.return_value = 0.8
        mock_wakeword_model.return_value = mock_wakeword_instance

        mock_wait.side_effect = [b"audio_data"]  # one listen only, as above
        mock_record.return_value = b"more_audio"
        mock_transcribe.return_value = "louder"
        mock_route_command.return_value = True

        easy.tray = Mock()
        # Main loop, first listen, then the poll after the command: the tray
        # slept and woke; the main loop's next poll carries on.
        easy.tray.poll.side_effect = [
            TrayAction.CONTINUE,
            TrayAction.CONTINUE,
            TrayAction.RESUME,
            TrayAction.CONTINUE,
        ]

        easy.run()

        mock_route_command.assert_called_once()
        mock_wait.assert_called_once()
        assert easy.tray.poll.call_count == 4

    @patch("subprocess.run")
    @patch("time.time")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    @patch.object(EasySpeak, "wait_for_speech")
    @patch.object(EasySpeak, "speak")
    @patch.object(EasySpeak, "flush_stream")
    def test_run_wake_word_detected_no_speech(
        self,
        mock_flush_stream,
        mock_speak,
        mock_wait,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_time,
        mock_subprocess_run,
        mock_plugin,
        readlog,
    ):
        """Test run method when wake word is detected but no speech follows."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]

        # Mock time for cooldown
        mock_time.return_value = 100.0

        # Mock PyAudio and stream
        mock_audio = Mock()
        mock_stream = Mock()

        # Multiple reads: initial loop read, second loop (interrupt)
        pcm_data = b"\x00\x00" * 1280
        mock_stream.read.side_effect = [
            pcm_data,  # First read in main loop
            KeyboardInterrupt(),  # Second loop iteration
        ]
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio

        # Mock wake word model to detect wake word
        mock_wakeword_instance = Mock()
        mock_wakeword_instance.predict.return_value = 0.8
        mock_wakeword_model.return_value = mock_wakeword_instance

        # Mock no speech detected
        mock_wait.return_value = None

        easy.run()

        # The startup greeting precedes the loop's "didn't hear anything".
        assert mock_speak.call_args_list == [
            (("Welcome! I'm ready.",),),
            (("I didn't hear anything.",),),
        ]

        # Check that flush_stream was called (2 times: after wake, after beep)
        assert mock_flush_stream.call_count == 2

        # Check cleanup
        mock_stream.stop_stream.assert_called_once()
        mock_stream.close.assert_called_once()
        mock_audio.terminate.assert_called_once()

    @staticmethod
    def _wake_once(mock_pyaudio, mock_wakeword_model):
        """Open a stream that hears the wake word once, then is interrupted."""
        mock_audio = Mock()
        mock_stream = Mock()
        mock_stream.read.side_effect = [b"\x00\x00" * 1280, KeyboardInterrupt()]
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio
        mock_wakeword_model.return_value.predict.return_value = 0.8

    @patch("subprocess.run")
    @patch("time.time", return_value=100.0)
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    @patch.object(EasySpeak, "wait_for_speech", return_value=b"audio")
    @patch.object(EasySpeak, "record_until_silence", return_value=b"more")
    @patch.object(EasySpeak, "transcribe", return_value="")
    @patch.object(EasySpeak, "_drain_feedback")
    @patch.object(EasySpeak, "speak")
    @patch.object(EasySpeak, "flush_stream")
    def test_run_unclear_speech_after_wake_is_answered_once(
        self,
        mock_flush_stream,
        mock_speak,
        mock_drain,
        mock_transcribe,
        mock_record,
        mock_wait,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_time,
        mock_subprocess_run,
        mock_plugin,
    ):
        """Speech that transcribes to nothing gets one reply, not one per round."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        self._wake_once(mock_pyaudio, mock_wakeword_model)

        easy.run()

        assert mock_speak.call_args_list == [
            (("Welcome! I'm ready.",),),
            (("Sorry, I didn't catch that.",),),
        ]

    @patch("subprocess.run")
    @patch("time.time", return_value=100.0)
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    @patch.object(EasySpeak, "wait_for_speech")
    @patch.object(EasySpeak, "record_until_silence", return_value=b"more")
    @patch.object(EasySpeak, "transcribe", side_effect=["", "louder"])
    @patch.object(EasySpeak, "route_command", return_value=True)
    @patch.object(EasySpeak, "_drain_feedback")
    @patch.object(EasySpeak, "speak")
    @patch.object(EasySpeak, "flush_stream")
    def test_run_unclear_speech_can_be_repeated_without_the_wake_word(
        self,
        mock_flush_stream,
        mock_speak,
        mock_drain,
        mock_route_command,
        mock_transcribe,
        mock_record,
        mock_wait,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_time,
        mock_subprocess_run,
        mock_plugin,
    ):
        """After the reply, the mic stays open for the user to say it again."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        self._wake_once(mock_pyaudio, mock_wakeword_model)
        mock_wait.side_effect = chain([b"audio", b"audio"], repeat(None))

        easy.run()

        mock_route_command.assert_called_once_with("louder")

    @patch("subprocess.run")
    @patch("time.time")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    @patch.object(EasySpeak, "wait_for_speech")
    @patch.object(EasySpeak, "record_until_silence")
    @patch.object(EasySpeak, "transcribe")
    @patch.object(EasySpeak, "route_command")
    @patch.object(EasySpeak, "flush_stream")
    def test_run_wake_word_cooldown(
        self,
        mock_flush_stream,
        mock_route_command,
        mock_transcribe,
        mock_record,
        mock_wait,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_time,
        mock_subprocess_run,
        mock_plugin,
    ):
        """Test run method respects wake word cooldown period."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]

        # Mock time to simulate cooldown - first call within cooldown, second after
        mock_time.side_effect = [
            100.0,
            101.0,
            105.0,
        ]  # 101 is within cooldown, 105 is after
        easy.last_wake_time = 100.0

        # Mock PyAudio and stream
        mock_audio = Mock()
        mock_stream = Mock()

        # Multiple reads: first triggers cooldown skip, second triggers processing, then interrupt
        pcm_data = b"\x00\x00" * 1280
        mock_stream.read.side_effect = [
            pcm_data,  # First read - within cooldown, skip
            pcm_data,  # Second read - after cooldown, process
            pcm_data,  # Loop back for next iteration
            KeyboardInterrupt(),  # Exit
        ]
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio

        # Mock wake word model to detect wake word on both calls
        mock_wakeword_instance = Mock()
        mock_wakeword_instance.predict.return_value = 0.8
        mock_wakeword_model.return_value = mock_wakeword_instance

        # Speech once (handled), then silence ends the follow-up window.
        mock_wait.side_effect = [b"audio_data", None, None]
        mock_record.return_value = b"more_audio"
        mock_transcribe.return_value = "test command"
        mock_route_command.return_value = True

        easy.run()

        # Check that command was only processed once (first wake word was within cooldown)
        assert mock_route_command.call_count == 1

        # Check cleanup
        mock_stream.stop_stream.assert_called_once()
        mock_stream.close.assert_called_once()
        mock_audio.terminate.assert_called_once()

    @patch("subprocess.run")
    @patch("time.time")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    @patch.object(EasySpeak, "wait_for_speech")
    @patch.object(EasySpeak, "record_until_silence")
    @patch.object(EasySpeak, "transcribe")
    @patch.object(EasySpeak, "route_command")
    def test_run_exit_command(
        self,
        mock_route_command,
        mock_transcribe,
        mock_record,
        mock_wait,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_time,
        mock_subprocess_run,
        mock_plugin,
        readlog,
    ):
        """Test run method exits when route_command returns False."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]

        # Mock time
        mock_time.return_value = 100.0

        # Mock PyAudio and stream
        mock_audio = Mock()
        mock_stream = Mock()

        pcm_data = b"\x00\x00" * 1280
        mock_stream.read.return_value = pcm_data
        mock_stream.get_read_available.return_value = 0
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio

        # Mock wake word model to detect wake word
        mock_wakeword_instance = Mock()
        mock_wakeword_instance.predict.return_value = 0.8
        mock_wakeword_model.return_value = mock_wakeword_instance

        # Mock speech detection and transcription
        mock_wait.return_value = b"audio_data"
        mock_record.return_value = b"more_audio"
        mock_transcribe.return_value = "exit"
        mock_route_command.return_value = False  # Exit command

        easy.run()

        # Check that route_command was called and returned False
        mock_route_command.assert_called_once()

        # Check cleanup
        mock_stream.stop_stream.assert_called_once()
        mock_stream.close.assert_called_once()
        mock_audio.terminate.assert_called_once()

    @patch("subprocess.run")
    @patch("time.time")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    def test_run_audio_buffer_management(
        self,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_time,
        mock_subprocess_run,
        mock_plugin,
        readlog,
    ):
        """Test run method manages audio buffer correctly when it exceeds 50 items."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]

        # Mock time
        mock_time.return_value = 100.0

        # Mock PyAudio and stream
        mock_audio = Mock()
        mock_stream = Mock()

        # Create a long sequence of reads to fill buffer > 50
        pcm_data = b"\x00\x00" * 1280
        # 52 reads to ensure buffer management is triggered (first pop happens at 51st iteration)
        read_sequence = [pcm_data] * 52 + [KeyboardInterrupt()]
        mock_stream.read.side_effect = read_sequence
        mock_stream.get_read_available.return_value = 0
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio

        # Mock wake word model to never detect (score below threshold)
        mock_wakeword_instance = Mock()
        mock_wakeword_instance.predict.return_value = 0.3
        mock_wakeword_model.return_value = mock_wakeword_instance

        easy.run()

        # Verify that the buffer was managed (should have read enough times to trigger buffer management)
        # The buffer pop happens after 51st item, so we verify that many reads happened
        assert mock_stream.read.call_count >= 52

        # Check cleanup
        mock_stream.stop_stream.assert_called_once()
        mock_stream.close.assert_called_once()
        mock_audio.terminate.assert_called_once()

    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    def test_run_quit_from_tray(
        self,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_plugin,
    ):
        """When the tray controller returns QUIT then the loop exits and cleans
        up without ever reading audio."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        easy.tray = Mock()
        easy.tray.poll.return_value = TrayAction.QUIT

        mock_stream = Mock()
        mock_audio = Mock()
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio

        easy.run()

        mock_stream.read.assert_not_called()
        mock_stream.stop_stream.assert_called_once()
        mock_stream.close.assert_called_once()
        mock_audio.terminate.assert_called_once()

    @patch.object(EasySpeak, "flush_stream")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    def test_run_resume_from_tray_restarts_iteration(
        self,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_flush_stream,
        mock_plugin,
    ):
        """A RESUME (woke from sleep) lets the wake greeting play out, resets the
        detector and flushes the mic so it starts fresh, skips the audio read,
        and loops again; the next CONTINUE proceeds to read."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        easy.tray = Mock()
        easy.tray.poll.side_effect = [TrayAction.RESUME, TrayAction.CONTINUE]

        mock_stream = Mock()
        mock_stream.read.side_effect = KeyboardInterrupt()
        mock_audio = Mock()
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio
        mock_wakeword_instance = Mock()
        mock_wakeword_model.return_value = mock_wakeword_instance

        easy.run()

        # Resume behaves like a fresh start: greeting drained, detector reset and
        # mic flushed after each, without consuming the main-loop read (only
        # CONTINUE reaches the mic).
        mock_wakeword_instance.reset.assert_called_once()
        assert mock_flush_stream.call_count == 2
        mock_stream.read.assert_called_once()

    @patch.object(EasySpeak, "flush_stream")
    @patch.object(EasySpeak, "_drain_feedback")
    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    def test_run_lets_the_trays_speech_finish_before_listening(
        self,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_drain,
        mock_flush_stream,
        mock_plugin,
    ):
        """When the tray spoke, e.g. greeting a second launch, the greeting plays
        out and the detector starts fresh before the mic is read again, so a wake
        word said over it can't record the greeting's tail as a command."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        easy.tray = Mock()
        easy.tray.poll.side_effect = [TrayAction.SPOKE, TrayAction.CONTINUE]
        order = Mock()
        order.attach_mock(mock_drain, "drain")
        mock_stream = Mock()
        mock_stream.read.side_effect = KeyboardInterrupt()
        order.attach_mock(mock_stream.read, "read")
        mock_audio = Mock()
        mock_audio.open.return_value = mock_stream
        mock_pyaudio.PyAudio.return_value = mock_audio
        mock_wakeword_instance = Mock()
        mock_wakeword_model.return_value = mock_wakeword_instance

        easy.run()

        assert [c[0] for c in order.mock_calls] == ["drain", "read"]
        assert order.read.call_args.args == (1280,)
        mock_wakeword_instance.reset.assert_called_once()

    @patch("easyspeak.core.main.pyaudio")
    @patch("easyspeak.core.main.WakeWordModel")
    @patch("easyspeak.core.main.load_whisper_model")
    @patch.object(EasySpeak, "load_plugins")
    def test_run_polls_tray_with_stream_callbacks(
        self,
        mock_load_plugins,
        mock_whisper_model,
        mock_wakeword_model,
        mock_pyaudio,
        mock_plugin,
    ):
        """The loop hands the tray its stream open/close callbacks so the
        controller can release/reacquire the mic without touching audio."""
        easy = EasySpeak()
        easy.plugins = [mock_plugin]
        easy.tray = Mock()
        easy.tray.poll.return_value = TrayAction.QUIT

        mock_audio = Mock()
        mock_audio.open.return_value = Mock()
        mock_pyaudio.PyAudio.return_value = mock_audio

        easy.run()

        easy.tray.poll.assert_called_with(easy._close_stream, easy._open_stream)


class TestEasySpeakShouldContinue:
    """Tests for the push-to-talk-aware capture guards."""

    def test_wait_for_speech_stops_when_should_continue_false(self):
        """A False predicate ends the wait immediately, reading nothing."""
        easy = EasySpeak()
        easy.stream = Mock()

        result = easy.wait_for_speech(timeout=5, should_continue=lambda: False)

        assert result is None
        easy.stream.read.assert_not_called()

    def test_wait_for_speech_runs_while_should_continue_true(self):
        """A True predicate lets the wait proceed and return detected speech."""
        easy = EasySpeak()
        easy.stream = Mock()
        loud = np.array([1000] * 1600, dtype=np.int16).tobytes()
        easy.stream.read = Mock(return_value=loud)

        result = easy.wait_for_speech(timeout=5, should_continue=lambda: True)

        assert result == loud

    def test_record_until_silence_stops_when_should_continue_false(self):
        """A False predicate cuts the recording short before reading."""
        easy = EasySpeak()
        easy.stream = Mock()

        result = easy.record_until_silence(should_continue=lambda: False)

        assert result == b""
        easy.stream.read.assert_not_called()

    def test_record_until_silence_runs_while_should_continue_true(self):
        """A True predicate records normally until the silence window."""
        easy = EasySpeak()
        easy.stream = Mock()
        loud = np.array([1000] * 1600, dtype=np.int16).tobytes()
        silent = np.array([10] * 1600, dtype=np.int16).tobytes()
        easy.stream.read = Mock(side_effect=[loud] * 6 + [silent] * 10)

        result = easy.record_until_silence(should_continue=lambda: True)

        assert isinstance(result, bytes)
        assert len(result) > 0


class TestEasySpeakPushToTalk:
    """Tests for hotkey-driven dictation hand-off."""

    def test_register_push_to_talk_stores_handler(self):
        """The dictation plugin's registration is kept for the hotkey to run."""
        easy = EasySpeak()
        handler = Mock()

        easy.register_push_to_talk(handler)

        assert easy._push_to_talk is handler

    def test_run_push_to_talk_without_handler_warns(self, readlog):
        """With no dictation plugin registered the press says so, audibly."""
        easy = EasySpeak()
        easy._push_to_talk = None

        with (
            patch.object(easy, "_play_wake_chime") as chime,
            patch.object(easy, "play_sound") as sound,
            patch.object(easy, "speak") as speak,
        ):
            easy._run_push_to_talk()

        assert "no dictation handler" in readlog().err.lower()
        chime.assert_not_called()
        assert sound.call_args.args[0].name == "dialog-error.oga"
        speak.assert_called_once_with("Dictation isn't available.")

    @patch("subprocess.run")
    def test_run_push_to_talk_acks_then_runs_handler(self, mock_run):
        """A press chimes (no spoken prompt) and runs the handler gated on hold."""
        easy = EasySpeak()
        easy.speak = Mock()  # the silent path must speak no prompt
        handler = Mock()
        easy.register_push_to_talk(handler)

        with (
            patch.object(easy, "_reset_detector") as reset,
            patch.object(easy, "_play_wake_chime") as chime,
        ):
            easy._run_push_to_talk()

        reset.assert_called_once_with()
        chime.assert_called_once_with()
        handler.assert_called_once_with(easy.hotkey.is_held)
        easy.speak.assert_not_called()


class TestOpenStream:
    """Tests for opening the microphone input stream."""

    def test_open_stream_success(self):
        """A working capture device stores the opened stream."""
        easy = EasySpeak()
        easy.audio = Mock()
        stream = easy.audio.open.return_value

        easy._open_stream()

        assert easy.stream is stream

    def test_open_stream_no_device_exits_cleanly(self):
        """A missing capture device exits with a message, not a raw traceback.

        The message is spoken and played in full before the exit.
        """
        easy = EasySpeak()
        easy.audio = Mock()
        easy.audio.open.side_effect = OSError(-9996, "Invalid input device")
        easy.speech = Mock()

        with pytest.raises(SystemExit) as exc_info:
            easy._open_stream()

        assert exc_info.value.code == 1
        assert easy.stream is None
        easy.speech.speak.assert_called_once_with(
            "I can't find a microphone, so I have to stop."
        )
        easy.speech.drain.assert_called_once()

    @patch("easyspeak.core.main.NOISE_FILTER", new=True)
    def test_open_stream_goes_through_the_noise_filter(self):
        """With the filter on, it starts first and the stream opens through it."""
        easy = EasySpeak()
        easy.audio = Mock()
        easy.noise_filter = MagicMock()

        easy._open_stream()

        easy.noise_filter.start.assert_called_once_with()
        easy.noise_filter.selected.assert_called_once_with()

    def test_open_stream_without_the_noise_filter(self):
        """With the filter off, nothing is started."""
        easy = EasySpeak()
        easy.audio = Mock()
        easy.noise_filter = MagicMock()

        easy._open_stream()

        easy.noise_filter.start.assert_not_called()

    def test_close_stream_stops_the_noise_filter(self):
        """Releasing the mic stops the filter too, since it holds the mic as well."""
        easy = EasySpeak()
        easy.stream = Mock()
        easy.noise_filter = Mock()

        easy._close_stream()

        easy.noise_filter.stop.assert_called_once_with()


class TestWaitForWake:
    """The single wake-word listen a wake-gated mode runs before each command."""

    def _daemon(self, score):
        """An EasySpeak whose mic, detector, reset and chime are stubbed out."""
        easy = EasySpeak()
        easy.stream = Mock()
        easy.wakeword = Mock()
        easy.wakeword.predict.return_value = score
        easy._reset_detector = Mock()
        easy._play_wake_chime = Mock()
        return easy

    def test_a_confident_score_wakes_and_chimes(self):
        """A score over the threshold resets the detector, chimes, and returns True."""
        easy = self._daemon(0.9)

        with (
            patch("easyspeak.core.main.time.monotonic", side_effect=[0, 1]),
            patch("easyspeak.core.main.time.time", return_value=100.0),
        ):
            assert easy.wait_for_wake(timeout=5) is True

        assert easy.last_wake_time == 100.0
        easy._reset_detector.assert_called_once_with()
        easy._play_wake_chime.assert_called_once_with()

    def test_a_quiet_score_is_ignored(self):
        """A read below the threshold is skipped; a later confident one still wakes."""
        easy = self._daemon(0.9)
        easy.wakeword.predict.side_effect = [0.1, 0.9]

        with (
            patch("easyspeak.core.main.time.monotonic", side_effect=[0, 1, 2]),
            patch("easyspeak.core.main.time.time", return_value=100.0),
        ):
            assert easy.wait_for_wake(timeout=10) is True

    def test_the_cooldown_suppresses_an_immediate_retrigger(self):
        """A wake within the cooldown of the last one is ignored until the deadline."""
        easy = self._daemon(0.9)
        easy.last_wake_time = 99.0  # 1s ago, inside the 3s cooldown

        with (
            patch("easyspeak.core.main.time.monotonic", side_effect=[0, 1, 2]),
            patch("easyspeak.core.main.time.time", return_value=100.0),
        ):
            assert easy.wait_for_wake(timeout=1.5) is False

        easy._play_wake_chime.assert_not_called()

    def test_silence_times_out(self):
        """No wake before the deadline returns False without touching the mic."""
        easy = self._daemon(0.9)

        with patch("easyspeak.core.main.time.monotonic", side_effect=[0, 0]):
            assert easy.wait_for_wake(timeout=0) is False

        easy.stream.read.assert_not_called()
