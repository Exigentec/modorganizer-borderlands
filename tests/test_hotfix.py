"""Hotfix mods for Borderlands 3: placement, the OpenHotfixLoader component, notifications and load order.

OpenHotfixLoader is a DLL plugin of the SDK's plugin loader.  Every file of it is a real file in the game's
Binaries folder (there is no mod for it); the hotfix mods themselves are plain files in ``ohl-mods``.
"""

import dataclasses
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import fakes

fakes.install()

from borderlands import hotfixorder, layout, netio, sdk, sdkcontent  # noqa: E402
from borderlands.game import BorderlandsGame  # noqa: E402
from borderlands.layout import Verdict  # noqa: E402
from borderlands.sdkdiagnose import SdkDiagnose  # noqa: E402
from borderlands.sdkmanager import PROBLEM_FILES, PROBLEM_NOT_ACTIVE, SdkManager  # noqa: E402
from borderlands.spec import (BORDERLANDS_2, BORDERLANDS_3, BORDERLANDS_4, HOTFIX_DIR, OPEN_HOTFIX_LOADER)  # noqa: E402
from borderlands.toolsmenu import BorderlandsTools  # noqa: E402
from tests.fakes import FakeEntry as E, FakeTree  # noqa: E402
from tests.test_sdkmanager import Hub, sha, zip_bytes  # noqa: E402

PLUGINS = "OakGame/Binaries/Win64/Plugins/"
OHL_FILES = {"LICENSE": b"gpl", "OpenHotfixLoader.dll": b"ohl-dll-1", "ohl-mods/": b""}
OHL_REAL = {PLUGINS + "LICENSE": b"gpl", PLUGINS + "OpenHotfixLoader.dll": b"ohl-dll-1"}
LOADER = "OakGame/Binaries/Win64/dsound.dll"


class Placement(unittest.TestCase):
    def test_only_borderlands_3_has_hotfix_support(self):
        self.assertIs(BORDERLANDS_3.hotfix, OPEN_HOTFIX_LOADER)
        self.assertIsNone(BORDERLANDS_4.hotfix)
        self.assertIsNone(BORDERLANDS_2.hotfix)

    def test_the_component_points_at_open_hotfix_loader(self):
        c = OPEN_HOTFIX_LOADER
        self.assertEqual((c.repo, c.asset, c.mod_name, c.dest), ("apple1417/OpenHotfixLoader", "OpenHotfixLoader.zip", "",
                                                                  PLUGINS))
        self.assertEqual(c.needs_dir, HOTFIX_DIR)
        self.assertEqual(HOTFIX_DIR, "OakGame/Binaries/Win64/Plugins/ohl-mods")
        (tag, digest), = c.pinned
        self.assertEqual((tag, len(digest)), ("v1.6", 64))
        self.assertIn("OakGame/Binaries/Win64/dsound.dll", c.loader_files)

    def test_loose_hotfix_files_are_moved_into_the_hotfix_folder(self):
        for name in ("Mod.bl3hotfix", "MOD.BL3HOTFIX", "latest.url", "Latest.URL"):
            self.assertEqual(layout.move_target(BORDERLANDS_3, name, False, ""), HOTFIX_DIR + "/", name)
            self.assertIs(layout.check(BORDERLANDS_3, [(name, False)]), Verdict.FIXABLE, name)

    def test_other_games_and_directories_are_not_affected(self):
        self.assertIsNone(layout.move_target(BORDERLANDS_4, "Mod.bl3hotfix", False, ""))
        self.assertIs(layout.check(BORDERLANDS_4, [("Mod.bl3hotfix", False)]), Verdict.INVALID)
        self.assertIsNone(layout.move_target(BORDERLANDS_3, "folder.bl3hotfix", True, ""))
        self.assertIsNone(layout.move_target(BORDERLANDS_3, "readme.txt", False, ""))

    def test_a_shortcut_named_like_documentation_stays_where_it_is(self):
        for name in ("Readme.url", "INSTALL.URL", "Nexus page about.url".replace("Nexus page ", "")):
            self.assertIsNone(layout.move_target(BORDERLANDS_3, name, False, ""), name)
        self.assertEqual(layout.move_target(BORDERLANDS_3, "Balands - latest.url", False, ""), HOTFIX_DIR + "/")

    def test_a_mod_that_already_has_the_folder_is_valid_as_it_is(self):
        self.assertIs(layout.check(BORDERLANDS_3, [("OakGame", True)]), Verdict.VALID)


