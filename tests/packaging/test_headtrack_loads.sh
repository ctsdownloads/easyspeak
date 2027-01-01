#!/usr/bin/env bash
# Runs the bundled Python with the head tracking pack copied in, so it runs where
# both are built (see packaging/build-in-docker.sh), not on any host.
set -euo pipefail

prefix="${1:-/opt/easyspeak}"

echo "[headtrack] the bundled Python finds the pack's libraries and loads its model"
"$prefix/venv/bin/python" -I - <<'PY'
import numpy as np
from sixdrepnet import SixDRepNet

from easyspeak.plugins.headtrack import model_file

path = model_file()
assert path, "the model isn't where head tracking looks for it"
model = SixDRepNet(gpu_id=-1, dict_path=path)
model.predict(np.zeros((224, 224, 3), np.uint8))
PY

echo "✔  Head tracking loads in the bundle."
