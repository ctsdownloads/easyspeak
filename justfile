# Project development tasks
# Run 'just' or 'just --list' to see all available commands.

set ignore-comments := true

# The distro releases `just check-installs` installs the packages in, as CI does
install_images := "debian:12 debian:13 ubuntu:22.04 ubuntu:24.04 ubuntu:26.04 fedora:43 fedora:44 fedora:45"

# Show this usage screen (default)
@help:
    just --list --unsorted

# Run codestyle and safety checks, tests, packaging, docs, and cleanup
[group('lifecycle')]
all: codestyle safety test check-docs check-desktop-integration compile-schemas check-python-packages check-distro-packages clean

# Remove build artifacts and reports (use -v for verbose, -n for dry-run)
[group('lifecycle')]
clean *args:
    uvx pyclean . {{ args }} --debris all --erase 'build/**/*' build result 'site/**/*' site --yes

# Check Python dependencies are up-to-date (uv.lock)
[group('lifecycle')]
requirements:
    uvx uv lock --upgrade
    uv run --no-project python packaging/dependency_changes.py

# Bump the hand-maintained pins in pins.toml to their current upstream versions
[group('lifecycle')]
update-pins:
    uv run --no-project --with packaging python packaging/update_pins.py
    git diff --color --exit-code pins.toml

# Run all code style checks (format, lint, js, yaml, pre-commit hooks)
[group('codestyle')]
codestyle: format lint lint-js lint-yaml precommit

# Check Python code style (use -- to apply, --diff to preview)
[group('codestyle')]
format *args=('--check'):
    uvx ruff format {{ args }}

# Lint the Python code (use -- for details, --fix to autocorrect)
[group('codestyle')]
lint *args=('--statistics'):
    uvx ruff check {{ args }}

# Lint the GNOME Shell extension JS (use --fix to autocorrect)
[group('codestyle')]
lint-js *args:
    eslint 'src/gnome@easyspeak.dev/*.js' {{ args }}

# Check YAML formatting: minimal indent, final newline (config in .yamllint.yaml)
[group('codestyle')]
lint-yaml *args:
    git ls-files '*.yml' '*.yaml' | xargs uvx yamllint -s {{ args }}

# Run the prek pre-commit hooks (file hygiene, shellcheck, REUSE) over all files
[group('codestyle')]
precommit *args=('run --all-files'):
    uvx prek {{ args }}

# Static type checking (use --pretty for error details)
[group('safety')]
types *args:
    uv run --extra=mypy mypy src {{ args }}

# Run all safety checks (update-pins, requirements, audit, types)
[group('safety')]
safety: update-pins requirements audit types

# Check project dependencies for known vulnerabilities
[group('safety')]
audit *args:
    uv run --with=pip-audit pip-audit --progress-spinner=off --skip-editable {{ args }}

# Run test suite and show coverage (unit tests, integration, acceptance)
[group('tests')]
test: test-js pytest coverage integration acceptance check-python-packages