class Archive(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.zip = self.root / "ohl.zip"
        self.zip.write_bytes(zip_bytes(OHL_FILES))

    def test_the_archive_is_read_from_its_own_root_and_placed_under_the_prefix(self):
        manifest = sdk.read_manifest(self.zip, prefix=PLUGINS)
        self.assertEqual(sorted(manifest), sorted(OHL_REAL))
        entry = manifest[PLUGINS + "OpenHotfixLoader.dll"]
        self.assertEqual((entry.member, entry.sha256), ("OpenHotfixLoader.dll", sha(b"ohl-dll-1")))
        game = self.root / "game"
        done = sdk.extract(self.zip, manifest, game, list(manifest))
        self.assertEqual((sorted(done.written), done.failed), (sorted(OHL_REAL), []))
        self.assertEqual((game / "OakGame/Binaries/Win64/Plugins/OpenHotfixLoader.dll").read_bytes(), b"ohl-dll-1")
        self.assertTrue(sdk.verify(manifest, game, sdk.Hasher()).complete)
        self.assertEqual(sdk.purge(manifest, game, sdk.Hasher()).removed.sort(), None)
        self.assertFalse((game / "OakGame/Binaries/Win64/Plugins/OpenHotfixLoader.dll").exists())

    def test_without_a_prefix_nothing_changes(self):
        manifest = sdk.read_manifest(self.zip)
        self.assertEqual(sorted(manifest), ["LICENSE", "OpenHotfixLoader.dll"])
        self.assertEqual(manifest["LICENSE"].member, "")

    def test_a_mod_with_files_in_the_hotfix_folder_is_found_ignoring_case(self):
        mod = self.root / "mod"
        (mod / "oakgame/binaries/WIN64/plugins/OHL-MODS").mkdir(parents=True)
        self.assertFalse(sdk.mod_has_files_in(mod, HOTFIX_DIR))                      # the folder alone is no mod
        (mod / "oakgame/binaries/WIN64/plugins/OHL-MODS/a.bl3hotfix").write_text("x")
        self.assertTrue(sdk.mod_has_files_in(mod, HOTFIX_DIR))
        self.assertFalse(sdk.mod_has_files_in(self.root / "nothing", HOTFIX_DIR))


class Base(unittest.TestCase):
    def setUp(self):
        fakes.LOG.clear()
        fakes.reset_ui()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.game_dir = self.root / "game"
        (self.game_dir / "OakGame/Binaries/Win64").mkdir(parents=True)
        (self.game_dir / "OakGame/Binaries/Win64/Borderlands3.exe").write_bytes(b"the game")
        self.mods_dir = self.root / "mods"
        self.mods_dir.mkdir()
        self.mods: list[tuple[str, Path]] = []
        self.running = False
        self.changes, self.after = [], []
        self.hub = Hub("apple1417/OpenHotfixLoader", "OpenHotfixLoader.zip")
        self.hub.zips = {"v1.6": zip_bytes(OHL_FILES)}
        self.hub.latest = "v1.6"
        self.hub.digest_published = False                      # as on the real release
        self.component = dataclasses.replace(OPEN_HOTFIX_LOADER, pinned=(("v1.6", sha(self.hub.zips["v1.6"])),))
        self.org = fakes.FakeOrganizer()
        self.org.base_path = str(self.root / "instance")
        self.org.mods_path = str(self.mods_dir)
        self.game = BorderlandsGame(BORDERLANDS_3)
        self.game.setGamePath(str(self.game_dir))
        self.game.init(self.org)
        self.org.managed = self.game
        self.loader_setups = 0
        sdkcontent.set_base(frozenset({"keepme"}))
        self.addCleanup(sdkcontent.set_base, frozenset())

    def put_loader(self):
        path = self.game_dir / LOADER
        path.write_bytes(b"loader")

    def manager(self, **over):
        def run_async(work, callback):
            try:
                result = work()
            except Exception as err:
                result = err
            callback(result)

        def loader_setup():
            self.loader_setups += 1
            if self.loader_comes:
                self.put_loader()

        kwargs = dict(component=self.component, update_check=lambda: True, on_change=lambda: self.changes.append(1),
                      fetch=self.hub.fetch, download=self.hub.download, run_async=run_async,
                      game_running=lambda binary: self.running, loader_setup=loader_setup,
                      after_change=lambda: self.after.append(1))
        kwargs.update(over)
        return SdkManager(self.org, BORDERLANDS_3, lambda: list(self.mods), lambda: None, **kwargs)

    loader_comes = True

    def choose(self, *labels):
        fakes.UI["choices"] = list(labels)

    def said(self, kind):
        return [d[2] for d in fakes.DIALOGS if d[0] == kind]

    def asked(self):
        return [d for d in fakes.DIALOGS if d[0] == "ask"]

    def log(self):
        return "\n".join(m for _, m in fakes.LOG)

    def real(self, rel):
        return sdk.path_of(self.game_dir, rel)

    def add_hotfix_mod(self, name="Cool Hotfix", files=("a.bl3hotfix",), active=True):
        folder = self.mods_dir / name
        for f in files:
            path = folder / HOTFIX_DIR / f
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("SparkPatchEntry,(1,1,0,),/Game/x,y,0,,1\n")
        if active:
            self.mods.append((name, folder))
        return folder

    def set_up(self, mgr):
        mgr.directory.mkdir(parents=True, exist_ok=True)
        mgr.zip_path.write_bytes(self.hub.zips["v1.6"])
        for rel, data in OHL_REAL.items():
            path = self.real(rel)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        mgr.state.update(enabled=True, tag="v1.6")
        mgr.refresh()


class SettingUp(Base):
    def test_it_installs_into_the_binaries_folder_with_no_mod_and_its_own_state(self):
        self.put_loader()
        mgr = self.manager()
        self.choose("Download")
        mgr.enable()
        for rel, data in OHL_REAL.items():
            self.assertEqual(self.real(rel).read_bytes(), data, rel)
        self.assertEqual(sorted(p.name for p in self.mods_dir.iterdir()), [])                # no mod of its own
        self.assertEqual(mgr.directory, self.root / "instance/plugin_state/borderlands/hotfix")
        self.assertTrue((mgr.directory / "state.json").is_file())
        self.assertEqual(mgr.zip_path.name, "OpenHotfixLoader.zip")
        self.assertEqual((mgr.state.enabled, mgr.state.tag), (True, "v1.6"))
        (question,) = self.asked()
        self.assertIn("Borderlands 3 hotfix loader v1.6", question[2])
        self.assertIn("github.com/apple1417/OpenHotfixLoader", question[2])
        self.assertIn("hotfix loader", self.said("information")[-1])
        self.assertNotIn("SDK Mod Support", self.said("information")[-1])
        self.assertEqual(sdkcontent.SdkModContent.base, frozenset({"keepme"}))              # the SDK's names are not touched

    def test_the_pinned_checksum_is_required_when_github_publishes_none(self):
        self.put_loader()
        seen = []
        real_download = self.hub.download

        def download(url, dest, expected_sha256="", progress=None, **kw):
            seen.append(expected_sha256)
            return real_download(url, dest, expected_sha256, progress, **kw)

        mgr = self.manager(download=download)
        self.choose("Download")
        mgr.enable()
        self.assertEqual(seen, [sha(self.hub.zips["v1.6"])])

    def test_an_archive_that_does_not_match_the_pin_is_discarded(self):
        self.put_loader()
        self.component = dataclasses.replace(OPEN_HOTFIX_LOADER, pinned=(("v1.6", "00" * 32),))
        mgr = self.manager()
        self.choose("Download")
        mgr.enable()
        self.assertIn("discarded", self.said("critical")[-1])
        self.assertFalse(mgr.zip_path.exists())
        self.assertFalse(self.real(PLUGINS + "OpenHotfixLoader.dll").exists())
        self.assertFalse(mgr.state.configured)

    def test_a_release_with_its_own_checksum_needs_no_pin(self):
        self.put_loader()
        self.hub.digest_published = True
        self.component = dataclasses.replace(OPEN_HOTFIX_LOADER, pinned=())
        mgr = self.manager()
        self.choose("Download")
        mgr.enable()
        self.assertTrue(self.real(PLUGINS + "OpenHotfixLoader.dll").is_file())

    def test_it_needs_a_plugin_loader_and_offers_to_set_the_sdk_up(self):
        mgr = self.manager()
        self.choose("Set up the SDK", "Download")
        mgr.enable()
        self.assertEqual(self.loader_setups, 1)
        self.assertTrue(self.real(PLUGINS + "OpenHotfixLoader.dll").is_file())
        self.assertIn("plugin loader", self.asked()[0][2])

    def test_declining_the_sdk_installs_nothing(self):
        mgr = self.manager()
        self.choose("Cancel")
        mgr.enable()
        self.assertEqual(self.loader_setups, 0)
        self.assertFalse(mgr.state.configured)
        self.assertFalse(mgr.zip_path.exists())

    def test_when_the_sdk_could_not_be_set_up_it_says_so(self):
        self.loader_comes = False
        mgr = self.manager()
        self.choose("Set up the SDK")
        mgr.enable()
        self.assertIn("SDK was not set up", self.said("warning")[-1])
        self.assertFalse(mgr.state.configured)

    def test_without_a_way_to_set_the_sdk_up_it_just_explains(self):
        mgr = self.manager(loader_setup=None)
        mgr.enable()
        self.assertIn("Set up the SDK first", self.said("warning")[-1])

    def test_either_loader_file_will_do(self):
        (self.game_dir / "OakGame/Binaries/Win64/d3d11.dll").write_bytes(b"other loader")
        self.assertTrue(self.manager().loader_present)

    def test_a_game_running_blocks_the_install_and_names_the_component(self):
        self.put_loader()
        self.running = True
        mgr = self.manager()
        self.choose("Download")
        mgr.enable()
        self.assertIn("hotfix loader files are in use", self.said("warning")[-1])


class Working(Base):
    def setUp(self):
        super().setUp()
        self.put_loader()
        self.mgr = self.manager()
        self.set_up(self.mgr)

    def test_a_missing_file_is_restored_before_a_launch(self):
        self.real(PLUGINS + "OpenHotfixLoader.dll").unlink()
        self.mgr.before_launch("C:/game/Borderlands3.exe")
        self.assertEqual(self.real(PLUGINS + "OpenHotfixLoader.dll").read_bytes(), b"ohl-dll-1")
        self.assertIn("restored 1 hotfix loader file(s)", self.log())
        self.assertTrue(self.after)                                  # the load order is brought up to date

    def test_disabling_removes_its_files_and_enabling_puts_them_back(self):
        self.choose("Disable")
        self.mgr.disable()
        self.assertFalse(self.real(PLUGINS + "OpenHotfixLoader.dll").exists())
        self.assertTrue((self.game_dir / LOADER).is_file())                                  # the SDK's loader stays
        self.assertIn("Hotfix mods".lower(), self.asked()[0][2].lower())
        self.assertIn("hotfix loader is disabled", self.said("information")[-1])
        self.mgr.enable()
        self.assertEqual(self.real(PLUGINS + "OpenHotfixLoader.dll").read_bytes(), b"ohl-dll-1")

    def test_a_changed_file_is_a_problem_and_repair_puts_it_right(self):
        self.real(PLUGINS + "OpenHotfixLoader.dll").write_bytes(b"tampered")
        self.mgr.refresh()
        self.assertEqual(self.mgr.problems(), [PROBLEM_FILES])
        self.assertIn("Some hotfix loader files", self.mgr.short_description(PROBLEM_FILES))
        self.choose("Replace them")
        self.mgr.fix(PROBLEM_FILES)
        self.assertEqual(self.real(PLUGINS + "OpenHotfixLoader.dll").read_bytes(), b"ohl-dll-1")

    def test_hotfix_mods_are_what_it_needs_and_sdk_mods_are_not(self):
        self.add_hotfix_mod("Hot")
        sdk_only = self.mods_dir / "Sdk"
        (sdk_only / "sdk_mods").mkdir(parents=True)
        (sdk_only / "sdk_mods/thing.sdkmod").write_text("x")
        self.mods.append(("Sdk", sdk_only))
        self.assertEqual(self.mgr.sdk_mods(), ["Hot"])

    def test_hotfix_mods_without_the_loader_are_a_problem_with_its_own_wording(self):
        mgr = self.manager()
        mgr.state.update(enabled=None)
        self.add_hotfix_mod("Hot")
        self.assertEqual(mgr.problems(), [PROBLEM_NOT_ACTIVE])
        self.assertEqual(mgr.short_description(PROBLEM_NOT_ACTIVE), "Hotfix mods are installed, but the hotfix loader is not set up")
        self.assertIn("These enabled mods are hotfix mods", mgr.full_description(PROBLEM_NOT_ACTIVE))

    def test_menu_entries_are_named_for_the_component(self):
        labels = [label for label, _tip, _cb in self.mgr.menu_entries()]
        self.assertEqual(labels, ["Borderlands hotfix loader: Disable", "Borderlands hotfix loader: Check for updates"])
        self.mgr.state.update(enabled=False)
        self.assertEqual(self.mgr.menu_entries()[0][0], "Borderlands hotfix loader: Enable")
        self.mgr.state.update(enabled=None)
        self.assertEqual(self.mgr.menu_entries()[0][0], "Borderlands hotfix loader: Set up...")

    def test_the_setup_offer_for_hotfix_mods_names_the_component(self):
        fresh = self.manager()
        fresh.state.update(enabled=None, setup_declined=False)
        self.add_hotfix_mod("Hot")
        self.choose("Not now")
        fresh.startup()
        (question,) = self.asked()
        self.assertIn("need the Borderlands 3 hotfix loader", question[2])
        self.assertIn("Set up the hotfix loader", question[3] if len(question) > 3 else str(question))

    def test_installing_a_hotfix_mod_before_the_loader_warns_in_the_log(self):
        fresh = self.manager()
        fresh.state.update(enabled=None)
        folder = self.add_hotfix_mod("New", active=False)
        fresh.on_mod_installed("New", folder)
        self.assertTrue([m for lvl, m in fakes.LOG if lvl == "warning" and "is a hotfix mod, but the hotfix loader is not set up" in m])

    def test_the_loader_files_are_checked_at_startup_and_an_update_is_looked_for(self):
        self.real(PLUGINS + "LICENSE").unlink()
        self.mgr.startup()
        self.assertTrue(self.real(PLUGINS + "LICENSE").is_file())
        self.assertEqual(self.hub.fetches, ["https://api.github.com/repos/apple1417/OpenHotfixLoader/releases/latest"])


class Notifications(Base):
    def setUp(self):
        super().setUp()
        self.put_loader()
        self.org.settings[("Borderlands Tools", "sdk_support")] = True
        self.plugin = BorderlandsTools()
        self.plugin._make_usvfs = lambda: None
        self.diag = SdkDiagnose(self.plugin)
        self.plugin.diagnose = self.diag
        self.plugin.init(self.org)
        self.diag.init(self.org)
        self.plugin.setParentWidget(None)
        self.plugin._active_mods = lambda: list(self.mods)

    def test_the_hotfix_loaders_problems_are_numbered_from_a_hundred(self):
        self.add_hotfix_mod("Hot")
        self.assertEqual(self.diag.activeProblems(), [100 + PROBLEM_NOT_ACTIVE])
        self.assertIn("Hotfix mods are installed", self.diag.shortDescription(100))
        self.assertIn("hotfix mods", self.diag.fullDescription(100))

    def test_the_guided_fix_goes_to_the_right_manager(self):
        self.add_hotfix_mod("Hot")
        mgr = self.plugin._hotfix_manager()
        mgr._fetch, mgr._download, mgr._sdk = self.hub.fetch, self.hub.download, self.component
        self.choose("Download")
        self.diag.startGuidedFix(100)
        self.assertTrue(self.real(PLUGINS + "OpenHotfixLoader.dll").is_file())

    def test_the_sdks_numbers_are_unchanged_and_other_games_have_only_those(self):
        self.assertEqual(self.diag.activeProblems(), [])
        org = fakes.FakeOrganizer()
        game = BorderlandsGame(BORDERLANDS_4)
        game.init(org)
        org.managed = game
        plugin = BorderlandsTools()
        diag = SdkDiagnose(plugin)
        plugin.diagnose = diag
        plugin.init(org)
        self.assertIsNone(plugin._hotfix_manager())
        self.assertEqual((diag.shortDescription(100), diag.fullDescription(101)), ("", ""))
        diag.startGuidedFix(102)

    def test_the_tools_menu_lists_both_components_entries(self):
        labels = [label for mgr in self.plugin._managers() for label, _t, _c in mgr.menu_entries()]
        self.assertIn("Borderlands SDK: Set up...", labels)
        self.assertIn("Borderlands hotfix loader: Set up...", labels)

    def test_the_content_column_flags_hotfix_mods(self):
        feature = sdkcontent.SdkModContent(sdk=False, hotfix_dir=HOTFIX_DIR)
        (content,) = feature.getAllContents()
        self.assertEqual((content.id, content.name), (3, "Hotfix mod"))
        yes = FakeTree(E("OakGame", True, [E("Binaries", True, [E("Win64", True, [E("Plugins", True, [
            E("ohl-mods", True, [E("a.bl3hotfix")])])])])]))
        empty_folder = FakeTree(E("OakGame", True, [E("Binaries", True, [E("Win64", True, [E("Plugins", True, [
            E("ohl-mods", True, [])])])])]))
        other = FakeTree(E("OakGame", True, [E("x.pak")]))
        self.assertEqual([feature.getContentsFor(t) for t in (yes, empty_folder, other)], [[3], [], []])


class LoadOrder(Base):
    def setUp(self):
        super().setUp()
        self.put_loader()
        self.org.settings[("Borderlands Tools", "sdk_support")] = True
        self.plugin = BorderlandsTools()
        self.plugin._make_usvfs = lambda: None
        self.plugin.init(self.org)
        self.plugin.setParentWidget(None)
        self.plugin._active_mods = lambda: list(self.mods)
        self.mgr = self.plugin._hotfix_manager()
        self.set_up(self.mgr)
        self.order = self.game_dir / HOTFIX_DIR / hotfixorder.NAME

    def turn_on(self, value=True):
        self.org.settings[("Borderlands Tools", "hotfix_load_order")] = value

    def test_it_is_off_by_default_and_writes_nothing(self):
        self.add_hotfix_mod("A")
        self.plugin._sync_load_order()
        self.assertFalse(self.order.exists())

    def test_it_lists_the_files_in_the_order_of_the_mods(self):
        self.turn_on()
        self.add_hotfix_mod("Low", ["zeta.bl3hotfix", "alpha.bl3hotfix"])
        self.add_hotfix_mod("High", ["beta.bl3hotfix"])
        self.plugin._sync_load_order()
        lines = self.order.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], hotfixorder.MARKER)
        self.assertEqual([l for l in lines if l.startswith("exec")],
                         ['exec "alpha.bl3hotfix"', 'exec "zeta.bl3hotfix"', 'exec "beta.bl3hotfix"'])
        self.assertIn("wrote the hotfix load order file (3 file(s)", self.log())

    def test_a_launch_rewrites_it_after_the_mods_changed_and_only_when_it_changed(self):
        self.turn_on()
        self.add_hotfix_mod("One", ["a.bl3hotfix"])
        self.plugin._on_about_to_run("C:/game/Borderlands3.exe")
        first = self.order.read_text(encoding="utf-8")
        mtime = self.order.stat().st_mtime_ns
        self.plugin._on_about_to_run("C:/game/Borderlands3.exe")
        self.assertEqual(self.order.stat().st_mtime_ns, mtime)                     # nothing changed: not rewritten
        self.add_hotfix_mod("Two", ["b.bl3hotfix"])
        self.plugin._on_about_to_run("C:/game/Borderlands3.exe")
        self.assertNotEqual(self.order.read_text(encoding="utf-8"), first)

    def test_turning_it_off_removes_the_file_again(self):
        self.turn_on()
        self.add_hotfix_mod("A")
        self.plugin._sync_load_order()
        self.assertTrue(self.order.exists())
        self.turn_on(False)
        self.plugin._sync_load_order()
        self.assertFalse(self.order.exists())

    def test_disabling_the_loader_removes_it_too(self):
        self.turn_on()
        self.add_hotfix_mod("A")
        self.plugin._sync_load_order()
        self.mgr.state.update(enabled=False)
        self.plugin._sync_load_order()
        self.assertFalse(self.order.exists())

    def test_a_file_of_that_name_that_is_not_ours_is_left_alone(self):
        self.turn_on()
        self.add_hotfix_mod("A")
        self.order.parent.mkdir(parents=True, exist_ok=True)
        self.order.write_text("my own file\n")
        self.plugin._sync_load_order()
        self.turn_on(False)
        self.plugin._sync_load_order()
        self.assertEqual(self.order.read_text(), "my own file\n")

    def test_a_failure_never_raises(self):
        self.turn_on()
        with mock.patch.object(hotfixorder, "hotfix_files", side_effect=RuntimeError("boom")):
            self.plugin._sync_load_order()
        self.assertTrue([m for lvl, m in fakes.LOG if lvl == "warning" and "load order" in m])

    def test_games_without_a_hotfix_loader_do_nothing(self):
        org = fakes.FakeOrganizer()
        game = BorderlandsGame(BORDERLANDS_4)
        game.init(org)
        org.managed = game
        plugin = BorderlandsTools()
        plugin.init(org)
        plugin._sync_load_order()

    def test_the_setting_exists_and_is_off(self):
        setting = next(s for s in self.plugin.settings() if s.key == "hotfix_load_order")
        self.assertIs(setting.default, False)


