#!/usr/bin/env python3
"""Sync the active Omarchy color theme into Zen Browser.

Writes clearly delimited managed blocks inside the target Zen Browser profile(s):
  - chrome/userChrome.css   (browser chrome, sidebar, tabs, urlbar, popups)
  - chrome/userContent.css  (internal pages, new tab, scrollbars, selection)
  - user.js                 (legacy stylesheet flag + dark/light mode prefs)

All user CSS/prefs outside the managed markers are preserved intact.
State and config live under ~/.local/state/omarchy/zen-theme/ so updating
settings never triggers an Omarchy shell plugin reload loop.
"""

from __future__ import annotations

import argparse
import configparser
import datetime as dt
import fcntl
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any

HOME = pathlib.Path.home()
OMARCHY_STATE = HOME / ".local" / "state" / "omarchy"
CURRENT_THEME_DIR = OMARCHY_STATE / "current" / "theme"
CURRENT_THEME_NAME_FILE = OMARCHY_STATE / "current" / "theme.name"
CURRENT_THEME_GEN_FILE = OMARCHY_STATE / "current" / "theme.generation"
CURRENT_BACKGROUND_LINK = OMARCHY_STATE / "current" / "background"
ALLOWED_BG_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".avif")

STATE_DIR = OMARCHY_STATE / "zen-theme"
CONFIG_FILE = STATE_DIR / "config.json"
STATUS_FILE = STATE_DIR / "status.json"

MARKER_BEGIN_CSS = "/* BEGIN OMARCHY ZEN THEME */"
MARKER_END_CSS = "/* END OMARCHY ZEN THEME */"
MARKER_BEGIN_JS = "// BEGIN OMARCHY ZEN THEME"
MARKER_END_JS = "// END OMARCHY ZEN THEME"

HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
FONT_NAME_RE = re.compile(r"^[A-Za-z0-9 _.,+()/:&-]{1,80}$")
VALID_PRESETS = ("minimal", "balanced", "tinted")
CORNER_RADII: dict[str, int] = {
    "sharp": 0,
    "subtle": 6,
    "rounded": 12,
    "pill": 16,
}
VALID_CORNERS = tuple(CORNER_RADII.keys())

DEFAULT_COLORS: dict[str, str] = {
    "mode": "dark",
    "accent": "#7daea3",
    "selection": "#504945",
    "muted": "#665c54",
    "background": "#282828",
    "dark_background": "#1e1e1e",
    "darker_background": "#161616",
    "lighter_background": "#3c3836",
    "foreground": "#d4be98",
    "dark_foreground": "#7c6f64",
    "light_foreground": "#bdae93",
    "bright_foreground": "#d4be98",
    "red": "#ea6962",
    "yellow": "#d8a657",
    "orange": "#e1875c",
    "green": "#a9b665",
    "cyan": "#89b482",
    "blue": "#7daea3",
    "magenta": "#d3869b",
    "brown": "#70432e",
}

DEFAULT_CONFIG: dict[str, Any] = {
    "autoSync": True,
    "autoRestart": True,
    "preset": "balanced",
    "corners": "rounded",
    "fontFamily": "",
    "styleChrome": True,
    "stylePages": True,
    "styleWeb": True,
    "styleHome": True,
    "matchMode": True,
    "syncAllProfiles": False,
}


def sanitize_font_name(value: Any) -> str:
    """Validate a font family name strictly so it cannot inject CSS."""
    raw = sanitize_text(value, 80)
    if raw in ("", "@omarchy"):
        return raw
    if not FONT_NAME_RE.match(raw):
        return ""
    if "/*" in raw or "*/" in raw:
        return ""
    return raw


def get_omarchy_font() -> str:
    """Return the active Omarchy desktop font name if available."""
    try:
        res = subprocess.run(
            ["omarchy", "font", "current"],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
        )
        if res.returncode == 0:
            return sanitize_font_name(res.stdout.strip().splitlines()[0] if res.stdout.strip() else "")
    except (OSError, subprocess.SubprocessError, IndexError):
        pass
    return ""


