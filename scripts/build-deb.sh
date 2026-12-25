#!/usr/bin/env bash
# Build a .deb package for YazSes.
# Produces a small meta-package that installs system deps and sets up
# the systemd service. Python dependencies are installed via pipx from PyPI.
set -euo pipefail

VERSION=$(python3 -c "
import tomllib, pathlib
data = tomllib.load(pathlib.Path('pyproject.toml').open('rb'))
print(data['project']['version'])
")
ARCH=$(dpkg --print-architecture)
PKG="yazses_${VERSION}_${ARCH}"
STAGING=$(mktemp -d)
trap "rm -rf $STAGING" EXIT

echo "Building ${PKG}.deb ..."

# Systemd user service (system-wide path, absolute binary location)
mkdir -p "$STAGING/usr/lib/systemd/user"
sed 's|%h/.local/bin/yazses-daemon|/usr/bin/yazses-daemon|g' \
    contrib/yazses.service > "$STAGING/usr/lib/systemd/user/yazses.service"

# ydotoold user service — required for Wayland keystroke injection (the only
# option on GNOME/KDE Wayland). postinst enables it for the installing user.
cp contrib/ydotoold.service "$STAGING/usr/lib/systemd/user/ydotoold.service"

# XDG autostart — imports DISPLAY/XAUTHORITY into the systemd user manager at
# every graphical login so PassEnvironment works on all desktop environments.
mkdir -p "$STAGING/etc/xdg/autostart"
cp contrib/yazses-session.desktop "$STAGING/etc/xdg/autostart/yazses-session.desktop"

# App-grid launcher (#59). A .deb can write into /usr/share, which a pipx or
# uv-tool install cannot — those users get the same files per-user via
# `yazses settings --install-launcher`.
mkdir -p "$STAGING/usr/share/applications"
cp contrib/yazses-settings.desktop "$STAGING/usr/share/applications/"
mkdir -p "$STAGING/usr/share/icons/hicolor/scalable/apps"
cp contrib/icons/yazses.svg "$STAGING/usr/share/icons/hicolor/scalable/apps/yazses.svg"
for size in 48 64 128 256; do
  mkdir -p "$STAGING/usr/share/icons/hicolor/${size}x${size}/apps"
  cp "contrib/icons/yazses-${size}.png" \
     "$STAGING/usr/share/icons/hicolor/${size}x${size}/apps/yazses.png"
done

# Example config
mkdir -p "$STAGING/usr/share/yazses"
cp examples/config.example.toml "$STAGING/usr/share/yazses/"

# Man page. Regenerated here rather than trusting the committed copy so the
# .TH version stamp always matches the package being built (the sync test
# deliberately ignores that line — see scripts/gen-man.py::body). Debian policy
# wants man pages gzipped; -n keeps the output reproducible.
# debian/yazses.manpages covers the dh/PPA path; this covers the .deb we
# actually publish to the APT repo.
# `yazses` must be importable to regenerate; prefer the uv venv (CI syncs one)
# and fall back to a bare interpreter for a local build inside an active venv.
if command -v uv >/dev/null 2>&1 && uv run python scripts/gen-man.py >/dev/null 2>&1; then
    echo "Regenerated man/yazses.1 (uv)."
elif python3 scripts/gen-man.py >/dev/null 2>&1; then
    echo "Regenerated man/yazses.1 (python3)."
elif [ -f man/yazses.1 ]; then
    echo "WARNING: could not regenerate man/yazses.1 (yazses not importable);" >&2
    echo "         shipping the committed copy — its version stamp may be stale." >&2
else
    echo "WARNING: no man page available; this .deb will ship without one." >&2
fi

if [ -f man/yazses.1 ]; then
    mkdir -p "$STAGING/usr/share/man/man1"
    gzip -9nc man/yazses.1 > "$STAGING/usr/share/man/man1/yazses.1.gz"
fi

# DEBIAN metadata
mkdir -p "$STAGING/DEBIAN"

cat > "$STAGING/DEBIAN/control" <<EOF
Package: yazses
Version: ${VERSION}
Architecture: all
Maintainer: Mohsen Seyedkazemi Ardebili <mohsen.seyedkazemi@gmail.com>
Depends: python3 (>= 3.11), python3-pip, python3-dev, build-essential, libportaudio2, pipx, xdotool | ydotool | wtype, xclip | wl-clipboard
Recommends: xdotool, xclip
Description: Local, offline-by-default voice dictation daemon for Linux
 Hold Right Alt anywhere on your desktop, speak, then release it.
 The transcribed text is injected into whatever application is focused.
 No internet required after initial model download. CPU-only inference.
 .
 Powered by faster-whisper (CTranslate2 backend).
Homepage: https://github.com/MSKazemi/yazses
EOF

cat > "$STAGING/DEBIAN/postinst" <<'EOF'
#!/bin/bash
set -e

if [ "$1" = "configure" ]; then
    # Install yazses Python package via pipx for each user who runs this
    # (or system-wide via pip if pipx is unavailable)
    if command -v pipx &>/dev/null; then
        CALLER="${SUDO_USER:-${USER:-root}}"
        if [ "$CALLER" != "root" ]; then
            # stderr is deliberately NOT discarded. This step compiles `evdev` from
            # source (it publishes no wheels), so it is the step most likely to fail on
            # a given machine — and silencing it produced a dpkg configure failure with
            # no diagnostic whatsoever, which is the least actionable failure possible.
            # `pipx install` exits 0 without changing anything when yazses is already
            # installed, so success is followed by an upgrade, not treated as one.
            su - "$CALLER" -c "if pipx install 'yazses[desktop]'; then pipx upgrade yazses || echo 'WARNING: yazses was not upgraded; the installed version remains. Run: pipx upgrade yazses' >&2; else pipx upgrade yazses; fi"
            su - "$CALLER" -c "pipx ensurepath"
            # The packaged unit's ExecStart is /usr/bin/yazses-daemon, but pipx installs
            # into the user's ~/.local/bin. Without these links the service crash-loops
            # (203/EXEC) and `yazses start` silently starts nothing.
            CALLER_HOME="$(getent passwd "$CALLER" | cut -d: -f6)"
            for bin in yazses yazses-daemon; do
                if [ -x "$CALLER_HOME/.local/bin/$bin" ] && [ ! -e "/usr/bin/$bin" ]; then
                    # -f: a link left dangling by an earlier install must not fail configure.
                    ln -sfn "$CALLER_HOME/.local/bin/$bin" "/usr/bin/$bin"
                fi
            done
        fi
    else
        pip3 install --quiet yazses
        ln -sf "$(pip3 show yazses | awk '/^Location/{print $2}')/../../bin/yazses" /usr/bin/yazses 2>/dev/null || true
        ln -sf "$(pip3 show yazses | awk '/^Location/{print $2}')/../../bin/yazses-daemon" /usr/bin/yazses-daemon 2>/dev/null || true
    fi

    # Enable ydotoold for the installing user on Wayland (only reliable injector
    # on GNOME/KDE Wayland). May only start after the next login (input group).
    CALLER="${SUDO_USER:-${USER:-root}}"
    if [ "$CALLER" != "root" ]; then
        su - "$CALLER" -c 'systemctl --user daemon-reload 2>/dev/null || true'
        su - "$CALLER" -c 'systemctl --user enable ydotoold.service 2>/dev/null || true'
    fi

    echo ""
    echo "YazSes installed."
    echo "A YazSes that is already running keeps the old version until: yazses restart"
    echo ""
    echo "Finish setup in one command (installs deps, joins input group, sets up ydotoold):"
    echo "  yazses setup"
    echo "  # then log out and back in"
    echo ""
    echo "Auto-start on login:"
    echo "  systemctl --user enable --now yazses.service"
    echo ""
    echo "See everything YazSes can do (all capabilities, on/off):"
    echo "  yazses features            # list every capability"
    echo "  yazses features info       # describe them all with examples"
fi
EOF
chmod 755 "$STAGING/DEBIAN/postinst"

cat > "$STAGING/DEBIAN/prerm" <<'EOF'
#!/bin/bash
set -e
case "$1" in
    remove|deconfigure)
        # Not on upgrade: nothing re-enables the service afterwards.
        # Maintainer scripts run as root, so each logged-in user's own service
        # manager has to be addressed through its bus; `su -` sets no
        # XDG_RUNTIME_DIR and `systemctl --user` then reaches nothing.
        for runtime in /run/user/*; do
            [ -S "$runtime/bus" ] || continue
            uid="${runtime##*/}"
            [ "$uid" != "0" ] || continue
            user="$(id -nu "$uid" 2>/dev/null)" || continue
            runuser -u "$user" -- env XDG_RUNTIME_DIR="$runtime" \
                DBUS_SESSION_BUS_ADDRESS="unix:path=$runtime/bus" \
                systemctl --user disable --now yazses.service >/dev/null 2>&1 || true
        done
        # The links postinst made; dpkg does not own them.
        for bin in yazses yazses-daemon; do
            if [ -L "/usr/bin/$bin" ]; then
                case "$(readlink "/usr/bin/$bin")" in
                    */.local/bin/"$bin") rm -f "/usr/bin/$bin" ;;
                esac
            fi
        done
        ;;
esac
EOF
chmod 755 "$STAGING/DEBIAN/prerm"

dpkg-deb --build "$STAGING" "${PKG}.deb"
echo "Built: ${PKG}.deb"
