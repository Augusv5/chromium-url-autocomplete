#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 shadid
"""
Chromium URL Autocomplete for KRunner.

Type the start of a web address in KRunner and get it completed the way the
browser's address bar does it: "you" -> youtube.com, ranked by how often you
typed and visited a site, how recently, and what you picked before. Reads the
history of Chromium-based browsers. Tested with Google Chrome and Chromium;
Brave, Vivaldi, Microsoft Edge and Opera use the same format but are untested.
Needs only Python 3.8+.

Run with --help for the command-line options.
"""
import configparser
import glob
import json
import math
import os
import re
import shlex
import shutil
import signal
import sqlite3
import struct
import subprocess
import sys
import time
import zlib
from urllib.parse import quote_plus, urlsplit

sys.dont_write_bytecode = True       # keep the install folder clean
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dbuslite  # noqa: E402  (bundled, standard library only)
from dbuslite import Variant  # noqa: E402

VERSION = "2.0.1"
HOMEPAGE = "https://github.com/Augusv5/chromium-url-autocomplete"
ISSUES_URL = HOMEPAGE + "/issues"
PLUGIN_ID = "chromeurlautocomplete"
BUS_NAME = "org.kde.chromeurlautocomplete"
OBJ_PATH = "/runner"
IFACE = "org.kde.krunner1"
APP_NAME = "chrome-url-autocomplete"

HOME = os.path.expanduser("~")
CONFIG_HOME = os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")
DATA_HOME = os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local", "share")
CACHE_HOME = os.environ.get("XDG_CACHE_HOME") or os.path.join(HOME, ".cache")

APP_DIR = os.path.join(DATA_HOME, APP_NAME)
CACHE_DIR = os.path.join(CACHE_HOME, APP_NAME)
CONFIG_FILE = os.path.join(CONFIG_HOME, APP_NAME + ".conf")
PLUGIN_FILE = os.path.join(DATA_HOME, "krunner", "dbusplugins", APP_NAME + ".desktop")
SERVICE_FILE = os.path.join(DATA_HOME, "dbus-1", "services", BUS_NAME + ".service")
INLINE_FILE = os.path.join(APP_DIR, "inline-sites.txt")      # sites we put into KRunner's history
CHANGES_FILE = os.path.join(APP_DIR, "settings-changed.json")  # what install changed, to undo it
KRUNNER_RC = os.path.join(CONFIG_HOME, "krunnerrc")
KRUNNER_STATE = os.path.join(DATA_HOME, "krunnerstaterc")

# Version 1 (the single-file installer) used these names.
OLD_PLUGIN_ID = "chromehistory"
OLD_BUS_NAME = "org.kde.chromehistory"
OLD_FILES = [os.path.join(DATA_HOME, "krunner", "dbusplugins", "chrome-history.desktop"),
             os.path.join(DATA_HOME, "dbus-1", "services", OLD_BUS_NAME + ".service")]
OLD_DIRS = [os.path.join(DATA_HOME, "chrome-krunner"), os.path.join(CACHE_HOME, "chrome-krunner")]
OLD_INLINE_FILE = os.path.join(DATA_HOME, "chrome-krunner", "injected-sites.txt")

DEBUG = bool(os.environ.get("CHROME_URL_AUTOCOMPLETE_DEBUG"))
WEBKIT_EPOCH_OFFSET = 11644473600          # seconds from 1601-01-01 to 1970-01-01
MIN_CHARS = 2
RECHECK_SECS = 15


def log(*args):
    if DEBUG:
        print("[%s]" % APP_NAME, *args, file=sys.stderr, flush=True)


# ============================================================== settings
DEFAULT_CONFIG = """\
# Settings for Chromium URL Autocomplete (KRunner plugin).
# Changes are picked up the next time you open KRunner.

[General]
# Which browser's history to use:
#   auto (your default browser if it's Chromium-based, otherwise the one you used last),
#   chrome, chrome-beta, chrome-dev, chromium, ungoogled-chromium, brave, vivaldi, edge, opera
browser = auto

# Only use one browser profile, by folder name (e.g. Default, "Profile 1"). Empty = all profiles.
profile =

# How many address suggestions to show.
results = 5

# Grey inline completion ("you" + "tube.com" in the search box). This works by keeping
# your most used sites in KRunner's own search history. true or false.
inline_completion = true

# How many of your top sites to offer for inline completion.
inline_sites = 150

# Show each site's own icon (favicon) instead of the browser icon. true or false.
favicons = true

# Add a "search the web" line below the suggestions. Empty = off. Example:
#   search_url = https://www.google.com/search?q={}
search_url =

# Unusual setup? Point to the browser's config folder (the one with "Local State" in it)
# and the command that opens it. Leave empty to detect automatically.
browser_dir =
browser_command =

# Quit the background process after this many idle minutes (0 = keep it running).
# KRunner starts it again automatically when you search.
idle_exit_minutes = 0
"""

_DEFAULTS = {"browser": "auto", "profile": "", "results": "5", "inline_completion": "true",
             "inline_sites": "150", "favicons": "true", "search_url": "", "browser_dir": "",
             "browser_command": "", "idle_exit_minutes": "0"}


class Settings:
    def __init__(self):
        self.mtime = None
        self.load()

    def load(self):
        cp = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=("#",))
        try:
            cp.read(CONFIG_FILE, encoding="utf-8")
            self.mtime = os.stat(CONFIG_FILE).st_mtime_ns
        except (OSError, configparser.Error) as e:
            log("settings not read:", e)
            self.mtime = None
        g = cp["General"] if cp.has_section("General") else {}

        def get(k):
            v = g.get(k, _DEFAULTS[k]) if g else _DEFAULTS[k]
            return (v or "").strip().strip('"')

        def get_bool(k):
            return get(k).lower() not in ("false", "no", "off", "0")

        def get_int(k, lo, hi):
            try:
                return max(lo, min(hi, int(get(k))))
            except ValueError:
                return int(_DEFAULTS[k])

        self.browser = get("browser").lower() or "auto"
        self.profile = get("profile")
        self.results = get_int("results", 1, 20)
        self.inline = get_bool("inline_completion")
        self.inline_sites = get_int("inline_sites", 10, 500)
        self.favicons = get_bool("favicons")
        self.search_url = get("search_url")
        self.browser_dir = os.path.expanduser(get("browser_dir"))
        self.browser_command = get("browser_command")
        self.idle_exit = get_int("idle_exit_minutes", 0, 24 * 60)

    def changed(self):
        try:
            m = os.stat(CONFIG_FILE).st_mtime_ns
        except OSError:
            m = None
        return m != self.mtime


