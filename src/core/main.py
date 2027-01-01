"""EasySpeak Core - Voice Control for Linux.

Loads plugins from plugins/ folder automatically.
Uses pyopen-wakeword for fast wake detection.
"""

import contextlib
import importlib
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pyaudio

from . import conversation
from .about import app_version
from .config import (
    COMMAND_LANGUAGE,
    COMMAND_PROMPT,
    COMMAND_PROMPTS,
    ERROR_SOUND,
    FOLLOWUP_IDLE_ROUNDS,
    HOTKEY_COMBO,
    LANGUAGE,
    LANGUAGE_WARNINGS,
    MAX_RECORD_SECONDS,
    MISUNDERSTAND_GRACE,
    NOISE_FILTER,
    NUMBER_WORDS,
    PARAKEET_MODEL,
    PARAKEET_QUANTIZATION,
    QUESTION_TIMEOUT,
    REQUIRE_WAKE_WORD,
    SILENCE_CALIBRATION_SECONDS,
    SILENCE_DURATION,
    SILENCE_NOISE_MARGIN,
    SILENCE_THRESHOLD,
    SILENCE_THRESHOLD_MAX,
    STT,
    STT_WARNINGS,
    TTS_WARNINGS,
    WAKE_COOLDOWN,
    WAKE_SOUND,
    WAKE_THRESHOLD,
    WAKE_WORD_SPOKEN,
    WHISPER_COMPUTE_TYPE,
    WHISPER_CPU_THREADS,
    WHISPER_MODEL,
    load_parakeet_model,
    load_whisper_model,
)
from .control import COMMAND_SETTINGS, write_settings_pages
from .gnome_extension import ensure_extension
from .hotkey import HotkeyListener
from .i18n import _
from .log import NOTIFY
from .noisefilter import NoiseFilter
from .speech import SpeechPipeline, suppressed_c_stderr
from .tray import Tray, TrayAction
from .wakeword import WakeWordModel

logger = logging.getLogger(__name__)

SOUND_PLAYERS = (["paplay"], ["pw-play"], ["canberra-gtk-play", "-f"])
SOUND_TIMEOUT = 5.0

WAKE_PREFIXES = (
    "hey jarvis",
    "hey jarvis,",
    "hey, jarvis",
    "hey, jarvis,",
    "hey jarvis.",
    "jarvis",
    "jarvis,",
)


def strip_wake_words(cmd):
    """Remove a leading spoken wake word and surrounding punctuation.

    Only a prefix is removed. Replacing every occurrence anywhere in the utterance
    would eat the word out of the middle of a command, so "search jarvis" would
    become "search" and a URL containing it would lose part of itself.
    Longest prefix first, so "hey jarvis," is matched before "jarvis". The case
    of what remains is kept: dictation inserts it as spoken, and every other
    consumer lowercases for itself.
    """
    cmd = cmd.strip()
    lowered = cmd.lower()
    for wake in sorted(WAKE_PREFIXES, key=len, reverse=True):
        if lowered == wake:
            return ""
        if lowered.startswith(wake):
            rest = cmd[len(wake) :]
            # Only a prefix if a word actually ends here.
            if not rest or rest[0] in " ,.!?":
                cmd = rest.strip()
                break
    return cmd.strip(".,!? ")


def _mean_level(samples):
    """Mean absolute amplitude of a chunk of int16 samples."""
    # Widened first: abs(-32768) does not fit in int16 and comes back negative.
    return np.abs(samples.astype(np.int32)).mean()