def list_installed_fonts() -> list[str]:
    """Return sorted unique font family names installed on the system."""
    families: set[str] = set()
    try:
        res = subprocess.run(
            ["fc-list", ":", "family"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                primary = line.split(",", 1)[0].strip()
                cleaned = sanitize_font_name(primary)
                if cleaned and cleaned != "@omarchy":
                    families.add(cleaned)
    except (OSError, subprocess.SubprocessError):
        pass
    return sorted(families, key=lambda s: s.lower())


def resolve_font_family(font_setting: str, omarchy_font: str = "") -> str:
    """Resolve the configured font setting to a concrete CSS font-family name."""
    cleaned = sanitize_font_name(font_setting)
    if cleaned == "@omarchy":
        return omarchy_font or get_omarchy_font()
    return cleaned


ZEN_RADIUS_STEPS = (1, 2, 4, 5, 6, 8, 10, 12, 14, 15, 16, 18, 20, 22, 24, 30)


def corner_metrics(corners: str) -> dict[str, int]:
    """Derive consistent Zen/Firefox border radii from a corner preset."""
    r = CORNER_RADII.get(corners, CORNER_RADII["rounded"])
    if r == 0:
        return {"outer": 0, "tab": 0, "urlbar": 0, "inner": 0, "small": 0, "webview": 0, "scale": 0}
    if r <= 6:
        return {"outer": r, "tab": 5, "urlbar": 6, "inner": 4, "small": 3, "webview": 6, "scale": 50}
    if r <= 12:
        return {"outer": r, "tab": 9, "urlbar": 10, "inner": 8, "small": 6, "webview": 10, "scale": 100}
    return {"outer": r, "tab": 12, "urlbar": 16, "inner": 10, "small": 8, "webview": 14, "scale": 135}


def sanitize_text(value: Any, max_len: int = 80) -> str:
    """Strip control chars and cap length for safe plain-text display."""
    text = CONTROL_RE.sub("", str(value or "")).strip()
    return text[:max_len]


def sanitize_css_comment(value: Any, max_len: int = 80) -> str:
    """Make a string safe to place inside a CSS comment."""
    return sanitize_text(value, max_len).replace("/*", "/ *").replace("*/", "* /")


def read_bounded(path: pathlib.Path, max_bytes: int) -> str:
    """Read at most max_bytes of UTF-8 text from a file."""
    with path.open("rb") as fh:
        raw = fh.read(max_bytes)
    return raw.decode("utf-8", errors="replace")


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def rgb_to_hex(r: float, g: float, b: float) -> str:
    return "#{:02x}{:02x}{:02x}".format(
        max(0, min(255, int(round(r)))),
        max(0, min(255, int(round(g)))),
        max(0, min(255, int(round(b)))),
    )


def mix_hex(a: str, b: str, t: float) -> str:
    """Blend color a toward b by factor t in [0, 1]."""
    t = max(0.0, min(1.0, t))
    ar, ag, ab = hex_to_rgb(a)
    br, bg, bb = hex_to_rgb(b)
    return rgb_to_hex(ar + (br - ar) * t, ag + (bg - ag) * t, ab + (bb - ab) * t)


def rgba(hex_color: str, alpha: float) -> str:
    r, g, b = hex_to_rgb(hex_color)
    a = max(0.0, min(1.0, alpha))
    return f"rgba({r}, {g}, {b}, {a:.3f})"


def relative_luminance(hex_color: str) -> float:
    r, g, b = (c / 255.0 for c in hex_to_rgb(hex_color))
    def lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def contrast_text(bg_hex: str, dark_candidate: str, light_candidate: str) -> str:
    bg_lum = relative_luminance(bg_hex)
    def ratio(a: float, b: float) -> float:
        hi, lo = max(a, b), min(a, b)
        return (hi + 0.05) / (lo + 0.05)
    d_ratio = ratio(bg_lum, relative_luminance(dark_candidate))
    l_ratio = ratio(bg_lum, relative_luminance(light_candidate))
    return dark_candidate if d_ratio >= l_ratio else light_candidate


def atomic_write_text(path: pathlib.Path, content: str) -> None:
    """Atomically write UTF-8 text via a temporary sibling file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_config() -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_FILE.is_file():
        try:
            raw = json.loads(read_bounded(CONFIG_FILE, 16384))
            if isinstance(raw, dict):
                for key in (
                    "autoSync",
                    "autoRestart",
                    "styleChrome",
                    "stylePages",
                    "styleWeb",
                    "styleHome",
                    "matchMode",
                    "syncAllProfiles",
                ):
                    if isinstance(raw.get(key), bool):
                        cfg[key] = raw[key]
                preset = raw.get("preset")
                if isinstance(preset, str) and preset in VALID_PRESETS:
                    cfg["preset"] = preset
                corners = raw.get("corners")
                if isinstance(corners, str) and corners in VALID_CORNERS:
                    cfg["corners"] = corners
                font_family = raw.get("fontFamily")
                if isinstance(font_family, str):
                    cfg["fontFamily"] = sanitize_font_name(font_family)
        except (OSError, json.JSONDecodeError):
            pass
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write_text(CONFIG_FILE, json.dumps(cfg, indent=2) + "\n")


def load_status_cache() -> dict[str, Any]:
    if STATUS_FILE.is_file():
        try:
            raw = json.loads(read_bounded(STATUS_FILE, 32768))
            if isinstance(raw, dict):
                return raw
        except (OSError, json.JSONDecodeError):
            pass
    return {}


def save_status(status: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write_text(STATUS_FILE, json.dumps(status, indent=2) + "\n")


def parse_colors_toml(path: pathlib.Path) -> dict[str, str]:
    """Parse Omarchy's flat colors.toml safely with strict hex validation."""
    colors = dict(DEFAULT_COLORS)
    if not path.is_file():
        return colors
    raw = read_bounded(path, 65536)
    kv_re = re.compile(r'^\s*([a-z_]+)\s*=\s*["\']([^"\']+)["\']\s*(?:#.*)?$')
    for line in raw.splitlines():
        m = kv_re.match(line)
        if not m:
            continue
        key, val = m.group(1), m.group(2).strip()
        if key == "mode":
            if val in ("dark", "light"):
                colors["mode"] = val
        elif key in colors and HEX_RE.match(val):
            colors[key] = val.lower()

    # Fill missing mode from background luminance only if not explicit
    if "mode" not in raw:
        colors["mode"] = "light" if relative_luminance(colors["background"]) > 0.45 else "dark"
    return colors


def read_theme_info() -> dict[str, Any]:
    name = "default"
    if CURRENT_THEME_NAME_FILE.is_file():
        try:
            candidate = sanitize_text(read_bounded(CURRENT_THEME_NAME_FILE, 128), 64)
            if candidate:
                name = candidate
        except OSError:
            pass
    generation = ""
    if CURRENT_THEME_GEN_FILE.is_file():
        try:
            generation = sanitize_text(read_bounded(CURRENT_THEME_GEN_FILE, 64), 64)
        except OSError:
            pass
    colors = parse_colors_toml(CURRENT_THEME_DIR / "colors.toml")
    return {
        "name": name,
        "generation": generation,
        "mode": colors["mode"],
        "colors": colors,
    }


def discover_zen_profiles() -> list[dict[str, Any]]:
    """Locate Zen Browser profiles from ~/.config/zen (or legacy ~/.zen)."""
    roots = [HOME / ".config" / "zen", HOME / ".zen"]
    profiles: list[dict[str, Any]] = []
    for root in roots:
        ini_path = root / "profiles.ini"
        if not ini_path.is_file():
            continue
        install_defaults: set[str] = set()
        installs_path = root / "installs.ini"
        if installs_path.is_file():
            try:
                inst_cfg = configparser.ConfigParser(interpolation=None)
                inst_cfg.read_string(read_bounded(installs_path, 65536))
                for sec in inst_cfg.sections():
                    d = inst_cfg.get(sec, "Default", fallback="").strip()
                    if d:
                        install_defaults.add(d)
            except (OSError, configparser.Error):
                pass

        try:
            cfg = configparser.ConfigParser(interpolation=None)
            cfg.read_string(read_bounded(ini_path, 65536))
        except (OSError, configparser.Error):
            continue

        for sec in cfg.sections():
            if not sec.startswith("Profile"):
                continue
            rel_path = cfg.get(sec, "Path", fallback="").strip()
            if not rel_path:
                continue
            is_rel = cfg.get(sec, "IsRelative", fallback="1").strip() == "1"
            full_path = (root / rel_path) if is_rel else pathlib.Path(rel_path)
            if not full_path.is_dir():
                continue
            name = sanitize_text(cfg.get(sec, "Name", fallback=full_path.name), 64)
            is_install_default = rel_path in install_defaults
            is_default_flag = cfg.get(sec, "Default", fallback="0").strip() == "1"
            profiles.append({
                "name": name,
                "path": str(full_path),
                "relativePath": rel_path,
                "isDefault": is_install_default or is_default_flag,
                "isInstallDefault": is_install_default,
            })
        if profiles:
            break

    # Put the install-locked default profile first, then Default=1, then others.
    profiles.sort(key=lambda p: (not p["isInstallDefault"], not p["isDefault"], p["name"].lower()))
    return profiles


def select_target_profiles(profiles: list[dict[str, Any]], sync_all: bool) -> list[dict[str, Any]]:
    if not profiles:
        return []
    if sync_all:
        return profiles
    return [profiles[0]]


def is_zen_running() -> tuple[bool, float]:
    """Return (running, earliest_start_epoch) by scanning /proc directly."""
    running = False
    latest_start = 0.0
    clk_tck = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
    try:
        uptime_s = float(pathlib.Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
        now = dt.datetime.now(dt.timezone.utc).timestamp()
        boot_time = now - uptime_s
    except (OSError, ValueError, IndexError):
        boot_time = 0.0

    try:
        for entry in pathlib.Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                comm = (entry / "comm").read_text(encoding="utf-8", errors="ignore").strip()
                if comm not in ("zen", "zen-bin", "zen-browser"):
                    continue
                stat_text = (entry / "stat").read_text(encoding="utf-8", errors="ignore")
                rparen = stat_text.rfind(")")
                if rparen == -1:
                    continue
                fields = stat_text[rparen + 2 :].split()
                if len(fields) > 19 and boot_time > 0:
                    start_ticks = float(fields[19])
                    proc_start = boot_time + (start_ticks / clk_tck)
                    if proc_start > latest_start:
                        latest_start = proc_start
                running = True
            except OSError:
                continue
    except OSError:
        pass
    return running, latest_start


def find_zen_main_pids() -> list[int]:
    """Return PIDs of main Zen Browser parent processes (excluding child/content processes)."""
    pids: list[int] = []
    try:
        for entry in pathlib.Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                comm = (entry / "comm").read_text(encoding="utf-8", errors="ignore").strip()
                if comm not in ("zen", "zen-bin", "zen-browser"):
                    continue
                raw_cmd = (entry / "cmdline").read_bytes()
                args = [a.decode("utf-8", errors="ignore") for a in raw_cmd.split(b"\x00") if a]
                # Skip helper/content/GPU/socket child processes.
                if "-contentproc" in args:
                    continue
                pids.append(int(entry.name))
            except (OSError, ValueError):
                continue
    except OSError:
        pass
    return pids


def restart_zen_gracefully(timeout_s: float = 6.0) -> bool:
    """Gracefully close Zen Browser (SIGTERM) and relaunch it detached."""
    zen_bin = shutil.which("zen-browser") or shutil.which("zen")
    if not zen_bin:
        return False

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = STATE_DIR / "restart.lock"
    try:
        with lock_path.open("w", encoding="utf-8") as lock_fh:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False

            main_pids = find_zen_main_pids()
            if not main_pids:
                return False

            for pid in main_pids:
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass

            deadline = time.monotonic() + max(1.0, timeout_s)
            while time.monotonic() < deadline:
                running, _ = is_zen_running()
                if not running:
                    break
                time.sleep(0.15)
            else:
                # Did not exit cleanly; avoid spawning a duplicate instance.
                return False

            # Short settle delay so profile lock files are completely released.
            time.sleep(0.25)
            uwsm_bin = shutil.which("uwsm")
            launch_cmd = [uwsm_bin, "app", "--", zen_bin] if uwsm_bin else [zen_bin]
            subprocess.Popen(
                launch_cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
            return True
    except (OSError, subprocess.SubprocessError):
        return False


def replace_managed_block(existing: str, begin: str, end: str, block: str) -> str:
    """Replace or append a clearly delimited managed block while preserving user content."""
    pattern = re.compile(
        re.escape(begin) + r".*?" + re.escape(end) + r"\n?",
        re.DOTALL,
    )
    if not block:
        # Remove managed block cleanly if disabled.
        updated = pattern.sub("", existing)
        return updated.strip() + "\n" if updated.strip() else ""

    wrapped = f"{begin}\n{block.rstrip()}\n{end}\n"
    if pattern.search(existing):
        return pattern.sub(lambda _: wrapped, existing, count=1)
    if existing.strip():
        return existing.rstrip() + "\n\n" + wrapped
    return wrapped


def sync_wallpaper_link(chrome_dir: pathlib.Path) -> str:
    """Symlink the active Omarchy wallpaper inside chrome/ and return its filename."""
    # Remove any previous omarchy-wallpaper.* links so extensions never conflict.
    for old in chrome_dir.glob("omarchy-wallpaper.*"):
        if old.is_symlink() or old.is_file():
            try:
                old.unlink()
            except OSError:
                pass
    try:
        target = CURRENT_BACKGROUND_LINK.resolve(strict=True)
    except OSError:
        return ""
    if not target.is_file():
        return ""
    ext = target.suffix.lower()
    if ext not in ALLOWED_BG_EXTS:
        return ""
    link_name = f"omarchy-wallpaper{ext}"
    link_path = chrome_dir / link_name
    try:
        link_path.symlink_to(target)
        return link_name
    except OSError:
        return ""


def generate_home_html(
    theme_name: str,
    c: dict[str, str],
    preset: str,
    corners: str,
    font_family: str,
    wallpaper_file: str,
    revision: str = "",
) -> str:
    """Generate a self-contained, offline-safe themed Zen Browser startpage."""
    is_light = c["mode"] == "light"
    bg = c["background"]
    dark_bg = c["dark_background"]
    darker_bg = c["darker_background"]
    light_bg = c["lighter_background"]
    fg = c["foreground"]
    dim_fg = c["dark_foreground"]
    accent = c["accent"]
    red = c["red"]
    yellow = c["yellow"]
    green = c["green"]
    blue = c["blue"]
    magenta = c["magenta"]
    on_accent = contrast_text(
        accent,
        darker_bg if not is_light else fg,
        c["bright_foreground"] if not is_light else "#ffffff",
    )
    radii = corner_metrics(corners)
    safe_name = sanitize_text(theme_name, 64)
    safe_font = sanitize_font_name(font_family)
    if safe_font == "@omarchy":
        safe_font = ""
    font_css = (
        f'"{safe_font}", system-ui, sans-serif'
        if safe_font
        else 'system-ui, -apple-system, "Segoe UI", sans-serif'
    )
    card_bg = rgba(dark_bg if not is_light else bg, 0.72 if wallpaper_file else 0.90)
    tile_bg = rgba(bg if not is_light else light_bg, 0.62 if wallpaper_file else 0.85)
    border_col = rgba(accent if preset == "tinted" else fg, 0.28 if preset == "tinted" else 0.14)
    border_hot = rgba(accent, 0.72)
    scrim_a = 0.72 if not is_light else 0.78
    scrim_b = 0.88 if not is_light else 0.90
    wp_css = f'url("{wallpaper_file}")' if wallpaper_file else "none"
    grid_col = rgba(fg, 0.045 if not is_light else 0.055)
    glow_a = rgba(accent, 0.22 if preset == "tinted" else 0.14)
    glow_b = rgba(magenta if not is_light else blue, 0.12 if preset != "minimal" else 0.06)

    # Escape JSON-embedded theme name safely for inline <script>
    theme_json = json.dumps(safe_name).replace("<", "\\u003c").replace(">", "\\u003e")
    mode_json = json.dumps(c["mode"])
    rev_json = json.dumps(sanitize_text(revision, 64))
    swatches_json = json.dumps([dark_bg, bg, light_bg, fg, accent, red, yellow, green, blue, magenta])

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="{"light" if is_light else "dark"}">
  <title>New Tab · {safe_name.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")}</title>
  <style>
    :root {{
      --bg: {bg};
      --dark-bg: {dark_bg};
      --fg: {fg};
      --dim: {dim_fg};
      --accent: {accent};
      --on-accent: {on_accent};
      --red: {red};
      --yellow: {yellow};
      --green: {green};
      --blue: {blue};
      --magenta: {magenta};
      --card: {card_bg};
      --tile: {tile_bg};
      --border: {border_col};
      --border-hot: {border_hot};
      --r-outer: {radii['outer']}px;
      --r-inner: {radii['inner']}px;
      --r-small: {radii['small']}px;
      --font: {font_css};
    }}

    * {{
      box-sizing: border-box;
      margin: 0;
      padding: 0;
    }}

    html, body {{
      min-height: 100vh;
      width: 100%;
      background-color: var(--bg);
      color: var(--fg);
      font-family: var(--font);
      overflow-x: hidden;
      -webkit-font-smoothing: antialiased;
    }}

    body {{
      min-height: 100vh;
      display: grid;
      place-items: center;
      position: relative;
      padding: 32px;
    }}

    .backdrop {{
      position: fixed;
      inset: 0;
      background-image:
        radial-gradient(60% 55% at 18% 18%, {glow_a}, transparent 70%),
        radial-gradient(50% 50% at 84% 80%, {glow_b}, transparent 70%),
        linear-gradient(155deg, {rgba(darker_bg if not is_light else bg, scrim_a)}, {rgba(dark_bg if not is_light else light_bg, scrim_b)}),
        {wp_css};
      background-size: cover;
      background-position: center;
      background-repeat: no-repeat;
      z-index: 0;
    }}

    .grid-overlay {{
      position: fixed;
      inset: 0;
      background-image:
        linear-gradient(to right, {grid_col} 1px, transparent 1px),
        linear-gradient(to bottom, {grid_col} 1px, transparent 1px);
      background-size: 44px 44px;
      mask-image: radial-gradient(ellipse 75% 70% at 50% 50%, black 35%, transparent 100%);
      -webkit-mask-image: radial-gradient(ellipse 75% 70% at 50% 50%, black 35%, transparent 100%);
      pointer-events: none;
      z-index: 1;
    }}

    .shell {{
      position: relative;
      z-index: 2;
      width: min(720px, 100%);
      display: flex;
      flex-direction: column;
      gap: 20px;
      animation: enter 240ms cubic-bezier(0.22, 1, 0.36, 1) both;
    }}

    @keyframes enter {{
      from {{ opacity: 0; transform: translateY(8px) scale(0.985); }}
      to {{ opacity: 1; transform: translateY(0) scale(1); }}
    }}

    .hero {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      padding: 0;
    }}

    .clock-wrap {{
      display: flex;
      flex-direction: column;
      gap: 4px;
    }}

    .clock {{
      font-size: clamp(3rem, 7vw, 4.6rem);
      font-weight: 600;
      letter-spacing: -0.04em;
      line-height: 0.95;
      font-variant-numeric: tabular-nums;
      color: var(--fg);
      text-shadow: 0 2px 24px {rgba(darker_bg if not is_light else bg, 0.5)};
    }}

    .clock-period {{
      font-size: 0.34em;
      font-weight: 500;
      letter-spacing: 0.04em;
      margin-left: 0.25em;
      color: {mix_hex(fg, dim_fg, 0.35)};
      vertical-align: baseline;
    }}

    .date {{
      font-size: 0.95rem;
      color: {mix_hex(fg, dim_fg, 0.35)};
      letter-spacing: 0.02em;
    }}

    .theme-meta {{
      display: flex;
      flex-direction: column;
      align-items: flex-end;
      gap: 8px;
    }}

    .badge {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 6px 12px;
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: var(--r-small);
      font-size: 0.78rem;
      letter-spacing: 0.03em;
      backdrop-filter: blur(14px);
    }}

    .badge-dot {{
      width: 7px;
      height: 7px;
      border-radius: {0 if radii["outer"] == 0 else 999}px;
      background: var(--accent);
      box-shadow: 0 0 10px {rgba(accent, 0.65)};
    }}

    .swatches {{
      display: flex;
      gap: 4px;
      justify-content: flex-end;
    }}

    .swatch {{
      width: 12px;
      height: 5px;
      border-radius: {0 if radii["outer"] == 0 else 2}px;
      border: 1px solid {rgba(fg, 0.14)};
    }}

    .search-wrap {{
      position: relative;
      z-index: 10;
    }}

    .search-card {{
      display: flex;
      align-items: center;
      gap: 10px;
      padding: 8px 10px 8px 10px;
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: var(--r-outer);
      backdrop-filter: blur(16px);
      transition: border-color 140ms ease, box-shadow 140ms ease;
    }}

    .search-card:focus-within {{
      border-color: var(--border-hot);
      box-shadow: 0 0 0 1px {rgba(accent, 0.30)}, 0 16px 40px {rgba(darker_bg if not is_light else fg, 0.22)};
    }}

    .engine-picker {{
      position: relative;
      flex: 0 0 auto;
    }}

    .engine-btn {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      border: 1px solid var(--border);
      background: {rgba(fg, 0.06)};
      color: var(--fg);
      font-family: inherit;
      font-size: 0.78rem;
      font-weight: 600;
      padding: 6px 9px;
      border-radius: var(--r-small);
      cursor: pointer;
      white-space: nowrap;
      transition: background 120ms ease, border-color 120ms ease;
    }}

    .engine-btn:hover,
    .engine-btn[aria-expanded="true"] {{
      background: {rgba(accent, 0.16)};
      border-color: var(--border-hot);
    }}

    .engine-icon {{
      width: 16px;
      height: 16px;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      flex: 0 0 16px;
    }}

    .engine-icon svg {{
      width: 16px;
      height: 16px;
      display: block;
    }}

    .engine-chevron {{
      width: 12px;
      height: 12px;
      opacity: 0.65;
      transition: transform 140ms ease;
    }}

    .engine-btn[aria-expanded="true"] .engine-chevron {{
      transform: rotate(180deg);
    }}

    .engine-menu {{
      margin-top: 8px;
      padding: 6px;
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: var(--r-inner);
      backdrop-filter: blur(16px);
      display: none;
      grid-template-columns: repeat(6, minmax(0, 1fr));
      gap: 6px;
    }}

    .engine-menu.open {{
      display: grid;
      animation: menuIn 140ms cubic-bezier(0.22, 1, 0.36, 1) both;
    }}

    @keyframes menuIn {{
      from {{ opacity: 0; transform: translateY(-4px); }}
      to {{ opacity: 1; transform: translateY(0); }}
    }}

    .engine-option {{
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 7px;
      width: 100%;
      border: 1px solid transparent;
      background: transparent;
      color: var(--fg);
      font-family: inherit;
      font-size: 0.78rem;
      padding: 7px 8px;
      border-radius: var(--r-small);
      cursor: pointer;
      white-space: nowrap;
      overflow: hidden;
      transition: background 110ms ease, border-color 110ms ease;
    }}

    .engine-option:hover {{
      background: {rgba(fg, 0.08)};
      border-color: var(--border);
    }}

    .engine-option.active {{
      background: {rgba(accent, 0.22)};
      border-color: {rgba(accent, 0.55)};
      color: var(--fg);
    }}

    .engine-opt-name {{
      font-weight: 500;
      overflow: hidden;
      text-overflow: ellipsis;
    }}

    .search-input {{
      flex: 1;
      min-width: 0;
      border: 0;
      outline: none;
      background: transparent;
      color: var(--fg);
      font-family: inherit;
      font-size: 0.98rem;
      padding: 6px 2px;
    }}

    .search-input::placeholder {{
      color: {mix_hex(fg, dim_fg, 0.55)};
    }}

    .go-btn {{
      border: 1px solid {rgba(accent, 0.55)};
      background: {rgba(accent, 0.18)};
      color: var(--fg);
      font-family: inherit;
      font-size: 0.8rem;
      font-weight: 600;
      padding: 7px 14px;
      border-radius: var(--r-small);
      cursor: pointer;
      transition: background 120ms ease, color 120ms ease;
    }}

    .go-btn:hover {{
      background: var(--accent);
      color: var(--on-accent);
    }}

    .section-head {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      padding: 0;
      margin-bottom: -8px;
    }}

    .section-title {{
      font-size: 0.74rem;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.09em;
      color: {mix_hex(fg, dim_fg, 0.48)};
    }}

    .section-actions {{
      display: flex;
      align-items: center;
      gap: 6px;
    }}

    .ghost-btn {{
      display: inline-flex;
      align-items: center;
      gap: 5px;
      border: 1px solid transparent;
      background: transparent;
      color: {mix_hex(fg, dim_fg, 0.40)};
      font-family: inherit;
      font-size: 0.74rem;
      font-weight: 500;
      padding: 4px 8px;
      border-radius: var(--r-small);
      cursor: pointer;
      transition: background 120ms ease, color 120ms ease, border-color 120ms ease;
    }}

    .ghost-btn:hover,
    .ghost-btn.active {{
      color: var(--fg);
      background: {rgba(fg, 0.07)};
      border-color: var(--border);
    }}

    .ghost-btn svg {{
      width: 12px;
      height: 12px;
    }}

    .tiles {{
      display: flex;
      flex-wrap: wrap;
      justify-content: center;
      gap: 10px;
    }}

    .tile-wrap {{
      position: relative;
      flex: 0 0 calc((100% - 30px) / 4);
      min-width: 0;
    }}

    .tile {{
      display: flex;
      align-items: center;
      gap: 11px;
      padding: 12px 14px;
      background: var(--tile);
      border: 1px solid var(--border);
      border-radius: var(--r-inner);
      color: var(--fg);
      text-decoration: none;
      backdrop-filter: blur(12px);
      transition: border-color 140ms ease, background 140ms ease;
      min-width: 0;
    }}

    .tile:hover {{
      border-color: var(--border-hot);
      background: {rgba(accent, 0.14)};
    }}

    .tile-badge {{
      width: 30px;
      height: 30px;
      flex: 0 0 30px;
      display: grid;
      place-items: center;
      border-radius: var(--r-small);
      font-size: 0.76rem;
      font-weight: 700;
      background: {rgba(fg, 0.07)};
      color: var(--tile-accent, var(--accent));
      border: 1px solid {rgba(fg, 0.10)};
      overflow: hidden;
      position: relative;
    }}

    .tile-favicon {{
      width: 18px;
      height: 18px;
      object-fit: contain;
      display: block;
      border-radius: {0 if radii["outer"] == 0 else 3}px;
    }}

    .tile-badge svg {{
      width: 16px;
      height: 16px;
      display: block;
    }}

    .tile-fallback {{
      font-size: 0.72rem;
      font-weight: 700;
      letter-spacing: 0.02em;
    }}

    .tile-meta {{
      min-width: 0;
      display: flex;
      flex-direction: column;
      gap: 1px;
    }}

    .tile-title {{
      font-size: 0.85rem;
      font-weight: 600;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}

    .tile-sub {{
      font-size: 0.7rem;
      color: {mix_hex(fg, dim_fg, 0.48)};
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}

    .tile-tools {{
      position: absolute;
      top: 5px;
      right: 5px;
      display: none;
      gap: 3px;
      z-index: 3;
    }}

    .editing .tile-tools {{
      display: flex;
    }}

    .editing .tile {{
      padding-right: 46px;
      border-style: dashed;
      border-color: {rgba(accent, 0.42)};
    }}

    .editing .tile:hover {{
      transform: none;
    }}

    .icon-btn {{
      width: 22px;
      height: 22px;
      display: grid;
      place-items: center;
      border: 1px solid var(--border);
      border-radius: var(--r-small);
      background: {rgba(dark_bg if not is_light else bg, 0.92)};
      color: var(--fg);
      font-family: inherit;
      font-size: 0.72rem;
      line-height: 1;
      cursor: pointer;
      transition: border-color 110ms ease, background 110ms ease, color 110ms ease;
    }}

    .icon-btn:hover {{
      border-color: var(--border-hot);
      background: {rgba(accent, 0.20)};
    }}

    .icon-btn.danger:hover {{
      border-color: {rgba(red, 0.75)};
      background: {rgba(red, 0.24)};
      color: {red};
    }}

    .add-tile {{
      display: none;
      flex: 0 0 calc((100% - 30px) / 4);
      align-items: center;
      justify-content: center;
      gap: 7px;
      padding: 12px 14px;
      min-height: 56px;
      background: {rgba(fg, 0.03)};
      border: 1px dashed var(--border);
      border-radius: var(--r-inner);
      color: {mix_hex(fg, dim_fg, 0.35)};
      font-family: inherit;
      font-size: 0.82rem;
      font-weight: 500;
      cursor: pointer;
      transition: border-color 120ms ease, color 120ms ease, background 120ms ease;
    }}

    .editing .add-tile,
    .add-tile.force-show {{
      display: flex;
    }}

    .add-tile:hover {{
      border-color: var(--border-hot);
      color: var(--fg);
      background: {rgba(accent, 0.10)};
    }}

    .editor-panel {{
      display: none;
      flex-direction: column;
      gap: 10px;
      padding: 14px;
      background: var(--card);
      border: 1px solid var(--border-hot);
      border-radius: var(--r-inner);
      backdrop-filter: blur(16px);
    }}

    .editor-panel.open {{
      display: flex;
      animation: menuIn 150ms cubic-bezier(0.22, 1, 0.36, 1) both;
    }}

    .editor-head {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      font-size: 0.8rem;
      font-weight: 600;
    }}

    .editor-fields {{
      display: grid;
      grid-template-columns: 1fr 1.6fr;
      gap: 8px;
    }}

    .editor-input {{
      width: 100%;
      padding: 8px 10px;
      border: 1px solid var(--border);
      border-radius: var(--r-small);
      background: {rgba(darker_bg if not is_light else bg, 0.72)};
      color: var(--fg);
      font-family: inherit;
      font-size: 0.84rem;
      outline: none;
    }}

    .editor-input:focus {{
      border-color: var(--border-hot);
    }}

    .editor-row {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
    }}

    .editor-error {{
      font-size: 0.74rem;
      color: {red};
      min-height: 1em;
    }}

    .editor-btns {{
      display: flex;
      gap: 6px;
    }}

    .btn-small {{
      border: 1px solid var(--border);
      background: {rgba(fg, 0.05)};
      color: var(--fg);
      font-family: inherit;
      font-size: 0.78rem;
      font-weight: 500;
      padding: 6px 12px;
      border-radius: var(--r-small);
      cursor: pointer;
    }}

    .btn-small:hover {{
      border-color: var(--border-hot);
    }}

    .btn-small.primary {{
      border-color: {rgba(accent, 0.6)};
      background: {rgba(accent, 0.22)};
      font-weight: 600;
    }}

    .btn-small.primary:hover {{
      background: var(--accent);
      color: var(--on-accent);
    }}

    .footer {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 0.72rem;
      color: {mix_hex(fg, dim_fg, 0.52)};
      padding: 0;
    }}

    .kbd {{
      display: inline-block;
      padding: 1px 6px;
      border: 1px solid var(--border);
      border-radius: var(--r-small);
      background: {rgba(fg, 0.05)};
      color: var(--fg);
      font-family: inherit;
      font-size: 0.68rem;
    }}

    @media (max-width: 660px) {{
      .hero {{ flex-direction: column; align-items: flex-start; }}
      .theme-meta {{ align-items: flex-start; }}
      .swatches {{ justify-content: flex-start; }}
      .engine-menu {{ grid-template-columns: repeat(3, minmax(0, 1fr)); }}
      .tile-wrap, .add-tile {{ flex: 0 0 calc((100% - 10px) / 2); }}
      .editor-fields {{ grid-template-columns: 1fr; }}
    }}
  </style>
