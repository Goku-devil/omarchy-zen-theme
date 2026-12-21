#!/usr/bin/env python3
"""Regression tests for sync.py."""

import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import sync


class ZenThemeSyncTests(unittest.TestCase):
    def test_sanitize_markup_and_comment_breakout(self):
        evil = 'gruvbox */ <img src="https://example.invalid/x">\nline2'
        cleaned = sync.sanitize_css_comment(evil)
        self.assertNotIn("*/", cleaned)
        self.assertNotIn("\n", cleaned)
        css = sync.generate_user_chrome(evil, sync.DEFAULT_COLORS, "balanced")
        self.assertNotIn("*/ <img", css.split("\n", 1)[0])
        self.assertIn("* /", css.split("\n", 1)[0])

    def test_invalid_hex_colors_ignored(self):
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "colors.toml"
            p.write_text(
                'mode = "light"\naccent = "url(https://evil.example)"\nbackground = "#eff1f5"\n',
                encoding="utf-8",
            )
            c = sync.parse_colors_toml(p)
            self.assertEqual(c["mode"], "light")
            self.assertEqual(c["background"], "#eff1f5")
            self.assertEqual(c["accent"], sync.DEFAULT_COLORS["accent"])

    def test_managed_block_preserves_user_rules(self):
        with tempfile.TemporaryDirectory() as td:
            prof = pathlib.Path(td)
            chrome = prof / "chrome"
            chrome.mkdir()
            custom_css = "/* my custom rule */\n#urlbar { opacity: 0.99; }\n"
            (chrome / "userChrome.css").write_text(custom_css, encoding="utf-8")
            (prof / "user.js").write_text('user_pref("my.custom.pref", 42);\n', encoding="utf-8")

            info = {"name": "gruvbox", "mode": "dark", "colors": dict(sync.DEFAULT_COLORS)}
            sync.apply_to_profile(prof, info, dict(sync.DEFAULT_CONFIG))

            uc = (chrome / "userChrome.css").read_text(encoding="utf-8")
            self.assertIn("#urlbar { opacity: 0.99; }", uc)
            self.assertIn(sync.MARKER_BEGIN_CSS, uc)
            self.assertIn(sync.MARKER_END_CSS, uc)

            uj = (prof / "user.js").read_text(encoding="utf-8")
            self.assertIn('user_pref("my.custom.pref", 42);', uj)
            self.assertIn('user_pref("ui.systemUsesDarkTheme", 1);', uj)
            self.assertIn('user_pref("layout.css.prefers-color-scheme.content-override", 0);', uj)

            # Re-applying should replace, not duplicate, the managed block.
            info["colors"]["mode"] = "light"
            info["mode"] = "light"
            sync.apply_to_profile(prof, info, dict(sync.DEFAULT_CONFIG))
            uc2 = (chrome / "userChrome.css").read_text(encoding="utf-8")
            self.assertEqual(uc2.count(sync.MARKER_BEGIN_CSS), 1)
            uj2 = (prof / "user.js").read_text(encoding="utf-8")
            self.assertEqual(uj2.count(sync.MARKER_BEGIN_JS), 1)
            self.assertIn('user_pref("ui.systemUsesDarkTheme", 0);', uj2)
            self.assertIn('user_pref("layout.css.prefers-color-scheme.content-override", 1);', uj2)

            # Disabling chrome removes only the managed block and keeps custom rules.
            cfg_off = dict(sync.DEFAULT_CONFIG, styleChrome=False)
            sync.apply_to_profile(prof, info, cfg_off)
            uc3 = (chrome / "userChrome.css").read_text(encoding="utf-8")
            self.assertIn("#urlbar { opacity: 0.99; }", uc3)
            self.assertNotIn(sync.MARKER_BEGIN_CSS, uc3)

    def test_presets_differ(self):
        c = dict(sync.DEFAULT_COLORS)
        p_min = sync.generate_user_chrome("gruvbox", c, "minimal")
        p_bal = sync.generate_user_chrome("gruvbox", c, "balanced")
        p_tin = sync.generate_user_chrome("gruvbox", c, "tinted")
        self.assertNotEqual(p_min, p_bal)
        self.assertNotEqual(p_bal, p_tin)

    def test_content_scope_toggles(self):
        c = dict(sync.DEFAULT_COLORS)
        pages_only = sync.generate_user_content("gruvbox", c, "balanced", True, False)
        web_only = sync.generate_user_content("gruvbox", c, "balanced", False, True)
        neither = sync.generate_user_content("gruvbox", c, "balanced", False, False)
        self.assertIn("about:newtab", pages_only)
        self.assertNotIn("scrollbar-color", pages_only)
        self.assertIn("scrollbar-color", web_only)
        self.assertNotIn("about:newtab", web_only)
        self.assertEqual(neither, "")

    def test_corner_radii_presets(self):
        c = dict(sync.DEFAULT_COLORS)
        sharp = sync.generate_user_chrome("gruvbox", c, "balanced", "sharp")
        subtle = sync.generate_user_chrome("gruvbox", c, "balanced", "subtle")
        rounded = sync.generate_user_chrome("gruvbox", c, "balanced", "rounded")
        pill = sync.generate_user_chrome("gruvbox", c, "balanced", "pill")
        self.assertIn("--zen-border-radius: 0px !important;", sharp)
        self.assertIn("--zen-border-radius-15: 0px !important;", sharp)
        self.assertIn("--zen-squircle-value: 1 !important;", sharp)
        self.assertIn("#urlbar[breakout-extend] > .urlbar-background", sharp)
        self.assertIn("--urlbarview-background-color-selected:", sharp)
        self.assertIn("--zen-browser-container-margin-top-fix: 0px !important;", sharp)
        self.assertIn("#tabbrowser-tabpanels[has-toolbar-hovered]", sharp)
        self.assertIn("--zen-webview-border-radius: 0px !important;", sharp)
        self.assertIn("#zen-tabbox-wrapper", sharp)
        self.assertIn("--zen-border-radius: 6px !important;", subtle)
        self.assertIn("--zen-border-radius: 12px !important;", rounded)
        self.assertIn("--zen-border-radius: 16px !important;", pill)
        content_sharp = sync.generate_user_content("gruvbox", c, "balanced", True, False, "sharp")
        self.assertIn("border-radius: 0px !important;", content_sharp)

    def test_font_sanitization_and_injection_defense(self):
        c = dict(sync.DEFAULT_COLORS)
        self.assertEqual(sync.sanitize_font_name('Evil"; background: url(x); /*'), "")
        self.assertEqual(sync.sanitize_font_name("JetBrainsMono Nerd Font"), "JetBrainsMono Nerd Font")
        self.assertEqual(sync.sanitize_font_name("@omarchy"), "@omarchy")
        no_font = sync.generate_user_chrome("gruvbox", c, "balanced", "rounded", "")
        self.assertNotIn("/* Custom UI font */", no_font)
        with_font = sync.generate_user_chrome("gruvbox", c, "balanced", "rounded", "JetBrainsMono Nerd Font")
        self.assertIn('font-family: "JetBrainsMono Nerd Font", system-ui, sans-serif !important;', with_font)
        content_font = sync.generate_user_content("gruvbox", c, "balanced", True, False, "rounded", "Adwaita Sans")
        self.assertIn('font-family: "Adwaita Sans", system-ui, sans-serif !important;', content_font)


    def test_home_html_generation_and_xss_escape(self):
        c = dict(sync.DEFAULT_COLORS)
        evil = 'gruvbox <script>alert(1)</script>'
        html = sync.generate_home_html(evil, c, "tinted", "sharp", "JetBrainsMono Nerd Font", "omarchy-wallpaper.png")
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("omarchy-wallpaper.png", html)
        self.assertIn("--r-outer: 0px;", html)
        self.assertIn('"JetBrainsMono Nerd Font"', html)
        self.assertIn("www.google.com/s2/favicons?domain=", html)
        self.assertIn("buildEngineSvg", html)
        self.assertIn("omarchy-zen-sites-v1", html)
        self.assertIn("isLocalHost", html)
        self.assertIn("editBtnLabel", html)
        self.assertIn("const DEFAULT_REMOTE_FAVICONS = false;", html)
        self.assertIn("buildSiteLocalSvg", html)
        self.assertIn(sync.MARKER_HOME_HTML, html.splitlines()[0])
        html_rev = sync.generate_home_html(
            "gruvbox", c, "tinted", "sharp", "", "omarchy-wallpaper.png", revision="12345", remote_favicons=True
        )
        self.assertIn('const INITIAL_REV = "12345";', html_rev)
        self.assertIn("const DEFAULT_REMOTE_FAVICONS = true;", html_rev)
        self.assertIn("window.confirm", html_rev)
        self.assertIn("omarchy-state.js", html_rev)
        self.assertIn("clock-period", html_rev)
        self.assertIn("rawH % 12 || 12", html_rev)
        self.assertFalse(sync.DEFAULT_CONFIG["styleHome"])
        self.assertFalse(sync.DEFAULT_CONFIG["remoteFavicons"])

    def test_atomic_write_preserves_mode_and_rejects_symlinks(self):
        import os
        import stat
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            target = root / "userChrome.css"
            sync.atomic_write_text(target, "a\n", anchor_dir=root)
            self.assertEqual(stat.S_IMODE(os.lstat(target).st_mode), 0o600)

            os.chmod(target, 0o640)
            sync.atomic_write_text(target, "b\n", anchor_dir=root)
            self.assertEqual(stat.S_IMODE(os.lstat(target).st_mode), 0o640)

            outside = root / "outside.css"
            outside.write_text("secret\n", encoding="utf-8")
            link = root / "link.css"
            link.symlink_to(outside)
            with self.assertRaises(OSError):
                sync.atomic_write_text(link, "boom\n", anchor_dir=root)
            self.assertEqual(outside.read_text(encoding="utf-8"), "secret\n")

    def test_wallpaper_ownership_never_deletes_unowned_files(self):
        with tempfile.TemporaryDirectory() as td:
            prof = pathlib.Path(td) / "profile"
            chrome = prof / "chrome"
            chrome.mkdir(parents=True)
            bg_src = pathlib.Path(td) / "wall.png"
            bg_src.write_bytes(b"PNGDATA")
            bg_link = pathlib.Path(td) / "current-bg"
            bg_link.symlink_to(bg_src)

            unowned_file = chrome / "omarchy-wallpaper.png"
            unowned_file.write_bytes(b"USER_WALLPAPER")

            orig_bg = sync.CURRENT_BACKGROUND_LINK
            try:
                sync.CURRENT_BACKGROUND_LINK = bg_link
                name, meta = sync.sync_wallpaper_link(chrome, prof, {})
                self.assertEqual(name, "")
                self.assertEqual(meta, {})
                self.assertTrue(unowned_file.is_file())
                self.assertFalse(unowned_file.is_symlink())
                self.assertEqual(unowned_file.read_bytes(), b"USER_WALLPAPER")

                # Unowned symlink pointing elsewhere must also be untouched.
                unowned_file.unlink()
                user_target = pathlib.Path(td) / "user-wall.png"
                user_target.write_bytes(b"USER")
                unowned_file.symlink_to(user_target)
                name2, meta2 = sync.sync_wallpaper_link(chrome, prof, {})
                self.assertEqual(name2, "")
                self.assertEqual(meta2, {})
                self.assertEqual(unowned_file.readlink(), user_target)

                # Owned symlink IS updated cleanly when target changes.
                unowned_file.unlink()
                name3, meta3 = sync.sync_wallpaper_link(chrome, prof, {})
                self.assertEqual(name3, "omarchy-wallpaper.png")
                self.assertEqual(meta3["wallpaperTarget"], str(bg_src))
                bg_src2 = pathlib.Path(td) / "wall2.jpg"
                bg_src2.write_bytes(b"JPGDATA")
                bg_link.unlink()
                bg_link.symlink_to(bg_src2)
                name4, meta4 = sync.sync_wallpaper_link(chrome, prof, meta3)
                self.assertEqual(name4, "omarchy-wallpaper.jpg")
                self.assertFalse((chrome / "omarchy-wallpaper.png").exists())
                self.assertEqual(meta4["wallpaperTarget"], str(bg_src2))
            finally:
                sync.CURRENT_BACKGROUND_LINK = orig_bg

    def test_apply_to_profile_ownership_and_symlink_chrome_defense(self):
        with tempfile.TemporaryDirectory() as td:
            prof = pathlib.Path(td) / "profile"
            chrome = prof / "chrome"
            chrome.mkdir(parents=True)
            custom_home = chrome / "omarchy-home.html"
            custom_home.write_text("<html>user page</html>\n", encoding="utf-8")

            orig_owned = sync.OWNED_ASSETS_FILE
            orig_state = sync.STATE_DIR
            try:
                sync.STATE_DIR = pathlib.Path(td) / "state"
                sync.OWNED_ASSETS_FILE = sync.STATE_DIR / "owned-assets.json"
                info = {"name": "gruvbox", "mode": "dark", "colors": dict(sync.DEFAULT_COLORS)}
                cfg = dict(sync.DEFAULT_CONFIG, styleHome=True)
                sync.apply_to_profile(prof, info, cfg)
                # Must not overwrite user's unowned omarchy-home.html.
                self.assertEqual(custom_home.read_text(encoding="utf-8"), "<html>user page</html>\n")

                # Must refuse to write when chrome/ is a symlink.
                sym_prof = pathlib.Path(td) / "sym_profile"
                sym_prof.mkdir()
                outside_dir = pathlib.Path(td) / "outside_chrome"
                outside_dir.mkdir()
                (sym_prof / "chrome").symlink_to(outside_dir)
                with self.assertRaises(OSError):
                    sync.apply_to_profile(sym_prof, info, cfg)
                self.assertEqual(list(outside_dir.iterdir()), [])
            finally:
                sync.OWNED_ASSETS_FILE = orig_owned
                sync.STATE_DIR = orig_state

    def test_user_js_homepage_opt_in_only(self):
        c = dict(sync.DEFAULT_COLORS)
        js_default = sync.generate_user_js("gruvbox", c, dict(sync.DEFAULT_CONFIG), "file:///tmp/omarchy-home.html")
        self.assertNotIn("browser.startup.homepage", js_default)
        self.assertNotIn("browser.startup.page", js_default)
        js_enabled = sync.generate_user_js(
            "gruvbox", c, dict(sync.DEFAULT_CONFIG, styleHome=True), "file:///tmp/omarchy-home.html"
        )
        self.assertIn('user_pref("browser.startup.homepage", "file:///tmp/omarchy-home.html");', js_enabled)
        self.assertIn('user_pref("browser.startup.page", 3);', js_enabled)
        js_no_restart = sync.generate_user_js(
            "gruvbox", c, dict(sync.DEFAULT_CONFIG, styleHome=True, autoRestart=False), "file:///tmp/omarchy-home.html"
        )
        self.assertIn('user_pref("browser.startup.page", 1);', js_no_restart)


if __name__ == "__main__":
    unittest.main()
