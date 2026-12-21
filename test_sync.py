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
        html_rev = sync.generate_home_html("gruvbox", c, "tinted", "sharp", "", "omarchy-wallpaper.png", revision="12345")
        self.assertIn('const INITIAL_REV = "12345";', html_rev)
        self.assertIn("omarchy-state.js", html_rev)
        self.assertIn("clock-period", html_rev)
        self.assertIn("rawH % 12 || 12", html_rev)
        js = sync.generate_user_js("gruvbox", c, dict(sync.DEFAULT_CONFIG), "file:///tmp/omarchy-home.html")
        self.assertIn('user_pref("browser.startup.homepage", "file:///tmp/omarchy-home.html");', js)
        self.assertIn('user_pref("browser.startup.page", 3);', js)
        js_no_restart = sync.generate_user_js(
            "gruvbox", c, dict(sync.DEFAULT_CONFIG, autoRestart=False), "file:///tmp/omarchy-home.html"
        )
        self.assertIn('user_pref("browser.startup.page", 1);', js_no_restart)


if __name__ == "__main__":
    unittest.main()