</head>
<body>
  <div class="backdrop" aria-hidden="true"></div>
  <div class="grid-overlay" aria-hidden="true"></div>

  <main class="shell" id="shell">
    <section class="hero">
      <div class="clock-wrap">
        <div class="clock" id="clock">--:--</div>
        <div class="date" id="date"></div>
      </div>
      <div class="theme-meta">
        <div class="badge">
          <span class="badge-dot"></span>
          <span id="themeBadge"></span>
        </div>
        <div class="swatches" id="swatches" aria-hidden="true"></div>
      </div>
    </section>

    <div class="search-wrap" id="searchWrap">
      <form class="search-card" id="searchForm" autocomplete="off">
        <div class="engine-picker" id="enginePicker">
          <button type="button" class="engine-btn" id="engineBtn" aria-haspopup="listbox" aria-expanded="false" aria-label="Choose search engine">
            <span class="engine-icon" id="engineIcon"></span>
            <svg class="engine-chevron" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M4 6l4 4 4-4"/>
            </svg>
          </button>
        </div>
        <input
          type="text"
          class="search-input"
          id="searchInput"
          placeholder="Search or enter an address…"
          spellcheck="false"
          autofocus
        >
        <button type="submit" class="go-btn">Go</button>
      </form>
      <div class="engine-menu" id="engineMenu" role="listbox" aria-label="Search engines"></div>
    </div>

    <div class="section-head">
      <span class="section-title">Top Sites</span>
      <div class="section-actions">
        <button type="button" class="ghost-btn" id="resetBtn" style="display:none;">Reset</button>
        <button type="button" class="ghost-btn" id="editBtn">
          <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M11.5 2.5l2 2L5 13H3v-2l8.5-8.5z"/>
          </svg>
          <span id="editBtnLabel">Customize</span>
        </button>
      </div>
    </div>

    <section class="tiles" id="tiles" aria-label="Top sites"></section>

    <form class="editor-panel" id="siteEditor" autocomplete="off">
      <div class="editor-head">
        <span id="editorTitle">Add Site</span>
      </div>
      <div class="editor-fields">
        <input type="text" class="editor-input" id="siteTitleInput" placeholder="Name (e.g. GitHub)" maxlength="40" required>
        <input type="text" class="editor-input" id="siteUrlInput" placeholder="URL (e.g. https://github.com)" maxlength="240" required>
      </div>
      <div class="editor-row">
        <span class="editor-error" id="editorError"></span>
        <div class="editor-btns">
          <button type="button" class="btn-small" id="cancelEditBtn">Cancel</button>
          <button type="submit" class="btn-small primary" id="saveSiteBtn">Save Site</button>
        </div>
      </div>
    </form>

    <footer class="footer">
      <span id="greeting"></span>
      <span><kbd class="kbd">/</kbd> search · <kbd class="kbd">Alt+E</kbd> switch engine</span>
    </footer>
  </main>

  <script>
    (function() {{
      const THEME = {theme_json};
      const MODE = {mode_json};
      const INITIAL_REV = {rev_json};
      const SWATCHES = {swatches_json};
      const MAX_SITES = 16;
      const STORAGE_SITES = "omarchy-zen-sites-v1";
      const STORAGE_ENGINE = "omarchy-zen-engine";
      const SVG_NS = "http://www.w3.org/2000/svg";

      const ENGINES = [
        {{ key: "ddg", name: "DuckDuckGo", short: "DDG", placeholder: "Search DuckDuckGo or enter an address…", url: "https://duckduckgo.com/?q=" }},
        {{ key: "google", name: "Google", short: "Google", placeholder: "Search Google or enter an address…", url: "https://www.google.com/search?q=" }},
        {{ key: "arch", name: "Arch Wiki", short: "Arch", placeholder: "Search Arch Wiki or enter an address…", url: "https://wiki.archlinux.org/index.php?search=" }},
        {{ key: "github", name: "GitHub", short: "GitHub", placeholder: "Search GitHub or enter an address…", url: "https://github.com/search?q=" }},
        {{ key: "youtube", name: "YouTube", short: "YouTube", placeholder: "Search YouTube or enter an address…", url: "https://www.youtube.com/results?search_query=" }},
        {{ key: "brave", name: "Brave Search", short: "Brave", placeholder: "Search Brave or enter an address…", url: "https://search.brave.com/search?q=" }}
      ];

      const DEFAULT_SITES = [
        {{ title: "GitHub", url: "https://github.com", color: {json.dumps(fg)} }},
        {{ title: "YouTube", url: "https://www.youtube.com", color: {json.dumps(red)} }},
        {{ title: "Reddit", url: "https://www.reddit.com", color: {json.dumps(c["orange"])} }},
        {{ title: "Arch Wiki", url: "https://wiki.archlinux.org", color: {json.dumps(blue)} }},
        {{ title: "Hacker News", url: "https://news.ycombinator.com", color: {json.dumps(yellow)} }},
        {{ title: "Omarchy", url: "https://omarchy.org", color: {json.dumps(green)} }},
        {{ title: "MDN Docs", url: "https://developer.mozilla.org", color: {json.dumps(c["cyan"])} }},
        {{ title: "Localhost", url: "http://localhost:3000", color: {json.dumps(magenta)} }}
      ];

      function el(tag, attrs, children) {{
        const node = document.createElementNS(SVG_NS, tag);
        if (attrs) {{
          Object.keys(attrs).forEach(k => node.setAttribute(k, String(attrs[k])));
        }}
        if (children) children.forEach(ch => node.appendChild(ch));
        return node;
      }}

      function buildEngineSvg(key) {{
        switch (key) {{
          case "google":
            return el("svg", {{ viewBox: "0 0 24 24", "aria-hidden": "true" }}, [
              el("path", {{ fill: "#EA4335", d: "M12 10.2v3.9h5.5c-.24 1.25-.95 2.31-2.02 3.02l3.27 2.54c1.9-1.75 3-4.33 3-7.4 0-.71-.06-1.4-.18-2.06H12z" }}),
              el("path", {{ fill: "#4285F4", d: "M12 22c2.7 0 4.97-.9 6.62-2.43l-3.27-2.54c-.9.6-2.05.96-3.35.96-2.58 0-4.76-1.74-5.54-4.08H3.09v2.62A10 10 0 0 0 12 22z" }}),
              el("path", {{ fill: "#FBBC05", d: "M6.46 13.91A6 6 0 0 1 6.14 12c0-.66.11-1.31.32-1.91V7.47H3.09A10 10 0 0 0 2 12c0 1.61.39 3.14 1.09 4.53l3.37-2.62z" }}),
              el("path", {{ fill: "#34A853", d: "M12 6.01c1.47 0 2.79.5 3.83 1.5l2.87-2.87C16.96 3.02 14.7 2 12 2a10 10 0 0 0-8.91 5.47l3.37 2.62C7.24 7.75 9.42 6.01 12 6.01z" }})
            ]);
          case "ddg":
            return el("svg", {{ viewBox: "0 0 24 24", "aria-hidden": "true" }}, [
              el("circle", {{ cx: "12", cy: "12", r: "10", fill: "#DE5833" }}),
              el("path", {{ fill: "#FFF", d: "M11.6 5.6c-2.5 0-4.1 1.6-4.1 4.1 0 1.3.2 3.1.4 4.8.1 1.1.8 2.9 1 3.9h5.3c-.2-.9-.1-1.6.1-2.5 1.3-.3 2.8-.6 2.8-1.4 0-.7-1.1-.8-2.3-.9-.5 0-1-.1-1.3-.2-.1-.5-.1-1.1-.1-1.6 0-1.9-.6-3.7-1.8-6.2z" }}),
              el("circle", {{ cx: "10.3", cy: "9.8", r: "0.75", fill: "#2E4057" }}),
              el("circle", {{ cx: "12.5", cy: "9.8", r: "0.75", fill: "#2E4057" }}),
              el("path", {{ fill: "#F7C948", d: "M12 11.4c1.5-.3 3.7-.4 4.2.5.4.8-1.4 1.2-3.4 1.2-1 0-1.6-.4-1.6-.9s.2-.7.8-.8z" }})
            ]);
          case "arch":
            return el("svg", {{ viewBox: "0 0 24 24", "aria-hidden": "true" }}, [
              el("path", {{ fill: "#1793D1", d: "M12 2.2c-.9 2.2-1.4 3.6-2.4 5.7.6.6 1.3 1.4 2.5 2.2-1.3-.5-2.2-1.1-2.8-1.6C8 11.1 6.1 14.8 2.2 21.8c3-1.7 5.3-2.8 7.5-3.2-.1-.4-.1-.9-.1-1.4l.01-.32c.06-2.26 1.24-3.99 2.63-3.87 1.39.12 2.47 2.04 2.41 4.3a7 7 0 0 1-.16 1.31c2.17.42 4.46 1.47 7.31 3.18-.57-1.05-1.07-1.99-1.56-2.89-.76-.59-1.56-1.36-3.18-2.2 1.12.29 1.92.63 2.55 1.01C14.7 8.43 14.28 7.21 12 2.2z" }})
            ]);
          case "github":
            return el("svg", {{ viewBox: "0 0 24 24", fill: "currentColor", "aria-hidden": "true" }}, [
              el("path", {{ d: "M12 2C6.48 2 2 6.58 2 12.24c0 4.52 2.87 8.35 6.84 9.7.5.1.68-.22.68-.49 0-.24-.01-1.04-.01-1.88-2.78.62-3.37-1.21-3.37-1.21-.45-1.18-1.11-1.5-1.11-1.5-.91-.64.07-.62.07-.62 1 .07 1.53 1.05 1.53 1.05.9 1.57 2.35 1.12 2.92.85.09-.66.35-1.12.64-1.37-2.22-.26-4.56-1.14-4.56-5.07 0-1.12.39-2.03 1.03-2.75-.1-.26-.45-1.3.1-2.71 0 0 .84-.27 2.75 1.05A9.3 9.3 0 0 1 12 6.88c.85 0 1.7.12 2.5.35 1.9-1.32 2.74-1.05 2.74-1.05.55 1.41.2 2.45.1 2.71.64.72 1.03 1.63 1.03 2.75 0 3.94-2.34 4.8-4.57 5.06.36.32.68.94.68 1.9 0 1.37-.01 2.48-.01 2.81 0 .27.18.6.69.49A10.22 10.22 0 0 0 22 12.24C22 6.58 17.52 2 12 2z" }})
            ]);
          case "youtube":
            return el("svg", {{ viewBox: "0 0 24 24", "aria-hidden": "true" }}, [
              el("rect", {{ x: "2", y: "5", width: "20", height: "14", rx: "4", fill: "#FF0033" }}),
              el("path", {{ fill: "#FFF", d: "M10 9.2l5.2 2.8L10 14.8z" }})
            ]);
          case "brave":
            return el("svg", {{ viewBox: "0 0 24 24", "aria-hidden": "true" }}, [
              el("path", {{ fill: "#FB542B", d: "M12 2l6.5 2.4 1.7 3.8-1.5 7.4L12 22l-6.7-6.4-1.5-7.4 1.7-3.8L12 2z" }}),
              el("path", {{ fill: "#FFF", d: "M12 6.2l3.8 1.6-.9 2.9 1.6 1.9-4.5 5.4-4.5-5.4 1.6-1.9-.9-2.9L12 6.2z" }})
            ]);
          default:
            return el("svg", {{ viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "2" }}, [
              el("circle", {{ cx: "11", cy: "11", r: "7" }}),
              el("path", {{ d: "M20 20l-4-4" }})
            ]);
        }}
      }}

      function buildLocalIconSvg() {{
        return el("svg", {{ viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "1.9", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" }}, [
          el("path", {{ d: "M4 6h16v12H4z" }}),
          el("path", {{ d: "M8 10l2.5 2L8 14" }}),
          el("path", {{ d: "M13 14h3" }})
        ]);
      }}

      function normalizeUrl(raw) {{
        const trimmed = String(raw || "").trim();
        if (!trimmed) return "";
        const withScheme = /^[a-z][a-z0-9+.-]*:/i.test(trimmed) ? trimmed : "https://" + trimmed;
        try {{
          const parsed = new URL(withScheme);
          if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return "";
          if (!parsed.hostname) return "";
          return parsed.href;
        }} catch (_) {{
          return "";
        }}
      }}

      function isLocalHost(hostname) {{
        const h = String(hostname || "").toLowerCase();
        if (h === "localhost" || h === "127.0.0.1" || h === "::1" || h.endsWith(".local")) return true;
        if (/^10\\.|^192\\.168\\.|^172\\.(1[6-9]|2\\d|3[01])\\./.test(h)) return true;
        return false;
      }}

      function getHostLabel(url) {{
        try {{
          const u = new URL(url);
          const host = u.hostname.replace(/^www\\./, "");
          return u.port ? host + ":" + u.port : host;
        }} catch (_) {{
          return url;
        }}
      }}

      function getMonogram(title) {{
        const parts = String(title || "?").trim().split(/\\s+/);
        if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
        return parts[0].slice(0, 2).toUpperCase();
      }}

      function loadSites() {{
        try {{
          const raw = localStorage.getItem(STORAGE_SITES);
          if (raw) {{
            const parsed = JSON.parse(raw);
            if (Array.isArray(parsed)) {{
              return parsed
                .filter(s => s && typeof s.title === "string" && typeof s.url === "string")
                .map(s => ({{
                  title: s.title.trim().slice(0, 40),
                  url: normalizeUrl(s.url),
                  color: typeof s.color === "string" && /^#[0-9a-fA-F]{{6}}$/.test(s.color) ? s.color : {json.dumps(accent)}
                }}))
                .filter(s => s.title && s.url)
                .slice(0, MAX_SITES);
            }}
          }}
        }} catch (_) {{}}
        return DEFAULT_SITES.map(s => ({{ ...s }}));
      }}

      function saveSites() {{
        try {{
          localStorage.setItem(STORAGE_SITES, JSON.stringify(sites));
        }} catch (_) {{}}
      }}

      let sites = loadSites();
      let editing = false;
      let editingIndex = -1;
      let engineIdx = 0;

      try {{
        const saved = localStorage.getItem(STORAGE_ENGINE);
        const found = ENGINES.findIndex(e => e.key === saved);
        if (found >= 0) engineIdx = found;
      }} catch (_) {{}}

      const shellEl = document.getElementById("shell");
      const clockEl = document.getElementById("clock");
      const dateEl = document.getElementById("date");
      const greetingEl = document.getElementById("greeting");
      const badgeEl = document.getElementById("themeBadge");
      const swatchesEl = document.getElementById("swatches");
      const tilesEl = document.getElementById("tiles");
      const engineBtn = document.getElementById("engineBtn");
      const engineIcon = document.getElementById("engineIcon");
      const engineMenu = document.getElementById("engineMenu");
      const searchForm = document.getElementById("searchForm");
      const searchInput = document.getElementById("searchInput");
      const editBtn = document.getElementById("editBtn");
      const editBtnLabel = document.getElementById("editBtnLabel");
      const resetBtn = document.getElementById("resetBtn");
      const siteEditor = document.getElementById("siteEditor");
      const editorTitle = document.getElementById("editorTitle");
      const siteTitleInput = document.getElementById("siteTitleInput");
      const siteUrlInput = document.getElementById("siteUrlInput");
      const editorError = document.getElementById("editorError");
      const cancelEditBtn = document.getElementById("cancelEditBtn");

      badgeEl.textContent = THEME + " · " + MODE;
      SWATCHES.forEach(hex => {{
        const s = document.createElement("span");
        s.className = "swatch";
        s.style.backgroundColor = hex;
        swatchesEl.appendChild(s);
      }});

      function renderEngineMenu() {{
        engineMenu.textContent = "";
        ENGINES.forEach((eng, idx) => {{
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "engine-option" + (idx === engineIdx ? " active" : "");
          btn.setAttribute("role", "option");
          btn.setAttribute("aria-selected", idx === engineIdx ? "true" : "false");

          const iconWrap = document.createElement("span");
          iconWrap.className = "engine-icon";
          iconWrap.appendChild(buildEngineSvg(eng.key));

          const nameSpan = document.createElement("span");
          nameSpan.className = "engine-opt-name";
          nameSpan.textContent = eng.short;

          btn.appendChild(iconWrap);
          btn.appendChild(nameSpan);

          btn.addEventListener("click", () => {{
            engineIdx = idx;
            updateEngine();
            closeEngineMenu();
            searchInput.focus();
          }});
          engineMenu.appendChild(btn);
        }});
      }}

      function updateEngine() {{
        const eng = ENGINES[engineIdx];
        engineIcon.textContent = "";
        engineIcon.appendChild(buildEngineSvg(eng.key));
        engineBtn.setAttribute("aria-label", eng.name + " — choose search engine");
        searchInput.placeholder = eng.placeholder;
        try {{ localStorage.setItem(STORAGE_ENGINE, eng.key); }} catch (_) {{}}
        renderEngineMenu();
      }}

      function openEngineMenu() {{
        engineMenu.classList.add("open");
        engineBtn.setAttribute("aria-expanded", "true");
      }}

      function closeEngineMenu() {{
        engineMenu.classList.remove("open");
        engineBtn.setAttribute("aria-expanded", "false");
      }}

      function cycleEngine() {{
        engineIdx = (engineIdx + 1) % ENGINES.length;
        updateEngine();
      }}

      engineBtn.addEventListener("click", ev => {{
        ev.stopPropagation();
        if (engineMenu.classList.contains("open")) closeEngineMenu();
        else openEngineMenu();
      }});

      document.addEventListener("click", ev => {{
        if (!document.getElementById("searchWrap").contains(ev.target)) closeEngineMenu();
      }});

      function openEditor(index) {{
        editingIndex = index;
        editorError.textContent = "";
        if (index >= 0 && sites[index]) {{
          editorTitle.textContent = "Edit Site";
          siteTitleInput.value = sites[index].title;
          siteUrlInput.value = sites[index].url;
        }} else {{
          editorTitle.textContent = "Add Site";
          siteTitleInput.value = "";
          siteUrlInput.value = "";
        }}
        siteEditor.classList.add("open");
        siteTitleInput.focus();
      }}

      function closeEditor() {{
        siteEditor.classList.remove("open");
        editingIndex = -1;
        editorError.textContent = "";
      }}

      function renderSites() {{
        tilesEl.textContent = "";
        sites.forEach((item, idx) => {{
          const wrap = document.createElement("div");
          wrap.className = "tile-wrap";

          const a = document.createElement("a");
          a.className = "tile";
          a.href = item.url;
          a.addEventListener("click", ev => {{
            if (editing) {{
              ev.preventDefault();
              openEditor(idx);
            }}
          }});

          const b = document.createElement("span");
          b.className = "tile-badge";
          b.style.setProperty("--tile-accent", item.color || {json.dumps(accent)});

          let host = "";
          try {{ host = new URL(item.url).hostname; }} catch (_) {{}}

          if (isLocalHost(host)) {{
            b.appendChild(buildLocalIconSvg());
          }} else {{
            const fallback = document.createElement("span");
            fallback.className = "tile-fallback";
            fallback.textContent = getMonogram(item.title);
            fallback.style.display = "none";

            const img = document.createElement("img");
            img.className = "tile-favicon";
            img.alt = "";
            img.loading = "lazy";
            img.decoding = "async";
            img.referrerPolicy = "no-referrer";
            img.src = "https://www.google.com/s2/favicons?domain=" + encodeURIComponent(host) + "&sz=64";
            img.addEventListener("error", () => {{
              img.remove();
              fallback.style.display = "inline";
            }});

            b.appendChild(img);
            b.appendChild(fallback);
          }}

          const meta = document.createElement("span");
          meta.className = "tile-meta";
          const t = document.createElement("span");
          t.className = "tile-title";
          t.textContent = item.title;
          const sub = document.createElement("span");
          sub.className = "tile-sub";
          sub.textContent = getHostLabel(item.url);
          meta.appendChild(t);
          meta.appendChild(sub);

          a.appendChild(b);
          a.appendChild(meta);
          wrap.appendChild(a);

          const tools = document.createElement("div");
          tools.className = "tile-tools";

          const editItemBtn = document.createElement("button");
          editItemBtn.type = "button";
          editItemBtn.className = "icon-btn";
          editItemBtn.title = "Edit " + item.title;
          editItemBtn.textContent = "✎";
          editItemBtn.addEventListener("click", ev => {{
            ev.stopPropagation();
            openEditor(idx);
          }});

          const delBtn = document.createElement("button");
          delBtn.type = "button";
          delBtn.className = "icon-btn danger";
          delBtn.title = "Remove " + item.title;
          delBtn.textContent = "×";
          delBtn.addEventListener("click", ev => {{
            ev.stopPropagation();
            sites.splice(idx, 1);
            saveSites();
            if (editingIndex === idx) closeEditor();
            renderSites();
          }});

          tools.appendChild(editItemBtn);
          tools.appendChild(delBtn);
          wrap.appendChild(tools);
          tilesEl.appendChild(wrap);
        }});

        if (sites.length < MAX_SITES) {{
          const addBtn = document.createElement("button");
          addBtn.type = "button";
          addBtn.className = "add-tile" + (sites.length === 0 ? " force-show" : "");
          addBtn.textContent = "+ Add Site";
          addBtn.addEventListener("click", () => openEditor(-1));
          tilesEl.appendChild(addBtn);
        }}
      }}

      editBtn.addEventListener("click", () => {{
        editing = !editing;
        shellEl.classList.toggle("editing", editing);
        editBtn.classList.toggle("active", editing);
        editBtnLabel.textContent = editing ? "Done" : "Customize";
        resetBtn.style.display = editing ? "inline-flex" : "none";
        if (!editing) closeEditor();
      }});

      resetBtn.addEventListener("click", () => {{
        sites = DEFAULT_SITES.map(s => ({{ ...s }}));
        saveSites();
        closeEditor();
        renderSites();
      }});

      cancelEditBtn.addEventListener("click", closeEditor);

      siteEditor.addEventListener("submit", ev => {{
        ev.preventDefault();
        const title = siteTitleInput.value.trim().slice(0, 40);
        const url = normalizeUrl(siteUrlInput.value);
        if (!title) {{
          editorError.textContent = "Please enter a site name.";
          return;
        }}
        if (!url) {{
          editorError.textContent = "Enter a valid http:// or https:// URL.";
          return;
        }}
        const palette = [{json.dumps(accent)}, {json.dumps(blue)}, {json.dumps(green)}, {json.dumps(yellow)}, {json.dumps(c["orange"])}, {json.dumps(magenta)}, {json.dumps(red)}];
        const entry = {{
          title,
          url,
          color: editingIndex >= 0 && sites[editingIndex] ? sites[editingIndex].color : palette[sites.length % palette.length]
        }};
        if (editingIndex >= 0) sites[editingIndex] = entry;
        else sites.push(entry);
        saveSites();
        closeEditor();
        renderSites();
      }});

      function tick() {{
        const now = new Date();
        const rawH = now.getHours();
        const h12 = rawH % 12 || 12;
        const mm = String(now.getMinutes()).padStart(2, "0");
        const period = rawH >= 12 ? "PM" : "AM";
        clockEl.textContent = h12 + ":" + mm;
        const periodEl = document.createElement("span");
        periodEl.className = "clock-period";
        periodEl.textContent = period;
        clockEl.appendChild(periodEl);
        dateEl.textContent = now.toLocaleDateString(undefined, {{
          weekday: "long", month: "long", day: "numeric"
        }});
        const h = rawH;
        greetingEl.textContent = h < 5 ? "Quiet hours" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
      }}

      updateEngine();
      renderSites();
      tick();
      setInterval(tick, 15000);

      searchForm.addEventListener("submit", ev => {{
        ev.preventDefault();
        const q = searchInput.value.trim();
        if (!q) return;
        const looksLikeUrl = /^https?:\\/\\//i.test(q) || (/^[a-z0-9-]+(\\.[a-z0-9-]+)+(\\/.*)?$/i.test(q) && !q.includes(" "));
        if (looksLikeUrl) {{
          window.location.href = /^https?:\\/\\//i.test(q) ? q : "https://" + q;
        }} else {{
          window.location.href = ENGINES[engineIdx].url + encodeURIComponent(q);
        }}
      }});

      document.addEventListener("keydown", ev => {{
        if (ev.key === "Escape") {{
          closeEngineMenu();
          if (siteEditor.classList.contains("open")) closeEditor();
        }} else if (ev.key === "/" && document.activeElement !== searchInput && document.activeElement !== siteTitleInput && document.activeElement !== siteUrlInput) {{
          ev.preventDefault();
          searchInput.focus();
        }} else if (ev.altKey && (ev.key === "e" || ev.key === "E")) {{
          ev.preventDefault();
          cycleEngine();
          searchInput.focus();
        }}
      }});

      // Live-reload the start page when sync.py updates omarchy-state.js.
      if (INITIAL_REV) {{
        let checkingRev = false;
        function checkForUpdates() {{
          if (document.hidden || checkingRev) return;
          checkingRev = true;
          const prev = document.getElementById("omarchy-rev-probe");
          if (prev) prev.remove();
          const s = document.createElement("script");
          s.id = "omarchy-rev-probe";
          s.src = "omarchy-state.js?t=" + Date.now();
          const finish = () => {{
            checkingRev = false;
            const next = window.__OMARCHY_REV;
            s.remove();
            if (next && next !== INITIAL_REV) {{
              window.location.reload();
            }}
          }};
          s.onload = finish;
          s.onerror = () => {{ checkingRev = false; s.remove(); }};
          document.head.appendChild(s);
        }}
        setInterval(checkForUpdates, 1500);
        document.addEventListener("visibilitychange", () => {{
          if (!document.hidden) checkForUpdates();
        }});
      }}
    }})();
  </script>
</body>
</html>
"""
def generate_user_chrome(
    theme_name: str,
    c: dict[str, str],
    preset: str,
    corners: str = "rounded",
    font_family: str = "",
    wallpaper_file: str = "",
) -> str:
    """Build Zen Browser userChrome.css matching the active Omarchy palette."""
    is_light = c["mode"] == "light"
    bg = c["background"]
    dark_bg = c["dark_background"]
    darker_bg = c["darker_background"]
    light_bg = c["lighter_background"]
    fg = c["foreground"]
    dim_fg = c["dark_foreground"]
    accent = c["accent"]
    selection = c["selection"]
    muted = c["muted"]
    red = c["red"]
    on_accent = contrast_text(accent, darker_bg if not is_light else fg, c["bright_foreground"] if not is_light else "#ffffff")

    if preset == "minimal":
        chrome_bg = dark_bg if not is_light else bg
        surface_bg = bg if not is_light else dark_bg
        toolbar_tint = mix_hex(chrome_bg, fg, 0.04)
        urlbar_bg = mix_hex(surface_bg, dark_bg, 0.25)
        border_col = rgba(fg, 0.08)
        hover_bg = rgba(fg, 0.07)
        active_tab_bg = mix_hex(surface_bg, light_bg, 0.45)
        active_tab_border = rgba(accent, 0.45)
        accent_wash = rgba(accent, 0.10)
    elif preset == "tinted":
        chrome_bg = mix_hex(dark_bg, accent, 0.14 if not is_light else 0.10)
        surface_bg = mix_hex(bg, accent, 0.09 if not is_light else 0.07)
        toolbar_tint = mix_hex(chrome_bg, accent, 0.10)
        urlbar_bg = mix_hex(bg, accent, 0.12)
        border_col = rgba(accent, 0.30)
        hover_bg = rgba(accent, 0.18)
        active_tab_bg = rgba(accent, 0.26)
        active_tab_border = rgba(accent, 0.72)
        accent_wash = rgba(accent, 0.22)
    else:  # balanced
        chrome_bg = mix_hex(dark_bg, bg, 0.35)
        surface_bg = bg
        toolbar_tint = mix_hex(chrome_bg, light_bg, 0.25)
        urlbar_bg = mix_hex(bg, light_bg, 0.30) if not is_light else mix_hex(bg, dark_bg, 0.15)
        border_col = rgba(muted if not is_light else fg, 0.28 if not is_light else 0.16)
        hover_bg = rgba(fg, 0.09)
        active_tab_bg = mix_hex(selection, accent, 0.22)
        active_tab_border = rgba(accent, 0.55)
        accent_wash = rgba(accent, 0.16)

    safe_name = sanitize_css_comment(theme_name, 64)
    color_scheme = "light" if is_light else "dark"
    radii = corner_metrics(corners)
    zen_radius_scale_lines = "\n".join(
        f"  --zen-border-radius-{step}: {0 if radii['scale'] == 0 else max(1, round(step * radii['scale'] / 100))}px !important;"
        for step in ZEN_RADIUS_STEPS
    )
    squircle_val = "1" if radii["scale"] == 0 else ("1.0" if radii["scale"] <= 50 else "1.3")
    safe_font = sanitize_font_name(font_family)
    if safe_font == "@omarchy":
        safe_font = ""
    font_var_line = f'  --omarchy-font: "{safe_font}", system-ui, sans-serif;\n' if safe_font else ""
    font_css_block = f"""
/* Custom UI font */
:root,
#main-window,
#navigator-toolbox,
#zen-sidebar-box,
#titlebar,
#nav-bar,
#PersonalToolbar,
#urlbar,
#urlbar-input,
#urlbar .urlbarView,
.tab-label,
menupopup,
menuitem,
menu,
panel,
findbar,
#statuspanel-label {{
  font-family: "{safe_font}", system-ui, sans-serif !important;
}}
""" if safe_font else ""
    webview_clip = "border-radius: 0px !important;"
    empty_bg_layers = (
        f"radial-gradient(55% 50% at 20% 20%, {rgba(accent, 0.22 if preset == 'tinted' else 0.14)}, transparent 70%),\n"
        f"    radial-gradient(45% 45% at 85% 82%, {rgba(c['magenta'] if not is_light else c['blue'], 0.12)}, transparent 70%),\n"
        f"    linear-gradient(155deg, {rgba(darker_bg if not is_light else bg, 0.72)}, {rgba(dark_bg if not is_light else light_bg, 0.88)}),\n"
        f"    url(\"{wallpaper_file}\")"
        if wallpaper_file
        else (
            f"radial-gradient(55% 50% at 20% 20%, {rgba(accent, 0.22 if preset == 'tinted' else 0.14)}, transparent 70%),\n"
            f"    radial-gradient(45% 45% at 85% 82%, {rgba(c['magenta'] if not is_light else c['blue'], 0.12)}, transparent 70%),\n"
            f"    radial-gradient(circle, {rgba(fg, 0.08)} 1px, transparent 1px)"
        )
    )
    empty_bg_size = "cover, cover, cover, cover" if wallpaper_file else "cover, cover, 28px 28px"

    return f"""/* Omarchy theme: {safe_name} ({c['mode']}, preset: {preset}, corners: {corners}) */
