# Installation

## Requirements

- Linux on Wayland with GNOME Shell 47+ or KDE Plasma 6 — see
  [Compatibility](compatibility.md) for what works where
- Working microphone
- ~2 GB disk space for models
- Python 3.11–3.14 — **source install only**; the prebuilt packages bundle their
  own runtime

Tested on Fedora and NixOS.

### Distribution releases

Which install path suits a release depends on the Python it ships. The prebuilt
packages bring their own and only use the system's `python3`, 3.10 or newer,
for the About dialog and for typing dictated text. A source install needs a
`python3` from 3.11 to 3.14, or [uv](https://docs.astral.sh/uv/), which fetches
one. The table is guidance from each release's Python, not a list of tested
installs; the desktop must still suit EasySpeak, see
[Compatibility](compatibility.md).

| Distribution | Release       | `python3` | Prebuilt packages | From source |
| ------------ | ------------- | :-------: | :---------------: | :---------: |
| Debian       | 12 "bookworm" |   3.11    |        ✅         |     ✅      |
| Debian       | 13 "trixie"   |   3.13    |        ✅         |     ✅      |
| Ubuntu       | 22.04 LTS     |   3.10    |        ✅         |   with uv   |
| Ubuntu       | 24.04 LTS     |   3.12    |        ✅         |     ✅      |
| Ubuntu       | 25.10         |   3.13    |        ✅         |     ✅      |
| Ubuntu       | 26.04 LTS     |   3.14    |        ✅         |     ✅      |
| Linux Mint   | 21.x          |   3.10    |        ✅         |   with uv   |
| Linux Mint   | 22.x          |   3.12    |        ✅         |     ✅      |
| LMDE         | 6             |   3.11    |        ✅         |     ✅      |
| LMDE         | 7             |   3.13    |        ✅         |     ✅      |
| Fedora       | 43, 44        |   3.14    |        ✅         |     ✅      |
| Fedora       | 45            |   3.15    |        ✅         |   with uv   |

## Quick install (prebuilt packages)

The easiest path. Download the latest **app** package, the
**[Parakeet pack][gh:releases:stt]** with the speech recognition model and a
**[language pack][gh:releases:lang]** from the [Releases page][gh:releases] and
install them together — just take the latest of each; the app and pack version
numbers are independent and need not match:

=== "Debian / Ubuntu"

    ```bash
    sudo apt install ./easyspeak_*_amd64.deb ./easyspeak-stt-parakeet_*_all.deb ./easyspeak-lang-en_*_all.deb
    ```

=== "Fedora / RHEL"

    ```bash
    sudo dnf install ./easyspeak-*.x86_64.rpm ./easyspeak-stt-parakeet-*.noarch.rpm ./easyspeak-lang-en-*.noarch.rpm
    ```

Besides English there are German, Italian, French and Spanish packs
(`easyspeak-lang-de`, `-it`, `-fr`, `-es`). Install the one for the language you
speak and set `EASYSPEAK_LANGUAGE` to its code, see [Usage](usage.md#configuration);
you dictate in that language, EasySpeak answers in it, and most commands take
that language's words too. The English commands work in every language.

This bundles the Python runtime, Piper, the GNOME Shell extension, and the speech
models — no `pip`/`uv` step and no compiler. **Log out and back in once** after
the first launch so GNOME loads the bundled extension. See the
[Packaging guide](packaging.md#install) for offline notes, more languages, and
hold-to-dictate setup.

## NixOS

The flake carries the runtime tools, the Parakeet model, the English language
pack and the sound theme, so there is no system-package step:

```bash
nix run github:ctsdownloads/easyspeak
```

Another language is one more command, then `EASYSPEAK_LANGUAGE=de` (or `it`,
`fr`, `es`) when running:

```bash
nix run github:ctsdownloads/easyspeak#lang -- de
```

Log out and back in once after the first launch so GNOME loads the bundled
Shell extension. See [Contributing](contributing.md#nixos) for the dev shell.

## Install from source

For development, or to run the latest unreleased code, install from the repository.
This path needs system build dependencies and a supported Python.

### Python

EasySpeak is tested against Python 3.11, 3.12, 3.13, and 3.14. Fedora 43's
default `python3` (3.14) works out of the box.

### 1. System packages

```bash
sudo dnf install \
  pipewire-utils \
  wireplumber \
  at-spi2-core \
  python3-gobject \
  qutebrowser \
  glib2 \
  ffmpeg-free \
  pulseaudio-utils \
  sound-theme-freedesktop \
  wl-clipboard \
  portaudio-devel \
  python3-devel \
  gcc
```

`wl-clipboard` is what dictation uses to place text. It types by putting the
text on the clipboard and sending a paste keystroke, because accessibility-level
insertion is silently ignored by Chromium-based applications — they accept the
call, report success, and discard the text. Without `wl-clipboard`, dictation
falls back to that path and quietly does nothing in a browser.

`python3-gobject` is needed for dictation. The tray menu's **About EasySpeak**
dialog also needs `libadwaita`, which ships with any GNOME desktop. Elsewhere it's
optional: without it, EasySpeak tells you its version and shows the details in a
notification instead. For the graphical dialog on other desktops, install it too:

```bash
sudo dnf install libadwaita
```

On KDE Plasma, `kdialog` shows the About information in Plasma's own look
instead, if it's installed (`sudo dnf install kdialog`).

Optionally, `sudo dnf install python3-adblock` gives qutebrowser Brave's
element-level ad blocker. EasySpeak configures the browser to use it when it is
present and falls back to host blocking when it is not, so this is worth having:
ad overlays are numbered like any other element, so they take link hints away
from the page underneath.

### 2. Piper TTS

```bash
mkdir -p ~/.local/bin
cd ~/.local/bin
wget https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_linux_x86_64.tar.gz
tar xzf piper_linux_x86_64.tar.gz
rm piper_linux_x86_64.tar.gz

echo 'export PATH="$HOME/.local/bin/piper:$PATH"' >> ~/.bashrc
source ~/.bashrc

mkdir -p ~/.local/share/piper
cd ~/.local/share/piper
wget -O en_US-amy-medium.onnx \
  "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/amy/medium/en_US-amy-medium.onnx"
wget -O en_US-amy-medium.onnx.json \
  "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/amy/medium/en_US-amy-medium.onnx.json"
```

### 3. Clone the repository

```bash
git clone https://github.com/ctsdownloads/easyspeak.git ~/easyspeak
cd ~/easyspeak
```

### 4. Python packages

The simplest path is [uv][uv]. Run it from the cloned repository and it does
everything in one step — it creates and updates the virtual environment, installs
every dependency declared in `pyproject.toml`, and launches EasySpeak from inside
that environment. There's no separate "install the requirements" command; the
first `uv run` sets it all up for you:

```bash
cd ~/easyspeak
uv run easyspeak
```

Prefer plain `pip`? Create a virtual environment first — most distributions ship
their system Python as [externally managed][pep-668], so installing into it
directly fails:

```bash
python3 -m venv ~/easyspeak-venv
source ~/easyspeak-venv/bin/activate
cd ~/easyspeak
pip install -e .
easyspeak
```

A Python-only installation has no bundled speech-recognition model, and EasySpeak
stays offline by default ([`EASYSPEAK_OFFLINE=strict`](usage.md#configuration)),
so on first run it reports the model as missing. Set `EASYSPEAK_OFFLINE=relaxed`
to have it fetch Parakeet (about 640 MB) from Hugging Face for you, or Whisper's
`base.en` (about 140 MB) with `EASYSPEAK_STT=whisper`; or install a
[language pack][gh:releases:lang], whose Whisper model is used until Parakeet is
installed.

### Head tracking (optional)

Head tracking requires a webcam and additional dependencies. With the distro
packages, install the [head tracking pack](packaging.md#head-tracking),
`easyspeak-plugin-headtrack`. With uv, add the extra to the run command and it
pulls them in for you:

```bash
uv run --extra head-tracking easyspeak
```

With a plain `pip` virtual environment, install the extra before running
`easyspeak`. PyTorch's CPU-only index spares you several GB of NVIDIA CUDA
libraries, which head tracking doesn't use:

```bash
pip install --extra-index-url https://download.pytorch.org/whl/cpu '.[head-tracking]'
```

The `head-tracking` extra pulls in `sixdrepnet`, `opencv-python` and PyTorch.
uv takes PyTorch from the CPU-only index by itself.

[gh:releases]: https://github.com/ctsdownloads/easyspeak/releases
[gh:releases:lang]: https://github.com/ctsdownloads/easyspeak/releases?q=lang
[gh:releases:stt]: https://github.com/ctsdownloads/easyspeak/releases?q=stt
[pep-668]: https://peps.python.org/pep-0668/
[uv]: https://docs.astral.sh/uv/