class EasySpeak:
    """The voice-control daemon: wake detection, transcription, and routing.

    Owns the audio pipeline (wake word -> speech recognizer), the loaded plugins, the
    text-to-speech pipeline, and the panel indicator, and exposes the small
    plugin-facing API ([`speak`][core.main.EasySpeak.speak],
    [`host_run`][core.main.EasySpeak.host_run],
    [`transcribe`][core.main.EasySpeak.transcribe], ...) that plugins use to act on
    commands.
    """

    def __init__(self):
        """Initialise daemon state; models and audio are loaded later in run()."""
        self.plugins = []
        self.whisper = None
        self.parakeet = None
        self.wakeword = None
        self.audio = None
        self.stream = None
        self.last_wake_time = 0
        self.misunderstand_count = 0
        self.help_shown = False
        self.needs_wake_word = False
        self.unrecognized = False
        self.spoke = False
        # Set by listen_modal when the tray asks to quit from inside a plugin's
        # modal mode, so the request survives the unwind back to the main loop.
        self.exit_requested = False
        self.last_misunderstand_time = 0
        self.last_reply_time = 0
        # A yes/no question asked by a plugin: what to do on yes and on no, and
        # when it was asked. See `ask`.
        self.question = None
        self.require_wake_word = REQUIRE_WAKE_WORD
        # Persistent text-to-speech pipeline (piper -> audio player) so the
        # voice model is loaded only once.
        self.speech = SpeechPipeline()
        # Panel indicator: owns the icon and the asleep lifecycle.
        self.tray = Tray(speak=self.speak, open_settings=self.open_settings)
        # Hold-to-dictate keyboard activation; the dictation plugin registers
        # the session to run while the combo is held (see register_push_to_talk).
        self.hotkey = HotkeyListener(HOTKEY_COMBO)
        self._push_to_talk = None
        # Remembered after the first sound plays, so later ones cost one process.
        self._sound_player = None
        # Raised to suit the room by calibrate_silence() once the mic is open.
        self.silence_threshold = SILENCE_THRESHOLD
        self.noise_filter = NoiseFilter()

    # --- Utilities for plugins ---

    def host_run(self, cmd, background=False, clean_env=False):
        """Run a shell command.

        With clean_env, EasySpeak's injected LD_LIBRARY_PATH and GI_TYPELIB_PATH
        are stripped from the child's environment. The dev flake prepends its own
        libraries (glib among them) to those paths for EasySpeak's own
        dependencies; left in place they leak into spawned desktop apps, which
        then load EasySpeak's flake-pinned libraries instead of their own rpath
        ones. A glib/GIO build mismatch there wedges GTK apps such as the file
        manager. Pass clean_env=True when launching external GUI programs so they
        run in the plain host environment.

        A background program gets its own session, so pressing Ctrl+C in the terminal
        EasySpeak runs in quits EasySpeak only, not the apps it opened.
        """
        env = None
        if clean_env:
            env = {
                k: v
                for k, v in os.environ.items()
                if k not in ("LD_LIBRARY_PATH", "GI_TYPELIB_PATH")
            }
        if background:
            return subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
                start_new_session=True,
            )
        return subprocess.run(cmd, capture_output=True, text=True, env=env)

    def speak(self, text):
        """Speak a phrase.

        Stable plugin-facing API; delegates to the pipeline.
        """
        self.spoke = True
        self.speech.speak(text)

    def tap_key(self, keycode):
        """Replay a multimedia key so the desktop renders its native feedback.

        Returns True if the key was injected, False if unavailable (e.g. a non-GNOME
        session) so the caller can fall back to a silent change. jeepney is imported
        lazily so the dependency isn't needed to load.
        """
        try:
            from . import mediakeys

            mediakeys.tap_key(keycode)
            return True
        except Exception:
            return False

    def deactivate(self):
        """Request the assistant go to sleep (plugin-facing).

        Releases the mic and stops wake detection until reactivated from the tray. The
        actual release happens at the listening loop's next tray poll (handled by the
        tray controller), right after the triggering command has finished and its
        reply has been drained, so the follow-up window does not stay open on it.
        """
        self.tray.request_sleep()

    def register_push_to_talk(self, handler):
        """Register the dictation session the hotkey runs while its combo is held.

        Plugin-facing: the dictation plugin registers here in its setup() so core
        can drive keyboard (silent) activation without importing a plugin
        directly. `handler` takes one `should_continue` predicate and runs
        until it returns False (the keys are released).
        """
        self._push_to_talk = handler

    # --- Plugin management ---

    def load_plugins(self):
        """Discover and import every plugin from the `plugins/` dir.

        A plugin is a package (a directory with `__init__.py`, and a `locale/` for
        its translations) or a plain module; names starting with `_` are skipped. A
        plugin is registered only if it exposes `NAME` and `handle`; its optional
        `setup` hook runs once. Import or setup failures are logged and skipped,
        never fatal.

        Commands are routed to the plugins in order of their `PRIORITY` (default
        50, lower first; equal ones by name), so a mode that must see a command
        first declares a low one, and the catch-all for help and exit a high one.
        """
        plugins_dir = Path(__file__).parent.parent / "plugins"
        if not plugins_dir.exists():
            logger.warning("No plugins directory found")
            return

        sys.path.insert(0, str(plugins_dir.parent))

        loaded = []
        for file in sorted(plugins_dir.iterdir()):
            is_package = file.is_dir() and (file / "__init__.py").is_file()
            if file.name.startswith("_") or not (is_package or file.suffix == ".py"):
                continue

            module_name = f"plugins.{file.stem}"
            try:
                module = importlib.import_module(module_name)
            except Exception as e:
                logger.warning("  ✗ Failed to load %s: %s", file.name, e)
                continue
            if hasattr(module, "NAME") and hasattr(module, "handle"):
                loaded.append(module)
            else:
                logger.warning(
                    "  ✗ Invalid plugin: %s (missing NAME or handle)", file.name
                )

        loaded.sort(key=lambda m: (getattr(m, "PRIORITY", 50), m.NAME))
        for module in loaded:
            try:
                if hasattr(module, "setup"):
                    module.setup(self)
            except Exception as e:
                logger.warning("  ✗ Failed to load %s: %s", module.NAME, e)
                continue
            self.plugins.append(module)
            logger.info("  ✓ Loaded: %s", module.NAME)

    def publish_settings(self):
        """Offer the plugins' settings windows in the Settings and the tray menu.

        A plugin with a settings window names it in `SETTINGS` and opens it with
        `open_settings()`. Its optional `settings_available()` says whether the
        window is any use here; one that isn't, e.g. because the plugin's extra
        libraries aren't installed, isn't offered.
        """
        pages = []
        for plugin in self.plugins:
            if not hasattr(plugin, "SETTINGS"):
                continue
            try:
                if not getattr(plugin, "settings_available", lambda: True)():
                    continue
            except Exception:
                logger.exception("Plugin error (%s)", plugin.NAME)
                continue
            command = f"{COMMAND_SETTINGS} {plugin.NAME}"
            pages.append({"label": plugin.SETTINGS, "command": command})
        try:
            write_settings_pages(pages)
        except OSError:
            logger.warning("Couldn't offer the settings windows.", exc_info=True)

    def open_settings(self, name):
        """Open the settings window of the plugin called `name`."""
        for plugin in self.plugins:
            if name == plugin.NAME and hasattr(plugin, "open_settings"):
                try:
                    plugin.open_settings()
                except Exception:
                    logger.exception("Plugin error (%s)", plugin.NAME)
                return
        logger.warning("There are no settings for %s.", name)

    def get_all_commands(self):
        """Get all commands from all plugins for help text."""
        commands = []
        for plugin in self.plugins:
            if hasattr(plugin, "COMMANDS"):
                commands.extend(plugin.COMMANDS)
        return commands

    def route_command(self, cmd, skip=None):
        """Route command to appropriate plugin. Plugin-facing.

        A plugin whose mode holds the microphone passes on what it doesn't
        handle itself, naming itself as `skip` so the command doesn't come back
        to it. A plugin that raises doesn't stop the others from trying the
        command. If none takes it, the command was understood but carrying it
        out broke, so the user hears an apology rather than "I didn't
        understand". Small talk that no plugin takes gets a short reply or
        passes in silence. A command wrapped in it is tried again, first
        without the small talk before it, as in "okay, search for thank you",
        then without it on both sides, as in "okay, scroll down, thanks".
        What no plugin takes, small talk included, gets a second pass through
        the plugins' `handle_unclaimed`, for what a plugin may mean although
        it isn't one of its commands. Returns False to exit.
        """
        cmd = strip_wake_words(cmd).lower()
        self.unrecognized = False

        if not cmd:
            return True
        if self.question is not None:
            answered = self._take_answer(cmd)
            if answered is not None:
                return answered

        readings = (cmd, *conversation.commands_in(cmd))
        for method in ("handle", "handle_unclaimed"):
            for command in readings:
                result = self._offer(command, skip, method)
                if result is not None:
                    return result
        if conversation.is_small_talk(cmd):
            self.misunderstand_count = 0
            self.help_shown = False
            self._answer_small_talk(cmd)
        else:
            self._report_not_understood()
        return True

    def _offer(self, cmd, skip, method="handle"):
        """Hand `cmd` to the plugins' `method`; None when none of them takes it.

        Otherwise what `route_command` returns: False to exit, True to go on,
        including after a plugin failed to carry the command out. A plugin
        without `method` is left out.
        """
        failed = False
        for plugin in self.plugins:
            handler = getattr(plugin, method, None)
            if skip == plugin.NAME or handler is None:
                continue
            try:
                result = handler(cmd, self)
                if result is True:
                    self.misunderstand_count = 0
                    self.help_shown = False
                    return True
                if result is False:
                    return False
            except Exception:
                logger.exception("Plugin error (%s)", plugin.NAME)
                failed = True

        if failed:
            self.misunderstand_count = 0
            self.help_shown = False
            self.speak(_("Sorry, something went wrong with that command."))
            return True
        return None

    def ask(self, question, on_yes, on_no=None):
        """Ask the user a yes/no question, and act on the answer. Plugin-facing.

        `question` is spoken, and the next thing said answers it: a yes, such as
        "sure" or "ja", calls `on_yes()`, a no, such as "no thanks", `on_no()`
        when given. Anything else drops the question and is taken as a command,
        as is anything said after QUESTION_TIMEOUT. Within MISUNDERSTAND_GRACE
        of the question being spoken, what's no answer is dropped as the open
        mic hearing the question itself.
        """
        self.speak(question)
        self.question = (on_yes, on_no, time.time())

    def _take_answer(self, cmd):
        """Act on `cmd` as the answer to the question asked; None if it's none.

        Returns what `route_command` does for the answer, or None to route
        `cmd` as a command after all.
        """
        on_yes, on_no, asked = self.question
        waited = time.time() - asked
        said = conversation.answer(cmd) if waited < QUESTION_TIMEOUT else None
        if said is None:
            if waited < MISUNDERSTAND_GRACE:
                logger.info("❓ Not an answer, likely the question heard back: %s", cmd)
                return True
            self.question = None
            return None
        self.question = None
        action = on_yes if said else on_no
        if action is not None:
            try:
                action()
            except Exception:
                logger.exception("Acting on the answer %r failed", cmd)
                self.speak(_("Sorry, something went wrong with that command."))
        return True

    def _answer_small_talk(self, cmd):
        """Reply to thanks, a greeting or "how are you"; let other small talk pass.

        No reply comes within MISUNDERSTAND_GRACE of the last one: what is heard
        then is almost always the open mic transcribing that reply, and "I'm
        fine, thanks" heard back would otherwise get "You're welcome".
        """
        now = time.time()
        answer = None
        if now - self.last_reply_time >= MISUNDERSTAND_GRACE:
            answer = conversation.reply(cmd)
        if answer is None:
            logger.info("💬 Small talk: %s", cmd)
            return
        self.last_reply_time = now
        self.speak(answer)

    def _report_not_understood(self):
        """Give gentle spoken feedback that no plugin matched the command.

        Misses within MISUNDERSTAND_GRACE of the last one are dropped: that
        burst is almost always the open mic transcribing this very feedback, and
        reacting would cascade into the help screen with no one having spoken; a
        real retry lands after the feedback plays out, past the window. The
        first real miss apologises, the next escalates to the command list
        (shown once per streak), and further misses keep the mic open without
        repeating it. The feedback never says "help", because the open mic would
        transcribe it and fire the help command in a loop.
        """
        now = time.time()
        if now - self.last_misunderstand_time < MISUNDERSTAND_GRACE:
            return
        self.last_misunderstand_time = now

        self.unrecognized = True
        self.misunderstand_count += 1
        if self.misunderstand_count == 1:
            self.speak(_("Sorry, I didn't understand."))
            return

        self.speak(_("I didn't understand."))
        if not self.help_shown:
            self._show_help()
            self.help_shown = True

    def _show_help(self):
        """Display the command list via the plugin that owns it.

        Delegates to the base plugin's `show_help` so the help text isn't duplicated
        here.
        """
        for plugin in self.plugins:
            if hasattr(plugin, "show_help"):
                plugin.show_help(self)
                return

    # --- Audio ---

    def _open_stream(self):
        """Open the microphone input stream.

        PortAudio probes every ALSA/JACK device on open, spamming stderr about hardware
        this machine lacks; hide that C-level noise while keeping our own Python output
        intact. When there is no capture device at all PortAudio raises a bare OSError
        (e.g. errno -9996); surface that as an actionable message instead of a raw
        traceback, since it commonly means a headless host such as WSL with no
        microphone bridged in. The user hears it too, before the exit: they may have
        woken EasySpeak from the tray after unplugging the microphone, with no terminal
        in sight.

        With `NOISE_FILTER` on, the stream reads a noise-suppressed copy of the
        microphone (see `core.noisefilter`) when one can be had.
        """
        if NOISE_FILTER:
            self.noise_filter.start()
        try:
            with suppressed_c_stderr(), self.noise_filter.selected():
                self.stream = self.audio.open(
                    format=pyaudio.paInt16,
                    channels=1,
                    rate=16000,
                    input=True,
                    frames_per_buffer=1280,
                )
        except OSError as exc:
            logger.error(  # noqa: TRY400
                "No microphone input device found (%s). EasySpeak needs a working "
                "PipeWire/PulseAudio or ALSA capture device; this is typically "
                "missing under WSL, which bridges no microphone by default.",
                exc,
            )
            self.speak(_("I can't find a microphone, so I have to stop."))
            self.speech.drain()
            raise SystemExit(1) from exc

    def _close_stream(self):
        """Release the microphone so other apps see it as free.

        Also clears GNOME's privacy mic indicator. The noise filter holds the
        microphone as well, so it goes too. The PyAudio instance is kept for
        reopening.
        """
        if self.stream is not None:
            for release in (self.stream.stop_stream, self.stream.close):
                with contextlib.suppress(OSError):
                    release()
            self.stream = None
        self.noise_filter.stop()

    def flush_stream(self):
        """Flush any remaining audio data from the stream buffer."""
        # intentionally suppress everything to prevent cleanup failures
        with contextlib.suppress(Exception):
            self.stream.read(
                self.stream.get_read_available(),
                exception_on_overflow=False,
            )

    def calibrate_silence(self):
        """Measure the room's noise floor and set the silence threshold above it.

        A fixed threshold assumes a quiet room. Where the ambient level sits above
        it, from a fan, a desktop or an air conditioner, `is_silence` never returns
        True, so nothing stops recording early and every utterance runs to its
        time cap.

        Uses the median chunk level so a cough or a passing car doesn't skew the
        measurement, and clamps the result: never below the configured floor, and
        never so high that speech itself would read as silence.
        """
        override = os.environ.get("EASYSPEAK_SILENCE_THRESHOLD")
        if override:
            with contextlib.suppress(ValueError):
                self.silence_threshold = int(override)
                logger.info(
                    "Silence threshold %d (from environment)", self.silence_threshold
                )
                return

        chunks = []
        for _tick in range(int(SILENCE_CALIBRATION_SECONDS * 16000 / 1600)):
            with contextlib.suppress(Exception):
                pcm = self.stream.read(1600, exception_on_overflow=False)
                chunks.append(_mean_level(np.frombuffer(pcm, dtype=np.int16)))

        if not chunks:
            return  # no audio to measure; the floor stands

        floor = float(np.median(chunks))
        self.silence_threshold = int(
            min(
                max(floor * SILENCE_NOISE_MARGIN, SILENCE_THRESHOLD),
                SILENCE_THRESHOLD_MAX,
            )
        )
        logger.info(
            "Room noise floor %.0f; silence threshold %d",
            floor,
            self.silence_threshold,
        )

    def is_silence(self, audio_chunk):
        """Return True if the audio chunk's mean amplitude is below the threshold."""
        return _mean_level(audio_chunk) < self.silence_threshold

    def record_until_silence(
        self, should_continue=None, max_seconds=None, silence_duration=None
    ):
        """Record mic audio until a short silence, or the cap. Plugin-facing.

        Returns the captured PCM bytes. `should_continue` (used by push-to-talk) lets
        a key release cut the recording short instead of waiting out the silence
        window.

        Both limits are adjustable because a command and a dictated sentence need
        very different ones: the command defaults stop recording during a
        mid-sentence pause, and cap a sentence at five seconds.
        """
        max_seconds = MAX_RECORD_SECONDS if max_seconds is None else max_seconds
        if silence_duration is None:
            silence_duration = SILENCE_DURATION

        frames = []
        silent_chunks = 0
        chunks_needed = int(silence_duration * 16000 / 1600)

        for i in range(int(max_seconds * 16000 / 1600)):
            if should_continue is not None and not should_continue():
                break
            pcm = self.stream.read(1600, exception_on_overflow=False)
            frames.append(pcm)

            if i >= 5:
                if self.is_silence(np.frombuffer(pcm, dtype=np.int16)):
                    silent_chunks += 1
                    if silent_chunks >= chunks_needed:
                        break
                else:
                    silent_chunks = 0

        return b"".join(frames)

    def wait_for_speech(self, timeout=5, should_continue=None):
        """Block until speech is heard, returning its first PCM chunk.

        Returns None if nothing is heard within `timeout` seconds. Plugin-facing.
        `should_continue` (used by push-to-talk) returns None early once it goes False,
        so a key release ends the wait.
        """
        for _tick in range(int(timeout * 16000 / 1600)):
            if should_continue is not None and not should_continue():
                return None
            pcm = self.stream.read(1600, exception_on_overflow=False)
            if not self.is_silence(np.frombuffer(pcm, dtype=np.int16)):
                return pcm
        return None

    PROMPT_ECHO_MIN_WORDS = 4

    @classmethod
    def _is_prompt_echo(cls, text, prompt):
        """Whether `text` is a verbatim, non-numeric run of words from `prompt`."""
        words = re.sub(r"[^\w\s]", " ", text.lower()).split()
        if len(words) < cls.PROMPT_ECHO_MIN_WORDS:
            return False
        if all(w.isdigit() or w in NUMBER_WORDS for w in words):
            return False
        prompt_words = re.sub(r"[^\w\s]", " ", prompt.lower()).split()
        span = len(words)
        return any(
            prompt_words[i : i + span] == words
            for i in range(len(prompt_words) - span + 1)
        )

    def transcribe(self, audio_data, prompt=None, language="en"):
        """Transcribe raw PCM audio to text with the configured speech model.

        `prompt` biases recognition (defaults to the command vocabulary), and
        `language` is the Whisper language code to transcribe as. The main loop
        passes `COMMAND_LANGUAGE` and dictation the user's `LANGUAGE`; the modes,
        whose words are still English, take the English default. Plugin-facing.
        An echo of that prompt is dropped as silence: Whisper hands its own
        `initial_prompt` back when given near-silence, and grid mode was executing
        that as a command. Parakeet (`EASYSPEAK_STT=parakeet`) takes neither a
        prompt nor a language: it tells the language apart itself.
        """
        samples = np.frombuffer(audio_data, dtype=np.int16).astype(np.float32) / 32768.0

        # The default prompt names the commands in the language being decoded,
        # so a mode still decoding English is not primed with German words.
        use_prompt = prompt or COMMAND_PROMPTS.get(language, COMMAND_PROMPT)
        started = time.monotonic()
        if self.parakeet is not None:
            text = self.parakeet.recognize(samples).strip()
        else:
            segments, _ = self.whisper.transcribe(
                samples,
                initial_prompt=use_prompt,
                beam_size=1,
                vad_filter=True,
                language=language,
                # Nothing here reads timestamps, and generating them costs tokens.
                without_timestamps=True,
                condition_on_previous_text=False,
            )
            text = " ".join([s.text for s in segments]).strip()
        logger.debug(
            "transcribed %.1fs of audio in %.2fs",
            len(audio_data) / 32000,
            time.monotonic() - started,
        )

        if text and self.parakeet is None and self._is_prompt_echo(text, use_prompt):
            logger.debug("Ignoring prompt echo: %s", text)
            return ""
        return text

    # --- Modal plugin modes ---

    def listen_modal(
        self,
        label,
        prompt=None,
        timeout=10,
        idle_timeout=30,
        max_record_seconds=None,
        silence_duration=None,
        wake_gated=True,
        language="en",
        should_continue=None,
    ):
        """Yield transcribed commands for a plugin's modal mode. Plugin-facing.

        Plugins that take over the microphone (grid, browser, dictation, head
        tracking) drive their listening from here rather than from a `while` loop
        of their own, so everything the main loop owns stays alive: the tray is
        polled between utterances, which keeps its Quit and Mute entries and the
        Quick Settings toggle working, and the mode ends `idle_timeout` seconds
        after the last command it understood rather than running unattended with
        the wake word unreachable.

        The deadline is wall-clock and only a recognised command pushes it back.
        Counting silent *rounds* instead doesn't work in a real room: any sound over
        the threshold ends the wait early, so ambient noise both resets a round-based
        counter forever and makes each round take an unpredictable amount of time.

        `label` names the mode in the exit log line and the spoken notice, and
        `prompt` biases Whisper towards that mode's vocabulary. `timeout` is how
        long a single listen waits for speech, and `idle_timeout` how long the mode
        survives without a recognised command. `max_record_seconds` and
        `silence_duration` fall back to the command defaults when None; dictation
        passes larger values, since a sentence has pauses in it and runs longer
        than a command. `wake_gated` is False for modes that capture continuous
        speech rather than commands, so `require_wake_word` does not ask for the
        wake word before every dictated sentence. `language` is passed on to
        [`transcribe`][core.main.EasySpeak.transcribe]. `should_continue`, if
        given, ends the mode as soon as it returns False, e.g. once a button
        ended what the mode was for, without waiting for the user to speak.

        Yields each recognised command stripped of the wake word and surrounding
        punctuation, in the case Whisper wrote it: dictation inserts it as is,
        the modes lowercase it to match their words. The generator simply stops
        when the mode should end, so a caller's `for` loop falls through to its
        own cleanup.
        """
        if self.spoke:
            self._drain_feedback()
            self.spoke = False

        deadline = time.monotonic() + idle_timeout
        while True:
            # The same poll the wake-word loop runs, so sleep and quit still work
            # while a mode holds the microphone.
            action = self.tray.poll(self._close_stream, self._open_stream)
            if action is TrayAction.QUIT:
                self.exit_requested = True
                return
            if action is TrayAction.RESUME:
                logger.info("%s mode ended: reactivated", label.capitalize())
                self._leave_unattended(label)
                return
            if action is TrayAction.SPOKE:
                self._drain_feedback()
            if should_continue is not None and not should_continue():
                return

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.info("%s mode ended: idle", label.capitalize())
                self._leave_unattended(label)
                return

            if (
                wake_gated
                and self.require_wake_word
                and not self.wait_for_wake(
                    timeout=min(timeout, remaining), should_continue=should_continue
                )
            ):
                continue

            self.flush_stream()
            # Never wait past the deadline, so the mode ends on time even when the
            # room is quiet enough that every listen runs its full length.
            first = self.wait_for_speech(
                timeout=min(timeout, remaining), should_continue=should_continue
            )
            if first is None:
                continue

            rest = self.record_until_silence(
                should_continue=should_continue,
                max_seconds=max_record_seconds,
                silence_duration=silence_duration,
            )
            if should_continue is not None and not should_continue():
                return
            text = self.transcribe(first + rest, prompt=prompt, language=language)
            if not text:
                # Noise, or an echo of our own prompt. Not a command, so the
                # deadline stands.
                continue

            spoken = strip_wake_words(text)
            if not spoken:
                continue  # the wake word on its own is not a command

            deadline = time.monotonic() + idle_timeout
            self.spoke = False
            yield spoken

            if self.spoke:
                self._drain_feedback()
                self.spoke = False
                deadline = time.monotonic() + idle_timeout

    def _leave_unattended(self, label):
        """Leave a mode nobody is talking to, and ask for the wake word next time.

        The user went quiet for the mode's idle time, or woke the daemon from the
        tray, so the follow-up window stays shut: the next command starts with
        the wake word, as the spoken notice says.
        """
        self.needs_wake_word = True
        self.speak(
            _("Leaving {label}. Say {wake_word_spoken} to continue.").format(
                label=label, wake_word_spoken=WAKE_WORD_SPOKEN
            )
        )

    # --- Main loop ---

    def wait_for_wake(self, timeout, should_continue=None):
        """Block until the wake word is heard, then chime. False on timeout.

        The same detector, cooldown and chime the main loop uses, so a mode that
        asks for the wake word behaves exactly like the wake-word loop does.
        `should_continue` returns False early once it goes False, as in
        [`wait_for_speech`][core.main.EasySpeak.wait_for_speech].
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if should_continue is not None and not should_continue():
                return False
            pcm = self.stream.read(1280, exception_on_overflow=False)
            score = self.wakeword.predict(pcm)
            if score <= WAKE_THRESHOLD:
                continue
            now = time.time()
            if now - self.last_wake_time < WAKE_COOLDOWN:
                continue
            self.last_wake_time = now
            logger.info("🎤 Wake! (confidence: %.2f)", score)
            self._reset_detector()
            self._play_wake_chime()
            return True
        return False

    def _reset_detector(self):
        """Reset the wake detector and drop buffered mic audio.

        Stale or half-primed state can't then fire a spurious wake.
        """
        self.wakeword.reset()
        self.flush_stream()

    def play_sound(self, sound):
        """Play a short desktop sound, best-effort. Plugin-facing.

        The daemon is voice-first, so an audible cue is often the only signal a
        user gets, especially with no Piper voice installed, where every spoken
        reply is dropped. Failures are never fatal, so a machine with no working
        player still runs. The working player is remembered after the first
        success, so a mode change costs one process, not three.
        """
        if not Path(sound).exists():
            logger.debug("sound file not found: %s", sound)
            return False
        players = [self._sound_player] if self._sound_player else SOUND_PLAYERS
        for player in players:
            try:
                result = subprocess.run(
                    [*player, str(sound)], capture_output=True, timeout=SOUND_TIMEOUT
                )
            except (OSError, subprocess.TimeoutExpired):
                continue
            if result.returncode == 0:
                self._sound_player = player
                return True
        self._sound_player = None
        logger.debug("no working audio player for %s", sound)
        return False

    def _play_wake_chime(self):
        """Play the wake acknowledgement sound, then flush the mic.

        Flushing drops the chime audio that bled into the mic so it isn't mistaken for
        the user speaking.
        """
        self.play_sound(WAKE_SOUND)
        self.flush_stream()

    def _drain_feedback(self):
        """Wait for a spoken reply to finish, then flush the mic.

        speak() is non-blocking, so flushing alone leaves the still-playing tail for the
        open mic to transcribe as the next command, with no one having spoken: "Sorry,
        I didn't understand." would escalate to help, "Opening files." would be routed.
        """
        self.speech.drain()
        self.flush_stream()

    def _run_push_to_talk(self):
        """Run a hotkey-triggered dictation session for as long as the keys are held.

        Triggered from the main loop when the silent-activation combo fires.
        Acknowledges with the wake chime but speaks no prompt, this being the *silent*
        path, then hands off to the registered dictation handler, gating it on the
        still-held key state so releasing the keys ends it. Without a registered handler
        (e.g. the dictation plugin didn't load) the error sound and a short reply say
        so, as a silent key press would look like it did nothing.
        """
        if self._push_to_talk is None:
            logger.warning("Hotkey pressed but no dictation handler is registered.")
            self.play_sound(ERROR_SOUND)
            self.speak(_("Dictation isn't available."))
            return
        logger.info("⌨️  Hotkey dictation")
        self._reset_detector()
        self._play_wake_chime()
        self._push_to_talk(self.hotkey.is_held)

    def _capture_command_session(self):
        """Capture and route commands after a wake, staying open for follow-ups.

        The mic stays open after every command, understood or not, so the user can
        go on ("open documents", then "louder") or try again after a miss, at their
        own pace and without repeating the wake word. A spoken reply is drained first,
        so the open mic does not transcribe the assistant's own voice as the next
        command. The session ends after FOLLOWUP_IDLE_ROUNDS quiet listens in a row,
        silence or noise, when a mode was left unattended (the wake word is then asked
        for, as its notice says), or when a command asks the daemon to exit, which
        returns True. Right after the wake word, silence or speech that can't be
        made out is answered out loud.

        The tray is polled before every listen, as the wake-word loop and the modes
        do, so a "go to sleep" just carried out releases the mic at once instead of
        keeping the follow-up window open on it, and the tray's Quit and mute reach
        the daemon while the window is open. Waking from that sleep ends the session
        and goes back to the wake word, once the wake greeting has played out, as a
        reactivation from the tray always does.
        """
        awake = True
        quiet = 0
        while True:
            action = self.tray.poll(self._close_stream, self._open_stream)
            if action is TrayAction.QUIT:
                return True
            if action is TrayAction.RESUME:
                self._drain_feedback()
                self._reset_detector()
                return False
            if action is TrayAction.SPOKE:
                self._drain_feedback()

            self.unrecognized = False
            self.spoke = False
            self.needs_wake_word = False

            heard = self.wait_for_speech(timeout=5)
            cmd = None
            if heard is not None:
                cmd = self.transcribe(
                    heard + self.record_until_silence(), language=COMMAND_LANGUAGE
                )
            if not cmd:
                if awake:
                    if heard is None:
                        self.speak(_("I didn't hear anything."))
                        return False
                    # Once only, so background noise can't keep it apologising.
                    self.speak(_("Sorry, I didn't catch that."))
                    self._drain_feedback()
                    awake = False
                    continue
                quiet += 1
                if quiet >= FOLLOWUP_IDLE_ROUNDS:
                    return False
                continue

            logger.info("👂 %s", cmd)
            if not self.route_command(cmd):
                return True
            # A plugin's modal mode may have taken the tray's Quit while it held
            # the microphone; honour it now that the stack has unwound.
            if self.exit_requested:
                return True
            self._reset_detector()
            if self.spoke:
                # Also before giving the mic back: the unattended-mode notice
                # names the wake word, and the detector must not hear it.
                self._drain_feedback()
            if self.needs_wake_word:
                return False
            quiet = 0
            awake = False

    def run(self):
        """Load models and plugins, then run the wake-word listen loop forever.

        Blocks until the user quits (voice command, tray, or Ctrl-C), always releasing
        the microphone and draining speech on the way out. When the tray wakes
        EasySpeak or greets a second launch, that speech plays out before the mic is
        read again, so it can't be recorded as a wake word or command.
        """
        logger.info("Loading OpenWakeWord...")
        self.wakeword = WakeWordModel()

        try:
            if STT == "parakeet":
                logger.info(
                    "Loading Parakeet (%s, %s, language=%s)...",
                    PARAKEET_MODEL,
                    PARAKEET_QUANTIZATION,
                    LANGUAGE,
                )
                self.parakeet = load_parakeet_model()
            else:
                logger.info(
                    "Loading Whisper (%s, %s, language=%s, cpu_threads=%s)...",
                    WHISPER_MODEL,
                    WHISPER_COMPUTE_TYPE,
                    LANGUAGE,
                    WHISPER_CPU_THREADS or "auto",
                )
                self.whisper = load_whisper_model()
        except RuntimeError as exc:
            logger.error("Cannot start EasySpeak: %s", exc)  # noqa: TRY400
            raise SystemExit(1) from exc
        # The order is not arbitrary: LANGUAGE_WARNINGS pair with the
        # "Loading Parakeet"/"Loading Whisper" line above.
        for warning in (*STT_WARNINGS, *LANGUAGE_WARNINGS, *TTS_WARNINGS):
            logger.warning(warning)

        ensure_extension()

        logger.info("\nLoading plugins...")
        self.load_plugins()

        if not self.plugins:
            logger.error("No plugins loaded. Exiting.")
            return
        self.publish_settings()

        # Warm up the text-to-speech pipeline now so the piper model is loaded
        # during startup, not on the first spoken response.
        logger.info("Warming up speech...")
        try:
            self.speech.ensure()
        except OSError as exc:
            logger.warning("Speech unavailable (%s); continuing without it.", exc)

        desktop = os.environ.get("XDG_CURRENT_DESKTOP") or "unknown desktop"
        if session := os.environ.get("XDG_SESSION_TYPE"):
            desktop = f"{desktop} ({session})"
        logger.info(
            "EasySpeak %s on %s, language %s",
            app_version(),
            desktop,
            LANGUAGE,
            extra=NOTIFY,
        )

        logger.info("""
╔══════════════════════════════════════════╗
║            EasySpeak                     ║
╠══════════════════════════════════════════╣
║  Wake word: "Hey Jarvis"                 ║
║  Say "help" for available commands       ║
╚══════════════════════════════════════════╝
""")

        try:
            with suppressed_c_stderr():
                self.audio = pyaudio.PyAudio()
            self._open_stream()

            # Measure the room before listening, so silence detection matches it.
            self.calibrate_silence()

            # Start keyboard (silent) activation; no-op if disabled or no
            # /dev/input access. Plugins have registered their handlers by now.
            self.hotkey.start()
            self.tray.started()
            logger.info("Listening for wake word...")
            audio_buffer = []

            while True:
                # The tray controller owns sleep/quit; it releases and reopens
                # the mic via these callbacks so this loop stays about audio.
                action = self.tray.poll(self._close_stream, self._open_stream)
                if action is TrayAction.QUIT:
                    break
                if action in (TrayAction.RESUME, TrayAction.SPOKE):
                    self._drain_feedback()
                    self._reset_detector()
                    audio_buffer = []
                    if action is TrayAction.RESUME:
                        logger.info("Listening for wake word...")
                    continue

                # Keyboard activation bypasses the wake word: dictate while held.
                if self.hotkey.take_activation():
                    self._run_push_to_talk()
                    self._reset_detector()
                    audio_buffer = []
                    logger.info("Listening for wake word...")
                    continue

                pcm = self.stream.read(1280, exception_on_overflow=False)

                audio_buffer.append(pcm)
                if len(audio_buffer) > 50:
                    audio_buffer.pop(0)

                score = self.wakeword.predict(pcm)

                if score > WAKE_THRESHOLD:
                    now = time.time()
                    if now - self.last_wake_time < WAKE_COOLDOWN:
                        continue
                    self.last_wake_time = now

                    logger.info("🎤 Wake! (confidence: %.2f)", score)

                    self._reset_detector()
                    audio_buffer = []
                    self._play_wake_chime()

                    if self._capture_command_session():
                        break

                    audio_buffer = []
                    logger.info("Listening for wake word...")

        except KeyboardInterrupt:
            logger.info("\nStopped (Ctrl+C).")
        finally:
            # Hide the indicator so the daemon's exit doesn't leave a stale icon.
            self.tray.stopped()
            self.hotkey.stop()
            self.speech.drain()
            if self.stream is not None:
                self.stream.stop_stream()
                self.stream.close()
            self.noise_filter.stop()
            if self.audio is not None:
                self.audio.terminate()