:root {{
  color-scheme: {color_scheme} !important;

  /* Omarchy palette tokens */
{font_var_line}  --omarchy-bg: {bg};
  --omarchy-dark-bg: {dark_bg};
  --omarchy-darker-bg: {darker_bg};
  --omarchy-lighter-bg: {light_bg};
  --omarchy-fg: {fg};
  --omarchy-dim-fg: {dim_fg};
  --omarchy-accent: {accent};
  --omarchy-on-accent: {on_accent};
  --omarchy-selection: {selection};
  --omarchy-muted: {muted};
  --omarchy-red: {red};
  --omarchy-chrome-bg: {chrome_bg};
  --omarchy-surface-bg: {surface_bg};
  --omarchy-border: {border_col};
  --omarchy-hover: {hover_bg};

  /* Rounded corners (including Zen 1.27 radius scale & squircle) */
  --zen-squircle-value: {squircle_val} !important;
  --zen-border-radius: {radii['outer']}px !important;
{zen_radius_scale_lines}
  --zen-webview-border-radius: 0px !important;
  --zen-native-inner-radius: 0px !important;
  --tab-border-radius: {radii['tab']}px !important;
  --urlbar-border-radius: {radii['urlbar']}px !important;
  --urlbar-background-border-radius: {radii['urlbar']}px !important;
  --urlbar-inner-border-radius: {radii['inner']}px !important;
  --urlbar-icon-border-radius: {radii['small']}px !important;
  --urlbarview-border-radius: {radii['outer']}px !important;
  --urlbarview-row-border-radius: {radii['inner']}px !important;
  --urlbarview-icon-border-radius: {radii['small']}px !important;
  --arrowpanel-border-radius: {radii['outer']}px !important;
  --arrowpanel-menuitem-border-radius: {radii['inner']}px !important;
  --panel-border-radius: {radii['outer']}px !important;
  --border-radius-xsmall: {radii['small']}px !important;
  --border-radius-small: {radii['small']}px !important;
  --border-radius-medium: {radii['inner']}px !important;
  --border-radius-large: {radii['outer']}px !important;
  --border-radius-xlarge: {radii['outer']}px !important;

  /* Zen Browser core theme variables */
  --zen-primary-color: {accent} !important;
  --zen-colors-primary: {surface_bg} !important;
  --zen-colors-secondary: {chrome_bg} !important;
  --zen-colors-tertiary: {toolbar_tint} !important;
  --zen-colors-border: {border_col} !important;
  --zen-colors-border-contrast: {rgba(accent, 0.35)} !important;
  --zen-colors-hover-bg: {hover_bg} !important;
  --zen-colors-input-bg: {urlbar_bg} !important;
  --zen-colors-primary-foreground: {fg} !important;
  --zen-main-browser-background: {chrome_bg} !important;
  --zen-browser-content-background: {bg} !important;
  --zen-themed-toolbar-bg-transparent: {chrome_bg} !important;
  --zen-toolbar-element-bg: {rgba(fg, 0.06)} !important;
  --zen-toolbar-element-bg-hover: {hover_bg} !important;
  --zen-urlbar-background: {urlbar_bg} !important;
  --zen-urlbar-background-base: {urlbar_bg} !important;
  --zen-urlbar-view-url-color: {accent} !important;
  --zen-urlbar-floating-outline-color: {active_tab_border} !important;
  --zen-dialog-background: {surface_bg} !important;
  --zen-dialog-border-color: {border_col} !important;
  --zen-input-border-color: {border_col} !important;
  --zen-appcontent-border: 1px solid {border_col} !important;

  /* Firefox chrome variables */
  --lwt-accent-color: {chrome_bg} !important;
  --lwt-text-color: {fg} !important;
  --toolbar-bgcolor: {chrome_bg} !important;
  --toolbar-color: {fg} !important;
  --toolbar-field-background-color: {urlbar_bg} !important;
  --toolbar-field-color: {fg} !important;
  --toolbar-field-focus-background-color: {surface_bg} !important;
  --toolbar-field-focus-color: {fg} !important;
  --toolbar-field-border-color: {border_col} !important;
  --toolbar-field-focus-border-color: {accent} !important;
  --toolbarbutton-hover-background: {hover_bg} !important;
  --toolbarbutton-active-background: {accent_wash} !important;
  --toolbarbutton-icon-fill: {fg} !important;
  --toolbarbutton-icon-fill-attention: {accent} !important;
  --arrowpanel-background: {surface_bg} !important;
  --arrowpanel-color: {fg} !important;
  --arrowpanel-border-color: {border_col} !important;
  --panel-item-hover-bgcolor: {hover_bg} !important;
  --panel-item-active-bgcolor: {accent_wash} !important;
  --panel-separator-color: {border_col} !important;
  --autocomplete-popup-highlight-background: {accent_wash} !important;
  --autocomplete-popup-highlight-color: {fg} !important;
  --urlbarview-background-color: {surface_bg} !important;
  --urlbarview-background-color-hover: {hover_bg} !important;
  --urlbarview-background-color-selected: {accent_wash} !important;
  --urlbarview-text-color-selected: {fg} !important;
  --urlbarview-result-button-selected-background-color: {accent} !important;
  --urlbarview-result-button-selected-color: {on_accent} !important;
  --focus-outline-color: {accent} !important;
  --tab-selected-bgcolor: {active_tab_bg} !important;
  --tab-selected-textcolor: {fg} !important;
  --tab-loading-fill: {accent} !important;
}}