# ============================================================== browsers
# packaging: (kind, config dir relative to $HOME, flatpak/snap id)
BROWSERS = [
    {"id": "chrome", "name": "Google Chrome", "short": "Chrome", "private": "--incognito",
     "launchers": ["google-chrome-stable", "google-chrome", "/opt/google/chrome/google-chrome"], "icon": "google-chrome",
     "desktop": ["google-chrome.desktop", "google-chrome-stable.desktop"],
     "packages": [("native", ".config/google-chrome", None),
                  ("flatpak", ".var/app/com.google.Chrome/config/google-chrome", "com.google.Chrome")]},
    {"id": "chrome-beta", "name": "Google Chrome Beta", "short": "Chrome Beta", "private": "--incognito",
     "launchers": ["google-chrome-beta", "/opt/google/chrome-beta/google-chrome-beta"], "icon": "google-chrome-beta", "desktop": ["google-chrome-beta.desktop"],
     "packages": [("native", ".config/google-chrome-beta", None)]},
    {"id": "chrome-dev", "name": "Google Chrome Dev", "short": "Chrome Dev", "private": "--incognito",
     "launchers": ["google-chrome-unstable", "/opt/google/chrome-unstable/google-chrome-unstable"],
     "icon": "google-chrome-unstable",
     "desktop": ["google-chrome-unstable.desktop"],
     "packages": [("native", ".config/google-chrome-unstable", None),
                  ("flatpak", ".var/app/com.google.ChromeDev/config/google-chrome-unstable", "com.google.ChromeDev")]},
    {"id": "chromium", "name": "Chromium", "short": "Chromium", "private": "--incognito",
     "launchers": ["chromium", "chromium-browser"], "icon": "chromium",
     "desktop": ["chromium.desktop", "chromium-browser.desktop", "chromium_chromium.desktop"],
     "packages": [("native", ".config/chromium", None),
                  ("flatpak", ".var/app/org.chromium.Chromium/config/chromium", "org.chromium.Chromium"),
                  ("snap", "snap/chromium/common/chromium", "chromium")]},
    {"id": "ungoogled-chromium", "name": "Ungoogled Chromium", "short": "Chromium", "private": "--incognito",
     "launchers": ["ungoogled-chromium"], "icon": "chromium", "desktop": ["ungoogled-chromium.desktop"],
     "packages": [("flatpak", ".var/app/io.github.ungoogled_software.ungoogled_chromium/config/chromium",
                   "io.github.ungoogled_software.ungoogled_chromium")]},
    {"id": "brave", "name": "Brave", "short": "Brave", "private": "--incognito",
     "launchers": ["brave-browser", "brave", "brave-browser-stable", "/opt/brave.com/brave/brave-browser"],
     "icon": "brave-browser",
     "desktop": ["brave-browser.desktop", "brave.desktop", "brave_brave.desktop"],
     "packages": [("native", ".config/BraveSoftware/Brave-Browser", None),
                  ("flatpak", ".var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser", "com.brave.Browser"),
                  ("snap", "snap/brave/current/.config/BraveSoftware/Brave-Browser", "brave")]},
    {"id": "vivaldi", "name": "Vivaldi", "short": "Vivaldi", "private": "--incognito",
     "launchers": ["vivaldi-stable", "vivaldi", "/opt/vivaldi/vivaldi"], "icon": "vivaldi",
     "desktop": ["vivaldi-stable.desktop", "vivaldi.desktop"],
     "packages": [("native", ".config/vivaldi", None),
                  ("flatpak", ".var/app/com.vivaldi.Vivaldi/config/vivaldi", "com.vivaldi.Vivaldi")]},
    {"id": "edge", "name": "Microsoft Edge", "short": "Edge", "private": "--inprivate",
     "launchers": ["microsoft-edge-stable", "microsoft-edge", "/opt/microsoft/msedge/microsoft-edge"],
     "icon": "microsoft-edge",
     "desktop": ["microsoft-edge.desktop", "microsoft-edge-stable.desktop"],
     "packages": [("native", ".config/microsoft-edge", None),
                  ("flatpak", ".var/app/com.microsoft.Edge/config/microsoft-edge", "com.microsoft.Edge")]},
    {"id": "opera", "name": "Opera", "short": "Opera", "private": "--private",
     "launchers": ["opera"], "icon": "opera", "desktop": ["opera.desktop", "opera_opera.desktop"],
     "packages": [("native", ".config/opera", None),
                  ("flatpak", ".var/app/com.opera.Opera/config/opera", "com.opera.Opera"),
                  ("snap", "snap/opera/current/.config/opera", "opera")]},
]


class Install:
    """One browser in one packaging format (e.g. Chrome as Flatpak) found on this computer."""

    def __init__(self, browser, kind, root, app_id):
        self.browser = browser
        self.kind = kind
        self.root = root
        self.app_id = app_id

    @property
    def label(self):
        return "%s (%s)" % (self.browser["name"], self.kind)

    @property
    def icon(self):
        return self.app_id if self.kind == "flatpak" else self.browser["icon"]

    def history_files(self):
        files = glob.glob(os.path.join(glob.escape(self.root), "*", "History"))
        if os.path.isfile(os.path.join(self.root, "History")):   # Opera keeps one profile at the top
            files.append(os.path.join(self.root, "History"))
        return [f for f in files if os.path.basename(os.path.dirname(f)) not in ("System Profile", "Guest Profile")]

    def last_used(self):
        return max((os.stat(f).st_mtime for f in self.history_files() if os.path.exists(f)), default=0)

    def command(self, override=""):
        if override:
            return shlex.split(override)
        if self.kind == "flatpak":
            flatpak = find_program("flatpak")
            if flatpak:
                return [flatpak, "run", self.app_id]
        if self.kind == "snap":
            for c in [self.app_id] + self.browser["launchers"]:
                path = find_program(c, ["/snap/bin"])
                if path:
                    return [path]
        for c in self.browser["launchers"]:
            path = find_program(c)
            if path:
                return [path]
        return []


def find_program(name, extra_dirs=()):
    """Like shutil.which, but also looks in the usual places in case KRunner gave us a short $PATH."""
    if os.path.isabs(name):
        return name if os.access(name, os.X_OK) else None
    dirs = list(extra_dirs) + ["/usr/local/bin", "/usr/bin", "/bin", "/snap/bin",
                               os.path.join(HOME, ".local", "bin")]
    path = os.environ.get("PATH", "") + os.pathsep + os.pathsep.join(dirs)
    return shutil.which(name, path=path)


def find_installs():
    found = []
    for b in BROWSERS:
        for kind, rel, app_id in b["packages"]:
            inst = Install(b, kind, os.path.join(HOME, rel), app_id)
            if inst.history_files():
                found.append(inst)
    return found


