#!/usr/bin/env bash
# Installs the packages in dist/ into a fresh container of each distro image
# given, e.g. `test_install.sh debian:12 fedora:44`, and checks they work there.
set -euo pipefail

command -v docker >/dev/null || { echo "error: docker is required" >&2; exit 1; }
root="$(cd "$(dirname "$0")/../.." && pwd)"

for image in "$@"; do
    docker run --rm \
        -v "$root/dist:/dist:ro" \
        -v "$root/tests/packaging:/checks:ro" \
        "$image" bash /checks/install_and_check.sh
done