/* Main window & sidebar */
#main-window,
#navigator-toolbox,
#zen-sidebar-box,
#zen-appcontent-navbar-container,
#zen-appcontent-navbar-wrapper,
#titlebar,
#PersonalToolbar,
#TabsToolbar,
#nav-bar {{
  background-color: var(--omarchy-chrome-bg) !important;
  color: var(--omarchy-fg) !important;
}}

#zen-appcontent-navbar-container,
#zen-appcontent-navbar-wrapper {{
  padding-top: 0 !important;
  margin-top: 0 !important;
}}

/* Collapse empty top hover strip & outer gap in Zen single-toolbar / compact mode
 * and disable Zen's delayed negative margin-top compensation that shifts pages. */
:root[zen-single-toolbar="true"]:not([customizing]) #zen-appcontent-navbar-wrapper:not([has-popup-menu]),
:root[zen-single-toolbar="true"]:not([customizing]) #zen-appcontent-navbar-wrapper[zen-has-hover]:not([has-popup-menu]),
:root[zen-single-toolbar="true"]:not([customizing]) #zen-appcontent-navbar-wrapper[zen-compact-mode-active]:not([has-popup-menu]) {{
  height: 0px !important;
  min-height: 0px !important;
  max-height: 0px !important;
  padding: 0px !important;
  margin: 0px !important;
  border: 0px !important;
  opacity: 0 !important;
  overflow: hidden !important;
  pointer-events: none !important;
  transition: none !important;
}}