class OrderFile(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def mod(self, name, files, folder=HOTFIX_DIR):
        path = self.root / name
        for f in files:
            (path / folder / f).parent.mkdir(parents=True, exist_ok=True)
            (path / folder / f).write_text("x")
        path.mkdir(exist_ok=True)
        return name, path

    def test_a_file_several_mods_supply_is_loaded_where_the_highest_priority_one_puts_it(self):
        mods = [self.mod("low", ["shared.bl3hotfix", "only_low.bl3hotfix"]), self.mod("high", ["SHARED.bl3hotfix"])]
        self.assertEqual(hotfixorder.hotfix_files(mods, HOTFIX_DIR), ["only_low.bl3hotfix", "SHARED.bl3hotfix"])

    def test_names_within_a_mod_sort_naturally(self):
        mods = [self.mod("m", ["10.txt", "2.txt", "B.txt", "a.txt"])]
        self.assertEqual(hotfixorder.hotfix_files(mods, HOTFIX_DIR), ["2.txt", "10.txt", "a.txt", "B.txt"])

    def test_only_files_directly_in_the_folder_count_and_hidden_ones_and_our_own_do_not(self):
        mods = [self.mod("m", ["ok.bl3hotfix", "sub/deep.bl3hotfix", "gone.bl3hotfix.mohidden", hotfixorder.NAME])]
        self.assertEqual(hotfixorder.hotfix_files(mods, HOTFIX_DIR), ["ok.bl3hotfix"])

    def test_mods_without_the_folder_or_missing_entirely_are_skipped(self):
        mods = [self.mod("other", ["x.txt"], folder="Elsewhere"), ("ghost", self.root / "ghost")]
        self.assertEqual(hotfixorder.hotfix_files(mods, HOTFIX_DIR), [])

    def test_the_file_quotes_every_name(self):
        text = hotfixorder.render(["with space.bl3hotfix"])
        self.assertIn('exec "with space.bl3hotfix"', text.splitlines())
        self.assertEqual(text.splitlines()[0], hotfixorder.MARKER)

    def test_write_is_idempotent_and_remove_only_deletes_our_file(self):
        game = self.root / "game"
        self.assertTrue(hotfixorder.write(game, HOTFIX_DIR, ["a.txt"]))
        self.assertFalse(hotfixorder.write(game, HOTFIX_DIR, ["a.txt"]))
        self.assertTrue(hotfixorder.write(game, HOTFIX_DIR, ["a.txt", "b.txt"]))
        self.assertTrue(hotfixorder.remove(game, HOTFIX_DIR))
        self.assertFalse(hotfixorder.remove(game, HOTFIX_DIR))

    def test_writing_no_names_removes_the_file(self):
        game = self.root / "game"
        hotfixorder.write(game, HOTFIX_DIR, ["a.txt"])
        hotfixorder.write(game, HOTFIX_DIR, [])
        self.assertFalse((game / HOTFIX_DIR / hotfixorder.NAME).exists())


if __name__ == "__main__":
    unittest.main()
