# Omarchy Zen Theme Sync

An [Omarchy](https://omarchy.org) shell bar plugin (`goku-devil.zen-theme`) that syncs your active Omarchy color theme, wallpaper, font, and corner style into [Zen Browser](https://zen-browser.app).

## Features

- **Minimal bar widget & popup card** — shows the active Omarchy theme name, dark/light badge, slim palette swatches, **Rounded Corners**, searchable **Font** menu, and a collapsible **Options** drawer. Every setting change syncs automatically, and notices only appear on errors, missing profile, or when a Zen restart is needed for `userChrome.css` / `userContent.css` / `user.js`. Left-click opens controls; right-click forces an immediate re-sync with a notification.
- **Style presets (CLI)** — `Minimal`, `Balanced`, and `Tinted` palettes mapped onto Zen's `--zen-*` and Firefox chrome tokens (selectable via `sync.py set --preset`).
- **Rounded corners** — `Sharp` (`0px`), `Subtle` (`6px`), `Rounded` (`12px`), and `Pill` (`16px`), overriding Zen 1.27's full `--zen-border-radius-*` scale, squircle factor, tabs, URL bar, menus, and internal pages.
- **Font picker** — searchable inline font menu listing installed fonts via `fc-list`, plus **Zen default** and **Match Omarchy** (tracks your current `omarchy font current`).
- **Dark / light mode matching** — writes Zen/Firefox color-scheme preferences (`ui.systemUsesDarkTheme`, `layout.css.prefers-color-scheme.content-override`, `browser.theme.*`) to match your Omarchy theme mode.
- **Themed start page (`omarchy-home.html`, opt-in)** — disabled by default so the plugin never changes your homepage unexpectedly. When enabled, uses your active Omarchy wallpaper (symlinked only with ownership tracking), live 12-hour clock, palette badge, horizontal search-engine icon bar (DuckDuckGo, Google, Arch Wiki, GitHub, YouTube, Brave Search), and customizable top sites with **local inline SVG icons and monogram fallbacks by default** (`localStorage` persisted, zero external requests). Automatically live-reloads when visible by polling `chrome/omarchy-state.js`.
- **Non-destructive managed blocks** — updates only content between `BEGIN/END OMARCHY ZEN THEME` markers in `chrome/userChrome.css`, `chrome/userContent.css`, and `user.js`, preserving any custom rules or preferences outside them.
- **Auto-restart Zen on theme change** — optionally sends a graceful `SIGTERM` to the main Zen process and relaunches it via `uwsm` (restoring open tabs via `browser.startup.page = 3`) whenever the Omarchy theme or font changes so `userChrome.css` updates immediately.
- **Compact/single-toolbar polish** — collapses the empty top hover strip in Zen's single-toolbar mode, removes outer right/bottom/top webview padding and outer webview corner radius, and disables the delayed negative `margin-top` shift on web pages. Also fixes Zen's unfocused sidebar URL bar fade-mask clipping with monospace fonts.
- **Zero idle polling** — watches `~/.local/state/omarchy/current/theme.generation` and its own status file instead of running background timers.

## Requirements

- Omarchy shell (`omarchy`, `omarchy-shell`)
- Zen Browser (profiles under `~/.config/zen/` or `~/.zen/`)
- Python 3 (stdlib only, no pip packages required)
- `fontconfig` (`fc-list`) for the font menu

## Installation

Once published to a Git repository (for example GitHub):

```bash
omarchy plugin add https://github.com/goku-devil/omarchy-zen-theme --enable
```

To install from a local checkout instead:

```bash
cp -r ~/omarchy-zen-theme ~/.config/omarchy/plugins/goku-devil.zen-theme
omarchy plugin validate ~/.config/omarchy/plugins/goku-devil.zen-theme
omarchy bar put goku-devil.zen-theme --section right
omarchy restart shell
```

### Optional Auto-Sync Hooks

Install the included hooks so switching your Omarchy theme or font updates Zen Browser automatically (respecting the **Auto-sync on theme change** toggle):

```bash
install -Dm755 ~/.config/omarchy/plugins/goku-devil.zen-theme/hooks/theme-set.d/50-zen-theme \
  ~/.config/omarchy/hooks/theme-set.d/50-zen-theme

install -Dm755 ~/.config/omarchy/plugins/goku-devil.zen-theme/hooks/font-set.d/50-zen-theme \
  ~/.config/omarchy/hooks/font-set.d/50-zen-theme
```

## Controls

| Setting | Options |
| --- | --- |
| **Style Preset (CLI)** | `Minimal`, `Balanced`, `Tinted` (`sync.py set --preset`) |
| **Rounded Corners** | `Sharp` (`0px`), `Subtle` (`6px`), `Rounded` (`12px`), `Pill` (`16px`) |
| **Font** | `Zen default`, `Match Omarchy`, or any installed font family |
| **Options (collapsible)** | Auto-sync, Auto-restart, Browser chrome, Internal pages, Themed start page (opt-in), Remote favicons (opt-in), Scrollbars & selection, Match dark / light mode, All Zen profiles (when multiple profiles exist) |

### Start Page Shortcuts

- `/` — focus search input
- `Alt+E` — cycle search engine
- `Esc` — close the engine selector or site editor
- **Customize** — add, edit, remove, or reset top sites (up to 16)

> **Note:** The themed start page (`omarchy-home.html`) reloads automatically whenever a theme, font, corner, or option changes. Zen Browser itself only reads `userChrome.css`, `userContent.css`, and `user.js` at startup, so a small warning dot appears on the bar icon until you restart Zen to apply chrome/internal-page changes.

## How It Works

Mutable config and status live under `~/.local/state/omarchy/zen-theme/` (not inside the plugin folder) so changing options never triggers shell plugin reloads:

- `~/.local/state/omarchy/zen-theme/config.json` — plugin preferences
- `~/.local/state/omarchy/zen-theme/status.json` — last sync metadata

Inside the target Zen profile(s):

- `chrome/userChrome.css` — browser chrome, sidebar, tabs, URL bar, popups, compact-mode layout fixes
- `chrome/userContent.css` — `about:newtab`, `about:home`, `about:preferences` / internal pages, scrollbars, selection colors
- `chrome/omarchy-home.html` — self-contained start page (when **Themed start page** is enabled)
- `chrome/omarchy-state.js` — tiny revision marker polled by visible start pages for live reload
- `chrome/omarchy-wallpaper.<ext>` — symlink to `~/.local/state/omarchy/current/background`
- `user.js` — `toolkit.legacyUserProfileCustomizations.stylesheets`, SVG context properties, dark/light prefs, and startup homepage

### CLI Usage

```bash
python3 sync.py status
python3 sync.py sync [--notify]
python3 sync.py fonts
python3 sync.py set --preset tinted --corners subtle --font "@omarchy"
```

### Security & Privacy

- All hex colors, font family names, theme names, and URLs are strictly validated/sanitized before being written to CSS, HTML, or `user.js`.
- All QML text elements use `Text.PlainText`, and dynamic tooltip strings are markup-neutralized before passing to shared Omarchy UI components.
- Files are written atomically via temp files in the destination directory, **preserving existing file modes** (new files use `0600`), staying strictly anchored inside the selected Zen profile, and rejecting symlinks along target paths.
- Generated assets (`omarchy-home.html`, `omarchy-state.js`, `omarchy-wallpaper.*`) are only replaced or removed after verifying plugin ownership (line-1 marker comments plus `~/.local/state/omarchy/zen-theme/owned-assets.json` exact symlink target tracking).
- On the opt-in start page, **local inline SVG icons and monograms are used by default** with zero external network requests. Remote site favicons (`https://www.google.com/s2/favicons` with `referrerPolicy="no-referrer"`) are **off by default** and require explicit opt-in (in **Options** or via a confirmation prompt inside **Customize**); note that enabling them sends each non-local saved site's hostname in the request URL. `localhost`, `*.local`, and private IPv4 addresses never trigger external favicon requests.

## Development & Tests

```bash
omarchy plugin validate .
python3 -W error test_sync.py -v
```

## Uninstall

```bash
omarchy plugin remove goku-devil.zen-theme
rm -f ~/.config/omarchy/hooks/theme-set.d/50-zen-theme
rm -f ~/.config/omarchy/hooks/font-set.d/50-zen-theme
rm -rf ~/.local/state/omarchy/zen-theme
```

To also remove the managed blocks from Zen Browser, delete the sections between `BEGIN OMARCHY ZEN THEME` and `END OMARCHY ZEN THEME` in your profile's `chrome/userChrome.css`, `chrome/userContent.css`, and `user.js` (plus `chrome/omarchy-home.html` and `chrome/omarchy-wallpaper.*`).

## License

[MIT](LICENSE)
