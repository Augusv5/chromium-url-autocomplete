# Changelog

## 2.0.1

- Renamed to **Chromium URL Autocomplete** (the GitHub project moved to
  https://github.com/Augusv5/chromium-url-autocomplete; old links redirect)
- The browser list now says what has actually been tested: Google Chrome and
  Chromium are tested; Brave, Vivaldi, Edge, Opera and Flatpak/Snap installs
  are expected to work but not tested yet
- No changes to how the plugin works

## 2.0.0

First public release.

- Completes web addresses in KRunner from your browser history, like the address bar
- Grey inline completion in KRunner's search box (Plasma 6)
- Reads history from Chromium-based browsers (Chrome and Chromium tested; Brave, Vivaldi, Edge,
  Opera, Flatpak and Snap detection included but untested at the time)
- Uses your default browser automatically; `browser =` setting to choose
- Several profiles; each page opens in the profile it came from
- Site icons (favicons)
- Actions: open in a private window, copy the address
- Settings file `~/.config/chrome-url-autocomplete.conf`
- Needs only Python 3.8+ (built-in D-Bus code, no dbus-python or PyGObject)
- Installer asks before changing KRunner settings; uninstaller undoes them
- `--doctor` setup check and `--test` command
- Replaces the earlier single-file "chrome-history" version automatically