def default_browser_desktop_id():
    """The desktop file of the default web browser, from the mimeapps.list files (XDG spec)."""
    desktops = [d.lower() for d in os.environ.get("XDG_CURRENT_DESKTOP", "KDE").split(":") if d]
    config_dirs = [CONFIG_HOME] + (os.environ.get("XDG_CONFIG_DIRS") or "/etc/xdg").split(":")
    data_dirs = [DATA_HOME] + (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    files = []
    for d in config_dirs:
        files += [os.path.join(d, x + "-mimeapps.list") for x in desktops] + [os.path.join(d, "mimeapps.list")]
    for d in data_dirs:
        files += [os.path.join(d, "applications", x + "-mimeapps.list") for x in desktops]
        files.append(os.path.join(d, "applications", "mimeapps.list"))
    for mime in ("x-scheme-handler/https", "x-scheme-handler/http", "text/html"):
        for f in files:
            try:
                cp = configparser.ConfigParser(interpolation=None, strict=False)
                cp.optionxform = str
                cp.read(f, encoding="utf-8")
                if cp.has_option("Default Applications", mime):
                    first = cp.get("Default Applications", mime).split(";")[0].strip()
                    if first:
                        return first
            except (configparser.Error, UnicodeDecodeError):
                continue
    return ""


def _install_for_desktop_id(desktop_id, installs):
    d = desktop_id.lower()
    for inst in installs:
        if inst.kind == "flatpak" and d == (inst.app_id or "").lower() + ".desktop":
            return inst
    for inst in installs:
        if d in [x.lower() for x in inst.browser["desktop"]]:
            if inst.kind == "snap" and "_" not in d:
                continue
            return inst
    # a known browser, but not in the format we found first: same browser, any format
    for inst in installs:
        if d in [x.lower() for x in inst.browser["desktop"]]:
            return inst
    return None


def choose_install(settings, installs=None):
    """Returns (Install or None, how it was chosen)."""
    if settings.browser_dir:
        root = settings.browser_dir
        b = next((x for x in BROWSERS if x["id"] == settings.browser), BROWSERS[0])
        inst = Install(b, "custom", root, None)
        return (inst if inst.history_files() else None), "browser_dir setting"
    installs = find_installs() if installs is None else installs
    if settings.browser and settings.browser != "auto":
        mine = [i for i in installs if i.browser["id"] == settings.browser]
        if mine:
            return max(mine, key=lambda i: i.last_used()), "browser setting"
        return None, "browser setting (%s not found)" % settings.browser
    if not installs:
        return None, "nothing found"
    desktop_id = default_browser_desktop_id()
    inst = _install_for_desktop_id(desktop_id, installs) if desktop_id else None
    if inst:
        same = [i for i in installs if i.browser is inst.browser]
        return max(same, key=lambda i: i.last_used()), "default browser (%s)" % desktop_id
    return max(installs, key=lambda i: i.last_used()), "most recently used"


def profile_names(root):
    try:
        with open(os.path.join(root, "Local State"), encoding="utf-8") as f:
            cache = json.load(f).get("profile", {}).get("info_cache", {})
        return {k: (v.get("name") or k) for k, v in cache.items()}
    except (OSError, ValueError, AttributeError):
        return {}


# ============================================================== reading the browser's databases
def webkit_age_days(ts, now):
    if not ts:
        return 3650.0
    return max(0.0, now - (ts / 1e6 - WEBKIT_EPOCH_OFFSET)) / 86400


def like_escape(s):
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def strip_url(url):
    """'https://www.example.com/a/' -> 'example.com/a'"""
    u = re.sub(r"^[a-z][a-z0-9+.-]*://", "", url, flags=re.I)
    u = re.sub(r"^www\.", "", u, flags=re.I)
    return u.rstrip("/")


class CachedDB:
    """A private copy of one of the browser's SQLite files (the browser keeps the original locked)."""

    def __init__(self, src):
        self.src = src
        name = re.sub(r"[^A-Za-z0-9]+", "_", os.path.relpath(src, HOME)).strip("_")
        self.dst = os.path.join(CACHE_DIR, name + ".sqlite")
        self.sig = None
        self.conn = None
        self.checked = 0.0

    def _signature(self):
        sig = []
        for p in (self.src, self.src + "-wal", self.src + "-journal"):
            try:
                st = os.stat(p)
                sig.append((st.st_mtime_ns, st.st_size))
            except OSError:
                sig.append(None)
        return tuple(sig)

    def invalidate(self):
        self.checked = 0.0

    def close(self):
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    def get(self):
        now = time.monotonic()
        if self.conn is not None and now - self.checked < RECHECK_SECS:
            return self.conn
        self.checked = now
        if not os.path.exists(self.src):
            return self.conn
        sig = self._signature()
        if self.conn is not None and sig == self.sig:
            return self.conn
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = self.dst + ".tmp"
        try:
            for suffix in ("", "-wal", "-shm", "-journal"):
                if os.path.exists(tmp + suffix):
                    os.remove(tmp + suffix)
            shutil.copyfile(self.src, tmp)
            if os.path.exists(self.src + "-wal"):
                shutil.copyfile(self.src + "-wal", tmp + "-wal")
            c = sqlite3.connect(tmp)
            c.execute("PRAGMA journal_mode=DELETE")   # folds a WAL file into the copy
            c.execute("SELECT name FROM sqlite_master LIMIT 1").fetchall()
            c.close()
        except (OSError, sqlite3.Error) as e:
            log("could not copy", self.src, "-", e)
            return self.conn                          # keep the last good copy
        self.close()
        os.replace(tmp, self.dst)
        self.conn = sqlite3.connect(self.dst, check_same_thread=False)
        self.sig = sig
        log("refreshed", self.src)
        return self.conn


class Profile:
    def __init__(self, history_path, display_name):
        d = os.path.dirname(history_path)
        self.dir = os.path.basename(d)
        self.top_level = False
        self.name = display_name
        self.history = CachedDB(history_path)
        self.shortcuts = CachedDB(os.path.join(d, "Shortcuts"))
        self.favicons = CachedDB(os.path.join(d, "Favicons"))

    def dbs(self):
        return (self.history, self.shortcuts, self.favicons)


# ============================================================== favicons
def _png_to_rgba(data, max_size=64):
    """Decode a PNG into (width, height, RGBA bytes). Returns None for formats we don't handle."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos, idat, palette, trns = 8, [], None, None
    w = h = depth = ctype = interlace = None
    while pos + 8 <= len(data):
        length, = struct.unpack(">I", data[pos:pos + 4])
        kind = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            w, h, depth, ctype, _c, _f, interlace = struct.unpack(">IIBBBBB", chunk)
        elif kind == b"PLTE":
            palette = chunk
        elif kind == b"tRNS":
            trns = chunk
        elif kind == b"IDAT":
            idat.append(chunk)
        elif kind == b"IEND":
            break
    if not w or interlace or ctype not in (0, 2, 3, 4, 6) or w > 512 or h > 512:
        return None
    if depth not in (1, 2, 4, 8, 16) or (depth < 8 and ctype not in (0, 3)) or (depth == 16 and ctype == 3):
        return None
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    bits_pp = channels * depth
    stride = (w * bits_pp + 7) // 8
    bpp = max(1, bits_pp // 8)
    try:
        raw = zlib.decompress(b"".join(idat))
    except zlib.error:
        return None
    if len(raw) < h * (stride + 1):
        return None
    rows, prev = [], bytearray(stride)
    for y in range(h):
        ft = raw[y * (stride + 1)]
        line = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        if ft == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 255
        elif ft == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 255
        elif ft == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 255
        elif ft == 4:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 255
        elif ft != 0:
            return None
        rows.append(line)
        prev = line
    out = bytearray(w * h * 4)
    o = 0
    for line in rows:
        if depth < 8:
            per_byte, mask = 8 // depth, (1 << depth) - 1
            vals = [(line[x // per_byte] >> (8 - depth * (x % per_byte + 1))) & mask for x in range(w)]
        elif depth == 16:
            vals = line[0::2]
        else:
            vals = line
        for x in range(w):
            if ctype == 3:
                idx = vals[x]
                if palette is None or 3 * idx + 2 >= len(palette):
                    return None
                r, g, b = palette[3 * idx:3 * idx + 3]
                a = trns[idx] if trns and idx < len(trns) else 255
            elif ctype == 0:
                v = vals[x]
                if depth < 8:
                    v = v * 255 // ((1 << depth) - 1)
                r = g = b = v
                a = 255
            elif ctype == 4:
                r = g = b = vals[2 * x]
                a = vals[2 * x + 1]
            elif ctype == 2:
                r, g, b = vals[3 * x:3 * x + 3]
                a = 255
            else:
                r, g, b, a = vals[4 * x:4 * x + 4]
            out[o:o + 4] = bytes((r, g, b, a))
            o += 4
    if w > max_size or h > max_size:                  # shrink big touch icons (nearest neighbour)
        nw, nh = min(w, max_size), min(h, max_size)
        small = bytearray(nw * nh * 4)
        for y in range(nh):
            sy = y * h // nh
            for x in range(nw):
                sx = x * w // nw
                s = (sy * w + sx) * 4
                small[(y * nw + x) * 4:(y * nw + x) * 4 + 4] = out[s:s + 4]
        return nw, nh, bytes(small)
    return w, h, bytes(out)


# ============================================================== search engine
class Engine:
    def __init__(self, settings):
        self.settings = settings
        self.install = None
        self.chosen_by = ""
        self.profiles = []
        self._all_profiles = []
        self.detected_at = 0.0
        self._icons = {}
        self.detect()

    def detect(self):
        inst, how = choose_install(self.settings)
        self.detected_at = time.monotonic()
        if (inst is not None and self.install is not None and inst.root == self.install.root
                and sorted(inst.history_files()) == sorted(p.history.src for p in self._all_profiles)):
            self.install, self.chosen_by = inst, how
            return
        for p in self.profiles:
            for db in p.dbs():
                db.close()
        self.install, self.chosen_by, self.profiles, self._icons = inst, how, [], {}
        self._all_profiles = []
        if inst is None:
            log("no browser history found (%s)" % how)
            return
        names = profile_names(inst.root)
        for hist in sorted(inst.history_files()):
            p = Profile(hist, "")
            if os.path.dirname(hist) == inst.root.rstrip("/"):
                p.top_level, p.dir = True, ""
            p.name = names.get(p.dir, p.dir or inst.browser["name"])
            self._all_profiles.append(p)
            if self.settings.profile and self.settings.profile not in (p.dir, p.name):
                continue
            self.profiles.append(p)
        log("using", inst.label, inst.root, "chosen by", how, "profiles:", [p.dir for p in self.profiles])

    def new_session(self):
        """Called when a KRunner search session ends: pick up new history and settings."""
        if self.settings.changed():
            self.settings.load()
            self.detect()
        elif time.monotonic() - self.detected_at > 60 or self.install is None:
            self.detect()
        for p in self.profiles:
            for db in p.dbs():
                db.invalidate()

    def history_signature(self):
        sig = []
        for p in self.profiles:
            try:
                st = os.stat(p.history.src)
                sig.append((st.st_mtime_ns, st.st_size))
            except OSError:
                sig.append(None)
        return tuple(sig)

    # ---- completion
    def search(self, query):
        q = query.strip()
        if len(q) < MIN_CHARS:
            return []
        out = self._complete(q) if " " not in q else []
        if not out and LOOKS_LIKE_ADDRESS.match(q):
            url = q if re.match(r"^[a-z][a-z0-9+.-]*://", q, re.I) else "https://" + q
            out.append({"score": -1, "url": url, "text": strip_url(q), "subtext": "Go to this address",
                        "pdir": "", "top": True})
        if self.settings.search_url and "{}" in self.settings.search_url:
            out.append({"score": -2, "url": self.settings.search_url.replace("{}", quote_plus(q)), "text": q,
                        "subtext": "Search the web", "pdir": "", "top": False, "search": True})
        return out

    def _complete(self, q):
        qs = strip_url(q.lower())
        if not qs:
            return []
        path_mode = "/" in qs
        pat = like_escape(qs) + "%"
        if path_mode:   # paths can have capitals: case-insensitive match (slower, but rare)
            where = ("url LIKE 'https://' || ? ESCAPE '\\' OR url LIKE 'http://' || ? ESCAPE '\\' "
                     "OR url LIKE 'https://www.' || ? ESCAPE '\\' OR url LIKE 'http://www.' || ? ESCAPE '\\'")
            params = (pat, pat, pat, pat)
        else:           # host names are stored in lower case: index range scans, fast even for huge histories
            where, params = [], []
            for scheme in ("https://", "http://", "https://www.", "http://www."):
                lo = scheme + qs
                where.append("(url >= ? AND url < ?)")
                params += [lo, lo[:-1] + chr(ord(lo[-1]) + 1)]
            where, params = " OR ".join(where), tuple(params)
        now = time.time()
        groups = {}
        multi = len(self.profiles) > 1
        for prof in self.profiles:
            conn = prof.history.get()
            if conn is None:
                continue
            try:
                rows = conn.execute(
                    "SELECT url, title, visit_count, typed_count, last_visit_time FROM urls "
                    "WHERE hidden = 0 AND (" + where + ") "
                    "ORDER BY typed_count DESC, visit_count DESC LIMIT 3000", params).fetchall()
            except sqlite3.Error as e:
                log("history query failed:", e)
                continue
            for url, title, visits, typed, last in rows:
                s = strip_url(url)
                if not s.lower().startswith(qs):
                    continue
                parts = urlsplit(url)
                is_root = parts.path in ("", "/") and not parts.query
                key = s.lower() if path_mode else s.split("/", 1)[0].lower()
                g = groups.setdefault(key, {"typed": 0, "visits": 0, "last": 0, "url": None, "root": False,
                                            "title": "", "best": -1, "prof": prof, "boost": 0.0})
                g["typed"] += typed or 0
                g["visits"] += visits or 0
                g["last"] = max(g["last"], last or 0)
                weight = 3 * (typed or 0) + (visits or 0)
                if path_mode or is_root:
                    better = (not g["root"]) or (url.startswith("https://") and not g["url"].startswith("https://"))
                    if g["url"] is None or better:
                        g["url"], g["root"], g["prof"] = url, True, prof
                        g["title"] = title or g["title"]
                if weight > g["best"]:
                    g["best"] = weight
                    if not g["root"]:
                        g["prof"] = prof
                    if not g["root"] or not g["title"]:
                        g["title"] = title or g["title"]
            sc = prof.shortcuts.get()          # what you picked in the address bar after typing this text
            if sc is None:
                continue
            try:
                for url, hits, last in sc.execute(
                        "SELECT url, number_of_hits, last_access_time FROM omni_box_shortcuts "
                        "WHERE text LIKE ? ESCAPE '\\'", (like_escape(q.lower()) + "%",)):
                    if not url.startswith(("http://", "https://")):
                        continue
                    sp = urlsplit(url)
                    if "/search" in sp.path or "q=" in sp.query:
                        continue               # a search you ran, not a site
                    s = strip_url(url)
                    key = s.lower() if (path_mode or not s.lower().startswith(qs)) else s.split("/", 1)[0].lower()
                    if key not in groups:
                        row = conn.execute("SELECT title FROM urls WHERE url = ? LIMIT 1", (url,)).fetchone()
                        groups[key] = {"typed": 0, "visits": 0, "last": last or 0, "url": url, "root": True,
                                       "title": (row[0] if row else "") or "", "best": 0, "prof": prof, "boost": 0.0}
                    g = groups[key]
                    g["boost"] = max(g["boost"], 5.0 * math.log1p(hits or 0) * math.exp(-webkit_age_days(last, now) / 60))
            except sqlite3.Error as e:
                log("shortcuts query failed:", e)
        results = []
        for key, g in groups.items():
            score = 3.0 * math.log1p(g["typed"]) + math.log1p(g["visits"])
            score += 2.0 * math.exp(-webkit_age_days(g["last"], now) / 30) + g["boost"]
            score -= len(key) / 40.0
            url = g["url"] or "https://" + key + "/"
            sub = g["title"] or url
            if multi and g["prof"].name:
                sub += "  ·  " + g["prof"].name
            results.append({"score": score, "url": url, "text": key, "subtext": sub,
                            "pdir": g["prof"].dir, "top": False, "prof": g["prof"], "host_mode": not path_mode})
        results.sort(key=lambda r: r["score"], reverse=True)
        results = results[:self.settings.results]
        if results:
            results[0]["top"] = True
        return results

    def top_sites(self, n):
        now = time.time()
        agg = {}
        for prof in self.profiles:
            conn = prof.history.get()
            if conn is None:
                continue
            try:
                rows = conn.execute(
                    "SELECT url, visit_count, typed_count, last_visit_time FROM urls WHERE hidden = 0 "
                    "AND (url LIKE 'https://%' OR url LIKE 'http://%') "
                    "ORDER BY typed_count DESC, visit_count DESC LIMIT 50000").fetchall()
            except sqlite3.Error as e:
                log("history query failed:", e)
                continue
            for url, visits, typed, last in rows:
                host = strip_url(url).split("/", 1)[0].lower()
                if not host or any(c in host for c in ",=\\[]\n\r\t ") or host.startswith(("localhost", "127.")):
                    continue
                a = agg.setdefault(host, [0, 0, 0])
                a[0] += typed or 0
                a[1] += visits or 0
                a[2] = max(a[2], last or 0)
        scored = []
        for host, (typed, visits, last) in agg.items():
            score = 3.0 * math.log1p(typed) + math.log1p(visits) + 2.0 * math.exp(-webkit_age_days(last, now) / 30)
            scored.append((score - len(host) / 40.0, host))
        scored.sort(reverse=True)
        return [h for _, h in scored[:n]]

    # ---- favicons
    def icon_for(self, result):
        prof, url = result.get("prof"), result["url"]
        if prof is None or not self.settings.favicons:
            return None
        key = (prof.dir, result["text"])
        if key in self._icons:
            return self._icons[key]
        conn = prof.favicons.get()
        img = None
        if conn is not None:
            q = ("SELECT b.image_data FROM icon_mapping m JOIN favicon_bitmaps b ON b.icon_id = m.icon_id "
                 "LEFT JOIN favicons f ON f.id = m.icon_id WHERE {} AND b.image_data IS NOT NULL "
                 "ORDER BY (IFNULL(f.icon_type, 1) = 1) DESC, (b.width BETWEEN 16 AND 64) DESC, "
                 "ABS(b.width - 32) LIMIT 1")
            try:
                row = conn.execute(q.format("m.page_url = ?"), (url,)).fetchone()
                if row is None and result.get("host_mode"):
                    host = result["text"]
                    pats = tuple(p % like_escape(host) for p in
                                 ("https://%s/%%", "https://www.%s/%%", "http://%s/%%", "http://www.%s/%%"))
                    row = conn.execute(q.format("(m.page_url LIKE ? ESCAPE '\\' OR m.page_url LIKE ? ESCAPE '\\' "
                                                "OR m.page_url LIKE ? ESCAPE '\\' OR m.page_url LIKE ? ESCAPE '\\')"),
                                       pats).fetchone()
                if row and row[0]:
                    decoded = _png_to_rgba(bytes(row[0]))
                    if decoded:
                        w, h, rgba = decoded
                        img = (w, h, w * 4, True, 8, 4, rgba)
            except (sqlite3.Error, struct.error, IndexError, ValueError) as e:
                log("favicon lookup failed:", e)
        if len(self._icons) > 500:
            self._icons.clear()
        self._icons[key] = img
        return img

    # ---- opening
    def open(self, url, profile_dir, private=False, token=None):
        inst = self.install
        cmd = inst.command(self.settings.browser_command) if inst else []
        if cmd:
            if profile_dir and len(self.profiles) > 1:
                cmd.append("--profile-directory=" + profile_dir)
            if private:
                cmd.append(inst.browser["private"])
            cmd.append(url)
        else:
            opener = find_program("xdg-open") or find_program("kde-open") or find_program("gio")
            if not opener:
                log("no way to open", url)
                return
            cmd = [opener, "open", url] if opener.endswith("gio") else [opener, url]
        env = dict(os.environ)
        if token:
            env["XDG_ACTIVATION_TOKEN"] = token
        log("running", cmd)
        subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)


LOOKS_LIKE_ADDRESS = re.compile(r"^([a-z][a-z0-9+.-]*://)?[\w-]+(\.[\w-]+)*\.[a-z]{2,}(:\d+)?(/\S*)?$", re.I)


# ============================================================== KDE config files
def kconfig_read(path, groups, key, default=None):
    header = "".join("[%s]" % g for g in groups)
    try:
        with open(path, encoding="utf-8") as f:
            cur = None
            for line in f:
                line = line.rstrip("\n")
                if line.startswith("["):
                    cur = line.strip()
                elif cur == header and "=" in line:
                    k, v = line.split("=", 1)
                    if k.strip() == key:
                        return v
    except OSError:
        pass
    return default


def kconfig_write(path, groups, key, value):
    """Set one key in a KDE config file, leaving the rest of the file untouched."""
    header = "".join("[%s]" % g for g in groups)
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().split("\n")
    except FileNotFoundError:
        lines = []
    start = next((i for i, l in enumerate(lines) if l.strip() == header), None)
    if start is None:
        while lines and lines[-1] == "":
            lines.pop()
        if lines:
            lines.append("")
        lines += [header, "%s=%s" % (key, value), ""]
    else:
        end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("[")), len(lines))
        for i in range(start + 1, end):
            if "=" in lines[i] and lines[i].split("=", 1)[0].strip() == key:
                if value is None:
                    del lines[i]
                    end -= 1
                    if not any(l.strip() for l in lines[start + 1:end]):   # group is empty now
                        del lines[start:end]
                        if start > 0 and start - 1 < len(lines) and lines[start - 1] == "":
                            del lines[start - 1]
                else:
                    lines[i] = "%s=%s" % (key, value)
                break
        else:
            if value is not None:
                last = end
                while last > start + 1 and lines[last - 1] == "":
                    last -= 1
                lines.insert(last, "%s=%s" % (key, value))
    text = "\n".join(lines).rstrip("\n")
    _atomic_write(path, text + "\n" if text else "")


def _atomic_write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + "." + APP_NAME + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    try:
        shutil.copymode(path, tmp)
    except OSError:
        pass
    os.replace(tmp, path)


def kconfig_notify(bus, filename, groups, keys):
    """Send the signal KConfig sends after a change, so running KDE apps re-read the file."""
    if bus is None:
        return
    try:
        bus.emit("/" + re.sub(r"[^A-Za-z0-9_/]", "_", filename), "org.kde.kconfig.notify", "ConfigChanged",
                 "a{saay}", ({"\x1d".join(groups): [k.encode() for k in keys]},))
    except (OSError, dbuslite.DBusError) as e:
        log("notify failed:", e)


# ============================================================== inline (grey) completion
def _split_kconfig_list(raw):
    items, cur, i = [], [], 0
    while i < len(raw):
        c = raw[i]
        if c == "\\" and i + 1 < len(raw):
            cur.append(raw[i:i + 2])
            i += 2
            continue
        if c == ",":
            items.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    items.append("".join(cur))
    return [x for x in items if x != ""]


def _unescape(item):
    return re.sub(r"\\(.)", lambda m: {"s": " ", "t": "\t", "n": "\n"}.get(m.group(1), m.group(1)), item)


def activity_ids(bus):
    """KRunner keeps one search history per Plasma activity, named by the activity's id."""
    ids = []
    if bus is not None:
        try:
            iface = ("org.kde.ActivityManager", "/ActivityManager/Activities", "org.kde.ActivityManager.Activities")
            cur = bus.call(*iface, "CurrentActivity", timeout=2)[0]
            ids = [cur] + [a for a in bus.call(*iface, "ListActivities", timeout=2)[0] if a != cur]
        except (dbuslite.DBusError, OSError, IndexError) as e:
            log("activity manager not reachable:", e)
    if not ids:
        cur = kconfig_read(os.path.join(CONFIG_HOME, "kactivitymanagerdrc"), ["main"], "currentActivity")
        if cur:
            ids.append(cur.strip())
        try:
            with open(os.path.join(CONFIG_HOME, "kactivitymanagerdrc"), encoding="utf-8") as f:
                group = None
                for line in f:
                    line = line.strip()
                    if line.startswith("["):
                        group = line
                    elif group == "[activities]" and "=" in line:
                        ids.append(line.split("=", 1)[0].strip())
        except OSError:
            pass
    out = []
    for i in ids:
        if re.fullmatch(r"[0-9a-fA-F-]{36}", i or "") and i not in out:
            out.append(i)
    return out


def _previous_inline_sites():
    prev = set()
    for path in (INLINE_FILE, OLD_INLINE_FILE):
        try:
            with open(path, encoding="utf-8") as f:
                prev |= set(f.read().split())
        except OSError:
            pass
    return prev


def update_krunner_history(sites, bus=None):
    """Keep `sites` in KRunner's search history so KRunner offers them as inline completion.

    Entries you typed yourself stay first, except ones that are only the start of a site
    ("you" for youtube.com), which go after the sites. Sites added earlier are replaced.
    Returns True if the file changed."""
    previous = _previous_inline_sites()
    if os.path.exists(KRUNNER_STATE + ".lock"):
        log("krunnerstaterc is locked, trying again later")
        return False
    try:
        with open(KRUNNER_STATE, encoding="utf-8") as f:
            old_text = f.read()
    except FileNotFoundError:
        old_text = ""
    lines = old_text.split("\n") if old_text else []
    lower_sites = [h.lower() for h in sites]

    def merged(raw):
        genuine = [x for x in _split_kconfig_list(raw) if x not in previous]
        keep, prefixes = [], []
        for g in genuine:
            gl = _unescape(g).lower()
            (prefixes if any(h.startswith(gl) for h in lower_sites) else keep).append(g)
        out, seen = [], set()
        for x in keep[:30] + list(sites) + prefixes:
            if x.lower() not in seen:
                seen.add(x.lower())
                out.append(x)
        return ",".join(out)

    header = "[PlasmaRunnerManager][History]"
    wanted = activity_ids(bus) + ["default"]
    start = next((i for i, l in enumerate(lines) if l.strip() == header), None)
    if start is None:
        if not sites:
            return False
        while lines and lines[-1] == "":
            lines.pop()
        if lines:
            lines.append("")
        lines += [header] + ["%s=%s" % (k, ",".join(sites)) for k in wanted] + [""]
    else:
        end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("[")), len(lines))
        present = set()
        for i in range(start + 1, end):
            if "=" in lines[i] and not lines[i].lstrip().startswith("#"):
                k, raw = lines[i].split("=", 1)
                present.add(k.strip())
                lines[i] = k + "=" + merged(raw)
        if not sites:      # removing: drop lists that are empty now
            lines[start + 1:end] = [l for l in lines[start + 1:end] if not re.match(r"^[^=#]+=\s*$", l)]
        if sites:
            for k in reversed([k for k in wanted if k not in present]):
                lines.insert(start + 1, k + "=" + merged(""))
    new_text = "\n".join(lines).rstrip("\n") + "\n"
    changed = new_text != old_text
    if changed:
        _atomic_write(KRUNNER_STATE, new_text)
        kconfig_notify(bus, "krunnerstaterc", ["PlasmaRunnerManager", "History"], wanted)
    os.makedirs(APP_DIR, exist_ok=True)
    with open(INLINE_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(sites))
    if os.path.exists(OLD_INLINE_FILE):
        try:
            os.remove(OLD_INLINE_FILE)
        except OSError:
            pass
    return changed


