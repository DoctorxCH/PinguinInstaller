"""View for managing, searching, editing, updating, and uninstalling applications."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from ..i18n import t  # noqa: E402
from ..installer import launch_app, open_folder, uninstall_app  # noqa: E402
from ..models import InstalledAppRecord, InstallPaths  # noqa: E402
from ..registry import Registry  # noqa: E402
from .dialogs import EditAppDialog  # noqa: E402


class InstalledAppsView(Gtk.Box):
    """Lists applications managed by PinguinInstaller with search, edit, update, and uninstall."""

    def __init__(
        self,
        window: Adw.ApplicationWindow,
        on_toast: Optional[Callable[[str], None]] = None,
        on_open_package: Optional[Callable[[Path], None]] = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._window = window
        self._on_toast = on_toast
        self._on_open_package = on_open_package
        self._paths = InstallPaths.default()
        self._registry = Registry(self._paths.registry_file)
        self._rows: List[Gtk.Widget] = []
        self._query = ""

        self._stack = Gtk.Stack(vexpand=True, hexpand=True)
        self.append(self._stack)

        # Empty state
        empty = Adw.StatusPage(
            icon_name="application-x-executable-symbolic",
            title=t("installed.empty_title"),
            description=t("installed.empty_desc"),
        )
        self._stack.add_named(empty, "empty")

        # List state with search filter
        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        clamp = Adw.Clamp(maximum_size=760, margin_top=20, margin_bottom=24, margin_start=20, margin_end=20)
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        clamp.set_child(vbox)
        scroll.set_child(clamp)

        self._search_entry = Gtk.SearchEntry(
            placeholder_text=t("installed.search_placeholder"),
        )
        self._search_entry.connect("search-changed", self._on_search_changed)
        vbox.append(self._search_entry)

        self._group = Adw.PreferencesGroup(title=t("installed.group_title"))
        vbox.append(self._group)
        self._stack.add_named(scroll, "list")

        self.refresh()

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self._query = entry.get_text().strip().lower()
        self._render_rows(self._registry.list_apps())

    def refresh(self) -> None:
        """Reload installed applications from the registry."""
        apps = self._registry.list_apps()
        if not apps:
            self._stack.set_visible_child_name("empty")
            return

        self._stack.set_visible_child_name("list")
        self._render_rows(apps)

    def _render_rows(self, apps: List[InstalledAppRecord]) -> None:
        for row in self._rows:
            self._group.remove(row)
        self._rows.clear()

        filtered = [
            rec
            for rec in apps
            if not self._query
            or self._query in rec.name.lower()
            or self._query in rec.app_id.lower()
            or self._query in rec.package_kind.lower()
        ]

        for rec in filtered:
            ver_part = f"v{rec.version} · " if rec.version else ""
            sub = f"{ver_part}{rec.install_path}"
            row = Adw.ActionRow(
                title=GLib.markup_escape_text(rec.name),
                subtitle=GLib.markup_escape_text(sub),
            )
            icon_widget = self._make_icon_widget(rec)
            row.add_prefix(icon_widget)

            if rec.pinned_to_dock:
                pin_icon = Gtk.Image.new_from_icon_name("view-pin-symbolic")
                pin_icon.set_tooltip_text(t("installed.pinned_badge"))
                pin_icon.add_css_class("dim-label")
                row.add_suffix(pin_icon)

            kind_pill = Gtk.Label(label=rec.package_kind, valign=Gtk.Align.CENTER)
            kind_pill.add_css_class("format-pill")
            row.add_suffix(kind_pill)

            btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2, valign=Gtk.Align.CENTER)

            launch_btn = Gtk.Button(icon_name="media-playback-start-symbolic", tooltip_text=t("installed.launch"))
            launch_btn.add_css_class("flat")
            launch_btn.connect("clicked", lambda _b, r=rec: self._handle_launch(r))
            btn_box.append(launch_btn)

            update_btn = Gtk.Button(
                icon_name="software-update-available-symbolic",
                tooltip_text=t("installed.update_downgrade"),
            )
            update_btn.add_css_class("flat")
            update_btn.connect("clicked", lambda _b, r=rec: self._pick_update_package(r))
            btn_box.append(update_btn)

            edit_btn = Gtk.Button(icon_name="emblem-system-symbolic", tooltip_text=t("installed.edit"))
            edit_btn.add_css_class("flat")
            edit_btn.connect("clicked", lambda _b, r=rec: self._open_edit_dialog(r))
            btn_box.append(edit_btn)

            folder_btn = Gtk.Button(icon_name="folder-open-symbolic", tooltip_text=t("installed.open_folder"))
            folder_btn.add_css_class("flat")
            folder_btn.connect("clicked", lambda _b, r=rec: open_folder(r.install_path))
            btn_box.append(folder_btn)

            del_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text=t("installed.uninstall"))
            del_btn.add_css_class("flat")
            del_btn.add_css_class("destructive-action")
            del_btn.connect("clicked", lambda _b, r=rec: self._confirm_uninstall(r))
            btn_box.append(del_btn)

            row.add_suffix(btn_box)
            self._group.add(row)
            self._rows.append(row)

    def _make_icon_widget(self, rec: InstalledAppRecord) -> Gtk.Image:
        for icon_str in rec.icon_files:
            p = Path(icon_str)
            if p.is_file():
                img = Gtk.Image.new_from_file(str(p))
                img.set_pixel_size(36)
                img.add_css_class("icon-rounded")
                return img
        img = Gtk.Image.new_from_icon_name("application-x-executable-symbolic")
        img.set_pixel_size(36)
        return img

    def _open_edit_dialog(self, rec: InstalledAppRecord) -> None:
        dlg = EditAppDialog(
            parent_window=self._window,
            record=rec,
            paths=self._paths,
            on_saved=lambda _u: self.refresh(),
            on_toast=self._on_toast,
        )
        dlg.present(self._window)

    def _pick_update_package(self, _rec: InstalledAppRecord) -> None:
        dialog = Gtk.FileDialog(title=t("installed.update_downgrade"))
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
        dialog.open(self._window, None, self._on_update_file_picked)

    def _on_update_file_picked(self, dialog: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
        try:
            gfile = dialog.open_finish(res)
        except GLib.Error:
            return
        if gfile and gfile.get_path() and self._on_open_package:
            self._on_open_package(Path(gfile.get_path()))

    def _handle_launch(self, rec: InstalledAppRecord) -> None:
        try:
            launch_app(rec)
        except Exception as exc:
            if self._on_toast:
                self._on_toast(t("installed.launch_error", name=rec.name, error=str(exc)))

    def _confirm_uninstall(self, rec: InstalledAppRecord) -> None:
        dlg = Adw.AlertDialog(
            heading=t("installed.confirm_title", name=rec.name),
            body=t("installed.confirm_body", path=rec.install_path),
        )
        dlg.add_response("cancel", t("installed.cancel"))
        dlg.add_response("remove", t("installed.uninstall"))
        dlg.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.connect("response", self._on_uninstall_response, rec)
        dlg.present(self._window)

    def _on_uninstall_response(
        self,
        _dlg: Adw.AlertDialog,
        response: str,
        rec: InstalledAppRecord,
    ) -> None:
        if response != "remove":
            return
        uninstall_app(rec, paths=self._paths)
        self.refresh()
        if self._on_toast:
            self._on_toast(t("installed.removed_toast", name=rec.name))