#zen-main-app-wrapper {{
  background: var(--omarchy-chrome-bg) !important;
}}

#zen-tabbox-wrapper,
#zen-appcontent-wrapper,
#tabbrowser-tabbox {{
  margin: 0px !important;
  padding: 0px !important;
  gap: 0px !important;
  border-radius: 0px !important;
  --zen-element-separation: 0px !important;
}}

#tabbrowser-tabpanels {{
  background-color: var(--omarchy-bg) !important;
  background-image:
    {empty_bg_layers} !important;
  background-size: {empty_bg_size} !important;
  background-position: center !important;
  background-repeat: {"no-repeat" if wallpaper_file else "no-repeat, no-repeat, repeat"} !important;
  margin: 0px !important;
  padding: 0px !important;
  border-radius: 0px !important;
}}

.browserSidebarContainer:not([is-zen-split="true"]),
.browserContainer,
.browserStack,
#tabbrowser-tabpanels .browserSidebarContainer .browserContainer,
#tabbrowser-tabpanels[has-toolbar-hovered] .browserSidebarContainer .browserContainer,
#tabbrowser-tabpanels[has-toolbar-hovered] .browserSidebarContainer:is(.deck-selected, [zen-split="true"]) .browserContainer {{
  --zen-browser-container-margin-top-fix: 0px !important;
  margin: 0px !important;
  padding: 0px !important;
  border-radius: 0px !important;
  border: none !important;
  transition: none !important;
}}

/* Tabs & vertical sidebar tabs */
.tabbrowser-tab .tab-background {{
  border-radius: {radii['tab']}px !important;
  transition: background-color 140ms ease, border-color 140ms ease !important;
}}

.tabbrowser-tab:hover .tab-background {{
  background-color: var(--omarchy-hover) !important;
}}

.tabbrowser-tab[selected="true"] .tab-background,
.tabbrowser-tab[multiselected="true"] .tab-background {{
  background-color: {active_tab_bg} !important;
  border: 1px solid {active_tab_border} !important;
}}

.tabbrowser-tab[selected="true"] .tab-label {{
  color: var(--omarchy-fg) !important;
}}

.tabbrowser-tab .tab-label {{
  color: {mix_hex(fg, dim_fg, 0.25)} !important;
}}

/* URL bar & floating results panel (targets Zen's .urlbar-background & floating mode) */
#urlbar,
#urlbar > .urlbar-background,
#urlbar-background,
.urlbar-background,
#urlbar[open] > .urlbar-background,
#urlbar[breakout-extend] > .urlbar-background,
#urlbar[zen-floating-urlbar="true"] > .urlbar-background {{
  border-radius: {radii['urlbar']}px !important;
}}

