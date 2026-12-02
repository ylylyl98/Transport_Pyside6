from __future__ import annotations

from PySide6 import QtCore

from app.constants import SETTINGS_APP, SETTINGS_ORG


def get_app_settings() -> QtCore.QSettings:
    return QtCore.QSettings(QtCore.QSettings.Format.IniFormat, QtCore.QSettings.Scope.UserScope, SETTINGS_ORG, SETTINGS_APP)


MAGNETIC_CONTROLS_KEY = "view/show_magnetic_controls"


def magnetic_controls_visible(settings=None) -> bool:
    """Keep existing installations unchanged unless this user hides magnetic UI."""
    settings = settings if settings is not None else get_app_settings()
    return settings.value(MAGNETIC_CONTROLS_KEY, True, type=bool)
