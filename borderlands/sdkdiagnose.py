"""MO2 notifications for the SDK: the same kind as "Overwrite contains files" or the FNIS check.

A plugin of its own, so the tools plugin stays a plain tool plugin (the same shape as MO2's bundled
checkers).  It owns no state: the problems come from the tools plugin's :class:`SdkManager`.
"""

from __future__ import annotations

import mobase
from PyQt6.QtCore import qWarning

from .spec import ALL_SPECS


class SdkDiagnose(mobase.IPluginDiagnose):
    def __init__(self, tools):
        super().__init__()
        self._tools = tools

    def init(self, organizer: mobase.IOrganizer) -> bool:
        return True

    def name(self) -> str:
        return "Borderlands SDK Notifications"

    def localizedName(self) -> str:
        return "Borderlands SDK Notifications"

    def author(self) -> str:
        return "Borderlands MO2 plugin contributors"

    def description(self) -> str:
        return "Warns when SDK mods (or hotfix mods) are installed but the SDK (or hotfix loader) is missing or off, when its files differ, and when an update exists."

    def version(self) -> mobase.VersionInfo:
        return mobase.VersionInfo("0.1.0")

    def requirements(self):
        return [mobase.PluginRequirementFactory.gameDependency({s.game_name for s in ALL_SPECS if s.sdk})]

    def settings(self) -> list[mobase.PluginSetting]:
        return []

    def invalidate(self) -> None:
        """Ask MO2 to ask again which problems are active."""
        try:
            self._invalidate()
        except Exception:
            pass

    HOTFIX_KEYS = 100  # the hotfix loader's problems are numbered from here, the SDK's from 0

    def _managers(self) -> list[tuple[int, object]]:
        """``(key offset, manager)`` for the SDK and the hotfix loader of the managed game."""
        found = [(0, self._tools.sdk_manager())]
        hotfix = getattr(self._tools, "hotfix_manager", None)
        if hotfix is not None:
            found.append((self.HOTFIX_KEYS, hotfix()))
        return [(offset, mgr) for offset, mgr in found if mgr is not None]

    def _for(self, key: int):
        offset = self.HOTFIX_KEYS if key >= self.HOTFIX_KEYS else 0
        mgr = next((m for o, m in self._managers() if o == offset), None)
        return mgr, key - offset

    def activeProblems(self) -> list[int]:
        try:
            return [offset + k for offset, mgr in self._managers() for k in mgr.problems()]
        except Exception as err:
            qWarning(f"Borderlands: could not work out the SDK notifications: {err}")
            return []

    def shortDescription(self, key: int) -> str:
        mgr, k = self._for(key)
        return mgr.short_description(k) if mgr is not None else ""

    def fullDescription(self, key: int) -> str:
        mgr, k = self._for(key)
        return mgr.full_description(k) if mgr is not None else ""

    def hasGuidedFix(self, key: int) -> bool:
        return True

    def startGuidedFix(self, key: int) -> None:
        mgr, k = self._for(key)
        if mgr is not None:
            mgr.fix(k)
