#!/usr/bin/env bash
# Stage a plugin pack into a tree that mirrors the install layout, for nfpm to
# package as easyspeak-plugin-<code>: the plugin's libraries under
# /opt/easyspeak/plugins/<code>/lib, a .pth file that adds them to the bundled
# venv, and the plugin's model under /opt/easyspeak/models/<code>. The libraries
# are those uv.lock pins for the plugin's extra, minus what the application
# bundle ships already; the model is checksum-verified against pins.toml.
#
#   packaging/stage-plugin.sh <code>     e.g. `headtrack`
set -euo pipefail

CODE="${1:?usage: stage-plugin.sh <plugin-code>}"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PREFIX=/opt/easyspeak

command -v uv >/dev/null   || { echo "error: uv is required" >&2; exit 1; }
command -v curl >/dev/null || { echo "error: curl is required" >&2; exit 1; }

# The bundled Python version, the extra, the download base URL, then one
# "name sha256" line per model file, from pins.toml.
PINS="$(uv run --no-project python - "$REPO_ROOT/pins.toml" "$CODE" <<'PY'
import sys
import tomllib

pins_file, code = sys.argv[1], sys.argv[2]
with open(pins_file, "rb") as f:
    pins = tomllib.load(f)
plugin = pins["plugin"].get(code)
if plugin is None:
    sys.exit(f"error: no pins for plugin '{code}' in pins.toml")
print(pins["python"]["bundle"])
print(plugin["extra"])
print(f"https://huggingface.co/{plugin['repo']}/resolve/{plugin['revision']}")
for name, sha256 in plugin["files"].items():
    print(f"{name} {sha256}")
PY
)"
PY_VERSION="$(sed -n 1p <<<"$PINS")"
EXTRA="$(sed -n 2p <<<"$PINS")"
BASE="$(sed -n 3p <<<"$PINS")"

STAGE="$REPO_ROOT/dist/stage-plugin-$CODE"
LIB="$STAGE$PREFIX/plugins/$CODE/lib"
MODELS="$STAGE$PREFIX/models/$CODE"
SITE="$STAGE$PREFIX/venv/lib/python$PY_VERSION/site-packages"
rm -rf "$STAGE"
mkdir -p "$LIB" "$MODELS" "$SITE"

echo ">> [$CODE] listing the '$EXTRA' libraries the application doesn't ship"
cd "$REPO_ROOT"
SKIP=()
while read -r name; do
    SKIP+=(--no-emit-package "$name")
done < <(uv export --frozen --no-dev --no-emit-project --extra bundle \
    --no-hashes --no-annotate --no-header --format requirements.txt \
    | sed -n 's/^\([A-Za-z0-9._-]*\)==.*/\1/p')
LOCK="$STAGE/pylock.toml"
uv export --frozen --no-dev --no-emit-project --extra "$EXTRA" \
    --format pylock.toml "${SKIP[@]}" --output-file "$LOCK" >/dev/null

echo ">> [$CODE] installing them for Python $PY_VERSION"
uv python install --quiet "$PY_VERSION"
uv pip install --quiet --no-deps --target "$LIB" -r "$LOCK" \
    --python "$PY_VERSION" --python-platform x86_64-manylinux_2_28
rm "$LOCK"
rm -rf "${LIB:?}/bin"
find "$LIB" -type d -name __pycache__ -prune -exec rm -rf {} +
echo "$PREFIX/plugins/$CODE/lib" > "$SITE/easyspeak-plugin-$CODE.pth"

echo ">> [$CODE] downloading the model from $BASE"
tail -n +4 <<<"$PINS" | while read -r name sha256; do
    curl -fsSL "$BASE/$name" -o "$MODELS/$name"
    echo "$sha256  $MODELS/$name" | sha256sum --check --quiet -
done

echo ">> [$CODE] plugin pack staged at $STAGE ($(du -sh "$STAGE" | cut -f1))"
