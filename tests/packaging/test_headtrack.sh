#!/usr/bin/env bash
set -euo pipefail

python=$(uv run --no-project python -c \
    'import tomllib; print(tomllib.load(open("pins.toml", "rb"))["python"]["bundle"])')
app=$(ls -t dist/easyspeak_*_amd64.deb | head -1)
deb=$(ls -t dist/easyspeak-plugin-headtrack_*.deb | head -1)
rpm=$(ls -t dist/easyspeak-plugin-headtrack-*.rpm | head -1)
want=$(dpkg-deb --field "$app" Version)

echo "[headtrack] carries the app's version ($want), as it's built for its bundle"
deb_v=$(dpkg-deb --field "$deb" Version)
rpm_v=$(rpm --query --package "$rpm" --queryformat '%{VERSION}' 2>/dev/null)
[ "$deb_v" = "$want" ] || { echo "  .deb version $deb_v != $want" >&2; exit 1; }
[ "$rpm_v" = "$want" ] || { echo "  .rpm version $rpm_v != $want" >&2; exit 1; }

echo "[headtrack] needs that very version of the app"
grep -qx "easyspeak (= $want)" < <(dpkg-deb --field "$deb" Depends | tr ',' '\n' | sed 's/^ *//') \
    || { echo "  .deb doesn't depend on easyspeak (= $want)" >&2; exit 1; }
rpm --query --requires --package "$rpm" 2>/dev/null | grep -qx "easyspeak = $want" \
    || { echo "  .rpm doesn't require easyspeak = $want" >&2; exit 1; }

lib=/opt/easyspeak/plugins/headtrack/lib
echo "[headtrack] ships its libraries (not the app's, nor CUDA), its model and notice"
for files in "$(dpkg-deb --contents "$deb")" "$(rpm --query --list --package "$rpm" 2>/dev/null)"; do
    for path in "$lib/sixdrepnet/__init__.py" "$lib/cv2/__init__.py" "$lib/torch/__init__.py" \
        "$lib/torchvision/__init__.py" /opt/easyspeak/models/headtrack/model.pth \
        "/opt/easyspeak/venv/lib/python$python/site-packages/easyspeak-plugin-headtrack.pth" \
        /usr/share/doc/easyspeak-plugin-headtrack/copyright /usr/share/doc/easyspeak-plugin-headtrack/MIT.txt; do
        grep -q "$path" <<<"$files" || { echo "  MISSING $path" >&2; exit 1; }
    done

    for name in numpy onnxruntime nvidia triton; do
        ! grep -q "$lib/$name" <<<"$files" || { echo "  SHIPS $name" >&2; exit 1; }
    done
done

echo "✔  Head tracking package looks good."
