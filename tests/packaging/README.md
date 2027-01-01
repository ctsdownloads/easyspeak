# Packaging tests

Content checks for all distributable artifacts the project provides. Most
tests don't install anything or run the code — each one builds the package,
lists its contents, and asserts that the right files are *present* and that
the wrong files are *absent* (no markdown, docs, tests, or dev-tooling
config to leak into a release).

`test_install.sh` goes further and proves the distro packages work: it installs
the app with every pack through the distro's own package manager, in a fresh
container of each supported distro release, and runs them there as an ordinary
user. Each language pack's voice speaks a command, its Whisper model and the
Parakeet model transcribe it, and the real plugins must carry it out; head
tracking loads its model. Then it removes the head tracking pack, which must
leave the app working, and everything else, which must leave nothing behind.

Another exception is `test_bundle.sh`: it runs the bundled Python, to prove that
EasySpeak and every library it installed still load without the parts of the
standard library the bundle leaves out. That Python only runs where the bundle
is built, so `packaging/stage-bundle.sh` calls the script itself, in the
container, before any package is made from the bundle. Likewise,
`test_headtrack_loads.sh` has the bundled Python load the head tracking model
from the pack's libraries, called by `packaging/build-in-docker.sh`.

Unlike the rest of `tests/`, these are plain **bash scripts**, not pytest —
they reach for `dpkg-deb`, `rpm`, `tar`, and `unzip` rather than importing
`easyspeak`.

## How they run

Each script needs its artifact built first, so they're driven through `just`
recipes that build, then verify. The distro packages build in a clean Ubuntu
container (Docker required); the Python packages build with `uv`:

```sh
just check-deb-package        # build app in-docker, then test_deb.sh
just check-rpm-package        # build app in-docker, then test_rpm.sh
just check-lang-packages      # build lang in-docker, then test_lang.sh
just check-stt-packages       # build the Parakeet pack in-docker, then test_stt.sh
just check-headtrack-package  # build app in-docker, then test_headtrack.sh
just check-distro-packages    # all of the above (app built once, each pack once)
just check-installs           # build everything, install it in each distro (or: just check-installs fedora:44)
just check-python-packages    # uv build, then test_python_wheel.sh + test_python_sdist.sh
```

Each script picks the newest matching artifact out of `dist/` and exits
non-zero on the first missing (or forbidden) path.

In CI, the Packages workflow (`.github/workflows/packages.yml`) builds all
distro packages and runs `test_install.sh` for each distro release, on pull
requests that change the packaging: `packaging/`, these tests, `pins.toml`,
`pyproject.toml`, `uv.lock` or `src/data/`. The language and speech model packs
are cached until their pins or packaging change.

## Layout

```sh
test_bundle.sh         # bundled Python: no Tcl/Tk, IDLE or pip, everything still imports
test_headtrack_loads.sh  # bundled Python + head tracking pack: the model loads and predicts
test_deb.sh            # dpkg-deb --contents: launcher, units, extension + schema present
test_rpm.sh            # rpm --query --list: same contract for the .rpm
test_lang.sh           # dpkg-deb + rpm: language pack ships the models, carries its own version
test_stt.sh            # dpkg-deb + rpm: Parakeet pack ships the model files and the license notice
test_headtrack.sh      # dpkg-deb + rpm: head tracking pack ships its libraries and model, not the app's
test_install.sh        # docker: install_and_check.sh in a fresh container per distro image
install_and_check.sh   # apt/dnf install everything, check as a user, remove, nothing left
check_installed.py     # one language: its voice speaks a command, the models hear it, a plugin acts
test_python_wheel.sh   # unzip -Z1: core + plugins + extension present, docs/tests absent
test_python_sdist.sh   # tar tzf: same contract for the source tarball
```
