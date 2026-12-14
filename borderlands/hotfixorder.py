"""Hotfix mods in Mod Organizer's mod order (an opt-in extra).

OpenHotfixLoader reads the files of ``ohl-mods`` in Explorer's name order, so the order of the mods in MO2
means nothing to it.  When this is on, the plugin writes one more file into that folder, named so that it sorts
before any mod's, which ``exec``s every hotfix file from the enabled mods in MO2's priority order, the lowest
priority first.  OHL loads a file only the first time it is referenced, so this file decides the order, and a
later (higher priority) hotfix overrides an earlier one, as a higher priority mod overrides a lower one.

The file is a real file in the game folder, rewritten before each launch and removed again when the option is
turned off.  Pure file handling, no MO2 or Qt.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

NAME = "0000 Mod Organizer load order.txt"
MARKER = "# Written by the Borderlands plugin for Mod Organizer 2. Do not edit: it is rewritten before each launch."
HIDDEN_SUFFIX = ".mohidden"  # MO2 hides files with this suffix from the game


def _natural_key(name: str):
    """Explorer's order, near enough: runs of digits compare as numbers, the rest ignoring case."""
    return [(0, int(part), "") if part.isdigit() else (1, 0, part.casefold()) for part in re.split(r"(\d+)", name) if part]


def _folder(mod: Path, rel_dir: str) -> Path | None:
    folder = Path(mod)
    try:
        for part in rel_dir.strip("/").split("/"):
            folder = next((c for c in folder.iterdir() if c.is_dir() and c.name.casefold() == part.casefold()), None)
            if folder is None:
                return None
    except OSError:
        return None
    return folder


def hotfix_files(mods: Iterable[tuple[str, Path]], rel_dir: str) -> list[str]:
    """File names to load, in load order.

    ``mods`` is ``(name, folder)`` for the enabled mods, lowest priority first.  Only files directly inside
    ``rel_dir`` count (OHL does not look deeper).  A name several mods supply is loaded where its highest
    priority mod puts it, since that is the copy the game folder shows.
    """
    placed: dict[str, tuple[int, str]] = {}  # case-folded name -> (mod index, real name)
    for index, (_name, path) in enumerate(mods):
        folder = _folder(path, rel_dir)
        if folder is None:
            continue
        try:
            children = list(folder.iterdir())
        except OSError:
            continue
        for child in children:
            lowered = child.name.casefold()
            if not child.is_file() or lowered == NAME.casefold() or lowered.endswith(HIDDEN_SUFFIX):
                continue
            placed[lowered] = (index, child.name)
    ordered = sorted(placed.values(), key=lambda item: (item[0], _natural_key(item[1])))
    return [name for _index, name in ordered]


def render(names: list[str]) -> str:
    lines = [MARKER, "# Loads the hotfix mods in the order of Mod Organizer 2's mod list, lowest priority first."]
    lines += [f'exec "{name}"' for name in names]
    return "\n".join(lines) + "\n"


def is_ours(path: Path) -> bool:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.readline().strip() == MARKER
    except (OSError, UnicodeDecodeError):
        return False


def write(game_dir: Path, rel_dir: str, names: list[str]) -> bool:
    """Write the load-order file into the game folder; True if it changed.

    A file of that name that this plugin did not write is left alone.
    """
    target = Path(game_dir).joinpath(*rel_dir.strip("/").split("/")) / NAME
    content = render(names)
    try:
        if target.exists():
            if not is_ours(target):
                return False
            if target.read_text(encoding="utf-8") == content:
                return False
        if not names:
            return remove(game_dir, rel_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
        return True
    except OSError:
        return False


def remove(game_dir: Path, rel_dir: str) -> bool:
    """Delete the load-order file if it is ours; True if it was removed."""
    target = Path(game_dir).joinpath(*rel_dir.strip("/").split("/")) / NAME
    try:
        if target.is_file() and is_ours(target):
            target.unlink()
            return True
    except OSError:
        pass
    return False