# Unit-test the GNOME Shell extension's pure JS helpers (needs node >= 22.5)
[group('tests')]
test-js *args:
    node --experimental-test-coverage --test-coverage-include='src/gnome@easyspeak.dev/**' \
        --test-coverage-lines=99 --test-coverage-branches=99 --test-coverage-functions=99 \
        --test tests/js/*.test.js {{ args }}

# Run test suite against the given Python versions (default: all supported), show coverage
[group('tests')]
test-pythons *v='3.11 3.12 3.13 3.14':
    set -e; for py in {{ v }}; do UV_PYTHON=$py just pytest; done
    just coverage

# Run pytest (use -q for silent, -v for verbose, -s for debug, -x to stop on error)
[group('tests')]
pytest *args:
    uv run --extra=unittest coverage run -m pytest {{ args }}

# Display test coverage report
[group('tests')]
coverage:
    -uvx coverage[toml] xml
    uvx coverage[toml] report

# Run integration tests (exercise external commands for real)
[group('tests')]
integration *args=('-v'):
    uv run --extra=integration pytest tests/integration {{ args }}

# Run acceptance tests (Gherkin scenarios via pytest-bdd)
[group('tests')]
acceptance *args=('-v'):
    uv run --extra=acceptance pytest tests/acceptance {{ args }}

# Run all QA checks for the generated documentation (docstrings, markdown, links)
[group('docs')]
check-docs: lint-docstrings lint-md check-links

# Check built docs and README/CONTRIBUTING for dead external links (network)
[group('docs')]
check-links *args: docs
    # linkchecker can't parse Markdown, so render README/CONTRIBUTING to HTML.
    mkdir -p build/linkcheck
    uvx --from markdown markdown_py README.md > build/linkcheck/readme.html
    uvx --from markdown markdown_py CONTRIBUTING.md > build/linkcheck/contributing.html
    uvx linkchecker --config linkcheckerrc {{ args }} \
        site/index.html build/linkcheck/readme.html build/linkcheck/contributing.html

# Guard docstrings against reST markup (mkdocstrings renders Markdown, not reST)
[group('docs')]
lint-docstrings:
    #!/usr/bin/env sh
    bt=$(printf '\140')
    if git ls-files 'src/**/*.py' | xargs grep -nE ":(func|meth|class|mod|data|attr|ref|exc|obj):$bt|$bt$bt"; then
        echo "error: reST markup in docstrings — use Markdown: backtick-code and [text][full.path] links." >&2
        exit 1
    fi

# Lint Markdown structure in all tracked *.md (lenient on style; config in pyproject.toml)
[group('docs')]
lint-md *args:
    git ls-files '*.md' | xargs uvx --from pymarkdownlnt pymarkdown {{ args }} scan

# Build the docs (use `serve` to serve them locally with live-reload)
[group('docs')]
docs *args=('build --strict'):
    uv run --extra=docs mkdocs {{ args }}

# Run a mike command for the versioned docs (e.g. `just docs-mike list`, `just docs-mike delete 0.4.0rc1`)
[group('docs')]
docs-mike *args:
    uv run --extra=docs mike {{ args }}

# Push a mike change to gh-pages, retrying on a fresh copy of the branch when another deploy pushed first
[group('docs')]
docs-push *args:
    #!/usr/bin/env bash
    set -uo pipefail
    for attempt in 1 2 3; do
        git fetch --force origin gh-pages:gh-pages
        uv run --extra=docs mike {{ args }} --push && exit 0
    done
    exit 1

# Build the Debian package and verify its contents
[group('release')]
check-deb-package: (package-app)
    bash tests/packaging/test_deb.sh

# Build the RedHat package and verify its contents
[group('release')]
check-rpm-package: (package-app)
    bash tests/packaging/test_rpm.sh

# Build every language pack and verify each carries its own version and models
[group('release')]
check-lang-packages: (package-lang)
    bash tests/packaging/test_lang.sh

# Build the Parakeet speech model pack and verify its version, files and notice
[group('release')]
check-stt-packages: (package-stt)
    bash tests/packaging/test_stt.sh

# Build the head tracking pack with the app and verify its version, libraries and model
[group('release')]
check-headtrack-package: (package-app)
    bash tests/packaging/test_headtrack.sh

# Install all packages in a fresh container of each distro, check they work and remove cleanly
[group('release')]
check-installs *images=install_images: (package-distro)
    bash tests/packaging/test_install.sh {{ images }}

# Build the app and every pack once each (just dedupes), check them all
[group('release')]
check-distro-packages: check-deb-package check-rpm-package check-headtrack-package check-lang-packages check-stt-packages

# Build the wheel and sdist, then verify their contents
[group('release')]
check-python-packages: (package '--quiet')
    bash tests/packaging/test_python_wheel.sh
    bash tests/packaging/test_python_sdist.sh

