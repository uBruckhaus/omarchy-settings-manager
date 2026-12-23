"""Interface translations (built in; nothing is downloaded or generated).

gettext style: the English text is the key. `_("Add a shortcut")`, and for
text with values `_("Opens {0}").format(name)`. Anything without a
translation stays English. The language follows the system (LC_ALL,
LC_MESSAGES, LANG) unless one is picked in the settings (`language` in
SETTINGS_FILE, "auto" or a code).
"""

import json
import os
from pathlib import Path

LANGUAGES = [
    ("en", "English"), ("de", "Deutsch"), ("fr", "Français"), ("es", "Español"),
    ("it", "Italiano"), ("pt", "Português"), ("nl", "Nederlands"), ("pl", "Polski"),
]
CODES = {code for code, _name in LANGUAGES}
SETTINGS_FILE = None  # set by the plugin: Path of a small JSON settings file
_lang = None


def system_language():
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = (os.environ.get(var) or "").lower()
        code = value.replace("-", "_").split("_")[0].split(".")[0].split("@")[0]
        if code in ("", "c", "posix"):
            continue
        return code if code in CODES else "en"
    return "en"


def _read_settings() -> dict:
    """The settings file through the plugin's safe reader: a regular file only (a FIFO never
    blocks), size-capped, invalid or nested-too-deep JSON counts as empty."""
    import plugins_core
    data = plugins_core.read_json_file(Path(SETTINGS_FILE), 64 * 1024)
    return data if isinstance(data, dict) else {}


def language_setting():
    """'auto' or a language code from the settings file."""
    if SETTINGS_FILE is None:
        return "auto"
    value = _read_settings().get("language")
    return value if isinstance(value, str) and value in CODES else "auto"


def save_language(code):
    """Store the choice (atomic, private); "auto" follows the system again."""
    if SETTINGS_FILE is None:
        return
    import plugins_core
    data = _read_settings()
    if code == "auto":
        data.pop("language", None)
    elif code in CODES:
        data["language"] = code
    plugins_core.write_private_json(Path(SETTINGS_FILE), data)
    global _lang
    _lang = None


def current():
    global _lang
    if _lang is None:
        setting = language_setting()
        _lang = setting if setting != "auto" else system_language()
    return _lang


def language_name(code):
    return dict(LANGUAGES).get(code, code)


_RENAME = None   # (old name, new name): the same app under another name (set_name)


def set_name(old, new):
    """The same app under another name (AI Agents Map → Asterism): every text says the new one."""
    global _RENAME
    _RENAME = (old, new) if old and new and old != new else None


def _named(text):
    return text.replace(*_RENAME) if _RENAME else text


def _(text):
    return _named(_table(current()).get(text, text))


def N_(text):
    """Mark a module-level constant for translation without translating it yet:
    the language is only known once settings are read. Translate it with _() where it is used."""
    return text


PLURAL_PREFIX = "\x04"   # plural tables live under their own keys, apart from plain msgids


def ngettext(one, other, n):
    """Plural: tables store a list of forms under PLURAL_PREFIX + the English
    `one` text ([one, other], or [one, few, many] for Polish)."""
    lang = current()
    return _named(pick_plural(lang, _table(lang).get(PLURAL_PREFIX + one), n, one, other))


def pick_plural(lang: str, forms, n: int, one: str, other: str) -> str:
    """The form for n from a table's list ([one, other], or [one, few, many] for Polish)."""
    if not isinstance(forms, list) or not forms or not all(isinstance(f, str) for f in forms):
        return one if n == 1 else other
    if lang == "pl" and len(forms) == 3:
        m10, m100 = n % 10, n % 100
        return forms[0] if n == 1 else forms[1] if 2 <= m10 <= 4 and not 12 <= m100 <= 14 else forms[2]
    if lang in ("fr", "pt"):
        return forms[0] if n <= 1 else forms[-1]
    return forms[0] if n == 1 else forms[-1]


# The tables: translations/<code>.json beside this file, one per language ({msgid: text}, plural
# forms under PLURAL_PREFIX + msgid as lists). Data files, read once, size-capped.
TRANSLATIONS = Path(__file__).resolve().parent / "translations"
MAX_TABLE = 2 * 1024 * 1024


_TABLES: dict[str, dict] = {}


def _load_table(code: str) -> dict:
    if code == "en" or code not in CODES:
        return {}
    table = {}
    # The main table, then one file per page module in translations/<code>/ (sorted), so that
    # page modules built side by side never edit the same file.
    parts = sorted((TRANSLATIONS / code).glob("*.json")) if (TRANSLATIONS / code).is_dir() else []
    for path in [TRANSLATIONS / f"{code}.json", *parts]:
        try:
            with open(path, "rb") as handle:
                data = json.loads(handle.read(MAX_TABLE + 1)[:MAX_TABLE])
        except (OSError, ValueError, RecursionError):
            continue
        if isinstance(data, dict):
            table.update({k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, (str, list))})
    return table


def _table(code: str) -> dict:
    if code == "en" or code not in CODES:
        return {}
    table = _TABLES.get(code)
    if table is None:
        table = _load_table(code)
        _TABLES[code] = table
    return table


def _load_tables() -> dict:
    tables = {}
    for code, _name in LANGUAGES:
        if code == "en":
            continue
        table = _load_table(code)
        if table:
            tables[code] = table
    return tables
