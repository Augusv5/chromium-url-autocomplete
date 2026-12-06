#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 shadid
# Installs Chromium URL Autocomplete for KRunner for the current user (no root needed).
# Works on any Linux distro with KDE Plasma and Python 3.8+.
#
#   ./install.sh              install, asking where suggestions should appear
#   ./install.sh --help       all options
set -e
cd "$(dirname "$0")"

PY=""
for candidate in /usr/bin/python3 /usr/local/bin/python3 python3; do
    if command -v "$candidate" >/dev/null 2>&1 &&
       "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' 2>/dev/null; then
        PY="$(command -v "$candidate")"
        break
    fi
done

if [ -z "$PY" ]; then
    echo "Python 3.8 or newer is needed and wasn't found. Install it with your package manager:"
    echo "  Debian/Ubuntu/KDE neon/TUXEDO OS:  sudo apt install python3"
    echo "  Fedora:                            sudo dnf install python3"
    echo "  Arch/Manjaro/EndeavourOS:          sudo pacman -S python"
    echo "  openSUSE:                          sudo zypper install python3"
    echo "Then run this script again."
    exit 1
fi

exec "$PY" ./chrome_url_autocomplete.py --install "$@"
