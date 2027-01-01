#!/usr/bin/env bash
# Runs as root inside a fresh distro container (see test_install.sh), with the
# packages in /dist and these scripts in /checks. Installs the app with every
# pack through the distro's package manager, checks that it works as an ordinary
# user would run it, then removes it all and checks nothing is left behind.
set -euo pipefail

newest() { ls -t "$@" 2>/dev/null | head -1; }

if command -v apt-get >/dev/null; then
    export DEBIAN_FRONTEND=noninteractive
    packages=("$(newest /dist/easyspeak_*_amd64.deb)"
        "$(newest /dist/easyspeak-plugin-headtrack_*_amd64.deb)"
        "$(newest /dist/easyspeak-stt-parakeet_*_all.deb)")
    for code in de en es fr it; do packages+=("$(newest /dist/easyspeak-lang-"$code"_*_all.deb)"); done
    install() { apt-get update -qq && apt-get install -y -qq --no-install-recommends "$@"; }
    remove() { apt-get purge -y -qq "$@"; }
else
    packages=("$(newest /dist/easyspeak-[0-9]*.x86_64.rpm)"
        "$(newest /dist/easyspeak-plugin-headtrack-*.x86_64.rpm)"
        "$(newest /dist/easyspeak-stt-parakeet-*.noarch.rpm)")
    for code in de en es fr it; do packages+=("$(newest /dist/easyspeak-lang-"$code"-*.noarch.rpm)"); done
    install() { dnf install -y -q --setopt=install_weak_deps=False "$@"; }
    remove() { dnf remove -y -q "$@"; }
    install util-linux >/dev/null  # runuser, on any desktop but not in the image
fi
for package in "${packages[@]}"; do
    [ -n "$package" ] || { echo "error: a package is missing from dist/" >&2; exit 1; }
done

PRETTY_NAME=$(grep -Po '^PRETTY_NAME="\K[^"]+' /etc/os-release)
echo "[install] $PRETTY_NAME: ${packages[*]##*/}"
install "${packages[@]}" >/dev/null

useradd --create-home tester
as_tester() { runuser -u tester -- env HOME=/home/tester "$@"; }
python=/opt/easyspeak/venv/bin/python
site=$(as_tester "$python" -c 'import sysconfig; print(sysconfig.get_path("purelib"))')

echo "[install] the launcher runs"
as_tester easyspeak --help >/dev/null
as_tester easyspeak --preview desktop >/dev/null

for code in de en es fr it; do
    as_tester env EASYSPEAK_LANGUAGE="$code" "$python" -I /checks/check_installed.py
done
as_tester bash /checks/test_headtrack_loads.sh /opt/easyspeak

echo "[remove] the app keeps working without the head tracking pack"
remove easyspeak-plugin-headtrack >/dev/null
[ ! -e "$site/easyspeak-plugin-headtrack.pth" ] || { echo "  the .pth file is left" >&2; exit 1; }
[ ! -e /opt/easyspeak/plugins/headtrack ] || { echo "  its libraries are left" >&2; exit 1; }
as_tester easyspeak --help >/dev/null
as_tester env EASYSPEAK_LANGUAGE=en "$python" -I /checks/check_installed.py

echo "[remove] removing everything leaves nothing behind"
remove easyspeak easyspeak-stt-parakeet easyspeak-lang-{de,en,es,fr,it} >/dev/null
for path in /opt/easyspeak /usr/bin/easyspeak /usr/share/applications/easyspeak.desktop \
    /etc/xdg/autostart/easyspeak.desktop /usr/lib/systemd/user/easyspeak-extension-refresh.service \
    /usr/lib/systemd/user/gnome-session-pre.target.wants/easyspeak-extension-refresh.service; do
    # -e alone follows a link, so it misses one whose target is gone.
    [ ! -e "$path" ] && [ ! -L "$path" ] || { echo "  LEFT $path: $(find "$path" -type f | head -3)" >&2; exit 1; }
done

echo "✔  $PRETTY_NAME installs, runs and removes EasySpeak cleanly."
