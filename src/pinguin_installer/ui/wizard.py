"""Modern 3-step installation wizard view (Drop -> Configure -> Progress)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk  # noqa: E402

from .. import APP_ID  # noqa: E402
from ..detector import (  # noqa: E402
    VALID_MAIN_CATEGORIES,
    analyze_package,
    detect_package_kind,
    detect_wine,
    find_recent_packages,
    is_supported_package,
    slugify_app_id,
)
from ..i18n import t  # noqa: E402
from ..installer import install_app, launch_app, open_folder  # noqa: E402
from ..models import (  # noqa: E402
    DetectedApp,
    InstalledAppRecord,
    InstallOptions,
    InstallPaths,
    PackageKind,
    compare_versions,
)
from ..sysdeps import install_component_on_demand  # noqa: E402


def texture_from_bytes(data: bytes) -> Optional[Gdk.Texture]:
    """Decode PNG or SVG bytes into a Gdk.Texture for live GTK4 previews."""
    if not data:
        return None
    try:
        return Gdk.Texture.new_from_bytes(GLib.Bytes.new(data))
    except Exception:
        pass
    try:
        loader = GdkPixbuf.PixbufLoader()
        loader.write(data)
        loader.close()
        pixbuf = loader.get_pixbuf()
        if pixbuf is not None:
            return Gdk.Texture.new_for_pixbuf(pixbuf)
    except Exception:
        pass
    return None


def _human_size(path: Path) -> str:
    try:
        size = path.stat().st_size
    except OSError:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{size} B"
        size /= 1024.0
    return ""


class InstallWizardView(Gtk.Box):
    """Multi-step Linux installation wizard with progressive disclosure."""

    def __init__(
        self,
        window: Adw.ApplicationWindow,
        on_install_complete: Optional[Callable[[InstalledAppRecord], None]] = None,
        on_toast: Optional[Callable[[str], None]] = None,
        on_open_support: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._window = window
        self._on_install_complete = on_install_complete
        self._on_toast = on_toast
        self._on_open_support = on_open_support
        self._paths = InstallPaths.default()
        self._detected: Optional[DetectedApp] = None
        self._installed_record: Optional[InstalledAppRecord] = None
        self._custom_icon_path: Optional[Path] = None
        self._custom_icon_bytes: Optional[bytes] = None
        self._custom_icon_ext: str = ""
        self._custom_target_dir: Path = self._paths.applications_dir
        self._app_id_manually_edited = False
        self._suppress_id_sync = False
        self._missing_lib_rows: List[Gtk.Widget] = []

        self._build_step_bar()

        self.stack = Gtk.Stack(
            transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT,
            transition_duration=240,
            vexpand=True,
            hexpand=True,
        )
        self.append(self.stack)

        self._build_drop_page()
        self._build_configure_page()
        self._build_progress_page()

        self._go_to_step("drop")
        self.refresh_recent_downloads()

    def _build_step_bar(self) -> None:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.CENTER)
        bar.add_css_class("step-bar")

        self._step_pills: dict[str, Gtk.Label] = {}
        steps = (("drop", t("step.select")), ("configure", t("step.review")), ("progress", t("step.install")))
        for idx, (key, label) in enumerate(steps):
            pill = Gtk.Label(label=label)
            pill.add_css_class("step-pill")
            bar.append(pill)
            self._step_pills[key] = pill
            if idx < len(steps) - 1:
                sep = Gtk.Image.new_from_icon_name("go-next-symbolic")
                sep.add_css_class("dim-label")
                bar.append(sep)
        self.append(bar)

    def _update_step_bar(self, active_step: str, all_done: bool = False) -> None:
        order = ["drop", "configure", "progress"]
        active_idx = order.index(active_step) if active_step in order else 0
        for idx, key in enumerate(order):
            pill = self._step_pills[key]
            pill.remove_css_class("step-active")
            pill.remove_css_class("step-done")
            if all_done or idx < active_idx:
                pill.add_css_class("step-done")
            elif idx == active_idx:
                pill.add_css_class("step-active")

    def _go_to_step(self, name: str) -> None:
        self.stack.set_visible_child_name(name)
        self._update_step_bar(name)

    # ------------------------------------------------------------------
    # Page 1: Drag & Drop + Recent Downloads
    # ------------------------------------------------------------------
    def _build_drop_page(self) -> None:
        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        clamp = Adw.Clamp(maximum_size=680, margin_top=18, margin_bottom=28, margin_start=20, margin_end=20)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        clamp.set_child(root)
        scroll.set_child(clamp)

        # Drop Zone card
        self._drop_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
            halign=Gtk.Align.FILL,
            valign=Gtk.Align.CENTER,
        )
        self._drop_box.add_css_class("drop-zone")

        drop_icon = Gtk.Image.new_from_icon_name(APP_ID)
        drop_icon.set_pixel_size(72)
        self._drop_box.append(drop_icon)

        title = Gtk.Label(label=t("drop.title"), wrap=True, justify=Gtk.Justification.CENTER)
        title.add_css_class("title-2")
        self._drop_box.append(title)

        subtitle = Gtk.Label(label=t("drop.subtitle"), wrap=True, justify=Gtk.Justification.CENTER)
        subtitle.add_css_class("dim-label")
        self._drop_box.append(subtitle)

        # Format pills
        pills = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, halign=Gtk.Align.CENTER)
        pills.set_margin_top(4)
        for fmt in (".tar.gz", ".tar.xz", ".tar.zst", ".zip", ".AppImage", ".deb", ".exe"):
            lbl = Gtk.Label(label=fmt)
            lbl.add_css_class("format-pill")
            pills.append(lbl)
        self._drop_box.append(pills)

        # Choose file button + analyzing spinner
        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, halign=Gtk.Align.CENTER)
        btn_row.set_margin_top(10)
        self._choose_btn = Gtk.Button(label=t("drop.choose_file"))
        self._choose_btn.add_css_class("suggested-action")
        self._choose_btn.add_css_class("pill")
        self._choose_btn.connect("clicked", self._on_choose_file_clicked)
        btn_row.append(self._choose_btn)
        self._drop_box.append(btn_row)

        self._analyzing_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
            halign=Gtk.Align.CENTER,
            visible=False,
        )
        self._analyzing_spinner = Gtk.Spinner()
        self._analyzing_lbl = Gtk.Label(label=t("drop.analyzing"))
        self._analyzing_box.append(self._analyzing_spinner)
        self._analyzing_box.append(self._analyzing_lbl)
        self._drop_box.append(self._analyzing_box)

        # Drag & Drop targets (Gdk.FileList and Gio.File)
        drop_list = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop_list.connect("enter", self._on_drag_enter)
        drop_list.connect("leave", self._on_drag_leave)
        drop_list.connect("drop", self._on_drop_filelist)
        self._drop_box.add_controller(drop_list)

        drop_single = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
        drop_single.connect("enter", self._on_drag_enter)
        drop_single.connect("leave", self._on_drag_leave)
        drop_single.connect("drop", self._on_drop_file)
        self._drop_box.add_controller(drop_single)

        root.append(self._drop_box)

        # Recent downloads quick-pick group
        self._recent_group = Adw.PreferencesGroup(title=t("drop.recent_title"))
        root.append(self._recent_group)
        self._recent_rows: List[Gtk.Widget] = []

        if self._on_open_support is not None:
            drop_support_btn = Gtk.Button(label=t("support.subtle_link"), halign=Gtk.Align.CENTER)
            drop_support_btn.add_css_class("flat")
            drop_support_btn.add_css_class("support-subtle")
            drop_support_btn.connect("clicked", lambda _b: self._on_open_support and self._on_open_support())
            root.append(drop_support_btn)

        self.stack.add_named(scroll, "drop")

    def refresh_recent_downloads(self) -> None:
        """Populate up to 4 recent supported packages from ~/Downloads & ~/Applications."""
        for row in self._recent_rows:
            self._recent_group.remove(row)
        self._recent_rows.clear()

        recent = find_recent_packages(limit=4)
        if not recent:
            empty_row = Adw.ActionRow(title=t("drop.recent_empty"))
            empty_row.set_sensitive(False)
            self._recent_group.add(empty_row)
            self._recent_rows.append(empty_row)
            return

        for path in recent:
            size_str = _human_size(path)
            sub = f"{path.parent} · {size_str}" if size_str else str(path.parent)
            row = Adw.ActionRow(
                title=GLib.markup_escape_text(path.name),
                subtitle=GLib.markup_escape_text(sub),
                activatable=True,
            )
            icon = Gtk.Image.new_from_icon_name("package-x-generic-symbolic")
            row.add_prefix(icon)

            try:
                kind_lbl = Gtk.Label(label=detect_package_kind(path).value, valign=Gtk.Align.CENTER)
                kind_lbl.add_css_class("format-pill")
                row.add_suffix(kind_lbl)
            except Exception:
                pass

            arrow = Gtk.Image.new_from_icon_name("go-next-symbolic")
            row.add_suffix(arrow)
            row.connect("activated", lambda _r, p=path: self.open_package(p))
            self._recent_group.add(row)
            self._recent_rows.append(row)

    def _on_drag_enter(self, *_args: object) -> Gdk.DragAction:
        self._drop_box.add_css_class("drop-active")
        return Gdk.DragAction.COPY

    def _on_drag_leave(self, *_args: object) -> None:
        self._drop_box.remove_css_class("drop-active")

    def _on_drop_filelist(self, _target: Gtk.DropTarget, value: object, _x: float, _y: float) -> bool:
        self._drop_box.remove_css_class("drop-active")
        if isinstance(value, Gdk.FileList):
            files = value.get_files()
            if files:
                path_str = files[0].get_path()
                if path_str:
                    self.open_package(Path(path_str))
                    return True
        return False

    def _on_drop_file(self, _target: Gtk.DropTarget, value: object, _x: float, _y: float) -> bool:
        self._drop_box.remove_css_class("drop-active")
        if isinstance(value, Gio.File):
            path_str = value.get_path()
            if path_str:
                self.open_package(Path(path_str))
                return True
        return False

    def _on_choose_file_clicked(self, _btn: Gtk.Button) -> None:
        dialog = Gtk.FileDialog(title=t("drop.choose_file"))
        flt = Gtk.FileFilter()
        flt.set_name(t("drop.filter_name"))
        for pat in (
            "*.tar.gz", "*.tgz", "*.tar.xz", "*.txz", "*.tar.bz2", "*.tbz2",
            "*.tar.zst", "*.tzst", "*.zip", "*.AppImage", "*.appimage", "*.deb", "*.exe", "*.EXE",
        ):
            flt.add_pattern(pat)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(flt)
        dialog.set_filters(filters)
        dialog.set_default_filter(flt)
        downloads = Path.home() / "Downloads"
        if downloads.is_dir():
            dialog.set_initial_folder(Gio.File.new_for_path(str(downloads)))
        dialog.open(self._window, None, self._on_file_dialog_done)

    def _on_file_dialog_done(self, dialog: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
        try:
            gfile = dialog.open_finish(res)
        except GLib.Error:
            return
        if gfile and gfile.get_path():
            self.open_package(Path(gfile.get_path()))

    def open_package(self, path: Path) -> None:
        """Analyze a package on a worker thread and transition to Step 2."""
        if not is_supported_package(path):
            self._show_error_dialog(t("drop.error_title"), t("drop.unsupported", name=path.name))
            return

        self._choose_btn.set_sensitive(False)
        self._analyzing_box.set_visible(True)
        self._analyzing_spinner.start()

        def worker() -> None:
            try:
                detected = analyze_package(path, self._paths)
                GLib.idle_add(self._on_analyze_success, detected)
            except Exception as exc:
                GLib.idle_add(self._on_analyze_error, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_analyze_success(self, detected: DetectedApp) -> bool:
        self._analyzing_spinner.stop()
        self._analyzing_box.set_visible(False)
        self._choose_btn.set_sensitive(True)
        self._populate_configure_page(detected)
        self._go_to_step("configure")
        return False

    def _on_analyze_error(self, message: str) -> bool:
        self._analyzing_spinner.stop()
        self._analyzing_box.set_visible(False)
        self._choose_btn.set_sensitive(True)
        self._show_error_dialog(t("drop.error_title"), message)
        return False

    # ------------------------------------------------------------------
    # Page 2: Clean Hero Card + Quick Setup + Collapsible Advanced
    # ------------------------------------------------------------------
    def _build_configure_page(self) -> None:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        clamp = Adw.Clamp(maximum_size=720, margin_top=14, margin_bottom=22, margin_start=20, margin_end=20)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        clamp.set_child(body)
        scroll.set_child(clamp)
        outer.append(scroll)

        # Hero Summary Card
        hero_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        hero_card.add_css_class("card")
        hero_card.add_css_class("hero-card")

        self._preview_image = Gtk.Image(pixel_size=72)
        self._preview_image.add_css_class("icon-rounded")
        hero_card.append(self._preview_image)

        summary_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True, valign=Gtk.Align.CENTER)
        self._summary_title = Gtk.Label(xalign=0, wrap=True)
        self._summary_title.add_css_class("title-2")
        summary_text.append(self._summary_title)

        badges = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._badge_version = Gtk.Label()
        self._badge_version.add_css_class("format-pill")
        self._badge_kind = Gtk.Label()
        self._badge_kind.add_css_class("format-pill")
        self._badge_compat = Gtk.Label()
        self._badge_compat.add_css_class("compat-pill")
        badges.append(self._badge_version)
        badges.append(self._badge_kind)
        badges.append(self._badge_compat)
        summary_text.append(badges)
        hero_card.append(summary_text)

        hero_icon_btn = Gtk.Button(label=t("config.change_icon"), valign=Gtk.Align.CENTER)
        hero_icon_btn.add_css_class("flat")
        hero_icon_btn.connect("clicked", self._on_choose_custom_icon)
        hero_card.append(hero_icon_btn)
        body.append(hero_card)

        # Compatibility Warnings Group (hidden unless .deb missing libs or AppImage missing FUSE2)
        self._compat_group = Adw.PreferencesGroup(visible=False)
        self._deb_missing_expander = Adw.ExpanderRow(visible=False)
        self._deb_missing_expander.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
        self._compat_group.add(self._deb_missing_expander)

        self._switch_extract_run = Adw.SwitchRow(
            title=t("config.appimage_extract_run"),
            subtitle=t("config.appimage_extract_run_sub"),
            active=False,
            visible=False,
        )
        self._compat_group.add(self._switch_extract_run)

        exe_modes = Gtk.StringList.new([
            t("config.exe_mode_portable"),
            t("config.exe_mode_installer"),
        ])
        self._combo_exe_mode = Adw.ComboRow(
            title=GLib.markup_escape_text(t("config.exe_mode")),
            model=exe_modes,
            visible=False,
        )
        self._compat_group.add(self._combo_exe_mode)

        self._wine_missing_row = Adw.ActionRow(
            title=GLib.markup_escape_text(t("compat.wine_missing")),
            subtitle=GLib.markup_escape_text(t("deps.wine_desc")),
            visible=False,
        )
        self._wine_install_btn = Gtk.Button(label=t("deps.install_wine"), valign=Gtk.Align.CENTER)
        self._wine_install_btn.add_css_class("suggested-action")
        self._wine_install_btn.add_css_class("pill")
        self._wine_install_btn.connect("clicked", self._on_install_wine_clicked)
        self._wine_missing_row.add_suffix(self._wine_install_btn)
        self._compat_group.add(self._wine_missing_row)

        self._exe_info_expander = Adw.ExpanderRow(
            title=GLib.markup_escape_text(t("exe.info_title")),
            subtitle=GLib.markup_escape_text(t("exe.info_sub")),
            expanded=False,
            visible=False,
        )
        self._exe_info_expander.add_prefix(Gtk.Image.new_from_icon_name("dialog-information-symbolic"))
        for key in ("exe.works_good", "exe.works_partial", "exe.works_no"):
            self._exe_info_expander.add_row(Adw.ActionRow(title=GLib.markup_escape_text(t(key))))
        self._compat_group.add(self._exe_info_expander)
        body.append(self._compat_group)

        # Quick Setup (essential everyday controls)
        quick_group = Adw.PreferencesGroup(
            title=t("config.section_quick"),
            description=t("config.section_quick_desc"),
        )
        self._entry_name = Adw.EntryRow(title=t("config.name"))
        self._entry_name.connect("changed", self._on_name_changed)
        quick_group.add(self._entry_name)

        preset_labels = Gtk.StringList.new([
            t("config.target_home_apps"),
            t("config.target_local_opt"),
            t("config.target_custom"),
        ])
        self._combo_target = Adw.ComboRow(title=t("config.target_preset"), model=preset_labels)
        self._combo_target.connect("notify::selected", self._on_target_preset_changed)
        quick_group.add(self._combo_target)

        self._switch_desktop = Adw.SwitchRow(
            title=t("config.create_desktop"),
            subtitle=t("config.create_desktop_sub"),
            active=True,
        )
        quick_group.add(self._switch_desktop)

        self._switch_dock = Adw.SwitchRow(
            title=t("config.pin_dock"),
            subtitle=t("config.pin_dock_sub"),
            active=True,
        )
        quick_group.add(self._switch_dock)

        self._switch_cli = Adw.SwitchRow(
            title=t("config.create_cli"),
            subtitle=t("config.create_cli_sub"),
            active=True,
        )
        self._switch_cli.connect("notify::active", self._on_cli_switch_changed)
        quick_group.add(self._switch_cli)
        body.append(quick_group)

        # Advanced Options (collapsed by default)
        adv_group = Adw.PreferencesGroup()
        self._adv_expander = Adw.ExpanderRow(
            title=GLib.markup_escape_text(t("config.advanced_title")),
            subtitle=GLib.markup_escape_text(t("config.advanced_sub")),
            expanded=False,
        )

        self._entry_id = Adw.EntryRow(title=t("config.app_id"))
        self._entry_id.connect("changed", self._on_id_changed)
        self._adv_expander.add_row(self._entry_id)

        self._entry_version = Adw.EntryRow(title=t("config.version"))
        self._adv_expander.add_row(self._entry_version)

        self._combo_exec = Adw.ComboRow(title=t("config.executable"))
        self._adv_expander.add_row(self._combo_exec)

        wine_archs = Gtk.StringList.new(["win64", "win32"])
        self._combo_wine_arch = Adw.ComboRow(
            title=t("config.wine_arch"),
            model=wine_archs,
            visible=False,
        )
        self._adv_expander.add_row(self._combo_wine_arch)

        self._icon_row = Adw.ActionRow(title=t("config.icon"))
        self._icon_combo = Gtk.DropDown()
        self._icon_combo.set_valign(Gtk.Align.CENTER)
        self._icon_combo.connect("notify::selected", self._on_icon_selected)
        self._icon_custom_btn = Gtk.Button(label=t("config.icon_custom"))
        self._icon_custom_btn.set_valign(Gtk.Align.CENTER)
        self._icon_custom_btn.connect("clicked", self._on_choose_custom_icon)
        self._icon_row.add_suffix(self._icon_combo)
        self._icon_row.add_suffix(self._icon_custom_btn)
        self._adv_expander.add_row(self._icon_row)

        self._cat_list = list(VALID_MAIN_CATEGORIES)
        cat_labels = Gtk.StringList.new([t(f"cat.{c}") for c in self._cat_list])
        self._combo_category = Adw.ComboRow(title=t("config.category"), model=cat_labels)
        self._adv_expander.add_row(self._combo_category)

        self._entry_wm_class = Adw.EntryRow(title=t("config.wm_class"))
        self._adv_expander.add_row(self._entry_wm_class)

        self._entry_cli_name = Adw.EntryRow(title=t("config.cli_name"))
        self._adv_expander.add_row(self._entry_cli_name)

        self._switch_icons = Adw.SwitchRow(
            title=t("config.install_icons"),
            subtitle=t("config.install_icons_sub"),
            active=True,
        )
        self._adv_expander.add_row(self._switch_icons)

        self._switch_delete = Adw.SwitchRow(
            title=t("config.delete_archive"),
            subtitle=t("config.delete_archive_sub"),
            active=False,
        )
        self._adv_expander.add_row(self._switch_delete)

        adv_group.add(self._adv_expander)
        body.append(adv_group)

        # Bottom action bar
        action_bar = Gtk.ActionBar()
        back_btn = Gtk.Button(label=t("config.back"))
        back_btn.add_css_class("pill")
        back_btn.connect("clicked", lambda _b: self._go_to_step("drop"))
        action_bar.pack_start(back_btn)

        self._install_btn = Gtk.Button(label=t("config.install_btn"))
        self._install_btn.add_css_class("suggested-action")
        self._install_btn.add_css_class("pill")
        self._install_btn.connect("clicked", self._on_install_clicked)
        action_bar.pack_end(self._install_btn)
        outer.append(action_bar)

        self.stack.add_named(outer, "configure")

    def _populate_configure_page(self, detected: DetectedApp) -> None:
        self._detected = detected
        self._custom_icon_path = None
        self._custom_icon_bytes = None
        self._custom_icon_ext = ""
        self._app_id_manually_edited = False

        self._suppress_id_sync = True
        self._entry_name.set_text(detected.name)
        self._entry_id.set_text(detected.app_id)
        self._suppress_id_sync = False

        self._entry_version.set_text(detected.version)
        self._entry_wm_class.set_text(detected.startup_wm_class or detected.name)

        # Summary header
        self._summary_title.set_text(detected.name)
        ver_label = f"v{detected.version}" if detected.version else "v—"
        self._badge_version.set_text(ver_label)
        self._badge_kind.set_text(detected.package_kind.value)

        # Compatibility status badge + warnings
        for cls in ("compat-ok", "compat-warn", "compat-update"):
            self._badge_compat.remove_css_class(cls)

        for row in self._missing_lib_rows:
            self._deb_missing_expander.remove(row)
        self._missing_lib_rows.clear()

        is_appimage = detected.package_kind == PackageKind.APPIMAGE
        is_deb = detected.package_kind == PackageKind.DEB
        is_exe = detected.package_kind == PackageKind.EXE

        show_compat_group = False
        self._deb_missing_expander.set_visible(False)
        self._switch_extract_run.set_visible(is_appimage)
        self._switch_extract_run.set_active(is_appimage and not detected.has_fuse2)
        self._combo_exe_mode.set_visible(is_exe)
        self._combo_wine_arch.set_visible(is_exe)
        self._exe_info_expander.set_visible(is_exe)
        self._wine_missing_row.set_visible(is_exe and not detected.has_wine)
        self._wine_install_btn.set_sensitive(True)
        self._wine_install_btn.set_label(t("deps.install_wine"))
        if is_exe:
            self._combo_exe_mode.set_selected(1 if detected.exe_is_installer else 0)
            self._combo_wine_arch.set_selected(1 if detected.exe_arch == "win32" else 0)

        install_btn_label = t("config.install_btn")

        if is_deb and detected.missing_libs:
            self._badge_compat.set_text(t("compat.deb_missing_title", count=len(detected.missing_libs)))
            self._badge_compat.add_css_class("compat-warn")
            self._deb_missing_expander.set_title(GLib.markup_escape_text(t("compat.deb_missing_title", count=len(detected.missing_libs))))
            self._deb_missing_expander.set_subtitle(GLib.markup_escape_text(t("compat.deb_missing_sub")))
            for lib in detected.missing_libs:
                lib_row = Adw.ActionRow(title=GLib.markup_escape_text(lib))
                self._deb_missing_expander.add_row(lib_row)
                self._missing_lib_rows.append(lib_row)
            self._deb_missing_expander.set_visible(True)
            self._deb_missing_expander.set_expanded(False)
            show_compat_group = True
        elif is_appimage and not detected.has_fuse2:
            self._badge_compat.set_text(t("compat.fuse2_missing"))
            self._badge_compat.add_css_class("compat-warn")
            show_compat_group = True
        elif is_exe and not detected.has_wine:
            self._badge_compat.set_text(t("compat.wine_missing"))
            self._badge_compat.add_css_class("compat-warn")
            show_compat_group = True
        elif detected.existing_record is not None:
            old_v = detected.existing_record.version or "?"
            new_v = detected.version or "?"
            cmp_kind = compare_versions(detected.existing_record.version, detected.version)
            if cmp_kind == "downgrade":
                self._badge_compat.set_text(t("compat.downgrade", old_version=old_v, new_version=new_v))
                self._badge_compat.add_css_class("compat-warn")
                install_btn_label = t("config.downgrade_btn")
            elif cmp_kind == "reinstall":
                self._badge_compat.set_text(t("compat.reinstall", version=new_v))
                self._badge_compat.add_css_class("compat-update")
                install_btn_label = t("config.reinstall_btn")
            else:
                self._badge_compat.set_text(t("compat.update", old_version=old_v, new_version=new_v))
                self._badge_compat.add_css_class("compat-update")
                install_btn_label = t("config.update_btn")
        elif is_deb:
            self._badge_compat.set_text(t("compat.deb_ok"))
            self._badge_compat.add_css_class("compat-ok")
        elif is_exe:
            self._badge_compat.set_text(t("compat.wine_ok", version=detected.wine_version or "wine"))
            self._badge_compat.add_css_class("compat-ok")
            show_compat_group = True
        else:
            self._badge_compat.set_text(t("compat.ready"))
            self._badge_compat.add_css_class("compat-ok")

        if is_appimage or is_exe:
            show_compat_group = True

        self._compat_group.set_visible(show_compat_group)
        self._install_btn.set_label(install_btn_label)

        # Executable combo (archives and .deb only)
        self._combo_exec.set_visible(not is_appimage and not is_exe)
        if not is_appimage and not is_exe and detected.executables:
            exec_labels = [e.rel_path for e in detected.executables]
            self._combo_exec.set_model(Gtk.StringList.new(exec_labels))
            idx = 0
            if detected.selected_executable in exec_labels:
                idx = exec_labels.index(detected.selected_executable)
            self._combo_exec.set_selected(idx)
        else:
            self._combo_exec.set_model(Gtk.StringList.new([]))

        # Icons dropdown + preview
        if detected.icons:
            icon_labels = [c.label for c in detected.icons]
            self._icon_combo.set_model(Gtk.StringList.new(icon_labels))
            self._icon_combo.set_selected(0)
            self._icon_combo.set_sensitive(True)
            self._update_icon_preview(detected.icons[0].data)
        else:
            self._icon_combo.set_model(Gtk.StringList.new([t("config.icon_none")]))
            self._icon_combo.set_selected(0)
            self._icon_combo.set_sensitive(False)
            self._preview_image.set_from_icon_name("application-x-executable")

        # Category
        main_cat = detected.categories[0] if detected.categories else "Utility"
        if main_cat in self._cat_list:
            self._combo_category.set_selected(self._cat_list.index(main_cat))

        # Target preset
        self._combo_target.set_selected(0)
        self._update_target_subtitle()

        # CLI defaults
        self._entry_cli_name.set_text(detected.app_id)
        has_cli_hint = bool(detected.cli_executable) or not is_appimage
        self._switch_cli.set_active(has_cli_hint)
        self._entry_cli_name.set_visible(self._switch_cli.get_active())

    def _update_icon_preview(self, data: Optional[bytes]) -> None:
        if data:
            tex = texture_from_bytes(data)
            if tex is not None:
                self._preview_image.set_from_paintable(tex)
                return
        self._preview_image.set_from_icon_name("application-x-executable")

    def _current_base_dir(self) -> Path:
        sel = self._combo_target.get_selected()
        if sel == 0:
            return self._paths.applications_dir
        if sel == 1:
            return self._paths.home / ".local" / "opt"
        return self._custom_target_dir

    def _update_target_subtitle(self) -> None:
        if self._detected is None:
            return
        base = self._current_base_dir()
        if self._detected.package_kind == PackageKind.APPIMAGE:
            slug = self._entry_id.get_text().strip() or self._detected.app_id
            final = base / f"{slug}.AppImage"
        else:
            name = self._entry_name.get_text().strip() or self._detected.name
            final = base / name
        self._combo_target.set_subtitle(t("config.target_preview", path=str(final)))

    def _on_name_changed(self, _entry: Adw.EntryRow) -> None:
        name = self._entry_name.get_text().strip()
        self._summary_title.set_text(name or "—")
        if not self._app_id_manually_edited and not self._suppress_id_sync and name:
            self._suppress_id_sync = True
            new_id = slugify_app_id(name)
            self._entry_id.set_text(new_id)
            self._entry_cli_name.set_text(new_id)
            self._suppress_id_sync = False
        self._update_target_subtitle()

    def _on_id_changed(self, _entry: Adw.EntryRow) -> None:
        if not self._suppress_id_sync:
            self._app_id_manually_edited = True
        self._update_target_subtitle()

    def _on_icon_selected(self, dropdown: Gtk.DropDown, _pspec: object) -> None:
        if self._detected is None or not self._detected.icons:
            return
        idx = dropdown.get_selected()
        if 0 <= idx < len(self._detected.icons):
            self._custom_icon_path = None
            self._custom_icon_bytes = None
            self._update_icon_preview(self._detected.icons[idx].data)

    def _on_choose_custom_icon(self, _btn: Gtk.Button) -> None:
        dialog = Gtk.FileDialog(title=t("config.icon_custom"))
        flt = Gtk.FileFilter()
        flt.set_name(t("config.icon_filter"))
        for pat in ("*.png", "*.svg"):
            flt.add_pattern(pat)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(flt)
        dialog.set_filters(filters)
        dialog.set_default_filter(flt)
        dialog.open(self._window, None, self._on_custom_icon_done)

    def _on_custom_icon_done(self, dialog: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
        try:
            gfile = dialog.open_finish(res)
        except GLib.Error:
            return
        if gfile and gfile.get_path():
            p = Path(gfile.get_path())
            data = p.read_bytes()
            self._custom_icon_path = p
            self._custom_icon_bytes = data
            self._custom_icon_ext = p.suffix.lower().lstrip(".")
            self._update_icon_preview(data)

    def _on_target_preset_changed(self, combo: Adw.ComboRow, _pspec: object) -> None:
        if combo.get_selected() == 2:
            dialog = Gtk.FileDialog(title=t("config.target_choose"))
            dialog.select_folder(self._window, None, self._on_custom_folder_done)
        self._update_target_subtitle()

    def _on_custom_folder_done(self, dialog: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
        try:
            gfile = dialog.select_folder_finish(res)
        except GLib.Error:
            self._combo_target.set_selected(0)
            self._update_target_subtitle()
            return
        if gfile and gfile.get_path():
            self._custom_target_dir = Path(gfile.get_path())
        else:
            self._combo_target.set_selected(0)
        self._update_target_subtitle()

    def refresh_dependency_ui(self) -> None:
        """Re-check Wine/FUSE2 availability when returning from ComponentsDialog."""
        if self._detected is None:
            return
        if self._detected.package_kind == PackageKind.EXE:
            has_wine, wine_ver = detect_wine()
            self._detected.has_wine = has_wine
            self._detected.wine_version = wine_ver
            self._populate_configure_page(self._detected)

    def _on_install_wine_clicked(self, btn: Gtk.Button) -> None:
        btn.set_sensitive(False)
        btn.set_label(t("deps.installing"))

        def worker() -> None:
            ok, msg = install_component_on_demand("wine")
            GLib.idle_add(self._on_install_wine_done, ok, msg)

        threading.Thread(target=worker, daemon=True).start()

    def _on_install_wine_done(self, ok: bool, msg: str) -> bool:
        self._wine_install_btn.set_sensitive(True)
        self._wine_install_btn.set_label(t("deps.install_wine"))
        self.refresh_dependency_ui()
        if self._on_toast:
            self._on_toast(t("deps.installed_ok") if ok else t("deps.install_failed", error=msg))
        return False

    def _on_cli_switch_changed(self, switch: Adw.SwitchRow, _pspec: object) -> None:
        self._entry_cli_name.set_visible(switch.get_active())

    def _on_install_clicked(self, _btn: Gtk.Button) -> None:
        if self._detected is None:
            return
        name = self._entry_name.get_text().strip()
        app_id = slugify_app_id(self._entry_id.get_text().strip())
        if not name or not app_id:
            self._show_error_dialog(t("config.section_app"), t("config.invalid_name"))
            return

        selected_exec = self._detected.selected_executable
        if self._detected.package_kind not in (PackageKind.APPIMAGE, PackageKind.EXE) and self._detected.executables:
            idx = self._combo_exec.get_selected()
            if 0 <= idx < len(self._detected.executables):
                selected_exec = self._detected.executables[idx].rel_path

        icon_bytes = self._custom_icon_bytes
        icon_ext = self._custom_icon_ext
        if icon_bytes is None and self._detected.icons:
            i_idx = self._icon_combo.get_selected()
            if 0 <= i_idx < len(self._detected.icons):
                cand = self._detected.icons[i_idx]
                icon_bytes = cand.data
                icon_ext = cand.extension

        cat_idx = self._combo_category.get_selected()
        category = self._cat_list[cat_idx] if 0 <= cat_idx < len(self._cat_list) else "Utility"

        options = InstallOptions(
            name=name,
            app_id=app_id,
            version=self._entry_version.get_text().strip(),
            comment=self._detected.comment,
            categories=[category],
            startup_wm_class=self._entry_wm_class.get_text().strip() or name,
            url_protocol=self._detected.url_protocol,
            install_base_dir=self._current_base_dir(),
            selected_executable=selected_exec,
            icon_bytes=icon_bytes,
            icon_ext=icon_ext,
            custom_icon_path=self._custom_icon_path,
            create_desktop=self._switch_desktop.get_active(),
            install_icons=self._switch_icons.get_active(),
            pin_to_dock=self._switch_dock.get_active(),
            create_cli_symlink=self._switch_cli.get_active(),
            cli_name=self._entry_cli_name.get_text().strip() or app_id,
            cli_rel_path=self._detected.cli_executable,
            appimage_extract_and_run=self._switch_extract_run.get_active(),
            exe_mode="installer" if self._combo_exe_mode.get_selected() == 1 else "portable",
            wine_arch="win32" if self._combo_wine_arch.get_selected() == 1 else "win64",
            delete_archive=self._switch_delete.get_active(),
        )
        self._start_installation(self._detected, options)

    # ------------------------------------------------------------------
    # Page 3: Progress & Completion
    # ------------------------------------------------------------------
    def _build_progress_page(self) -> None:
        clamp = Adw.Clamp(maximum_size=620, margin_top=24, margin_bottom=28, margin_start=20, margin_end=20)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, valign=Gtk.Align.CENTER)
        card.add_css_class("card")
        card.add_css_class("progress-card")
        clamp.set_child(card)

        self._prog_icon = Gtk.Image.new_from_icon_name("system-software-install-symbolic")
        self._prog_icon.set_pixel_size(64)
        card.append(self._prog_icon)

        self._prog_title = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
        self._prog_title.add_css_class("title-2")
        card.append(self._prog_title)

        self._prog_sub = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
        self._prog_sub.add_css_class("dim-label")
        card.append(self._prog_sub)

        self._prog_bar = Gtk.ProgressBar(show_text=True)
        self._prog_bar.set_margin_top(6)
        card.append(self._prog_bar)

        self._prog_step_lbl = Gtk.Label(xalign=0)
        self._prog_step_lbl.add_css_class("caption")
        self._prog_step_lbl.add_css_class("dim-label")
        card.append(self._prog_step_lbl)

        self._log_buffer = Gtk.TextBuffer()
        log_view = Gtk.TextView(buffer=self._log_buffer, editable=False, monospace=True)
        log_view.set_margin_top(6)
        log_view.set_margin_bottom(6)
        log_view.set_margin_start(6)
        log_view.set_margin_end(6)
        log_scroll = Gtk.ScrolledWindow(min_content_height=150, vexpand=False)
        log_scroll.set_child(log_view)

        expander = Gtk.Expander(label=t("progress.log_expander"))
        expander.set_child(log_scroll)
        card.append(expander)

        self._done_buttons = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=10,
            halign=Gtk.Align.CENTER,
            visible=False,
        )
        self._done_buttons.set_margin_top(6)

        self._launch_btn = Gtk.Button(label=t("progress.launch"))
        self._launch_btn.add_css_class("suggested-action")
        self._launch_btn.add_css_class("pill")
        self._launch_btn.connect("clicked", self._on_launch_clicked)
        self._done_buttons.append(self._launch_btn)

        self._folder_btn = Gtk.Button(label=t("progress.open_folder"))
        self._folder_btn.add_css_class("pill")
        self._folder_btn.connect("clicked", self._on_open_folder_clicked)
        self._done_buttons.append(self._folder_btn)

        self._another_btn = Gtk.Button(label=t("progress.another"))
        self._another_btn.add_css_class("pill")
        self._another_btn.connect("clicked", self._on_install_another_clicked)
        self._done_buttons.append(self._another_btn)

        self._retry_back_btn = Gtk.Button(label=t("config.back"), visible=False)
        self._retry_back_btn.add_css_class("pill")
        self._retry_back_btn.connect("clicked", lambda _b: self._go_to_step("configure"))
        self._done_buttons.append(self._retry_back_btn)

        card.append(self._done_buttons)

        self._done_support_btn = Gtk.Button(
            label=t("support.subtle_link"),
            halign=Gtk.Align.CENTER,
            visible=False,
        )
        self._done_support_btn.add_css_class("flat")
        self._done_support_btn.add_css_class("support-subtle")
        self._done_support_btn.connect("clicked", lambda _b: self._on_open_support and self._on_open_support())
        card.append(self._done_support_btn)

        self.stack.add_named(clamp, "progress")

    def _start_installation(self, detected: DetectedApp, options: InstallOptions) -> None:
        self._installed_record = None
        self._prog_icon.set_from_icon_name("system-software-install-symbolic")
        self._prog_title.set_text(t("progress.title_running", name=options.name))
        self._prog_sub.set_text(t("progress.sub_running"))
        self._prog_bar.set_fraction(0.02)
        self._prog_step_lbl.set_text(t("progress.step_prepare"))
        self._log_buffer.set_text("")
        self._done_buttons.set_visible(False)
        self._done_support_btn.set_visible(False)
        self._launch_btn.set_visible(True)
        self._folder_btn.set_visible(True)
        self._retry_back_btn.set_visible(False)
        self._go_to_step("progress")

        def progress_cb(frac: float, label: str) -> None:
            GLib.idle_add(self._update_progress_ui, frac, label)

        def log_cb(line: str) -> None:
            GLib.idle_add(self._append_log_line, line)

        def worker() -> None:
            try:
                rec = install_app(
                    detected=detected,
                    options=options,
                    paths=self._paths,
                    progress_cb=progress_cb,
                    log_cb=log_cb,
                )
                GLib.idle_add(self._on_install_success, rec)
            except Exception as exc:
                GLib.idle_add(self._on_install_error, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _update_progress_ui(self, frac: float, label: str) -> bool:
        self._prog_bar.set_fraction(max(0.0, min(1.0, frac)))
        self._prog_step_lbl.set_text(label)
        return False

    def _append_log_line(self, line: str) -> bool:
        end = self._log_buffer.get_end_iter()
        self._log_buffer.insert(end, line + "\n")
        return False

    def _on_install_success(self, record: InstalledAppRecord) -> bool:
        self._installed_record = record
        self._prog_bar.set_fraction(1.0)
        self._prog_icon.set_from_icon_name("emblem-ok-symbolic")
        self._prog_title.set_text(t("progress.title_done", name=record.name))
        self._prog_sub.set_text(t("progress.sub_done", path=record.install_path))
        self._done_buttons.set_visible(True)
        if self._on_open_support is not None:
            self._done_support_btn.set_visible(True)
        self._update_step_bar("progress", all_done=True)
        self.refresh_recent_downloads()
        if self._on_install_complete:
            self._on_install_complete(record)
        return False

    def _on_install_error(self, message: str) -> bool:
        self._prog_icon.set_from_icon_name("dialog-error-symbolic")
        self._prog_title.set_text(t("progress.title_error"))
        self._prog_sub.set_text(t("progress.sub_error", error=message))
        self._append_log_line(f"ERROR: {message}")
        self._launch_btn.set_visible(False)
        self._folder_btn.set_visible(False)
        self._retry_back_btn.set_visible(True)
        self._done_buttons.set_visible(True)
        self._done_support_btn.set_visible(False)
        return False

    def _on_launch_clicked(self, _btn: Gtk.Button) -> None:
        if self._installed_record:
            try:
                launch_app(self._installed_record)
            except Exception as exc:
                self._show_error_dialog(t("progress.launch"), str(exc))

    def _on_open_folder_clicked(self, _btn: Gtk.Button) -> None:
        if self._installed_record:
            open_folder(self._installed_record.install_path)

    def _on_install_another_clicked(self, _btn: Gtk.Button) -> None:
        self.refresh_recent_downloads()
        self._go_to_step("drop")

    def _show_error_dialog(self, heading: str, body: str) -> None:
        dlg = Adw.AlertDialog(heading=heading, body=body)
        dlg.add_response("ok", "OK")
        dlg.present(self._window)
