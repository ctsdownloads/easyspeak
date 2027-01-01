# Packaging tests

Content checks for all distributable artifacts the project provides. The
tests don't install anything or run the code — each one builds the package,
lists its contents, and asserts that the right files are *present* and that
the wrong files are *absent* (no markdown, docs, tests, or dev-tooling
config to leak into a release).

The exception is `test_bundle.sh`: it runs the bundled Python, to prove that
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
just check-python-packages    # uv build, then test_python_wheel.sh + test_python_sdist.sh
```

Each script picks the newest matching artifact out of `dist/` and exits
non-zero on the first missing (or forbidden) path.

## Layout

```sh
test_bundle.sh         # bundled Python: no Tcl/Tk, IDLE or pip, everything still imports
test_headtrack_loads.sh  # bundled Python + head tracking pack: the model loads and predicts
test_deb.sh            # dpkg-deb --contents: launcher, units, extension + schema present
test_rpm.sh            # rpm --query --list: same contract for the .rpm
test_lang.sh           # dpkg-deb + rpm: language pack ships the models, carries its own version
test_stt.sh            # dpkg-deb + rpm: Parakeet pack ships the model files and the license notice
test_headtrack.sh      # dpkg-deb + rpm: head tracking pack ships its libraries and model, not the app's
test_python_wheel.sh   # unzip -Z1: core + plugins + extension present, docs/tests absent
test_python_sdist.sh   # tar tzf: same contract for the source tarball
```