# ============================================================== the KRunner plugin (D-Bus service)
def serve():
    try:
        bus = dbuslite.Connection()
    except (ConnectionError, OSError) as e:
        print("Cannot reach the D-Bus session bus:", e, file=sys.stderr)
        return 1
    if bus.request_name(BUS_NAME) != 1:
        log("another copy is already running")
        return 0
    settings = Settings()
    engine = Engine(settings)
    state = {"token": None, "in_session": False, "inline_sig": None, "inline_timer": None,
             "idle_timer": None, "last_match": 0.0}

    def refresh_inline():
        state["inline_timer"] = None
        try:
            if settings.inline and engine.profiles:
                update_krunner_history(engine.top_sites(settings.inline_sites), bus)
                state["inline_sig"] = engine.history_signature()
            elif not settings.inline and _previous_inline_sites():
                update_krunner_history([], bus)
        except Exception as e:  # never let this take the plugin down
            log("inline completion update failed:", e)

    def schedule_inline(delay):
        if state["inline_timer"] is not None:
            bus.cancel_timer(state["inline_timer"])
        state["inline_timer"] = bus.add_timer(delay, refresh_inline)

    def touch():
        if settings.idle_exit:
            if state["idle_timer"] is not None:
                bus.cancel_timer(state["idle_timer"])
            state["idle_timer"] = bus.add_timer(settings.idle_exit * 60, bus.stop)

    def match(query):
        touch()
        now = time.monotonic()
        if now - state["last_match"] > 10:      # in case KRunner didn't tell us the last session ended
            state["in_session"] = False
        state["last_match"] = now
        if not state["in_session"]:
            state["in_session"] = True
            # you may have visited new sites since last time: update the grey suggestions now
            if engine.history_signature() != state["inline_sig"]:
                engine.new_session()
                if settings.inline:
                    schedule_inline(0.2)
        out = []
        try:
            results = engine.search(query)
        except Exception as e:
            log("search failed:", e)
            return out
        n = len(results)
        for i, r in enumerate(results):
            category_relevance = 100 if r["top"] else (30 if r.get("search") else 70)
            props = {
                "subtext": Variant("s", r["subtext"]),
                "urls": Variant("as", [r["url"]]),
                "category": Variant("s", engine.install.browser["short"] if engine.install else "Web"),
                "actions": Variant("as", [] if r.get("search") else ["private", "copy"]),
            }
            icon = engine.install.icon if engine.install else "internet-web-browser"
            if r.get("search"):
                icon = "search"
            else:
                img = engine.icon_for(r)
                if img:
                    props["icon-data"] = Variant("(iiibiiay)", img)
            out.append((r["pdir"] + "\t" + r["url"], r["text"], icon, category_relevance,
                        max(0.01, 1.0 - i / max(n, 1)), props))
        return out

    def actions():
        return [("private", "Open in a private window", "view-private"),
                ("copy", "Copy address", "edit-copy")]

    def set_token(token):
        state["token"] = token

    def run(match_id, action_id):
        touch()
        pdir, _, url = match_id.partition("\t")
        if action_id == "copy":
            copy_to_clipboard(bus, url)
        else:
            engine.open(url, pdir, private=(action_id == "private"), token=state["token"])
        state["token"] = None

    def teardown():
        state["in_session"] = False
        engine.new_session()
        # KRunner saves its own history right after you run something; update after it.
        schedule_inline(1.5)

    bus.export(OBJ_PATH, IFACE, "Match", "s", "a(sssida{sv})", match)
    bus.export(OBJ_PATH, IFACE, "Actions", "", "a(sss)", actions)
    bus.export(OBJ_PATH, IFACE, "Run", "ss", "", run)
    bus.export(OBJ_PATH, IFACE, "Teardown", "", "", teardown)
    bus.export(OBJ_PATH, IFACE, "SetActivationToken", "s", "", set_token)
    bus.export(OBJ_PATH, "org.kde.chromeurlautocomplete", "Version", "", "s", lambda: VERSION)
    bus.export(OBJ_PATH, "org.kde.chromeurlautocomplete", "Quit", "", "", bus.stop)
    schedule_inline(0.5)
    touch()
    log("ready, version", VERSION)
    bus.run()
    return 0


