{
  description = "EasySpeak — voice control for Linux desktops (fully local, Wayland-native)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs =
    {
      self,
      nixpkgs,
      flake-utils,
    }:
    flake-utils.lib.eachDefaultSystem (
      system:
      let
        pkgs = nixpkgs.legacyPackages.${system};

        python = pkgs.python314;

        # Dedicated interpreter for dictation's AT-SPI helper: it needs PyGObject
        # + the AT-SPI typelib, which uv can't put in a wheel venv (EASYSPEAK_ATSPI_PYTHON).
        atspiPython = python.withPackages (ps: [ ps.pygobject3 ]);

        # Typelibs the helpers' `gi` imports resolve at runtime: GLib/GObject/Gio,
        # GIRepository and Atspi for dictation, GTK 4 and libadwaita (with the
        # libraries GTK's own typelib requires) for the About dialog.
        giTypelibPath = with pkgs; lib.makeSearchPath "lib/girepository-1.0" [
          glib.out
          gobject-introspection
          at-spi2-core
          gtk4
          libadwaita
          graphene
          pango.out
          harfbuzz
          gdk-pixbuf.out
        ];

        # .git is stripped from the flake source, so derive a PEP 440 "local
        # version" for setuptools_scm (clean rev > dirty rev > nothing).
        pretendVersion =
          if self ? rev then
            "0.0.0+g${builtins.substring 0 8 self.rev}"
          else if self ? dirtyRev then
            "0.0.0+g${builtins.substring 0 8 self.dirtyRev}.dirty"
          else
            "0.0.0+nix";

        # Shared libraries that Python wheels dlopen at runtime. nix-ld does NOT
        # cover these: the wheels are dlopen'd by a Nix-store Python, whose glibc
        # loader only searches LD_LIBRARY_PATH/rpath, not NIX_LD_LIBRARY_PATH.
        runtimeLibs = with pkgs; [
          portaudio # libportaudio.so for pyaudio
          stdenv.cc.cc.lib # libstdc++ for onnxruntime / faster-whisper
          zlib # libz.so.1
          # head-tracking extra: opencv-python's cv2.abi3.so links these.
          glib # libglib-2.0.so.0 + libgthread-2.0.so.0
          libGL # libGL.so.1
          libxcb # libxcb.so.1
          at-spi2-core # libatspi.so.0 for the dictation helper's gi import
        ];

        uvWithRuntimeLibs = pkgs.symlinkJoin {
          name = "uv-with-runtime-libs";
          paths = [ pkgs.uv ];
          nativeBuildInputs = [ pkgs.makeWrapper ];
          postBuild = ''
            for program in uv uvx; do
              wrapProgram $out/bin/$program --prefix LD_LIBRARY_PATH : '${pkgs.lib.makeLibraryPath runtimeLibs}'
            done
          '';
        };

        # Tools the app shells out to (paplay, ffplay, piper, etc).
        runtimeTools = with pkgs; [
          ffmpeg # ffplay for TTS playback (NOT -headless; that strips SDL)
          pulseaudio # paplay for the wake-word chime
          piper-tts # TTS engine
          qutebrowser # browser plugin + "open browser" / help page (bundles python-adblock)
          sound-theme-freedesktop # /usr/share/sounds/freedesktop/...
          wl-clipboard # wl-copy/wl-paste: dictation places text by pasting
          wireplumber # wpctl: absolute volume levels
          glib # gsettings for the AT-SPI bridge, gdbus for the Shell extension
          dbus # dbus-send: MPRIS media player detection
          pipewire # pw-play, preferred over paplay when present
          xdg-utils # xdg-open: the files plugin
          procps # pgrep/pkill: the browser and apps plugins
          kdePackages.kdialog # native About window on KDE Plasma (see core.tray)
        ];

        # Native toolchain needed when uv compiles wheels from source
        # (pyaudio is the usual culprit).
        buildTools = with pkgs; [
          gcc
          pkg-config
          portaudio
        ];

        # The chime/error-bell default to the FHS sounds dir, absent on NixOS;
        # EASYSPEAK_SOUNDS_DIR (commonEnv) redirects to the Nix store one.
        soundsNixDir = "${pkgs.sound-theme-freedesktop}/share/sounds/freedesktop/stereo";

        # One derivation per language pack in pins.toml, laid out as the
        # .deb/.rpm install it (whisper/<model>/... and piper/...), each file
        # fetched at build time from its pinned revision and verified against
        # its pinned checksum. The English pack and the Parakeet model are
        # linked into a models directory under XDG_STATE_HOME that
        # EASYSPEAK_MODELS_DIR points at;
        # `easyspeak-lang <code>...` links the others in on demand, so
        # EASYSPEAK_LANGUAGE selects a pack exactly as it does with the
        # packages installed, without fetching every language up front.
        langPins = (builtins.fromTOML (builtins.readFile ./pins.toml)).lang;
        languagePack =
          code: lang:
          let
            hf = "https://huggingface.co";
            whisper = lang.whisper;
            piper = lang.piper;
          in
          pkgs.linkFarm "easyspeak-lang-${code}" (
            pkgs.lib.mapAttrsToList (file: sha256: {
              name = "whisper/${whisper.model}/${file}";
              path = pkgs.fetchurl {
                url = "${hf}/${whisper.repo}/resolve/${whisper.revision}/${file}";
                inherit sha256;
              };
            }) whisper.files
            ++ pkgs.lib.mapAttrsToList (file: sha256: {
              name = "piper/${file}";
              path = pkgs.fetchurl {
                url = "${hf}/${piper.repo}/resolve/${piper.revision}/${piper.path}/${file}";
                inherit sha256;
              };
            }) piper.files
          );
        languagePacks = pkgs.lib.mapAttrs languagePack langPins;

        # The speech model packs the same way: `stt-parakeet` is the Parakeet
        # model every language shares, linked in by default since it is the
        # default recognizer.
        sttPins = (builtins.fromTOML (builtins.readFile ./pins.toml)).stt;
        sttPack =
          code: stt:
          pkgs.linkFarm "easyspeak-stt-${code}" (
            pkgs.lib.mapAttrsToList (file: sha256: {
              name = file;
              path = pkgs.fetchurl {
                url = "https://huggingface.co/${stt.repo}/resolve/${stt.revision}/${file}";
                inherit sha256;
              };
            }) stt.files
          );
        sttPacks = pkgs.lib.mapAttrs sttPack sttPins;
        modelsDir = ''"''${EASYSPEAK_MODELS_DIR:-''${XDG_STATE_HOME:-$HOME/.local/state}/easyspeak/models}"'';

        easyspeakLang = pkgs.writeShellApplication {
          name = "easyspeak-lang";
          text = ''
            # Fetch language packs on demand, e.g. `easyspeak-lang de it`.
            [ $# -gt 0 ] || { echo "usage: easyspeak-lang <language-code>..." >&2; exit 2; }
            models_dir=${modelsDir}
            mkdir -p "$models_dir"
            for code in "$@"; do
              nix build '${self}'"#lang-$code" --out-link "$models_dir/$code"
              echo "$code: $models_dir/$code"
            done
          '';
        };

        # Env shared by the `nix run` wrapper and the dev shell, so `uv run
        # easyspeak` behaves identically in both; `:-`/`:+` defaulting lets a
        # value the user already exported win. SETUPTOOLS_SCM matters only when
        # .git is missing (e.g. a tarball checkout); the pyaudio build flags
        # compile it against the Nix-store portaudio (CPPFLAGS/LDFLAGS feed
        # distutils, C_INCLUDE_PATH/LIBRARY_PATH feed gcc); relaxed download
        # behavior allows EasySpeak to fetch a Whisper model from Hugging Face.
        commonEnv = with pkgs; ''
          export C_INCLUDE_PATH="${portaudio}/include''${C_INCLUDE_PATH:+:$C_INCLUDE_PATH}"
          export CPPFLAGS="-I${portaudio}/include ''${CPPFLAGS:-}"
          export EASYSPEAK_ATSPI_PYTHON='${atspiPython}/bin/python3'
          export EASYSPEAK_OFFLINE="''${EASYSPEAK_OFFLINE:-relaxed}"
          export EASYSPEAK_MODELS_DIR=${modelsDir}
          mkdir -p "$EASYSPEAK_MODELS_DIR"
          # A real directory there, from a download in relaxed mode, would
          # swallow the link instead of being replaced by it.
          for pack in en parakeet; do
            [ -d "$EASYSPEAK_MODELS_DIR/$pack" ] && [ ! -L "$EASYSPEAK_MODELS_DIR/$pack" ] && rm -rf "''${EASYSPEAK_MODELS_DIR:?}/$pack"
          done
          ln -sfn '${languagePacks.en}' "$EASYSPEAK_MODELS_DIR/en"
          ln -sfn '${sttPacks.parakeet}' "$EASYSPEAK_MODELS_DIR/parakeet"
          export EASYSPEAK_SOUNDS_DIR="''${EASYSPEAK_SOUNDS_DIR:-${soundsNixDir}}"
          export GI_TYPELIB_PATH='${giTypelibPath}'":''${GI_TYPELIB_PATH:-}"
          export LDFLAGS="-L${portaudio}/lib -Wl,-rpath,${portaudio}/lib ''${LDFLAGS:-}"
          export LIBRARY_PATH="${portaudio}/lib''${LIBRARY_PATH:+:$LIBRARY_PATH}"
          export SETUPTOOLS_SCM_PRETEND_VERSION_FOR_EASYSPEAK_LINUX="''${SETUPTOOLS_SCM_PRETEND_VERSION_FOR_EASYSPEAK_LINUX:-${pretendVersion}}"
          export UV_PYTHON='${python}/bin/python'
          # GTK's settings schemas for the About dialog, appended so the apps
          # EasySpeak launches still find the system's own schemas first.
          export XDG_DATA_DIRS="''${XDG_DATA_DIRS:-/usr/local/share:/usr/share}:${gtk4}/share/gsettings-schemas/${gtk4.name}:${gsettings-desktop-schemas}/share/gsettings-schemas/${gsettings-desktop-schemas.name}"
        '';

        easyspeak = pkgs.writeShellApplication {
          name = "easyspeak";
          runtimeInputs = with pkgs; [
            python
            uvWithRuntimeLibs
            coreutils
            gnused
            easyspeakLang
          ]
          ++ runtimeTools
          ++ buildTools;
          text = ''
            set -euo pipefail

            # uv needs a writable project dir, but /nix/store is read-only, so
            # mirror the source under XDG_STATE_HOME.
            state_dir="''${XDG_STATE_HOME:-$HOME/.local/state}/easyspeak"
            src_dir="$state_dir/src"
            stamp="$src_dir/.nix-store-path"
            mkdir -p "$state_dir"

            if [ ! -f "$stamp" ] || [ "$(cat "$stamp" 2>/dev/null || true)" != "${./.}" ]; then
              rm -rf "$src_dir"
              cp -r --no-preserve=mode,ownership "${./.}" "$src_dir"
              echo "${./.}" > "$stamp"
            fi

            export UV_CACHE_DIR="''${XDG_CACHE_HOME:-$HOME/.cache}/easyspeak/uv"
            export UV_PROJECT_ENVIRONMENT="$state_dir/venv"
            export EASYSPEAK_LAUNCHER="''${EASYSPEAK_LAUNCHER:-$0}"
            ${commonEnv}
            cd "$src_dir"
            exec uv run easyspeak "$@"
          '';
        };
      in
      {
        packages = {
          default = easyspeak;
          easyspeak = easyspeak;
          easyspeak-lang = easyspeakLang;
        }
        // pkgs.lib.mapAttrs' (code: pack: pkgs.lib.nameValuePair "lang-${code}" pack) languagePacks
        // pkgs.lib.mapAttrs' (code: pack: pkgs.lib.nameValuePair "stt-${code}" pack) sttPacks;

        apps = {
          default = {
            type = "app";
            program = "${easyspeak}/bin/easyspeak";
          };
          lang = {
            type = "app";
            program = "${easyspeakLang}/bin/easyspeak-lang";
          };
        };

        devShells.default = pkgs.mkShell {
          packages = with pkgs; [
            python
            uvWithRuntimeLibs
            just
            easyspeakLang # fetch a language pack on demand (see `easyspeak-lang`)
            eslint # JS linter for the GNOME Shell extension (see `just lint-js`)
            nodejs # `node --test` for the extension's JS helpers (see `just test-js`)
            desktop-file-utils # desktop-file-validate for the launcher (see `just check-desktop-integration`)
            glib.dev # glib-compile-schemas for the extension's GSettings schema (see `just compile-schemas`)
            dpkg # dpkg-deb to read .deb contents (see tests/packaging/test_deb.sh)
            rpm # rpm to read .rpm contents (see tests/packaging/test_rpm.sh)
            unzip # read .whl contents (see tests/packaging/test_python_wheel.sh)
          ]
          ++ runtimeTools
          ++ buildTools;
          shellHook = ''
            # mkShell's setup-hooks pile other apps' site-packages onto
            # PYTHONPATH; uv would inherit them into PEP 517 builds and produce
            # wheels with the wrong ABI. Strip both to keep uv pure.
            unset PYTHONPATH PYTHONHOME

            ${commonEnv}
            echo "EasySpeak dev shell — Python $(python --version 2>&1 | awk '{print $2}'), uv $(uv --version | awk '{print $2}')"
            echo "Run:  uv run [--extra head-tracking] easyspeak"
            echo "      easyspeak-lang de && uv run easyspeak --language de"
            echo "      just --list"
          '';
        };
      }
    );
}
