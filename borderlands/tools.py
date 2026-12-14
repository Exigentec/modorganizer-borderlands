"""Find the programs that mods ship under ``Tools/`` and read where a mod came from.

Pure file handling, no MO2 or Qt, so it is testable on its own.
"""

from __future__ import annotations

import hashlib
import os
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .spec import TOOLS_DIR

MAX_FILES_SCANNED = 5000  # per mod, a guard against a huge tree


@dataclass(frozen=True)
class Tool:
    mod: str          # mod name in MO2
    mod_path: Path    # the mod's folder
    rel: str          # path below the game folder, e.g. "Tools/PhaseLoot/PhaseLoot.exe"
    real: Path        # the file inside the mod folder

    @property
    def label(self) -> str:
        return self.rel.split("/", 1)[1] if "/" in self.rel else self.rel


def discover(mods: Iterable[tuple[str, Path]]) -> list[Tool]:
    """Programs under ``Tools/`` of the given mods, ``mods`` ordered lowest priority first.

    Mods are layered by priority, so when two mods provide the same path only the later
    (higher-priority) one is what the game folder shows, and only that one is returned.
    """
    found: dict[str, Tool] = {}
    for name, path in mods:
        tools_dir = next((p for p in _children(path) if p.is_dir() and p.name.casefold() == TOOLS_DIR), None)
        if tools_dir is None:
            continue
        scanned = 0
        for root, _dirs, files in os.walk(tools_dir):
            for file in files:
                scanned += 1
                if scanned > MAX_FILES_SCANNED:
                    break
                if not file.casefold().endswith(".exe"):
                    continue
                real = Path(root) / file
                rel = "Tools/" + real.relative_to(tools_dir).as_posix()
                found[rel.casefold()] = Tool(name, Path(path), rel, real)
    return sorted(found.values(), key=lambda t: (t.rel.casefold(), t.mod.casefold()))


def _children(path: Path):
    try:
        return list(Path(path).iterdir())
    except OSError:
        return []


def sha256_of(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while block := handle.read(chunk):
            digest.update(block)
    return digest.hexdigest()


@dataclass(frozen=True)
class NexusLink:
    mod_id: int
    game_name: str  # Nexus domain, e.g. "borderlands4"
    archive: str = ""  # the download the mod was installed from (MO2's ``installationFile``), a name or a path


def read_nexus_link(mod_path: Path) -> NexusLink | None:
    """The Nexus mod a folder was installed from, from MO2's own ``meta.ini``; None if none."""
    try:
        text = (Path(mod_path) / "meta.ini").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    mod_id = re.search(r"(?m)^modid=(\d+)\s*$", text)
    repo = re.search(r"(?m)^repository=(.*?)\s*$", text)
    game = re.search(r"(?m)^gameName=(.*?)\s*$", text)
    if not mod_id or int(mod_id.group(1)) <= 0 or not repo or repo.group(1).casefold() != "nexus" or not game:
        return None
    archive = re.search(r"(?m)^installationFile=(.*?)\s*$", text)
    return NexusLink(int(mod_id.group(1)), game.group(1).casefold(), archive.group(1).strip('"') if archive else "")


def find_archive(link: NexusLink, downloads: Path | str | None) -> Path | None:
    """The zip a Nexus mod was installed from, if it is still on disk.

    ``installationFile`` is a bare name for downloads made through MO2 (looked up in its downloads folder) and a
    full path for archives installed from elsewhere. Only ``.zip`` is read: no other format can be opened here
    without extra software, and a program is never run from the archive, only compared against it.
    """
    if not link.archive:
        return None
    given = Path(link.archive)
    candidates = [given] if given.is_absolute() else ([Path(downloads) / given.name] if downloads else [])
    for path in candidates:
        if path.suffix.casefold() == ".zip" and path.is_file():
            return path
    return None


def md5_of(path: Path, chunk: int = 1 << 20) -> str:
    """MD5 of a file: the key Nexus Mods indexes its archives by (an identifier, not a security check)."""
    digest = hashlib.md5()
    with open(path, "rb") as handle:
        while block := handle.read(chunk):
            digest.update(block)
    return digest.hexdigest()


MAX_ARCHIVE_PROGRAMS = 2000
MAX_PROGRAM_BYTES = 1 << 30      # one program inside an archive
MAX_PROGRAM_TOTAL = 4 << 30      # all programs inside an archive


def archive_program_hashes(path: Path, chunk: int = 1 << 20) -> set[str]:
    """SHA-256 of every ``.exe`` inside a zip, read as a stream and never extracted to disk.

    Raises ``OSError`` or ``zipfile.BadZipFile`` when the archive cannot be read, so the caller can fall back to
    asking the user. Entries that are oversized or beyond the limits are skipped rather than hashed, which at
    worst leaves the program unmatched.
    """
    hashes: set[str] = set()
    total = 0
    with zipfile.ZipFile(path) as archive:
        infos = [i for i in archive.infolist() if not i.is_dir() and i.filename.casefold().endswith(".exe")]
        for info in infos[:MAX_ARCHIVE_PROGRAMS]:
            if info.file_size > MAX_PROGRAM_BYTES or total + info.file_size > MAX_PROGRAM_TOTAL:
                continue
            total += info.file_size
            digest = hashlib.sha256()
            read = 0
            with archive.open(info) as member:
                while block := member.read(chunk):
                    read += len(block)
                    if read > MAX_PROGRAM_BYTES:  # the header lied about the size
                        break
                    digest.update(block)
                else:
                    hashes.add(digest.hexdigest())
    return hashes