def copy_to_clipboard(bus, text):
    try:
        bus.call("org.kde.klipper", "/klipper", "org.kde.klipper.klipper", "setClipboardContents", "s", (text,),
                 timeout=2)
        return
    except (dbuslite.DBusError, OSError) as e:
        log("klipper not available:", e)
    for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
        if find_program(cmd[0]):
            try:
                subprocess.run(cmd, input=text.encode(), timeout=3, check=False)
                return
            except (OSError, subprocess.SubprocessError):
                continue


# ============================================================== install / uninstall
DEFAULT_FAVORITES = ["krunner_sessions", "krunner_powerdevil", "krunner_services", "krunner_systemsettings"]

PLUGIN_DESKTOP = """\
[Desktop Entry]
Name=Chromium URL Autocomplete
Comment=Completes web addresses from your Chromium or Chrome history, like the address bar
Icon=internet-web-browser
Type=Service
X-KDE-ServiceTypes=Plasma/Runner
X-KDE-PluginInfo-Name={plugin_id}
X-KDE-PluginInfo-Version={version}
X-KDE-PluginInfo-License=GPL-3.0-or-later
X-KDE-PluginInfo-Website={homepage}
X-KDE-PluginInfo-EnabledByDefault=true
X-Plasma-API=DBus
X-Plasma-DBusRunner-Service={bus_name}
X-Plasma-DBusRunner-Path={path}
X-Plasma-Request-Actions-Once=true
X-Plasma-Runner-Syntaxes=:q:
X-Plasma-Runner-Syntax-Descriptions=Completes :q: to a web address you've visited
"""

