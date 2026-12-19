"""Onde ficam a configuracao e as gravacoes."""

import os
import sys
from pathlib import Path


def config_dir():
    env = os.environ.get("CAMERAS_CONFIG_DIR")
    if env:
        return Path(env)
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home())) / "Cameras"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "cameras"


def records_dir():
    env = os.environ.get("CAMERAS_RECORDS_DIR")
    if env:
        return Path(env)
    return Path.home() / "Videos" / "Cameras"