#urlbar-background,
.urlbar-background {{
  background-color: {urlbar_bg} !important;
  border: 1px solid {border_col} !important;
}}

#urlbar[focused="true"] > #urlbar-background,
#urlbar[focused="true"] > .urlbar-background,
#urlbar[open] > #urlbar-background,
#urlbar[open] > .urlbar-background,
#urlbar[breakout-extend] > .urlbar-background {{
  background-color: {surface_bg} !important;
  border-color: {accent} !important;
  border-radius: {radii['urlbar']}px !important;
  box-shadow: 0 0 0 1px {rgba(accent, 0.35)} !important;
}}

#urlbar-input-container {{
  padding-inline: 8px !important;
}}

/* Prevent Zen's scheme fade mask from clipping the URL bar text (e.g. "tps://gi") */
#urlbar:not([focused="true"]):not([open]) #urlbar-input,
#navigator-toolbox[zen-has-implicit-hover="true"] .urlbar:not([focused]) > .urlbar-input-container > .urlbar-input-box > #urlbar-input,
.urlbar:not([focused])[textoverflow] > .urlbar-input-container > .urlbar-input-box > #urlbar-input {{
  mask-image: none !important;
  -webkit-mask-image: none !important;
  text-overflow: ellipsis !important;
  overflow: hidden !important;
}}

#urlbar:not([focused="true"]):not([open]) .urlbar-input-box {{
  overflow: hidden !important;
  min-width: 0 !important;
}}

#urlbar:not([focused="true"]):not([open]) #urlbar-input {{
  font-size: 12px !important;
}}

#urlbar[zen-floating-urlbar="true"] .urlbar-input-container,
#urlbar .urlbar-input-box,
#urlbar .urlbar-page-action,
#urlbar .urlbarView {{
  border-radius: {radii['inner']}px !important;
}}

#urlbar .urlbarView-row > .urlbarView-row-inner,
.urlbarView-row-inner {{
  border-radius: {radii['inner']}px !important;
}}

#urlbar .urlbarView-row[selected] > .urlbarView-row-inner,
#urlbar .urlbarView-row[aria-selected="true"] > .urlbarView-row-inner,
#urlbar .urlbarView-row:hover > .urlbarView-row-inner {{
  background-color: {accent_wash} !important;
  color: {fg} !important;
  border-radius: {radii['inner']}px !important;
}}

#urlbar .urlbarView-row[selected] .urlbarView-title,
#urlbar .urlbarView-row[selected] .urlbarView-action,
#urlbar .urlbarView-row[selected] .urlbarView-favicon {{
  color: {fg} !important;
  fill: {fg} !important;
}}

#urlbar .urlbarView-url {{
  color: {accent} !important;
}}

/* Sidebar New Tab & top/footer buttons */
#tabs-newtab-button,
.tabs-newtab-button,
#vertical-tabs-newtab-button,
#zen-sidebar-top-buttons toolbarbutton,
#zen-sidebar-top-buttons toolbarbutton > .toolbarbutton-icon,
#zen-sidebar-foot-buttons toolbarbutton,
#zen-sidebar-foot-buttons toolbarbutton > .toolbarbutton-icon {{
  border-radius: {radii['tab']}px !important;
}}

/* Context menus, popups & arrow panels */
menupopup,
panel:not([type="arrow"]),
.panel-subview-body {{
  --panel-background: {surface_bg} !important;
  --panel-color: {fg} !important;
  --panel-border-color: {border_col} !important;
  border-radius: {radii['outer']}px !important;
}}

menuitem,
menu {{
  color: {fg} !important;
  border-radius: {radii['small']}px !important;
}}

menuitem[_moz-menuactive="true"],
menu[_moz-menuactive="true"] {{
  background-color: {accent_wash} !important;
  color: {fg} !important;
}}

/* Findbar & status panel */
findbar {{
  background-color: {chrome_bg} !important;
  color: {fg} !important;
  border-top: 1px solid {border_col} !important;
}}

#statuspanel-label {{
  background-color: {surface_bg} !important;
  color: {fg} !important;
  border: 1px solid {border_col} !important;
  border-radius: {radii['small']}px !important;
}}

/* Zen sidebar footer buttons & workspace indicator */
#zen-sidebar-foot-buttons toolbarbutton,
toolbarbutton.toolbarbutton-1 > .toolbarbutton-icon {{
  border-radius: {radii['small']}px !important;
}}

#zen-sidebar-foot-buttons toolbarbutton:hover,
toolbarbutton.toolbarbutton-1:hover > .toolbarbutton-icon {{
  background-color: var(--omarchy-hover) !important;
}}

::selection {{
  background-color: {selection} !important;
  color: {fg} !important;
}}{font_css_block}"""


def generate_user_content(
    theme_name: str,
    c: dict[str, str],
    preset: str,
    style_pages: bool,
    style_web: bool,
    corners: str = "rounded",
    font_family: str = "",
    wallpaper_file: str = "",
) -> str:
    """Build Zen Browser userContent.css for internal pages and web scrollbars/selection."""
    if not style_pages and not style_web:
        return ""

    is_light = c["mode"] == "light"
    bg = c["background"]
    dark_bg = c["dark_background"]
    light_bg = c["lighter_background"]
    fg = c["foreground"]
    dim_fg = c["dark_foreground"]
    accent = c["accent"]
    selection = c["selection"]
    muted = c["muted"]
    on_accent = contrast_text(accent, dark_bg if not is_light else fg, c["bright_foreground"] if not is_light else "#ffffff")
    card_bg = mix_hex(bg, accent, 0.08 if preset == "tinted" else 0.02)
    if preset != "tinted":
        card_bg = mix_hex(bg, light_bg, 0.35 if not is_light else 0.25)
    border_col = rgba(accent if preset == "tinted" else (muted if not is_light else fg), 0.28 if not is_light else 0.18)
    safe_name = sanitize_css_comment(theme_name, 64)
    color_scheme = "light" if is_light else "dark"
    radii = corner_metrics(corners)
    zen_radius_scale_lines = "\n".join(
        f"  --zen-border-radius-{step}: {0 if radii['scale'] == 0 else max(1, round(step * radii['scale'] / 100))}px !important;"
        for step in ZEN_RADIUS_STEPS
    )
    squircle_val = "1" if radii["scale"] == 0 else ("1.0" if radii["scale"] <= 50 else "1.3")
    safe_font = sanitize_font_name(font_family)
    if safe_font == "@omarchy":
        safe_font = ""
    page_font_line = f'    font-family: "{safe_font}", system-ui, sans-serif !important;\n' if safe_font else ""
    newtab_bg_img = (
        f'    background-image: radial-gradient(60% 55% at 18% 18%, {rgba(accent, 0.20)}, transparent 70%), linear-gradient(155deg, {rgba(dark_bg, 0.72)}, {rgba(bg, 0.88)}), url("{wallpaper_file}") !important;\n'
        f'    background-size: cover !important;\n'
        f'    background-position: center !important;\n'
        if wallpaper_file
        else f'    background-image: radial-gradient(55% 50% at 20% 20%, {rgba(accent, 0.16)}, transparent 70%), radial-gradient(circle, {rgba(fg, 0.06)} 1px, transparent 1px) !important;\n    background-size: cover, 32px 32px !important;\n'
    )

    parts: list[str] = [f"/* Omarchy theme: {safe_name} ({c['mode']}, preset: {preset}, corners: {corners}) */"]

    if style_pages:
        parts.append(f"""
@-moz-document url("about:newtab"), url("about:home"), url("about:privatebrowsing") {{
  :root,
  html,
  body {{
    color-scheme: {color_scheme} !important;
    background-color: {bg} !important;
{newtab_bg_img}    color: {fg} !important;
{page_font_line}    --newtab-background-color: {bg} !important;
    --newtab-background-color-secondary: {card_bg} !important;
    --newtab-text-primary-color: {fg} !important;
    --newtab-text-secondary-color: {dim_fg} !important;
    --newtab-primary-action-background: {accent} !important;
    --newtab-primary-element-text-color: {on_accent} !important;
    --newtab-element-hover-color: {rgba(fg, 0.08)} !important;
    --newtab-element-active-color: {rgba(accent, 0.20)} !important;
    --newtab-border-color: {border_col} !important;
    --newtab-search-icon: {accent} !important;
  }}

  .search-wrapper .search-handoff-button,
  .search-wrapper input {{
    background-color: {card_bg} !important;
    color: {fg} !important;
    border: 1px solid {border_col} !important;
    border-radius: {radii['urlbar']}px !important;
  }}

  .top-site-outer .tile {{
    background-color: {card_bg} !important;
    border: 1px solid {border_col} !important;
    border-radius: {radii['outer']}px !important;
  }}

  .top-site-outer:hover .tile {{
    border-color: {accent} !important;
  }}
}}

@-moz-document url-prefix("about:preferences"),
               url-prefix("about:settings"),
               url-prefix("about:addons"),
               url-prefix("about:downloads"),
               url-prefix("about:history"),
               url-prefix("about:config"),
               url-prefix("about:support"),
               url-prefix("about:profiles"),
               url-prefix("about:debugging"),
               url-prefix("about:memory") {{
  :root {{
    color-scheme: {color_scheme} !important;
{page_font_line}    --in-content-page-background: {bg} !important;
    --in-content-page-color: {fg} !important;
    --in-content-box-background: {card_bg} !important;
    --in-content-box-background-odd: {dark_bg} !important;
    --in-content-box-border-color: {border_col} !important;
    --in-content-border-color: {border_col} !important;
    --in-content-border-highlight: {accent} !important;
    --in-content-primary-button-background: {accent} !important;
    --in-content-primary-button-text-color: {on_accent} !important;
    --in-content-primary-button-background-hover: {mix_hex(accent, fg, 0.12)} !important;
    --in-content-accent-color: {accent} !important;
    --in-content-focus-outline-color: {accent} !important;
    --in-content-link-color: {accent} !important;
    --in-content-link-color-hover: {mix_hex(accent, fg, 0.20)} !important;
    --in-content-deemphasized-text: {dim_fg} !important;
    --in-content-button-background: {card_bg} !important;
    --in-content-button-background-hover: {rgba(fg, 0.10)} !important;
    --in-content-table-background: {card_bg} !important;
    --color-accent-primary: {accent} !important;
    --background-color-canvas: {bg} !important;
    --background-color-box: {card_bg} !important;
    --text-color: {fg} !important;
    --text-color-deemphasized: {dim_fg} !important;
    --border-color: {border_col} !important;
    --border-radius-small: {radii['small']}px !important;
    --border-radius-medium: {radii['inner']}px !important;
    --border-radius-large: {radii['outer']}px !important;
  }}

  body {{
    background-color: {bg} !important;
    color: {fg} !important;
  }}
}}""".strip())

    if style_web:
        thumb_col = rgba(accent if preset == "tinted" else muted, 0.55 if not is_light else 0.45)
        parts.append(f"""
/* Web page scrollbars & text selection */
:root {{
  scrollbar-color: {thumb_col} transparent;
}}

