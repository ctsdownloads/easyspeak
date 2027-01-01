"""Check that an installed EasySpeak works in one language, speech models and all.

Run by the bundled Python as an ordinary user, once per installed language pack,
with `EASYSPEAK_LANGUAGE` set to its code (see `install_and_check.sh`). The
language pack's Piper voice speaks a volume command, its Whisper model and the
Parakeet model each transcribe it, and the real plugins must take the text as
the command: the system plugin presses the volume-up key. No microphone, sound
card or desktop is needed, as the audio goes from the voice to the model
directly.
"""

import json
import os
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
from easyspeak.core import config
from easyspeak.core.main import EasySpeak
from easyspeak.plugins import dictation
from easyspeak.plugins.system import KEY_VOLUME_UP

SAID = {
    "en": "Volume up.",
    "de": "Lautstärke hoch.",
    "it": "Volume più alto.",
    "fr": "Volume plus fort.",
    "es": "Sube el volumen.",
}
# Piper varies each reading a little at random, and Whisper sometimes mishears
# one, so the voice reads the same way every time.
STEADY = ["--noise-scale", "0", "--noise-w-scale", "0"]
# Every plugin the app ships; an import or setup failure only shows in the log.
PLUGINS = {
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
LANGUAGE = os.environ["EASYSPEAK_LANGUAGE"]
PACK = config.MODELS_DIR / LANGUAGE


def check(passed, what):
    """Say what was checked, and stop with an error if it didn't pass."""
    print(f"  {'ok' if passed else 'FAILED'}  {what}", flush=True)  # noqa: T201
    if not passed:
        sys.exit(1)


def spoken(text):
    """`text` as the language pack's voice says it: 16 kHz mono 16-bit PCM."""
    voice = Path(config.PIPER_MODEL)
    rate = json.loads(Path(f"{voice}.json").read_text())["audio"]["sample_rate"]
    raw = subprocess.run(
        [config.PIPER_BIN, "--model", str(voice), "--output-raw", *STEADY],
        input=text.encode(),
        capture_output=True,
        check=True,
    ).stdout
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    at = np.arange(0, len(samples), rate / 16000)
    resampled = np.interp(at, np.arange(len(samples)), samples)
    silence = np.zeros(8000, dtype=np.int16)
    speech = resampled.astype(np.int16)
    return np.concatenate([silence, speech, silence]).tobytes()


def daemon():
    """An EasySpeak with the real plugins, its keys and replies only recorded."""
    easy = EasySpeak()
    easy.keys = []
    easy.tap_key = lambda key: easy.keys.append(key) or True
    easy.host_run = lambda *a, **k: types.SimpleNamespace(
        returncode=0, stdout="", stderr=""
    )
    easy.speak = lambda text: None
    easy.speech = MagicMock()
    easy.tray = MagicMock()
    easy.load_plugins()
    return easy


def understood(easy, text):
    """Whether routing `text` pressed the volume-up key, as the command would."""
    easy.keys.clear()
    easy.misunderstand_count = 0
    easy.route_command(text)
    return easy.keys == [KEY_VOLUME_UP]


print(f"[{LANGUAGE}] the installed speech models hear {SAID[LANGUAGE]!r}")  # noqa: T201
check(Path(config.PIPER_MODEL).is_relative_to(PACK), f"voice {config.PIPER_MODEL}")
check(
    Path(config.WHISPER_MODEL).is_relative_to(PACK), f"Whisper {config.WHISPER_MODEL}"
)
check(config.REPLY_LANGUAGE == LANGUAGE, f"replies in {config.REPLY_LANGUAGE!r}")

audio = spoken(SAID[LANGUAGE])
easy = daemon()
names = {plugin.NAME for plugin in easy.plugins}
check(names == PLUGINS, f"plugins {', '.join(sorted(names))}")
easy.whisper = config.load_whisper_model()
text = easy.transcribe(audio, language=config.COMMAND_LANGUAGE)
check(understood(easy, text), f"Whisper heard {text!r}, taken as the command")

easy.whisper, easy.parakeet = None, config.load_parakeet_model()
text = easy.transcribe(audio)
check(understood(easy, text), f"Parakeet heard {text!r}, taken as the command")

if LANGUAGE == "en":
    check(dictation.atspi_python() is not None, "dictation finds AT-SPI")