FILES_TO_COPY = ["chrome_url_autocomplete.py", "dbuslite.py", "uninstall.sh", "README.md", "LICENSE",
                 "chrome-url-autocomplete.conf.example"]


def say(msg):
    print("\033[1m==>\033[0m " + msg if sys.stdout.isatty() else "==> " + msg, flush=True)


def warn(msg):
    print("\033[33m!!\033[0m  " + msg if sys.stdout.isatty() else "!!  " + msg, flush=True)


def _bus():
    try:
        return dbuslite.Connection()
    except (ConnectionError, OSError) as e:
        warn("No D-Bus session bus (%s). Run this from inside your Plasma session." % e)
        return None


def _stop_service(bus, name):
    if bus is None:
        return
    try:
        if not bus.name_has_owner(name):
            return
        pid = bus.name_pid(name)
        os.kill(pid, signal.SIGTERM)
        for _ in range(30):
            if not bus.name_has_owner(name):
                return
            time.sleep(0.1)
    except (dbuslite.DBusError, OSError, ProcessLookupError) as e:
        log("could not stop", name, e)


def _quit_krunner(bus):
    """Make KRunner restart (it starts again by itself the next time you open it)."""
    if bus is None:
        return
    try:
        if not bus.name_has_owner("org.kde.krunner"):
            return
        bus.call("org.kde.krunner", "/MainApplication", "org.qtproject.Qt.QCoreApplication", "quit", timeout=3)
    except (dbuslite.DBusError, OSError) as e:
        log("krunner quit via D-Bus failed:", e)
        for tool in ("kquitapp6", "kquitapp5"):
            if shutil.which(tool):
                subprocess.run([tool, "krunner"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                break
    for _ in range(40):
        try:
            if not bus.name_has_owner("org.kde.krunner"):
                return
        except (dbuslite.DBusError, OSError):
            return
        time.sleep(0.1)


def _favorites():
    raw = kconfig_read(KRUNNER_RC, ["Plugins", "Favorites"], "plugins")
    if raw is None:
        return list(DEFAULT_FAVORITES)
    return [x for x in _split_kconfig_list(raw)]


def set_placement(bus, placement):
    """placement: first | after-apps | remove"""
    favs = [f for f in _favorites() if f not in (PLUGIN_ID, OLD_PLUGIN_ID)]
    if placement == "first":
        favs.insert(0, PLUGIN_ID)
    elif placement == "after-apps":
        idx = favs.index("krunner_services") + 1 if "krunner_services" in favs else len(favs)
        favs.insert(idx, PLUGIN_ID)
    # going back to exactly KRunner's built-in list: remove the key instead of writing it out
    value = None if (placement == "remove" and favs == DEFAULT_FAVORITES) else ",".join(favs)
    kconfig_write(KRUNNER_RC, ["Plugins", "Favorites"], "plugins", value)
    kconfig_notify(bus, "krunnerrc", ["Plugins", "Favorites"], ["plugins"])


def _browser_history_plugin_active():
    dirs = [DATA_HOME] + (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    present = any(os.path.exists(os.path.join(d, "krunner", "dbusplugins", "plasma-runner-browserhistory.desktop"))
                  for d in dirs)
    enabled = (kconfig_read(KRUNNER_RC, ["Plugins"], "browserhistoryEnabled", "true") or "true").strip() != "false"
    return present and enabled


def _ask(question, options, default):
    """options: list of (key, label). Returns the chosen key."""
    print()
    print(question)
    for n, (_k, label) in enumerate(options, 1):
        print("  %d) %s" % (n, label))
    keys = [k for k, _ in options]
    while True:
        try:
            ans = input("Choose [%d]: " % (keys.index(default) + 1)).strip()
        except EOFError:
            return default
        if not ans:
            return default
        if ans.isdigit() and 1 <= int(ans) <= len(options):
            return keys[int(ans) - 1]
        if ans.lower() in ("y", "yes") and len(options) == 2:
            return keys[0]
        if ans.lower() in ("n", "no") and len(options) == 2:
            return keys[1]


def _load_changes():
    try:
        with open(CHANGES_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_changes(changes):
    os.makedirs(APP_DIR, exist_ok=True)
    with open(CHANGES_FILE, "w", encoding="utf-8") as f:
        json.dump(changes, f, indent=1)


def _migrate_v1(bus):
    old_present = any(os.path.exists(p) for p in OLD_FILES) or any(os.path.isdir(d) for d in OLD_DIRS)
    if not old_present:
        return None
    say("Replacing the earlier version (chrome-history)")
    _stop_service(bus, OLD_BUS_NAME)
    if (kconfig_read(KRUNNER_RC, ["Plugins"], "browserhistoryEnabled", "") or "").strip() == "false":
        changes = _load_changes()          # the old installer turned it off; let uninstall undo that
        changes["hid_browser_history"] = True
        _save_changes(changes)
    placement = None
    favs = _favorites()
    if OLD_PLUGIN_ID in favs:
        i = favs.index(OLD_PLUGIN_ID)
        placement = "first" if i == 0 else "after-apps"
    for p in OLD_FILES:
        if os.path.exists(p):
            os.remove(p)
    if os.path.exists(OLD_INLINE_FILE):               # keep the list so those entries get replaced cleanly
        os.makedirs(APP_DIR, exist_ok=True)
        prev = _previous_inline_sites()
        with open(INLINE_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(sorted(prev)))
        os.remove(OLD_INLINE_FILE)
    for d in OLD_DIRS:
        shutil.rmtree(d, ignore_errors=True)
    return placement


def cmd_install(args):
    src = os.path.dirname(os.path.abspath(__file__))
    interactive = sys.stdin.isatty() and "--yes" not in args
    placement = "first" if "--first" in args else "after-apps" if "--after-apps" in args else \
        "unchanged" if "--keep-order" in args else None
    hide_bh = True if "--hide-browser-history" in args else False if "--keep-browser-history" in args else None
    bus = _bus()

    print("Chromium URL Autocomplete %s for KRunner" % VERSION)
    migrated_placement = _migrate_v1(bus)
    if placement is None and migrated_placement:
        placement = migrated_placement
    _stop_service(bus, BUS_NAME)

    # 1. files
    say("Installing to " + APP_DIR.replace(HOME, "~"))
    os.makedirs(APP_DIR, exist_ok=True)
    for name in FILES_TO_COPY:
        s, d = os.path.join(src, name), os.path.join(APP_DIR, name)
        if os.path.exists(s) and os.path.abspath(s) != os.path.abspath(d):
            shutil.copyfile(s, d)
    for name in ("chrome_url_autocomplete.py", "uninstall.sh"):
        p = os.path.join(APP_DIR, name)
        if os.path.exists(p):
            os.chmod(p, 0o755)
    shutil.rmtree(CACHE_DIR, ignore_errors=True)
    os.makedirs(os.path.dirname(PLUGIN_FILE), exist_ok=True)
    with open(PLUGIN_FILE, "w", encoding="utf-8") as f:
        f.write(PLUGIN_DESKTOP.format(plugin_id=PLUGIN_ID, version=VERSION, bus_name=BUS_NAME, path=OBJ_PATH,
                                      homepage=HOMEPAGE))
    os.makedirs(os.path.dirname(SERVICE_FILE), exist_ok=True)
    python = sys.executable or "python3"
    with open(SERVICE_FILE, "w", encoding="utf-8") as f:
        f.write('[D-BUS Service]\nName=%s\nExec="%s" "%s"\n'
                % (BUS_NAME, python, os.path.join(APP_DIR, "chrome_url_autocomplete.py")))
    if not os.path.exists(CONFIG_FILE):
        os.makedirs(CONFIG_HOME, exist_ok=True)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            f.write(DEFAULT_CONFIG)
    for opt in args:
        if opt.startswith("--browser="):
            _set_setting("browser", opt.split("=", 1)[1])
        elif opt == "--no-inline":
            _set_setting("inline_completion", "false")

    # 2. which browser
    settings = Settings()
    inst, how = choose_install(settings)
    if inst:
        say("Using %s history from %s (%s)" % (inst.label, inst.root.replace(HOME, "~"), how))
    else:
        warn("No Chromium-based browser history found yet (%s). Open your browser once; the plugin "
             "picks it up automatically." % how)

    # 3. optional KRunner settings
    changes = _load_changes()
    if placement is None:
        placement = _ask("Where should address suggestions appear in KRunner?",
                         [("first", "Above everything else (recommended; Enter then opens the suggested site)"),
                          ("after-apps", "Right after applications"),
                          ("unchanged", "Leave KRunner's order alone")], "first") if interactive else "unchanged"
    if placement != "unchanged":
        set_placement(bus, placement)
        changes["placement"] = placement
        say("Suggestions will be listed %s" % ("first" if placement == "first" else "right after applications"))
    if hide_bh is None:
        hide_bh = False
        if interactive and _browser_history_plugin_active():
            hide_bh = _ask("The Plasma Browser Integration extension also adds a \"Browser History\" section, "
                           "which searches page titles. Turn it off?",
                           [("yes", "Yes, only show address suggestions"), ("no", "No, keep both")], "yes") == "yes"
    if hide_bh and _browser_history_plugin_active():
        kconfig_write(KRUNNER_RC, ["Plugins"], "browserhistoryEnabled", "false")
        kconfig_notify(bus, "krunnerrc", ["Plugins"], ["browserhistoryEnabled"])
        changes["hid_browser_history"] = True
        say("Turned off the \"Browser History\" section")
    hb = kconfig_read(KRUNNER_RC, ["General"], "historyBehavior", "CompletionSuggestion")
    if settings.inline and hb == "Disabled":
        turn_on = "--enable-completion" in args or (interactive and _ask(
            "KRunner's inline completion is switched off. Turn it on (needed for the grey completion)?",
            [("yes", "Yes"), ("no", "No")], "yes") == "yes")
        if turn_on:
            kconfig_write(KRUNNER_RC, ["General"], "historyBehavior", "CompletionSuggestion")
            kconfig_notify(bus, "krunnerrc", ["General"], ["historyBehavior"])
            changes["enabled_completion"] = True
        else:
            warn("Grey completion stays off until you set KRunner's History option to \"Suggest completion\".")
    _save_changes(changes)

    # 4. activate
    if bus is not None:
        try:
            bus.reload_config()   # the session bus only notices new .service files after a reload
        except dbuslite.DBusError as e:
            warn("Couldn't reload the session bus (%s). If the plugin doesn't appear, log out and back in." % e)
    _quit_krunner(bus)
    engine = Engine(settings)
    if settings.inline and engine.profiles:
        say("Setting up inline completion")
        update_krunner_history(engine.top_sites(settings.inline_sites), bus)
    ok = _self_test(bus, engine)

    print()
    print("Done%s. Press Alt+Space and type the start of a site you visit, e.g. \"%s\"."
          % ("" if ok else " (with warnings, see above)", (engine.top_sites(1) or ["you"])[0][:3]))
    print("Enter opens it in your browser. Tab or Right arrow accepts the inline completion.")
    print("Settings: %s" % CONFIG_FILE.replace(HOME, "~"))
    print("Check the setup any time:  %s --doctor" % os.path.join(APP_DIR, "chrome_url_autocomplete.py").replace(HOME, "~"))
    print("Uninstall:                 %s" % os.path.join(APP_DIR, "uninstall.sh").replace(HOME, "~"))
    print("Problems or ideas:         %s" % ISSUES_URL)
    return 0 if ok else 1


def _set_setting(key, value):
    if not os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            f.write(DEFAULT_CONFIG)
    with open(CONFIG_FILE, encoding="utf-8") as f:
        lines = f.read().split("\n")
    for i, l in enumerate(lines):
        if re.match(r"^\s*%s\s*=" % re.escape(key), l):
            lines[i] = "%s = %s" % (key, value)
            break
    else:
        lines.append("%s = %s" % (key, value))
    _atomic_write(CONFIG_FILE, "\n".join(lines))


def _self_test(bus, engine):
    if bus is None:
        return False
    sample = (engine.top_sites(1) or ["you"])[0][:3]
    try:
        res = bus.call(BUS_NAME, OBJ_PATH, IFACE, "Match", "s", (sample,), timeout=10)[0]
    except (dbuslite.DBusError, OSError) as e:
        warn("KRunner can't start the plugin yet (%s). Log out and back in once, then try again." % e)
        return False
    if res:
        say("Self-test: \"%s\" completes to %s" % (sample, res[0][1]))
    else:
        say("Self-test: the plugin is running (no history to suggest from yet)")
    return True


def cmd_uninstall(args):
    bus = _bus()
    print("Removing Chromium URL Autocomplete")
    _stop_service(bus, BUS_NAME)
    _stop_service(bus, OLD_BUS_NAME)
    if _previous_inline_sites():
        update_krunner_history([], bus)
        say("Removed its sites from KRunner's search history (your own searches are kept)")
    changes = _load_changes()
    if PLUGIN_ID in _favorites() or OLD_PLUGIN_ID in _favorites():
        set_placement(bus, "remove")
    if changes.get("hid_browser_history"):
        kconfig_write(KRUNNER_RC, ["Plugins"], "browserhistoryEnabled", None)
        kconfig_notify(bus, "krunnerrc", ["Plugins"], ["browserhistoryEnabled"])
        say("Turned the \"Browser History\" section back on")
    for p in [PLUGIN_FILE, SERVICE_FILE] + OLD_FILES:
        if os.path.exists(p):
            os.remove(p)
    for d in [CACHE_DIR] + OLD_DIRS:
        shutil.rmtree(d, ignore_errors=True)
    if "--keep-settings" not in args and os.path.exists(CONFIG_FILE):
        os.remove(CONFIG_FILE)
    shutil.rmtree(APP_DIR, ignore_errors=True)
    if bus is not None:
        try:
            bus.reload_config()
        except dbuslite.DBusError:
            pass
    _quit_krunner(bus)
    say("Done.")
    return 0


# ============================================================== diagnostics
def cmd_doctor():
    ok_mark, bad_mark = ("\033[32m✓\033[0m", "\033[31m✗\033[0m") if sys.stdout.isatty() else ("OK ", "XX ")

    def line(ok, text):
        print(" %s %s" % (ok_mark if ok else bad_mark, text))

    print("Chromium URL Autocomplete %s — setup check" % VERSION)
    line(sys.version_info >= (3, 8), "Python %s at %s" % (sys.version.split()[0], sys.executable))
    line(os.path.exists(PLUGIN_FILE), "KRunner plugin file " + PLUGIN_FILE.replace(HOME, "~"))
    line(os.path.exists(SERVICE_FILE), "D-Bus service file " + SERVICE_FILE.replace(HOME, "~"))
    enabled = (kconfig_read(KRUNNER_RC, ["Plugins"], PLUGIN_ID + "Enabled", "true") or "true").strip() != "false"
    line(enabled, "Enabled in System Settings > Search > Plasma Search")
    favs = _favorites()
    pos = ("listed first" if favs and favs[0] == PLUGIN_ID else "listed right after: " + favs[favs.index(PLUGIN_ID) - 1]
           if PLUGIN_ID in favs else "not a favourite (shown after apps and settings)")
    line(True, "Position in KRunner: " + pos)
    hb = kconfig_read(KRUNNER_RC, ["General"], "historyBehavior", "CompletionSuggestion")
    line(hb != "Disabled", "KRunner history mode: %s%s" % (hb, " (grey text)" if hb == "CompletionSuggestion" else
                                                            " (fills in selected text)" if hb == "ImmediateCompletion" else ""))
    settings = Settings()
    line(True, "Settings file %s%s" % (CONFIG_FILE.replace(HOME, "~"), "" if os.path.exists(CONFIG_FILE) else " (not created, using defaults)"))
    installs = find_installs()
    line(bool(installs), "Browsers with history: " + (", ".join(i.label for i in installs) or "none found"))
    print("     default browser: %s" % (default_browser_desktop_id() or "unknown"))
    inst, how = choose_install(settings, installs)
    line(inst is not None, "Using: %s (%s)" % (inst.label if inst else "nothing", how))
    if inst:
        cmd = inst.command(settings.browser_command)
        line(bool(cmd), "Opens pages with: %s" % (" ".join(cmd) if cmd else "xdg-open (browser command not found)"))
        engine = Engine(settings)
        line(bool(engine.profiles), "Profiles: " + (", ".join("%s (%s)" % (p.name, p.dir or "top") for p in engine.profiles) or "none"))
        top = engine.top_sites(5)
        line(bool(top), "Top sites: " + (", ".join(top) or "none"))
    bus = None
    try:
        bus = dbuslite.Connection()
        line(True, "D-Bus session bus: " + dbuslite.session_bus_address())
    except (ConnectionError, OSError) as e:
        line(False, "D-Bus session bus: %s" % e)
    if bus is not None:
        acts = activity_ids(bus)
        print("     activities: %s" % (", ".join(acts) or "none"))
        try:
            running = bus.name_has_owner(BUS_NAME)
            res = bus.call(BUS_NAME, OBJ_PATH, IFACE, "Match", "s", (((top or ["you"])[0] if inst else "you")[:3],),
                           timeout=10)[0]
            line(True, "Plugin responds over D-Bus%s; sample: %s" % ("" if running else " (started now)",
                                                                       res[0][1] if res else "no results"))
        except (dbuslite.DBusError, OSError, NameError) as e:
            line(False, "Plugin does not respond over D-Bus: %s" % e)
    inline = _previous_inline_sites()
    line(not settings.inline or bool(inline), "Inline completion: %s, %d sites in KRunner's history"
         % ("on" if settings.inline else "off", len(inline)))
    print()
    print("Something not working? Report it at %s and paste this output." % ISSUES_URL)
    return 0


INSTALL_OPTIONS = {"--first", "--after-apps", "--keep-order", "--hide-browser-history", "--keep-browser-history",
                   "--no-inline", "--enable-completion", "--yes"}


def main(argv):
    args = argv[1:]
    if not args:
        return serve()
    cmd = args[0]
    if cmd in ("--install", "--uninstall"):
        allowed = INSTALL_OPTIONS if cmd == "--install" else {"--keep-settings"}
        bad = [a for a in args[1:] if a not in allowed and not (cmd == "--install" and a.startswith("--browser="))]
        if bad and not {"-h", "--help"} & set(bad):
            print("Unknown option %s (see --help)" % " ".join(bad), file=sys.stderr)
            return 2
        if bad:
            cmd = "--help"
    if cmd in ("-h", "--help"):
        print(__doc__.strip())
        print("""
Usage: chrome_url_autocomplete.py [command]
  (no command)           run as the KRunner plugin (KRunner starts it for you)
  --install [options]    install for the current user (what install.sh runs)
      --first | --after-apps | --keep-order   where suggestions appear in KRunner
      --hide-browser-history | --keep-browser-history
      --browser=NAME     chrome, chromium, brave, vivaldi, edge, opera, ... (default: auto)
      --no-inline        don't use KRunner's inline completion
      --enable-completion  switch KRunner's inline completion on if it's off
      --yes              don't ask questions
  --uninstall [--keep-settings]
  --doctor               check the setup and show what's found
  --test TEXT            show what TEXT completes to
  --version""")
        return 0
    if cmd == "--version":
        print(VERSION)
        return 0
    if cmd == "--install":
        return cmd_install(args[1:])
    if cmd == "--uninstall":
        return cmd_uninstall(args[1:])
    if cmd == "--doctor":
        return cmd_doctor()
    if cmd == "--test":
        settings = Settings()
        engine = Engine(settings)
        if not engine.profiles:
            print("No browser history found (%s)." % engine.chosen_by)
            return 1
        print("Using %s (%s)" % (engine.install.label, engine.chosen_by))
        for r in engine.search(" ".join(args[1:]) or "you"):
            icon = "icon" if engine.icon_for(r) else "    "
            print("  %s %s %-45s %s" % ("->" if r["top"] else "  ", icon, r["text"][:45], r["subtext"][:50]))
        return 0
    print("Unknown option %s (see --help)" % cmd, file=sys.stderr)
    return 2


if __name__ == "__main__":
    if sys.version_info < (3, 8):
        sys.exit("Chromium URL Autocomplete needs Python 3.8 or newer.")
    sys.exit(main(sys.argv))
