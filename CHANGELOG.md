# Changelog

## 2.0.0

First public release.

- Completes web addresses in KRunner from your browser history, like the address bar
- Grey inline completion in KRunner's search box (Plasma 6)
- Google Chrome, Chromium, Brave, Vivaldi, Microsoft Edge and Opera; native, Flatpak and Snap
- Uses your default browser automatically; `browser =` setting to choose
- Several profiles; each page opens in the profile it came from
- Site icons (favicons)
- Actions: open in a private window, copy the address
- Settings file `~/.config/chrome-url-autocomplete.conf`
- Needs only Python 3.8+ (built-in D-Bus code, no dbus-python or PyGObject)
- Installer asks before changing KRunner settings; uninstaller undoes them
- `--doctor` setup check and `--test` command
- Replaces the earlier single-file "chrome-history" version automatically
