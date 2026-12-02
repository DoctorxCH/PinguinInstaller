"""Tests for extensible JSON i18n subsystem."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from pinguin_installer import i18n


class TestI18n(unittest.TestCase):
    def tearDown(self) -> None:
        i18n.reload_locales()
        i18n.set_language("en")

    def test_en_and_de_key_parity(self) -> None:
        en_file = i18n.LOCALES_DIR / "en.json"
        de_file = i18n.LOCALES_DIR / "de.json"
        en_data = json.loads(en_file.read_text(encoding="utf-8"))
        de_data = json.loads(de_file.read_text(encoding="utf-8"))

        en_keys = {k for k in en_data if not k.startswith("_")}
        de_keys = {k for k in de_data if not k.startswith("_")}
        self.assertEqual(en_keys, de_keys)

    def test_available_languages_and_switching(self) -> None:
        langs = i18n.available_languages()
        self.assertIn("en", langs)
        self.assertIn("de", langs)

        i18n.set_language("de")
        self.assertEqual(i18n.get_language(), "de")
        self.assertEqual(i18n.t("config.install_btn"), "Installieren")

        i18n.set_language("en")
        self.assertEqual(i18n.get_language(), "en")
        self.assertEqual(i18n.t("config.install_btn"), "Install")

    def test_flags_and_detailed_languages(self) -> None:
        detailed = i18n.available_languages_detailed()
        by_code = {code: (flag, name) for code, flag, name in detailed}
        self.assertEqual(by_code["de"], ("🇩🇪", "Deutsch"))
        self.assertEqual(by_code["en"], ("🇬🇧", "English"))
        self.assertEqual(i18n.get_language_flag("de"), "🇩🇪")

    def test_fallback_for_unknown_language_and_key(self) -> None:
        i18n.set_language("xx_YY")
        self.assertEqual(i18n.get_language(), "en")
        self.assertEqual(i18n.t("nonexistent.translation.key"), "nonexistent.translation.key")


if __name__ == "__main__":
    unittest.main()
