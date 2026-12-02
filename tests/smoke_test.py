# SPDX-License-Identifier: GPL-3.0-or-later
"""
End-to-end test: builds a fake home folder with Chrome history, installs the plugin,
talks to it over D-Bus the way KRunner does, then uninstalls it.

Run it with tests/run.sh (it sets up a private D-Bus session and a temporary home).
"""
import json
import os
import sqlite3
import struct
import subprocess
import sys
import time
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True
import dbuslite  # noqa: E402

HOME = os.environ["HOME"]
EVENTS = os.path.join(os.environ["TEST_TMP"], "events.log")
SCRIPT = os.path.join(ROOT, "chrome_url_autocomplete.py")
DATA = os.environ["XDG_DATA_HOME"]
CONFIG = os.environ["XDG_CONFIG_HOME"]
OFF = 11644473600
failures = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what, flush=True)
    if not cond:
        failures.append(what)


def wk(days_ago):
    return int((time.time() - days_ago * 86400 + OFF) * 1e6)


def png(w, h, rgba):
    raw = b"".join(b"\0" + bytes(rgba) * w for _ in range(h))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def make_profile(d, rows, shortcuts=(), icons=()):
    os.makedirs(d, exist_ok=True)
    c = sqlite3.connect(os.path.join(d, "History"))
    c.execute("CREATE TABLE urls(id INTEGER PRIMARY KEY AUTOINCREMENT,url LONGVARCHAR,title LONGVARCHAR,"
              "visit_count INTEGER DEFAULT 0 NOT NULL,typed_count INTEGER DEFAULT 0 NOT NULL,"
              "last_visit_time INTEGER NOT NULL,hidden INTEGER DEFAULT 0 NOT NULL)")
    c.execute("CREATE INDEX urls_url_index ON urls (url)")
    c.executemany("INSERT INTO urls(url,title,visit_count,typed_count,last_visit_time,hidden) VALUES (?,?,?,?,?,?)",
                  [(u, t, v, ty, wk(a), h) for u, t, v, ty, a, h in rows])
    c.commit()
    c.close()
    s = sqlite3.connect(os.path.join(d, "Shortcuts"))
    s.execute("CREATE TABLE omni_box_shortcuts(id VARCHAR PRIMARY KEY,text VARCHAR,fill_into_edit VARCHAR,"
              "url VARCHAR,document_type INTEGER,contents VARCHAR,contents_class VARCHAR,description VARCHAR,"
              "description_class VARCHAR,transition INTEGER,type INTEGER,keyword VARCHAR,"
              "last_access_time INTEGER,number_of_hits INTEGER)")
    s.executemany("INSERT INTO omni_box_shortcuts(id,text,url,last_access_time,number_of_hits) VALUES (?,?,?,?,?)",
                  [(str(i), t, u, wk(a), n) for i, (t, u, a, n) in enumerate(shortcuts)])
    s.commit()
    s.close()
    f = sqlite3.connect(os.path.join(d, "Favicons"))
    f.execute("CREATE TABLE icon_mapping(id INTEGER PRIMARY KEY,page_url LONGVARCHAR NOT NULL,icon_id INTEGER,"
              "page_url_type INTEGER DEFAULT 0)")
    f.execute("CREATE TABLE favicons(id INTEGER PRIMARY KEY,url LONGVARCHAR NOT NULL,icon_type INTEGER DEFAULT 1)")
    f.execute("CREATE TABLE favicon_bitmaps(id INTEGER PRIMARY KEY,icon_id INTEGER NOT NULL,last_updated INTEGER "
              "DEFAULT 0,image_data BLOB,width INTEGER DEFAULT 0,height INTEGER DEFAULT 0,last_requested "
              "INTEGER DEFAULT 0)")
    for i, (page, data, w) in enumerate(icons, 1):
        f.execute("INSERT INTO favicons(id,url) VALUES (?,?)", (i, page + "favicon.ico"))
        f.execute("INSERT INTO icon_mapping(page_url,icon_id) VALUES (?,?)", (page, i))
        f.execute("INSERT INTO favicon_bitmaps(icon_id,image_data,width,height) VALUES (?,?,?,?)", (i, data, w, w))
    f.commit()
    f.close()


