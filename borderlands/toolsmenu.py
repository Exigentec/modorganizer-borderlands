"""MO2 tool plugin: a Tools menu entry that runs programs shipped by mods under ``Tools/``.

The program is started through MO2's virtual file system from its place in the game
folder, so it sees every active mod.  Before it starts, the plugin hashes it and checks it:
Nexus Mods installs against what Nexus published and scanned, everything else on
VirusTotal.  The policy itself lives in :mod:`trust`; this module only talks to MO2 and Qt.
"""

from __future__ import annotations

from pathlib import Path

import mobase
from PyQt6.QtCore import Qt, qInfo, qWarning
from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtWidgets import QApplication, QInputDialog, QMessageBox

from . import hotfixorder, peinfo, sdkcontent, tools, trust, tweaks, ui, virustotal
from .nexus import NexusClient
from .sdkmanager import SdkManager
from .usvfsmanager import UsvfsManager
from .spec import ALL_SPECS, GameSpec

KEY_SETTING = "virustotal_api_key"
DISMISS_SETTING = "virustotal_prompt_dismissed"
SDK_UPDATE_SETTING = "sdk_update_check"
SDK_SUPPORT_SETTING = "sdk_support"
LOAD_ORDER_SETTING = "hotfix_load_order"
TITLE = "Borderlands tools"


def _truthy(value) -> bool:
    return value is True or str(value).strip().casefold() in ("1", "true", "yes")


def _on_by_default(value) -> bool:
    """A setting that is on unless it was explicitly turned off (None: not readable, so the default)."""
    return True if value is None else _truthy(value)


def _nexus_text(v) -> str:
    text = v.kind + (f" - {v.reason}" if v.reason else "")
    text += f" (file '{v.file_name}' {v.file_version})" if v.file_name else ""
    return text + (f" [identified by the {v.via}]" if v.via else "")


def _vt_text(r) -> str:
    text = r.kind + (f" - {r.reason}" if r.reason else "")
    if r.labels:
        shown = "; ".join(f"{engine}: {label}" for engine, label in r.labels[:12])
        text += f" [{shown}" + (f"; and {len(r.labels) - 12} more" if len(r.labels) > 12 else "") + "]"
    return text


