#!/bin/sh
# Runs the end-to-end test in a throw-away home folder and a private D-Bus session.
# Needs dbus-run-session (package "dbus" or "dbus-daemon").  Usage: tests/run.sh [python]
set -e
PY="${1:-python3}"
HERE="$(cd "$(dirname "$0")" && pwd)"
TEST_TMP="$(mktemp -d)"
trap 'rm -rf "$TEST_TMP"' EXIT

export TEST_TMP
export HOME="$TEST_TMP/home"
export XDG_CONFIG_HOME="$HOME/.config" XDG_DATA_HOME="$HOME/.local/share" XDG_CACHE_HOME="$HOME/.cache"
export XDG_DATA_DIRS="$TEST_TMP/none" XDG_CONFIG_DIRS="$TEST_TMP/none" XDG_CURRENT_DESKTOP=KDE
export PATH="$TEST_TMP/bin:$PATH"
mkdir -p "$HOME"

dbus-run-session -- "$PY" "$HERE/smoke_test.py"
