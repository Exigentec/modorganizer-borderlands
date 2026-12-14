"""Static, Qt-free description of every supported Borderlands game.

Everything that differs between the games lives here as data, so the MO2 glue in
``game.py`` stays generic.  Facts below were taken from the install directories on
disk (see README "Verified vs assumed").
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Redirect:
    """Send everything written under one game folder to a dedicated overwrite-style mod.

    Files created or changed under ``game_dir`` land in the mod ``mod_name`` instead of
    MO2's global Overwrite.  Deletions are recorded as ``<file><deleted_suffix>`` markers
    in that mod.  Define one per folder; ``GameSpec.redirects`` lists them.
    """

    mod_name: str
    # Relative to the game root, forward slashes.
    game_dir: str
    # Copy files that already exist in the real game folder into the mod (never
    # overwriting), so edits to them are captured instead of changing the originals.
    seed_existing: bool = True
    deleted_suffix: str = ".deleted"
    # Several redirects may share one mod (each folder lands in its own subfolder of it); each needs its
    # own record of what it held, so a second redirect for the same mod gives itself a different key.
    manifest_key: str = ""

    @property
    def slug(self) -> str:
        return re.sub(r"[^A-Za-z0-9]+", "_", self.manifest_key or self.mod_name).strip("_").lower()


@dataclass(frozen=True)
class MoveRule:
    """Loose files at a mod's top level that belong somewhere else in the game dir.

    ``target`` is relative to the game root, uses forward slashes and may contain
    ``{pak_subdir}``, which is replaced by the per-game "pak_subdir" plugin setting.
    """

    suffixes: tuple[str, ...]
    target: str


@dataclass(frozen=True)
class NestedRule:
    """Content that may sit in subfolders of the folder the user picked as the game directory.

    Used only when the user (or MO2) chooses a sub-folder with "Set as <game> directory".
    ``mode`` says how matching content is placed:

    * ``"folder"``: each top-level subfolder holding files with ``suffixes`` (at any depth)
      moves whole into ``target``, keeping its structure.  A top-level folder named
      ``anchor`` *is* the target, so its children move instead.
    * ``"flatten"``: each file with ``suffixes`` moves straight into ``target``.  Only
      done when the subfolder holds nothing else and no file names collide.
    * ``"package"``: each top-level Python package folder (it has an ``__init__.py``, or
      is ``Name/Name/__init__.py`` double nested) moves into ``target``.

    ``exclusive``: a folder with matching files is handled by this rule alone; other rules
    are not asked (a program's folder may hold a ``.pak`` template that is not game content).
    ``variants``: identically named files in sibling folders are alternative variants of one
    mod, so the whole selection is refused instead of mounting all of them.
    """

    name: str
    target: str
    mode: str
    suffixes: tuple[str, ...] = ()
    anchor: str = ""
    exclusive: bool = False
    variants: bool = False


@dataclass(frozen=True)
class SdkSpec:
    """The modding SDK this game needs, published as a zip on a GitHub release."""

    repo: str   # "owner/name"
    asset: str  # file name of the release asset, also the name of the cached copy
    # The mod that holds the archive's entire contents, kept at the lowest priority and managed by
    # the plugin (like a redirect mod, but at the other end of the list).
    mod_name: str = "SDK Mod Support"
    # Files under these folders (game-folder relative, forward slashes) must also be real files in
    # the game folder: the game loads the SDK's loader before the virtual file system is in place.
    real_prefixes: tuple[str, ...] = ("OakGame/Binaries/",)
    # How the component is named to the user ("SDK", "hotfix loader") and what it loads ("SDK mods").
    label: str = "SDK"
    mods_label: str = "SDK mods"
    # The plugin's per-instance folder for this component's state and cached archive (under plugin_state/borderlands).
    state_dir: str = "sdk"
    # A folder (game-relative, ending in "/") the archive's files go under, for archives laid out from their own root.
    dest: str = ""
    # When set, the mods that need this component are the ones with files in this game-relative folder, rather
    # than the ones with SDK mods; and the component is not the SDK itself.
    needs_dir: str = ""
    # When set, one of these game-relative files must exist before the component can work (a plugin loader).
    loader_files: tuple[str, ...] = ()
    # (release tag, SHA-256 of its asset) for releases GitHub publishes no checksum for.
    pinned: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class GameSpec:
    plugin_name: str
    game_name: str
    short_name: str
    nexus_name: str
    nexus_id: int
    steam_id: str
    # Relative to the game directory.
    binary: str
    # (title, relative path) pairs offered as extra executables in MO2.
    extra_executables: tuple[tuple[str, str], ...]
    # Folder name under "<Documents>/My Games".
    docs_folder: str
    # Relative to the documents folder.
    ini_files: tuple[str, ...]
    # Lower-case top-level folders that are valid inside a mod (relative to game root).
    mod_dirs: frozenset[str]
    move_rules: tuple[MoveRule, ...]
    # None: game has no loose-pak convention, so no "pak_subdir" setting is offered.
    default_pak_subdir: str | None = None
    description: str = ""
    redirects: tuple[Redirect, ...] = ()
    nested_rules: tuple[NestedRule, ...] = ()
    sdk: SdkSpec | None = None
    # A second component, installed into the same Binaries folder through the SDK's plugin loader.
    hotfix: SdkSpec | None = None


# Settings written by pyunrealsdk mods, and the keybinds the SDK's keybinds package saves: both end up
# in the one mod "SDK Mod Settings" (under sdk_mods/settings and sdk_mods/keybinds).  The keybinds
# folder also holds the keybinds package itself (code, supplied by the SDK's own mod), which must
# never be copied, hence seed_existing=False.
SDK_MOD_SETTINGS = Redirect("SDK Mod Settings", "sdk_mods/settings")
SDK_KEYBINDS = Redirect("SDK Mod Settings", "sdk_mods/keybinds", seed_existing=False,
                        manifest_key="SDK Mod Settings keybinds")

# Standalone helper programs shipped as mods ("Tools/<name>/<name>.exe"), valid for every game.
TOOLS_DIR = "tools"
_WILLOW_DIRS = frozenset({"willowgame", "binaries", "engine", "dlc", TOOLS_DIR})
_WILLOW_INIS = (
    "WillowGame/Config/WillowEngine.ini",
    "WillowGame/Config/WillowGame.ini",
    "WillowGame/Config/WillowInput.ini",
)
_PAK_SUFFIXES = (".pak", ".utoc", ".ucas")
PAK_SUFFIXES = _PAK_SUFFIXES

# UE paks mount recursively, so a mod's own subfolders are kept as they are (they often
# hold identically named paks, e.g. one folder per language).
PAK_NESTED = NestedRule(
    "pak", "OakGame/Content/Paks/{pak_subdir}", "folder", suffixes=_PAK_SUFFIXES, anchor="Paks",
    variants=True,
)
# A folder holding a program (.exe) is a tool: it moves whole into Tools/, whatever else it holds.
TOOL_NESTED = NestedRule("program", "Tools/", "folder", suffixes=(".exe",), exclusive=True)
# The pyunrealsdk loader only looks at the direct children of sdk_mods: *.sdkmod files and
# folders with an __init__.py, so these cannot stay nested.
SDK_NESTED = (
    NestedRule("sdk mod", "sdk_mods/", "flatten", suffixes=(".sdkmod",)),
    NestedRule("sdk package", "sdk_mods/", "package"),
)

BORDERLANDS_GOTY_ENHANCED = GameSpec(
    plugin_name="Borderlands GOTY Enhanced Support Plugin",
    game_name="Borderlands GOTY Enhanced",
    short_name="borderlandsgotyenhanced",
    nexus_name="borderlandsgotyenhanced",
    nexus_id=2776,
    steam_id="729040",
    binary="Binaries/Win64/BorderlandsGOTY.exe",
    extra_executables=(("Borderlands GOTY Enhanced Launcher", "Binaries/Win64/Launcher.exe"),),
    docs_folder="Borderlands Game of the Year",
    ini_files=_WILLOW_INIS,
    mod_dirs=_WILLOW_DIRS,
    move_rules=(MoveRule((".upk",), "WillowGame/CookedPC/"),),
    nested_rules=(TOOL_NESTED,),
    description="Adds support for Borderlands: Game of the Year Edition Enhanced (Steam).",
)

BORDERLANDS_2 = GameSpec(
    plugin_name="Borderlands 2 Support Plugin",
    game_name="Borderlands 2",
    short_name="borderlands2",
    nexus_name="borderlands2",
    nexus_id=428,
    steam_id="49520",
    binary="Binaries/Win32/Borderlands2.exe",
    extra_executables=(("Borderlands 2 Launcher", "Binaries/Win32/Launcher.exe"),),
    docs_folder="Borderlands 2",
    ini_files=_WILLOW_INIS,
    mod_dirs=_WILLOW_DIRS,
    move_rules=(MoveRule((".upk",), "WillowGame/CookedPCConsole/"),),
    nested_rules=(TOOL_NESTED,),
    description="Adds support for Borderlands 2 (Steam).",
)

BORDERLANDS_PRE_SEQUEL = GameSpec(
    plugin_name="Borderlands The Pre-Sequel Support Plugin",
    game_name="Borderlands The Pre-Sequel",
    short_name="borderlandspresequel",
    nexus_name="borderlandspresequel",
    nexus_id=875,
    steam_id="261640",
    binary="Binaries/Win32/BorderlandsPreSequel.exe",
    extra_executables=(
        ("Borderlands The Pre-Sequel Launcher", "Binaries/Win32/Launcher.exe"),
    ),
    docs_folder="Borderlands The Pre-Sequel",
    ini_files=_WILLOW_INIS,
    mod_dirs=_WILLOW_DIRS,
    move_rules=(MoveRule((".upk",), "WillowGame/CookedPCConsole/"),),
    nested_rules=(TOOL_NESTED,),
    description="Adds support for Borderlands: The Pre-Sequel (Steam).",
)

# OpenHotfixLoader (a proxyless hotfix injector) reads every file in ohl-mods/ next to its DLL, in Explorer's
# name order, and merges them into the hotfixes the game fetches at the title screen.  The loader is a plugin of
# the SDK's plugin loader, so it needs one of those.  v1.6 (2022) is its last release and GitHub gives no
# checksum for the asset, hence the pinned one.
HOTFIX_DIR = "OakGame/Binaries/Win64/Plugins/ohl-mods"
HOTFIX_SUFFIXES = (".bl3hotfix", ".url")
OPEN_HOTFIX_LOADER = SdkSpec(
    "apple1417/OpenHotfixLoader", "OpenHotfixLoader.zip",
    mod_name="", label="hotfix loader", mods_label="hotfix mods", state_dir="hotfix",
    dest="OakGame/Binaries/Win64/Plugins/", needs_dir=HOTFIX_DIR,
    loader_files=("OakGame/Binaries/Win64/dsound.dll", "OakGame/Binaries/Win64/d3d11.dll"),
    pinned=(("v1.6", "4a72b9311208e06c59ad044ff7a85fad9994d3420c04f0c63f001ae22661550b"),),
)

BORDERLANDS_3 = GameSpec(
    plugin_name="Borderlands 3 Support Plugin",
    game_name="Borderlands 3",
    short_name="borderlands3",
    nexus_name="borderlands3",
    nexus_id=2953,
    steam_id="397540",
    binary="OakGame/Binaries/Win64/Borderlands3.exe",
    extra_executables=(),
    docs_folder="Borderlands 3",
    ini_files=(
        "Saved/Config/WindowsNoEditor/Engine.ini",
        "Saved/Config/WindowsNoEditor/GameUserSettings.ini",
        "Saved/Config/WindowsNoEditor/Input.ini",
    ),
    mod_dirs=frozenset({"oakgame", "engine", "sdk_mods", TOOLS_DIR}),
    move_rules=(
        MoveRule(_PAK_SUFFIXES, "OakGame/Content/Paks/{pak_subdir}"),
        # pyunrealsdk mods, as for Borderlands 4 (the Oak mod manager uses the same sdk_mods layout).
        MoveRule((".sdkmod",), "sdk_mods/"),
        # Hotfix mods (text files read by OpenHotfixLoader); ".url" shortcuts make it download the latest copy.
        MoveRule(HOTFIX_SUFFIXES, HOTFIX_DIR + "/"),
    ),
    # Unreal convention; not verified against this install (it has no mod paks).
    default_pak_subdir="~mods",
    description="Adds support for Borderlands 3 (Steam), including pyunrealsdk .sdkmod mods and hotfix mods.",
    redirects=(SDK_MOD_SETTINGS, SDK_KEYBINDS),
    nested_rules=(PAK_NESTED, *SDK_NESTED, TOOL_NESTED),
    # The same SDK family as Borderlands 4's, in its own repository and release asset (the repository also
    # publishes wl-sdk.zip for Wonderlands, which is not a game this plugin manages).
    sdk=SdkSpec("bl-sdk/oak-mod-manager", "bl3-sdk.zip"),
    hotfix=OPEN_HOTFIX_LOADER,
)

BORDERLANDS_4 = GameSpec(
    plugin_name="Borderlands 4 Support Plugin",
    game_name="Borderlands 4",
    short_name="borderlands4",
    nexus_name="borderlands4",
    nexus_id=8148,
    steam_id="1285190",
    binary="OakGame/Binaries/Win64/Borderlands4.exe",
    # The 566 KB root-level exe is the Steam launch stub; the real game is the 647 MB one.
    extra_executables=(("Borderlands 4 (Steam stub)", "Borderlands4.exe"),),
    docs_folder="Borderlands 4",
    ini_files=(
        "Saved/Config/Windows/Engine.ini",
        "Saved/Config/Windows/GameUserSettings.ini",
        "Saved/Config/Windows/Input.ini",
    ),
    mod_dirs=frozenset({"oakgame", "engine", "sdk_mods", TOOLS_DIR}),
    move_rules=(
        MoveRule(_PAK_SUFFIXES, "OakGame/Content/Paks/{pak_subdir}"),
        # pyunrealsdk mods: zip archives of a Python package (see sdk_mods/ on disk).
        MoveRule((".sdkmod",), "sdk_mods/"),
    ),
    # Existing BL4 mods on disk sit directly in Content/Paks, not in a subfolder.
    default_pak_subdir="",
    description="Adds support for Borderlands 4 (Steam), including pyunrealsdk .sdkmod mods.",
    redirects=(SDK_MOD_SETTINGS, SDK_KEYBINDS),
    nested_rules=(PAK_NESTED, *SDK_NESTED, TOOL_NESTED),
    sdk=SdkSpec("bl-sdk/oak2-mod-manager", "oak2-sdk.zip"),
)

ALL_SPECS = (
    BORDERLANDS_GOTY_ENHANCED,
    BORDERLANDS_2,
    BORDERLANDS_PRE_SEQUEL,
    BORDERLANDS_3,
    BORDERLANDS_4,
)