::selection,
::-moz-selection {{
  background-color: {selection};
  color: {fg};
}}""".strip())

    return "\n\n".join(parts)


def generate_user_js(
    theme_name: str,
    c: dict[str, str],
    cfg: dict[str, Any],
    home_url: str = "",
) -> str:
    """Build managed user.js preferences for custom stylesheets, dark/light mode, and home page."""
    needs_css = cfg["styleChrome"] or cfg["stylePages"] or cfg["styleWeb"]
    lines = [
        f"// Omarchy theme: {sanitize_css_comment(theme_name, 64)} ({c['mode']})",
        f'user_pref("toolkit.legacyUserProfileCustomizations.stylesheets", {"true" if needs_css else "false"});',
        'user_pref("svg.context-properties.content.enabled", true);',
    ]
    if cfg.get("styleHome", True) and home_url:
        # Preserve open tabs on restart when auto-restart is enabled.
        startup_page = 3 if cfg.get("autoRestart", True) else 1
        lines.extend([
            f'user_pref("browser.startup.homepage", "{home_url}");',
            f'user_pref("browser.startup.page", {startup_page});',
        ])
    if cfg["matchMode"]:
        is_dark = c["mode"] != "light"
        # Firefox preference conventions:
        #   ui.systemUsesDarkTheme: 1 = dark, 0 = light
        #   layout.css.prefers-color-scheme.content-override: 0 = dark, 1 = light
        #   browser.theme.toolbar-theme / content-theme: 0 = dark, 1 = light
        lines.extend([
            f'user_pref("ui.systemUsesDarkTheme", {1 if is_dark else 0});',
            f'user_pref("layout.css.prefers-color-scheme.content-override", {0 if is_dark else 1});',
            f'user_pref("browser.theme.toolbar-theme", {0 if is_dark else 1});',
            f'user_pref("browser.theme.content-theme", {0 if is_dark else 1});',
        ])
    return "\n".join(lines)


def apply_to_profile(
    profile_path: pathlib.Path,
    theme_info: dict[str, Any],
    cfg: dict[str, Any],
) -> None:
    chrome_dir = profile_path / "chrome"
    chrome_dir.mkdir(parents=True, exist_ok=True)

    user_chrome_path = chrome_dir / "userChrome.css"
    user_content_path = chrome_dir / "userContent.css"
    user_js_path = profile_path / "user.js"
    home_html_path = chrome_dir / "omarchy-home.html"
    state_js_path = chrome_dir / "omarchy-state.js"

    wallpaper_file = sync_wallpaper_link(chrome_dir)
    resolved_font = resolve_font_family(cfg.get("fontFamily", ""))
    revision = f"{int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)}"
    home_url = ""
    if cfg.get("styleHome", True):
        html = generate_home_html(
            theme_info["name"],
            theme_info["colors"],
            cfg["preset"],
            cfg.get("corners", "rounded"),
            resolved_font,
            wallpaper_file,
            revision=revision,
        )
        atomic_write_text(home_html_path, html)
        atomic_write_text(state_js_path, f"window.__OMARCHY_REV = {json.dumps(revision)};\n")
        home_url = home_html_path.resolve().as_uri()
    else:
        for stale in (home_html_path, state_js_path):
            if stale.is_file():
                try:
                    stale.unlink()
                except OSError:
                    pass

    chrome_block = (
        generate_user_chrome(
            theme_info["name"],
            theme_info["colors"],
            cfg["preset"],
            cfg.get("corners", "rounded"),
            resolved_font,
            wallpaper_file,
        )
        if cfg["styleChrome"]
        else ""
    )
    content_block = generate_user_content(
        theme_info["name"],
        theme_info["colors"],
        cfg["preset"],
        cfg["stylePages"],
        cfg["styleWeb"],
        cfg.get("corners", "rounded"),
        resolved_font,
        wallpaper_file,
    )
    js_block = generate_user_js(theme_info["name"], theme_info["colors"], cfg, home_url)

    old_chrome = user_chrome_path.read_text(encoding="utf-8", errors="replace") if user_chrome_path.is_file() else ""
    new_chrome = replace_managed_block(old_chrome, MARKER_BEGIN_CSS, MARKER_END_CSS, chrome_block)
    if new_chrome or user_chrome_path.is_file():
        atomic_write_text(user_chrome_path, new_chrome)

    old_content = user_content_path.read_text(encoding="utf-8", errors="replace") if user_content_path.is_file() else ""
    new_content = replace_managed_block(old_content, MARKER_BEGIN_CSS, MARKER_END_CSS, content_block)
    if new_content or user_content_path.is_file():
        atomic_write_text(user_content_path, new_content)

    old_js = user_js_path.read_text(encoding="utf-8", errors="replace") if user_js_path.is_file() else ""
    new_js = replace_managed_block(old_js, MARKER_BEGIN_JS, MARKER_END_JS, js_block)
    atomic_write_text(user_js_path, new_js)


def build_status(
    theme_info: dict[str, Any],
    cfg: dict[str, Any],
    profiles: list[dict[str, Any]],
    cache: dict[str, Any],
    error: str = "",
) -> dict[str, Any]:
    targets = select_target_profiles(profiles, cfg["syncAllProfiles"])
    zen_running, zen_start = is_zen_running()
    synced_epoch = float(cache.get("lastSyncedEpoch", 0) or 0)
    synced_theme = sanitize_text(cache.get("syncedTheme", ""), 64)
    synced_preset = cache.get("syncedPreset", "")
    synced_corners = cache.get("syncedCorners", "")
    synced_font = sanitize_font_name(cache.get("syncedFont", ""))
    synced_mode = cache.get("syncedMode", "")
    synced_gen = sanitize_text(cache.get("syncedGeneration", ""), 64)
    omarchy_font = get_omarchy_font()
    resolved_font = resolve_font_family(cfg.get("fontFamily", ""), omarchy_font)

    css_installed = False
    if targets:
        p = pathlib.Path(targets[0]["path"])
        css_installed = (p / "chrome" / "userChrome.css").is_file() or (p / "chrome" / "userContent.css").is_file()

    in_sync = bool(
        targets
        and synced_theme == theme_info["name"]
        and synced_preset == cfg["preset"]
        and synced_corners == cfg.get("corners", "rounded")
        and synced_font == resolved_font
        and synced_mode == theme_info["mode"]
        and (not theme_info["generation"] or synced_gen == theme_info["generation"])
    )
    restart_needed = bool(zen_running and synced_epoch > 0 and synced_epoch >= zen_start)

    c = theme_info["colors"]
    return {
        "themeName": theme_info["name"],
        "themeMode": theme_info["mode"],
        "themeGeneration": theme_info["generation"],
        "palette": {
            "background": c["background"],
            "darkBackground": c["dark_background"],
            "lighterBackground": c["lighter_background"],
            "foreground": c["foreground"],
            "accent": c["accent"],
            "selection": c["selection"],
            "muted": c["muted"],
            "red": c["red"],
            "yellow": c["yellow"],
            "green": c["green"],
            "blue": c["blue"],
            "magenta": c["magenta"],
        },
        "config": cfg,
        "profiles": [{"name": p["name"], "path": p["path"], "isDefault": p["isDefault"]} for p in profiles],
        "profileCount": len(profiles),
        "targetProfileCount": len(targets),
        "targetProfileName": targets[0]["name"] if targets else "",
        "zenFound": len(profiles) > 0,
        "zenRunning": zen_running,
        "cssInstalled": css_installed,
        "syncedTheme": synced_theme,
        "syncedPreset": synced_preset,
        "syncedCorners": synced_corners,
        "syncedFont": synced_font,
        "omarchyFont": omarchy_font,
        "resolvedFont": resolved_font,
        "syncedMode": synced_mode,
        "syncedGeneration": synced_gen,
        "lastSynced": sanitize_text(cache.get("lastSynced", ""), 64),
        "lastSyncedEpoch": synced_epoch,
        "inSync": in_sync,
        "restartNeeded": restart_needed,
        "lastError": sanitize_text(error or cache.get("lastError", ""), 160),
    }


def notify_user(title: str, body: str) -> None:
    """Send a desktop notification safely using argv list (no shell)."""
    try:
        subprocess.run(
            ["omarchy-notification-send", sanitize_text(title, 64), sanitize_text(body, 180)],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def do_sync(notify: bool = False) -> dict[str, Any]:
    cfg = load_config()
    theme_info = read_theme_info()
    profiles = discover_zen_profiles()
    targets = select_target_profiles(profiles, cfg["syncAllProfiles"])
    cache = load_status_cache()

    if not targets:
        err = "No Zen Browser profile found under ~/.config/zen"
        cache["lastError"] = err
        status = build_status(theme_info, cfg, profiles, cache, error=err)
        save_status(status)
        if notify:
            notify_user("Zen Theme", err)
        return status

    try:
        for prof in targets:
            apply_to_profile(pathlib.Path(prof["path"]), theme_info, cfg)
    except OSError as exc:
        err = f"Failed to write Zen theme: {exc.strerror or exc}"
        cache["lastError"] = err
        status = build_status(theme_info, cfg, profiles, cache, error=err)
        save_status(status)
        if notify:
            notify_user("Zen Theme", err)
        return status

    now = dt.datetime.now(dt.timezone.utc)
    resolved_font = resolve_font_family(cfg.get("fontFamily", ""))
    cache = {
        "syncedTheme": theme_info["name"],
        "syncedPreset": cfg["preset"],
        "syncedCorners": cfg.get("corners", "rounded"),
        "syncedFont": resolved_font,
        "syncedMode": theme_info["mode"],
        "syncedGeneration": theme_info["generation"],
        "lastSynced": now.strftime("%Y-%m-%d %H:%M"),
        "lastSyncedEpoch": now.timestamp(),
        "lastError": "",
    }
    status = build_status(theme_info, cfg, profiles, cache)
    save_status(status)
    if notify:
        suffix = " (restart Zen to apply)" if status["zenRunning"] else ""
        notify_user(
            "Zen Theme",
            f"Synced {theme_info['name']} ({cfg['preset']}) to {targets[0]['name']}{suffix}",
        )
    return status


def parse_bool_flag(raw: str) -> bool:
    v = raw.strip().lower()
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    raise argparse.ArgumentTypeError(f"Expected boolean, got {raw!r}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync Omarchy theme to Zen Browser")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("status", help="Print current sync status JSON")
    sub.add_parser("fonts", help="Print installed font families JSON")

    p_sync = sub.add_parser("sync", help="Sync active Omarchy theme to Zen Browser")
    p_sync.add_argument("--notify", action="store_true", help="Send desktop notification")
    p_sync.add_argument("--restart", action="store_true", help="Gracefully restart Zen if running")

    p_hook = sub.add_parser("hook", help="Theme-set hook entry point")
    p_hook.add_argument("theme", nargs="?", default="", help="Theme name argument from omarchy-hook")

    p_set = sub.add_parser("set", help="Update plugin config and optionally re-sync")
    p_set.add_argument("--preset", choices=VALID_PRESETS)
    p_set.add_argument("--corners", choices=VALID_CORNERS)
    p_set.add_argument("--font", dest="font_family")
    p_set.add_argument("--auto-sync", type=parse_bool_flag)
    p_set.add_argument("--auto-restart", type=parse_bool_flag)
    p_set.add_argument("--sync-all", type=parse_bool_flag)
    p_set.add_argument("--style-chrome", type=parse_bool_flag)
    p_set.add_argument("--style-pages", type=parse_bool_flag)
    p_set.add_argument("--style-web", type=parse_bool_flag)
    p_set.add_argument("--style-home", type=parse_bool_flag)
    p_set.add_argument("--match-mode", type=parse_bool_flag)
    p_set.add_argument("--no-sync", action="store_true")

    args = parser.parse_args()
    cmd = args.command or "status"

    if cmd == "status":
        cfg = load_config()
        theme_info = read_theme_info()
        profiles = discover_zen_profiles()
        cache = load_status_cache()
        status = build_status(theme_info, cfg, profiles, cache)
        print(json.dumps(status))
        return 0

    if cmd == "fonts":
        print(json.dumps({"fonts": list_installed_fonts(), "omarchyFont": get_omarchy_font()}))
        return 0

    if cmd == "sync":
        status = do_sync(notify=args.notify)
        if args.restart and status.get("zenRunning") and not status.get("lastError"):
            restart_zen_gracefully()
        print(json.dumps(status))
        return 0 if not status.get("lastError") else 1

    if cmd == "hook":
        cfg = load_config()
        if not cfg.get("autoSync", True):
            return 0
        prev = load_status_cache()
        status = do_sync(notify=False)
        changed = (
            prev.get("syncedTheme") != status.get("syncedTheme")
            or prev.get("syncedMode") != status.get("syncedMode")
            or prev.get("syncedFont") != status.get("syncedFont")
            or prev.get("syncedGeneration") != status.get("syncedGeneration")
        )
        if changed and cfg.get("autoRestart", True) and status.get("zenRunning") and not status.get("lastError"):
            restart_zen_gracefully()
        return 0 if not status.get("lastError") else 1

    if cmd == "set":
        cfg = load_config()
        resync = not args.no_sync
        if args.preset is not None:
            cfg["preset"] = args.preset
        if args.corners is not None:
            cfg["corners"] = args.corners
        if args.font_family is not None:
            cfg["fontFamily"] = sanitize_font_name(args.font_family)
        if args.auto_sync is not None:
            cfg["autoSync"] = args.auto_sync
            if (
                not args.auto_sync
                and args.auto_restart is None
                and args.preset is None
                and args.corners is None
                and args.font_family is None
                and args.style_chrome is None
                and args.style_pages is None
                and args.style_web is None
                and args.style_home is None
                and args.match_mode is None
                and args.sync_all is None
            ):
                resync = False
        if args.auto_restart is not None:
            cfg["autoRestart"] = args.auto_restart
        if args.sync_all is not None:
            cfg["syncAllProfiles"] = args.sync_all
        if args.style_chrome is not None:
            cfg["styleChrome"] = args.style_chrome
        if args.style_pages is not None:
            cfg["stylePages"] = args.style_pages
        if args.style_web is not None:
            cfg["styleWeb"] = args.style_web
        if args.style_home is not None:
            cfg["styleHome"] = args.style_home
        if args.match_mode is not None:
            cfg["matchMode"] = args.match_mode
        save_config(cfg)
        if resync:
            status = do_sync(notify=False)
        else:
            theme_info = read_theme_info()
            profiles = discover_zen_profiles()
            cache = load_status_cache()
            status = build_status(theme_info, cfg, profiles, cache)
            save_status(status)
        print(json.dumps(status))
        return 0 if not status.get("lastError") else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