def build_home():
    chrome = os.path.join(HOME, ".config/google-chrome")
    make_profile(os.path.join(chrome, "Default"), [
        ("https://www.youtube.com/", "YouTube", 400, 120, 0.1, 0),
        ("https://youtu.be/xyz", "Short link", 2, 0, 5, 0),
        ("https://chatgpt.com/", "ChatGPT", 300, 40, 0.1, 0),
        ("https://chatgpt.com/settings", "Settings", 50, 30, 0.2, 0),
        ("https://github.com/", "GitHub", 200, 60, 0.5, 0),
        ("https://gitlab.example.org/", "GitLab", 2, 0, 30, 0),
        ("https://mail.google.com/mail/u/0/#inbox", "Inbox - Gmail", 900, 5, 0.01, 0),
        ("https://hidden.example.com/", "hidden", 50, 50, 0.1, 1),
    ], shortcuts=[("gm", "https://mail.google.com/mail/u/0/#inbox", 0.1, 30),
                  ("you sub", "https://www.google.com/search?q=youtube+subtitles", 0.1, 20)],
        icons=[("https://www.youtube.com/", png(16, 16, (255, 0, 0, 255)), 16)])
    make_profile(os.path.join(chrome, "Profile 1"), [("https://www.heise.de/", "heise online", 80, 30, 0.3, 0)])
    with open(os.path.join(chrome, "Local State"), "w") as f:
        json.dump({"profile": {"info_cache": {"Default": {"name": "Me"}, "Profile 1": {"name": "Work"}}}}, f)
    os.makedirs(CONFIG, exist_ok=True)
    with open(os.path.join(CONFIG, "mimeapps.list"), "w") as f:
        f.write("[Default Applications]\nx-scheme-handler/https=google-chrome.desktop\n")
    with open(os.path.join(CONFIG, "kactivitymanagerdrc"), "w") as f:
        f.write("[main]\ncurrentActivity=11111111-2222-3333-4444-555555555555\n")
    with open(os.path.join(CONFIG, "krunnerrc"), "w") as f:
        f.write("[General]\nFreeFloating=true\n")
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, "krunnerstaterc"), "w") as f:
        f.write("[PlasmaRunnerManager][History]\n11111111-2222-3333-4444-555555555555=you,konsole\n")
    bindir = os.path.join(os.environ["TEST_TMP"], "bin")
    os.makedirs(bindir, exist_ok=True)
    launcher = os.path.join(bindir, "google-chrome-stable")
    with open(launcher, "w") as f:
        f.write('#!/bin/sh\necho "LAUNCH $*" >> "%s"\n' % EVENTS)
    os.chmod(launcher, 0o755)


def history_line():
    with open(os.path.join(DATA, "krunnerstaterc")) as f:
        for line in f:
            if line.startswith("11111111-"):
                return line.strip().split("=", 1)[1].split(",")
    return []


