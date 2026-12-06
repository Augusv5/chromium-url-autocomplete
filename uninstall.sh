#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 shadid
# Removes Chromium URL Autocomplete and undoes the KRunner changes it made.
#   ./uninstall.sh                 remove everything, including the settings file
#   ./uninstall.sh --keep-settings keep ~/.config/chrome-url-autocomplete.conf
cd "$(dirname "$0")"

SCRIPT=./chrome_url_autocomplete.py
[ -f "$SCRIPT" ] || SCRIPT="${XDG_DATA_HOME:-$HOME/.local/share}/chrome-url-autocomplete/chrome_url_autocomplete.py"

for candidate in /usr/bin/python3 /usr/local/bin/python3 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
        exec "$candidate" "$SCRIPT" --uninstall "$@"
    fi
done

# No Python any more: remove the files by hand.
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
rm -f "$DATA/krunner/dbusplugins/chrome-url-autocomplete.desktop" \
      "$DATA/dbus-1/services/org.kde.chromeurlautocomplete.service"
rm -rf "$DATA/chrome-url-autocomplete" "${XDG_CACHE_HOME:-$HOME/.cache}/chrome-url-autocomplete"
echo "Removed the plugin files."
