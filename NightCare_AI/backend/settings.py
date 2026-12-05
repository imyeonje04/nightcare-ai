"""Private server settings. Process environment overrides the saved values."""

from os import environ
from pathlib import Path


SETTINGS_FILE = Path(environ.get("LOCALAPPDATA") or Path.home() / ".config") / "NightCare" / ".env"


def saved_settings():
    try:
        lines = SETTINGS_FILE.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return {}
    values = {}
    for line in lines:
        name, separator, value = line.partition("=")
        if separator and name.strip().isidentifier():
            values[name.strip()] = value.strip()
    return values


def setting(name, default=""):
    if name in environ:
        return environ[name]
    return saved_settings().get(name, default)