def main():
    print("Python", sys.version.split()[0])
    build_home()

    print("unit checks")
    sys.path.insert(0, ROOT)
    import chrome_url_autocomplete as cua
    w, h, data = cua._png_to_rgba(png(3, 2, (1, 2, 3, 4)))
    check((w, h, data) == (3, 2, bytes((1, 2, 3, 4)) * 6), "PNG decoding")
    check(cua._split_kconfig_list(r"a,b\,c,,d") == ["a", r"b\,c", "d"], "KConfig list parsing")
    check(cua.strip_url("https://www.Example.com/a/") == "Example.com/a", "address normalising")

    print("install")
    r = subprocess.run([sys.executable, SCRIPT, "--install", "--yes", "--first"], capture_output=True, text=True)
    print("    " + r.stdout.replace("\n", "\n    ").rstrip())
    if r.stderr.strip():
        print("    stderr: " + r.stderr.strip())
    check(r.returncode == 0, "installer exits cleanly")
    check(os.path.exists(os.path.join(DATA, "krunner/dbusplugins/chrome-url-autocomplete.desktop")), "plugin file")
    check(os.path.exists(os.path.join(DATA, "dbus-1/services/org.kde.chromeurlautocomplete.service")), "service file")
    with open(os.path.join(CONFIG, "krunnerrc")) as f:
        check("plugins=chromeurlautocomplete," in f.read(), "listed first in KRunner")
    hist = history_line()
    check(hist[:2] == ["konsole", "youtube.com"], "inline completion: own searches first, then sites")
    check("you" in hist and hist.index("you") > hist.index("youtube.com"), "inline completion: 'you' moved behind")

    print("KRunner calls over D-Bus")
    bus = dbuslite.Connection()
    name, path, iface = "org.kde.chromeurlautocomplete", "/runner", "org.kde.krunner1"

    def match(q):
        return bus.call(name, path, iface, "Match", "s", (q,), timeout=10)[0]

    res = match("you")
    check(bool(res) and res[0][1] == "youtube.com", "'you' completes to youtube.com")
    check(bool(res) and res[0][3] == 100, "top result has the highest relevance")
    check(bool(res) and "icon-data" in res[0][5], "favicon is sent")
    check(all("google.com/search" not in m[0] for m in res), "searches you ran are not suggested")
    res = match("gm")
    check(bool(res) and res[0][1].startswith("mail.google.com"), "learned shortcut 'gm' -> Gmail")
    res = match("hidden")
    check(not res, "hidden history entries are skipped")
    res = match("heis")
    check(bool(res) and "Work" in res[0][5]["subtext"].value, "second profile is searched and named")
    check(match("y") == [], "one letter gives nothing (KRunner's own completion covers that)")
    res = match("git")
    check([m[1] for m in res][:2] == ["github.com", "gitlab.example.org"], "ranking: often-used site first")
    actions = bus.call(name, path, iface, "Actions")[0]
    check([a[0] for a in actions] == ["private", "copy"], "actions")
    bus.call(name, path, iface, "SetActivationToken", "s", ("tok",))
    bus.call(name, path, iface, "Run", "ss", ("Default\thttps://www.youtube.com/", ""))
    bus.call(name, path, iface, "Run", "ss", ("Profile 1\thttps://www.heise.de/", "private"))
    time.sleep(0.5)
    events = open(EVENTS).read() if os.path.exists(EVENTS) else ""
    check("LAUNCH --profile-directory=Default https://www.youtube.com/" in events, "opens in the right profile")
    check("--profile-directory=Profile 1 --incognito https://www.heise.de/" in events, "private window")

    print("new history is picked up")
    c = sqlite3.connect(os.path.join(HOME, ".config/google-chrome/Default/History"))
    c.execute("INSERT INTO urls(url,title,visit_count,typed_count,last_visit_time) VALUES (?,?,?,?,?)",
              ("https://zz-new-site.org/", "New", 500, 200, wk(0)))
    c.commit()
    c.close()
    bus.call(name, path, iface, "Teardown")
    time.sleep(2.5)
    check("zz-new-site.org" in history_line(), "new site added to inline completion after a session")
    res = match("zz")
    check(bool(res) and res[0][1] == "zz-new-site.org", "new site suggested")

    print("doctor")
    r = subprocess.run([sys.executable, os.path.join(DATA, "chrome-url-autocomplete/chrome_url_autocomplete.py"),
                        "--doctor"], capture_output=True, text=True)
    check(r.returncode == 0 and "XX" not in r.stdout, "setup check is all OK")
    if "XX" in r.stdout:
        print(r.stdout)

    print("uninstall")
    r = subprocess.run([sys.executable, SCRIPT, "--uninstall"], capture_output=True, text=True)
    check(r.returncode == 0, "uninstaller exits cleanly")
    check(not os.path.exists(os.path.join(DATA, "chrome-url-autocomplete")), "files removed")
    check(not os.path.exists(os.path.join(DATA, "krunner/dbusplugins/chrome-url-autocomplete.desktop")),
          "plugin file removed")
    hist = history_line()
    check("youtube.com" not in hist and "konsole" in hist and "you" in hist, "own searches kept, sites removed")
    with open(os.path.join(CONFIG, "krunnerrc")) as f:
        check("chromeurlautocomplete" not in f.read(), "KRunner order restored")
    for _ in range(30):
        if not bus.name_has_owner(name):
            break
        time.sleep(0.1)
    check(not bus.name_has_owner(name), "background process stopped")

    print()
    if failures:
        print("%d check(s) failed:" % len(failures))
        for f in failures:
            print("  - " + f)
        return 1
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
