# Chromium URL Autocomplete for KRunner

Type the start of a web address in KRunner and it gets completed the way your
browser's address bar does it:

```
you   →  you|tube.com        (Enter opens youtube.com)
chat  →  chat|gpt.com
gitl  →  gitl|ab.example.org
```

The suggestions come from your own browsing history. Sites are ranked by how
often you typed them, how often you visited them, how recently, and what you
picked earlier after typing the same letters.

## Features

- **Address completion** in KRunner (Alt+Space), with site icons
- **Grey inline completion** in the search box, like the address bar (Plasma 6)
- Reads the history of **Chromium-based browsers** (see *Browsers* below for what's tested)
- Uses your **default browser** automatically, or the one you pick
- **Several browser profiles** are supported, and each page opens in the profile it came from
- Extra actions on every result: open in a **private window**, **copy the address**
- **No dependencies** apart from Python 3.8 or newer, so it works on any distro
- Reads local files only and never connects to the internet

## Browsers

| Browser | Status |
|---|---|
| Chromium (distro package) | Tested, with a real Chromium build while it was running |
| Google Chrome (distro package / vendor .deb or .rpm) | Tested on a real Plasma 6.7 desktop |
| Chromium as Flatpak or Snap | Finds the history files in those locations; opening pages not tested yet |
| Brave, Vivaldi, Microsoft Edge, Opera | **Not tested yet.** They use the same history format, so they should work |
| Google Chrome as Flatpak | **Not tested yet** |

Using one of the untested ones? Please [open an issue](https://github.com/Augusv5/chromium-url-autocomplete/issues)
and say whether it works. That's how this table gets filled in.

## Requirements

- KDE Plasma 6. It was developed on Plasma 6.7. On Plasma 5.27 the suggestions
  should work, but the grey inline completion hasn't been tested there.
- Python 3.8 or newer. Almost every desktop distro has this installed already.
- One of the supported browsers, opened at least once.

## Installing

**From the KDE Store:** open *System Settings → Search → Plasma Search*, click
*Get New Plugins…*, search for "Chromium URL Autocomplete" and click *Install*. A
terminal window opens and asks a couple of short questions.

**By hand:** download and unpack the archive, then run the installer in a terminal:

```sh
tar xf chromium-url-autocomplete-*.tar.gz
cd chromium-url-autocomplete
./install.sh
```

You don't need root. Everything is installed for your user only, in
`~/.local/share/chrome-url-autocomplete`.

The installer asks:

1. **Where suggestions should appear.** KRunner normally lists applications and
   settings first. If you put the address suggestions first, pressing Enter opens
   the site that's greyed in.
2. **Whether to turn off "Browser History".** This question only comes up if you
   have the Plasma Browser Integration extension, which adds its own section
   that searches page titles.

You can skip the questions with options:

| Option | Meaning |
|---|---|
| `--first` / `--after-apps` / `--keep-order` | Where suggestions appear |
| `--hide-browser-history` / `--keep-browser-history` | The extension's section |
| `--browser=brave` | Use this browser instead of detecting it |
| `--no-inline` | Don't use the grey inline completion |
| `--enable-completion` | Turn KRunner's inline completion on if it's switched off |
| `--yes` | Ask nothing and keep KRunner's settings as they are |

## Using it

Press **Alt+Space** and start typing an address.

- **Enter** opens the top suggestion in your browser.
- **Tab** or **Right arrow** accepts the grey completion in the search box.
- The buttons on each result open it in a **private window** or **copy the address**.
- Typing a full address you've never visited, like `example.org`, offers to go there.

## Settings

The settings are in `~/.config/chrome-url-autocomplete.conf`. Every option is
explained in the file. Changes take effect the next time you open KRunner.

```ini
[General]
browser = auto            # or chrome, chromium, brave, vivaldi, edge, opera, ...
profile =                 # only one profile, e.g. "Default" or "Work"
results = 5
inline_completion = true
inline_sites = 150
favicons = true
search_url =              # e.g. https://duckduckgo.com/?q={}
```

## How the grey completion works

KRunner draws its grey (or highlighted) completion only from its own list of
past searches. Plugins can't add to that list directly, so this plugin keeps your
most-used sites in it. That list is stored in `~/.local/share/krunnerstaterc`. Some
things to know about this:

- Searches you typed yourself, like app names or calculations, stay at the top,
  so `kon` still completes to `konsole`.
- When you press Down on an empty search box, the history list shows sites too.
- This isn't an official KRunner feature, so a future Plasma version could change
  how it works. If that happens, the suggestions in the list keep working.
- `inline_completion = false` turns it off, and removes the sites again the next
  time you open KRunner.

KRunner's *History* setting (the sliders icon in KRunner) decides how the
completion looks. *Suggest completion* shows grey text. *Complete immediately*
fills the text in and highlights it, which is how Chrome does it.

## Troubleshooting

Run the setup check. It shows what was found and what isn't working:

```sh
~/.local/share/chrome-url-autocomplete/chrome_url_autocomplete.py --doctor
```

Common problems:

- **No suggestions appear.** Check that *Chromium URL Autocomplete* is ticked in
  *System Settings → Search → Plasma Search*. If you just installed it, log out
  and back in once.
- **The wrong browser is used.** Set `browser =` in the settings file.
- **Your browser is installed somewhere unusual.** Set `browser_dir =` and
  `browser_command =` in the settings file.
- **Enter opens an app instead of the site.** Move the plugin up under
  *Favorites* in *Plasma Search*, or run `./install.sh --first`.

To see what a word completes to without KRunner, run `chrome_url_autocomplete.py --test you`.

## Reporting problems and ideas

Please open an issue at
**https://github.com/Augusv5/chromium-url-autocomplete/issues**.
The bug report form asks for the output of `--doctor`, which shows what the
plugin found on your system. With that, most problems can be fixed without
lots of back and forth.

## Privacy

The plugin reads your browser's history, shortcut and favicon files on your
computer. It copies them to `~/.cache/chrome-url-autocomplete` because the
browser keeps the originals locked. Nothing is sent anywhere, and the plugin
makes no network connections.

## Uninstalling

From the KDE Store dialog, click *Uninstall*. Or run:

```sh
~/.local/share/chrome-url-autocomplete/uninstall.sh
```

Uninstalling removes the plugin, takes its sites out of KRunner's search history
(your own past searches stay), and undoes the KRunner settings the installer
changed. Add `--keep-settings` to keep your settings file.

## Development

`tests/run.sh` installs the plugin into a throw-away home folder with made-up
browser history, talks to it over a private D-Bus session the way KRunner does,
and uninstalls it again. GitHub runs it on Python 3.8 to 3.13 for every change.
`./make-release.sh` builds the archive for the KDE Store.

## License

GPL-3.0-or-later. See `LICENSE`.

Google Chrome is a trademark of Google LLC. This project isn't affiliated with
or endorsed by Google, or by any other browser vendor.

The internal file and folder names (`chrome_url_autocomplete.py`,
`~/.local/share/chrome-url-autocomplete`, ...) are from before the project was
renamed. They stay as they are so existing installs keep working.
