"""Extensible JSON-based internationalization (i18n) helper.

Contributors can add a new language by placing a `<lang>.json` file inside
`src/pinguin_installer/locales/` with a `"_language_name"` metadata key.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, List, Tuple

LOCALES_DIR = Path(__file__).resolve().parent / "locales"

_translations: Dict[str, Dict[str, str]] = {}
_language_names: Dict[str, str] = {}
_language_flags: Dict[str, str] = {}
_current_lang: str = "en"


def _load_locales() -> None:
    _translations.clear()
    _language_names.clear()
    _language_flags.clear()
    if not LOCALES_DIR.is_dir():
        return
    for json_file in sorted(LOCALES_DIR.glob("*.json")):
        code = json_file.stem.lower()
        try:
            with json_file.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
        except Exception:
            continue
        if isinstance(data, dict):
            _language_names[code] = str(data.get("_language_name", code.upper()))
            _language_flags[code] = str(data.get("_flag", "🌐"))
            _translations[code] = {
                str(k): str(v) for k, v in data.items() if not str(k).startswith("_")
            }


def reload_locales() -> None:
    """Reload locale files from disk (useful for tests or live plugins)."""
    _load_locales()


def available_languages() -> Dict[str, str]:
    """Return mapping of language code -> human-readable native language name."""
    if not _translations:
        _load_locales()
    return dict(_language_names)


def available_languages_detailed() -> List[Tuple[str, str, str]]:
    """Return list of (code, flag_emoji, native_name) tuples."""
    if not _translations:
        _load_locales()
    return [
        (code, _language_flags.get(code, "🌐"), _language_names.get(code, code.upper()))
        for code in sorted(_language_names)
    ]


def get_language_flag(code: str | None = None) -> str:
    """Return flag emoji for the given or active language code."""
    if not _translations:
        _load_locales()
    target = (code or _current_lang).lower()
    return _language_flags.get(target, "🌐")


def detect_system_language() -> str:
    """Detect preferred language from POSIX locale environment variables."""
    if not _translations:
        _load_locales()
    for env_key in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        raw = os.environ.get(env_key, "").strip()
        if not raw:
            continue
        # LANGUAGE can be colon-separated e.g. "de_DE:de:en_US"
        for part in raw.split(":"):
            code = part.split(".")[0].split("@")[0].split("_")[0].lower()
            if code in _translations:
                return code
    return "en" if "en" in _translations else next(iter(_translations), "en")


def get_language() -> str:
    """Return the active language code."""
    return _current_lang


def set_language(code: str | None = None) -> str:
    """Set active language code (or auto-detect when None). Returns active code."""
    global _current_lang
    if not _translations:
        _load_locales()
    if code is None:
        _current_lang = detect_system_language()
        return _current_lang
    norm = code.split(".")[0].split("_")[0].lower()
    if norm in _translations:
        _current_lang = norm
    elif "en" in _translations:
        _current_lang = "en"
    return _current_lang


def t(key: str, **kwargs: object) -> str:
    """Translate `key` using the active language with English fallback."""
    if not _translations:
        _load_locales()
    text = (
        _translations.get(_current_lang, {}).get(key)
        or _translations.get("en", {}).get(key)
        or key
    )
    if kwargs:
        try:
            return text.format(**kwargs)
        except Exception:
            return text
    return text


_load_locales()
set_language(None)