class BorderlandsTools(mobase.IPluginTool):
    def __init__(self):
        super().__init__()
        self._organizer: mobase.IOrganizer
        self._sdk_mgr: SdkManager | None = None
        self._hotfix_mgr: SdkManager | None = None
        self.diagnose = None  # the SDK notifications plugin, set by createPlugins
        self._make_usvfs = self._default_usvfs  # replaced in tests
        self._parent = None
        self._nexus = NexusClient()
        self._vt: virustotal.VirusTotalClient | None = None
        self._vt_key = ""
        self._make_vt = virustotal.VirusTotalClient  # replaced in tests
        self._menu = None            # MO2's Tools menu, once found
        self._menu_actions: list = []  # the per-tool entries we added to it

    # -- plugin identity ---------------------------------------------------------

    def init(self, organizer: mobase.IOrganizer) -> bool:
        self._organizer = organizer
        organizer.onUserInterfaceInitialized(self._on_ui)
        organizer.onAboutToRun(self._on_about_to_run)
        organizer.onFinishedRun(self._on_finished_run)
        organizer.onProfileChanged(lambda _old, _new: self._on_profile_changed())
        mod_list = organizer.modList()
        mod_list.onModInstalled(self._on_mod_installed)
        mod_list.onModStateChanged(lambda states: self._notify_later())
        mod_list.onModRemoved(lambda name: self._notify_later())
        mod_list.onModMoved(lambda *_args: self._sync_order_later())
        return True

    def name(self) -> str:
        return "Borderlands Tools"

    def localizedName(self) -> str:
        return "Borderlands Tools"

    def author(self) -> str:
        return "Borderlands MO2 plugin contributors"

    def description(self) -> str:
        return "Runs programs that mods ship under Tools/, after checking them against Nexus Mods or VirusTotal."

    def version(self) -> mobase.VersionInfo:
        return mobase.VersionInfo("0.1.0")

    def requirements(self):
        return [mobase.PluginRequirementFactory.gameDependency({spec.game_name for spec in ALL_SPECS})]

    def settings(self) -> list[mobase.PluginSetting]:
        return [
            mobase.PluginSetting(
                KEY_SETTING,
                "Your free VirusTotal API key (https://www.virustotal.com/gui/join-us). Used to check "
                "programs that did not come from Nexus Mods. Stored as plain text in ModOrganizer.ini.",
                "",
            ),
            mobase.PluginSetting(
                DISMISS_SETTING,
                "Do not ask about the VirusTotal API key at startup.",
                False,
            ),
            mobase.PluginSetting(
                SDK_SUPPORT_SETTING,
                "Manage the Borderlands 3/4 SDK (set-up, files, notifications, its menu entries). Turn off to leave "
                "the SDK alone; the usvfs upgrade and revert handling does not depend on it. Takes effect after "
                "a restart.",
                True,
            ),
            mobase.PluginSetting(
                SDK_UPDATE_SETTING,
                "Check for a newer Borderlands SDK release at startup (one request to GitHub) and offer to update.",
                True,
            ),
            mobase.PluginSetting(
                LOAD_ORDER_SETTING,
                "Borderlands 3: load hotfix mods in Mod Organizer's mod order (lowest priority first, so higher ones "
                "win). Off: OpenHotfixLoader loads them in file name order. Writes one small file into the hotfix "
                "folder of the game before each launch.",
                False,
            ),
            *(mobase.PluginSetting(t.setting, t.description, True) for t in tweaks.TWEAKS),
        ]

    def displayName(self) -> str:
        return "Borderlands: Choose a tool..."

    def tooltip(self) -> str:
        return "Run a program that an installed mod ships under Tools/, after checking it."

    def icon(self) -> QIcon:
        return QIcon()

    def setParentWidget(self, widget) -> None:
        self._parent = widget

    # -- helpers -------------------------------------------------------------------

    def _spec(self) -> GameSpec | None:
        managed = self._organizer.managedGame()
        if not managed:
            return None
        return next((s for s in ALL_SPECS if s.plugin_name == managed.name()), None)

    def _setting(self, key: str):
        try:
            return self._organizer.pluginSetting(self.name(), key)
        except Exception:
            return None

    def _active_mods(self) -> list[tuple[str, Path]]:
        """Active mods, lowest priority first (the last one wins, as in the VFS)."""
        mod_list = self._organizer.modList()
        mods = []
        for name in mod_list.allModsByProfilePriority():
            if not mod_list.state(name) & mobase.ModState.ACTIVE:
                continue
            mod = mod_list.getMod(name)
            if mod is not None:
                mods.append((name, Path(mod.absolutePath())))
        return mods

    def _approvals(self) -> trust.ApprovalStore:
        path = Path(self._organizer.basePath()) / "plugin_state" / "borderlands" / "approved_tools.json"
        return trust.ApprovalStore(path)

    def _sdk_manager(self) -> SdkManager | None:
        """The SDK manager for the managed game, or None if that game has no SDK."""
        spec = self._spec()
        if spec is None or spec.sdk is None:
            return None
        if self._sdk_mgr is None or self._sdk_mgr._spec is not spec:
            def update_check() -> bool:
                value = self._setting(SDK_UPDATE_SETTING)
                return value is None or _truthy(value)

            self._sdk_mgr = SdkManager(self._organizer, spec, self._active_mods, lambda: self._parent,
                                       update_check=update_check, on_change=self._notify,
                                       usvfs_manager=self._make_usvfs(),
                                       sdk_active=lambda: _on_by_default(self._setting(SDK_SUPPORT_SETTING)))
        return self._sdk_mgr

    def _hotfix_manager(self) -> SdkManager | None:
        """The hotfix loader's manager for the managed game, or None if that game has none."""
        spec = self._spec()
        if spec is None or spec.hotfix is None:
            return None
        if self._hotfix_mgr is None or self._hotfix_mgr._spec is not spec:
            def update_check() -> bool:
                value = self._setting(SDK_UPDATE_SETTING)
                return value is None or _truthy(value)

            def set_up_sdk() -> None:
                sdk_mgr = self._sdk_manager()
                if sdk_mgr is not None:
                    sdk_mgr.enable()

            self._hotfix_mgr = SdkManager(self._organizer, spec, self._active_mods, lambda: self._parent,
                                          component=spec.hotfix, update_check=update_check, on_change=self._notify,
                                          sdk_active=lambda: _on_by_default(self._setting(SDK_SUPPORT_SETTING)),
                                          loader_setup=set_up_sdk, after_change=self._sync_load_order)
        return self._hotfix_mgr

    def _managers(self) -> list[SdkManager]:
        """The SDK's manager, then the hotfix loader's, for the games that have them."""
        return [m for m in (self._sdk_manager(), self._hotfix_manager()) if m is not None]

    def _default_usvfs(self) -> UsvfsManager:
        return UsvfsManager(self._organizer, lambda: self._parent, on_change=self._notify)

    sdk_manager = _sdk_manager  # the notifications plugin reads the managers through these names
    hotfix_manager = _hotfix_manager

    # -- hotfix mods in MO2's mod order (opt-in) -------------------------------------

    def _sync_load_order(self) -> None:
        """Write (or remove) the file that makes OpenHotfixLoader follow MO2's mod order; never raises."""
        try:
            mgr = self._hotfix_manager()
            if mgr is None:
                return
            rel_dir = mgr._sdk.needs_dir
            want = (_truthy(self._setting(LOAD_ORDER_SETTING)) and mgr.active and bool(mgr.state.enabled)
                    and mgr.state.configured)
            if not want:
                if hotfixorder.remove(mgr.game_dir, rel_dir):
                    self._log("removed the hotfix load order file from the game folder")
                return
            names = hotfixorder.hotfix_files(self._active_mods(), rel_dir)
            if hotfixorder.write(mgr.game_dir, rel_dir, names):
                self._log(f"wrote the hotfix load order file ({len(names)} file(s), in MO2's mod order)")
        except Exception as err:
            qWarning(f"Borderlands: could not write the hotfix load order file: {err}")

    def _sync_order_later(self) -> None:
        QTimer.singleShot(0, self._sync_load_order)

    # -- notifications -------------------------------------------------------------

    def _notify(self) -> None:
        """Ask MO2 to ask again which SDK problems are active."""
        if self.diagnose is not None:
            self.diagnose.invalidate()

    def _notify_later(self) -> None:
        QTimer.singleShot(0, self._notify)

    # -- launches: the real SDK files must be right the moment a program starts -------

    def _on_about_to_run(self, app_path, *_rest) -> bool:
        for mgr in self._managers():
            try:
                mgr.before_launch(app_path)
            except Exception as err:
                qWarning(f"Borderlands: could not check the {mgr._label} before a launch: {err}")
        self._sync_load_order()  # after the heals: the loader's files and the mods' order are both right at launch
        return True  # never block a launch

    def _on_finished_run(self, app_path, _exit_code=0) -> None:
        for mgr in self._managers():
            try:
                mgr.after_run(app_path)
            except Exception as err:
                qWarning(f"Borderlands: could not check the {mgr._label} after a launch: {err}")

    def _on_profile_changed(self) -> None:
        for mgr in self._managers():
            try:
                mgr.on_profile_changed()
            except Exception as err:
                qWarning(f"Borderlands: could not check the {mgr._label} after the profile changed: {err}")
        self._sync_load_order()

    def _on_mod_installed(self, mod) -> None:
        name, path = mod.name(), Path(mod.absolutePath())  # read now: the object may not outlive the callback

        def after() -> None:  # after the game plugin has placed the mod's files
            for mgr in self._managers():
                try:
                    mgr.on_mod_installed(name, path)
                except Exception as err:
                    qWarning(f"Borderlands: could not check '{name}' for {mgr._mods_label}: {err}")
            self._sync_load_order()
            self._notify()

        QTimer.singleShot(0, after)

    def _key(self) -> str:
        key = self._setting(KEY_SETTING)
        return key.strip() if isinstance(key, str) else ""

    def _vt_client(self):
        key = self._key()
        if not key:
            return None
        if self._vt is None or key != self._vt_key:
            self._vt, self._vt_key = self._make_vt(key), key
        return self._vt

    # -- startup prompt ------------------------------------------------------------

    def _on_ui(self, window) -> None:
        if self._spec() is not None:
            self._attach_menu(window)
        # MO2 calls this from inside the main window's constructor.  Dialogs (and a restart) must wait for
        # the real event loop, or MO2 is left half started: see ui.when_running.
        ui.when_running(lambda: self._startup_checks(window), lambda: window)

    def _startup_checks(self, window) -> None:
        mgr = None
        try:
            mgr = self._sdk_manager()
            if mgr is not None:
                mgr.startup()
        except Exception as err:  # never let the SDK check break MO2's startup
            qWarning(f"Borderlands: could not check the SDK at startup: {err}")
        try:
            hotfix = self._hotfix_manager()
            if hotfix is not None and not getattr(mgr and mgr.usvfs, "restarting", False):
                hotfix.startup()
            self._sync_load_order()
        except Exception as err:
            qWarning(f"Borderlands: could not check the hotfix loader at startup: {err}")
        try:
            if mgr is not None and mgr.active and not getattr(mgr.usvfs, "restarting", False):
                marker = Path(self._organizer.basePath()) / "plugin_state" / "borderlands" / "ui_state.json"
                sdkcontent.show_column_once(window, marker)
        except Exception as err:
            qWarning(f"Borderlands: could not show the Content column: {err}")
        try:
            if mgr is not None and getattr(mgr.usvfs, "restarting", False):
                return  # MO2 is restarting: the key prompt can wait for the new session
            if self._spec() is None or self._key() or _truthy(self._setting(DISMISS_SETTING)):
                return
            self._ask_for_key(window)
        except Exception as err:  # never let a prompt break MO2's startup
            qWarning(f"Borderlands: could not show the VirusTotal key prompt: {err}")

    # -- one menu entry per tool ---------------------------------------------------

    def _attach_menu(self, window) -> None:
        """Add a "Borderlands: <tool>" entry to MO2's Tools menu for every program found.

        MO2 rebuilds that menu from scratch each time it opens (on ``aboutToShow``) and a plugin
        can only register fixed entries, so we connect to the same signal.  Qt runs slots in the
        order they were connected, so ours runs after MO2's rebuild and always sees the current
        mods: a disabled or removed mod's tools simply do not get an entry.
        """
        try:
            find = getattr(window, "findChild", None)
            action = find(QAction, "actionTool") if find else None
            menu = action.menu() if action is not None else None
            if menu is None:
                if find:
                    qWarning("Borderlands: could not find MO2's Tools menu, so tools have no entries of their own; "
                             "use Tools > Borderlands: Choose a tool...")
                return
            self._parent = window
            if self._menu is None:
                self._menu = menu
                menu.aboutToShow.connect(self._refresh_menu)
        except Exception as err:
            qWarning(f"Borderlands: could not add tool entries to the Tools menu: {err}")

    def _refresh_menu(self) -> None:
        menu = self._menu
        try:
            # MO2's rebuild (menu.clear()) normally removed, and Qt deleted, our old entries; touching
            # a deleted one would raise, so only remove those that are still in the menu.
            present = menu.actions()
            for old in self._menu_actions:
                if old in present:
                    menu.removeAction(old)
            self._menu_actions = []
            if self._spec() is None:
                return
            found = tools.discover(self._active_mods())
            sdk_entries = [entry for mgr in self._managers() for entry in mgr.menu_entries()]
            if not found and not sdk_entries:
                return
            labels = peinfo.entry_names([(peinfo.display_name(t.real), t.mod) for t in found])
            self._menu_actions.append(menu.addSeparator())
            for tool, label in zip(found, labels):
                entry = QAction("Borderlands: " + label.replace("&", "&&"), menu)
                entry.setToolTip(f"{tool.rel}  ({tool.mod})")
                entry.triggered.connect(lambda checked=False, t=tool: self._entry_triggered(t))
                menu.addAction(entry)
                self._menu_actions.append(entry)
            if found and sdk_entries:  # the programs mods ship, then the plugin's own support entries
                self._menu_actions.append(menu.addSeparator())
            for label, tip, callback in sdk_entries:
                entry = QAction(label, menu)
                entry.setToolTip(tip)
                entry.triggered.connect(lambda checked=False, cb=callback: QTimer.singleShot(0, cb))
                menu.addAction(entry)
                self._menu_actions.append(entry)
        except Exception as err:  # a broken entry list must never break MO2's menu
            qWarning(f"Borderlands: could not list tools in the Tools menu: {err}")

    def _entry_triggered(self, tool: tools.Tool) -> None:
        QTimer.singleShot(0, lambda: self._run_entry(tool))  # after the menu has closed, as MO2 does

    def _run_entry(self, tool: tools.Tool) -> None:
        try:
            spec = self._spec()
            if spec is not None:
                self._run(tool, spec)
        except Exception as err:
            qWarning(f"Borderlands: could not run {tool.rel}: {err}")
            QMessageBox.critical(self._parent, TITLE, f"Something went wrong: {err}")

    def _ask_for_key(self, parent) -> None:
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle(TITLE)
        box.setTextFormat(Qt.TextFormat.RichText)
        box.setText(
            "<p><b>Set up a VirusTotal key?</b></p>"
            "<p>Borderlands tools can check programs that did not come from Nexus Mods on VirusTotal "
            "before running them. That needs your own free API key (personal use, 500 lookups a day).</p>"
            f"<p>1. <a href=\"{virustotal.SIGN_UP_URL}\">Create a free VirusTotal account</a><br>"
            f"2. Copy your key from <a href=\"{virustotal.KEY_PAGE_URL}\">your account's API key page</a><br>"
            "3. Paste it into <b>Settings &rarr; Plugins &rarr; Borderlands Tools &rarr; "
            f"{KEY_SETTING}</b></p>"
            "<p>Without a key, such programs ask for your confirmation the first time instead.</p>"
        )
        box.setStandardButtons(QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel)
        ok = box.button(QMessageBox.StandardButton.Ok)
        cancel = box.button(QMessageBox.StandardButton.Cancel)
        ok.setText("Remind me next time")
        cancel.setText("Don't ask again")
        box.setEscapeButton(ok)  # closing the window must not silence the reminder
        box.exec()
        if box.clickedButton() is cancel:
            self._organizer.setPluginSetting(self.name(), DISMISS_SETTING, True)

    # -- running a tool ------------------------------------------------------------

    def display(self) -> None:
        try:
            self._display()
        except Exception as err:
            qWarning(f"Borderlands: the tools menu failed: {err}")
            QMessageBox.critical(self._parent, TITLE, f"Something went wrong: {err}")

    def _display(self) -> None:
        spec = self._spec()
        if spec is None:
            QMessageBox.information(self._parent, TITLE, "No Borderlands game is being managed in this instance.")
            return
        found = tools.discover(self._active_mods())
        if not found:
            QMessageBox.information(
                self._parent, TITLE,
                "No programs found. Install a mod that ships a Tools/ folder, and make sure it is enabled: "
                "programs from disabled mods are not listed.",
            )
            return
        labels = [f"{t.label}    ({t.mod})" for t in found]
        choice, ok = QInputDialog.getItem(self._parent, TITLE, "Run:", labels, 0, False)
        if ok and choice in labels:
            self._run(found[labels.index(choice)], spec)

    def _log(self, message: str) -> None:
        qInfo(f"Borderlands: {message}")

    def _run(self, tool: tools.Tool, spec: GameSpec) -> None:
        try:
            sha256 = tools.sha256_of(tool.real)
        except OSError as err:
            QMessageBox.critical(self._parent, TITLE, f"Could not read {tool.label}: {err}")
            return

        link = tools.read_nexus_link(tool.mod_path)
        linked = link is not None and link.game_name == spec.nexus_name.casefold()
        store = self._approvals()
        approved = store.is_approved(sha256)
        self._log(f"checking {tool.rel} from '{tool.mod}' (SHA-256 {sha256[:16]}...)")
        self._log("  source: " + (f"Nexus Mods, mod {link.mod_id}" if linked
                                  else "not from Nexus Mods (no matching mod id in the mod's meta.ini)"))
        nexus = vt = None
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            if linked:
                archive = self._archive_for(link)
                self._log("  installed from archive: " + (str(archive) if archive else "not found in the downloads folder"))
                nexus = self._nexus.check(sha256, spec.nexus_id, link.mod_id, archive)
            else:
                client = self._vt_client()
                vt = client.lookup(sha256) if client else None
        finally:
            QApplication.restoreOverrideCursor()

        if linked:
            self._log("  Nexus Mods ruling: " + _nexus_text(nexus))
            self._log("  VirusTotal: not consulted (the program is from Nexus Mods)")
        elif vt is not None:
            self._log("  VirusTotal ruling: " + _vt_text(vt))
        else:
            self._log("  VirusTotal: not consulted (no API key set)")
        self._log("  approved by you before: " + ("yes" if approved else "no"))

        decision = trust.decide(
            label=tool.label, mod=tool.mod, sha256=sha256, linked=linked,
            approved=approved, nexus=nexus, vt=vt, vt_key_set=bool(self._key()),
        )
        self._log(f"  decision: {decision.action.value} ({decision.rule})")
        if decision.action is trust.Action.REFUSE:
            qWarning(f"Borderlands: refused to run {tool.rel} from '{tool.mod}'.")
            QMessageBox.critical(self._parent, TITLE, decision.text)
            return
        if decision.action is trust.Action.CONFIRM:
            answer = QMessageBox.warning(
                self._parent, TITLE, decision.text,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            yes = answer == QMessageBox.StandardButton.Yes
            self._log("  you answered: " + ("yes, run it" if yes else "no"))
            if not yes:
                return
            if decision.remember:
                store.approve(sha256, tool.mod, tool.rel)
                self._log("  remembered this exact file as approved")
        self._start(tool, spec)

    def _archive_for(self, link: tools.NexusLink) -> Path | None:
        """The zip this mod was installed from, if MO2's downloads folder still has it."""
        try:
            return tools.find_archive(link, self._organizer.downloadsPath())
        except Exception as err:  # the lookup is only a fallback; never let it stop the check itself
            self._log(f"  could not look for the downloaded archive: {err}")
            return None

    def _tweak_for(self, tool: tools.Tool) -> tweaks.ToolTweak | None:
        """The enabled tweak for this program, if any (logging why not)."""
        tweak = tweaks.match(tools.read_nexus_link(tool.mod_path), tool.real.name)
        if tweak is None:
            return None
        value = self._setting(tweak.setting)
        if value is not None and not _truthy(value):
            self._log(f"tweak for {tweak.title} is switched off ({tweak.setting})")
            return None
        self._log(f"tweak for {tweak.title} is on ({tweak.setting})")
        return tweak

    def _start(self, tool: tools.Tool, spec: GameSpec) -> None:
        # Started from the mod's real folder: MO2 cannot launch a file that exists only in the
        # virtual game folder ("file does not exist").  The process is still hooked into the
        # virtual file system, so it sees every active mod.
        tweak = self._tweak_for(tool)
        handle = self._organizer.startApplication(str(tool.real), [], str(tool.real.parent))
        qInfo(f"Borderlands: started {tool.rel} from '{tool.mod}'.")
        if tweak is not None and tweak.built_file:
            self._after_run(tool, tweak, spec, handle)

    def _after_run(self, tool: tools.Tool, tweak: tweaks.ToolTweak, spec: GameSpec, handle) -> None:
        """Wait for the program to exit, then offer to move what it built into the game folder."""
        try:
            self._log(f"waiting for {tweak.title} to exit")
            # MO2 shows its usual lock screen meanwhile.  refresh=False matters: by default MO2 starts a
            # refresh when the program exits and then waits in a nested event loop until it reports
            # completion, which can hang until some unrelated UI action triggers another refresh.
            self._organizer.waitForApplication(handle, False)
            self._log(f"{tweak.title} has exited")
            built = tweaks.find_built(tool.mod_path, tweak)
            if not built:
                self._log(f"{tweak.title} exited; no file to place ({tweak.built_file})")
                return
            subdir = self._organizer.pluginSetting(spec.plugin_name, "pak_subdir")
            dest_dir = tweaks.destination(tool.mod_path, tweak, subdir if isinstance(subdir, str) else "")
            shown = dest_dir.relative_to(tool.mod_path).as_posix()
            replacing = [p.name for p in built if (dest_dir / p.name).exists()]
            answer = QMessageBox.question(
                self._parent, TITLE,
                tweaks.prompt_text(tweak, [p.name for p in built], shown, replacing),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self._log(f"you chose not to move {', '.join(p.name for p in built)}; left in {built[0].parent.name}")
                return
            for path in built:
                dest, replaced = tweaks.move(path, dest_dir)
                self._log(f"moved {path.name} to {shown}" + (" (replaced the previous one)" if replaced else ""))
            self._refresh_mod(tool.mod)
        except Exception as err:  # the tool already ran; never turn a tidy-up failure into a crash
            qWarning(f"Borderlands: could not place what {tweak.title} built: {err}")
            QMessageBox.critical(self._parent, TITLE, f"Could not move the file {tweak.title} built: {err}")

    def _refresh_mod(self, name: str) -> None:
        try:
            mod = self._organizer.modList().getMod(name)
            if mod is not None:
                self._organizer.modDataChanged(mod)
        except Exception:
            pass  # only a refresh of MO2's view; the files are already in place