# Build Python package and check its metadata renders for PyPI
[group('release')]
package *args:
    uv build {{ args }}
    uvx twine check dist/*.whl dist/*.tar.gz

# Verify package version is same as Git tag
[group('release')]
ensure_version_matches tag:
    python -c '\
    from importlib.metadata import version ;\
    ver = version("easyspeak-linux") ;\
    tag = "{{ tag }}" ;\
    error = f"`{ver}` != `{tag}`" ;\
    abort = f"Package version does not match the Git tag ({error}). ABORTING." ;\
    raise SystemExit(0 if ver and tag and ver == tag else abort)'

# Build and upload package to personal package index (UV_PUBLISH_URL)
[group('release')]
publish: package
    just ensure_version_matches ${GIT_TAG}
    uv publish

# Check GNOME desktop integration files
[group('packaging')]
check-desktop-integration:
    desktop-file-validate src/data/easyspeak.desktop
    desktop-file-validate src/data/easyspeak-autostart.desktop

# Refresh a language's reply translations from the code, e.g. `just translations de`
[group('lifecycle')]
translations lang:
    #!/usr/bin/env bash
    set -euo pipefail
    [ "{{ lang }}" != en ] || { echo "English is the source language; it has no catalog" >&2; exit 1; }
    pot=$(mktemp)
    trap 'rm -f "$pot"' EXIT
    for package in src/core src/plugins/*/; do
        package="${package%/}"
        domain=$(basename "$package")
        uvx --from babel pybabel -q extract --no-location --sort-output --project EasySpeak --copyright-holder 'EasySpeak contributors' --msgid-bugs-address https://github.com/ctsdownloads/easyspeak/issues -o "$pot" "$package"
        grep -q '^msgid "[^"]' "$pot" || continue
        po="$package/locale/{{ lang }}/LC_MESSAGES/$domain.po"
        if [ -f "$po" ]; then
            uvx --from babel pybabel -q update --ignore-pot-creation-date --ignore-obsolete -i "$pot" -o "$po" -l {{ lang }}
        else
            mkdir -p "$(dirname "$po")"
            uvx --from babel pybabel -q init -i "$pot" -o "$po" -l {{ lang }}
        fi
        sed -i -e 's/^"Project-Id-Version: .*$/"Project-Id-Version: EasySpeak\\n"/' -e '/^"Generated-By: /d' "$po"
        printf '%s\n' "$(cat "$po")" > "$po"
        echo "$po"
    done

# Verify the reply catalogs are in step with the code: `just translations` would change nothing
[group('codestyle')]
check-translations:
    #!/usr/bin/env bash
    set -euo pipefail
    for lang in src/core/locale/*/; do
        lang="$(basename "$lang")"
        [ "$lang" = en ] || just translations "$lang" >/dev/null
    done
    git diff --color --exit-code -- '*.po'

# Verify the helpers run by the system's Python still load on the oldest one we serve, 3.10
[group('codestyle')]
check-system-python:
    uv run --no-project --python 3.10 python -I -c 'import runpy, sys; [runpy.run_path(f, run_name="helper") for f in sys.argv[1:]]' src/core/about.py src/core/settings_window.py src/plugins/dictation/_atspi_insert.py

# Recompile the bundled GSettings schema after editing the .gschema.xml
[group('packaging')]
compile-schemas:
    glib-compile-schemas --strict 'src/gnome@easyspeak.dev/schemas'

# Build the /opt/easyspeak app bundle (CI/container only, not the host)
[group('packaging')]
stage-bundle:
    bash packaging/stage-bundle.sh

# Stage a language pack's speech models, e.g. `just stage-lang en`
[group('packaging')]
stage-lang code:
    bash packaging/stage-lang.sh {{ code }}

# Build the application and head tracking .deb and .rpm in a clean ubuntu container -> ./dist
[group('packaging')]
package-app version='0.0.0':
    bash packaging/build-in-docker.sh {{ version }}

# Build language packs' .deb and .rpm; no code builds all, e.g. `just package-lang en`
[group('packaging')]
package-lang *codes:
    bash packaging/build-packs-in-docker.sh lang {{ codes }}

# Build the speech model packs' .deb and .rpm, e.g. `just package-stt parakeet`
[group('packaging')]
package-stt *codes:
    bash packaging/build-packs-in-docker.sh stt {{ codes }}

# Build every distro package (app + all packs) locally -> ./dist
[group('packaging')]
package-distro version='0.0.0': (package-app version) (package-lang) (package-stt)
