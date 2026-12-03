"""Modal dialogs for editing installed apps, reporting bugs, and installing system runtimes."""

from __future__ import annotations

import configparser
import threading
import urllib.parse
from pathlib import Path
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from .. import DONATE_URL, ISSUES_URL  # noqa: E402
from ..detector import VALID_MAIN_CATEGORIES  # noqa: E402
from ..i18n import t  # noqa: E402
from ..installer import update_installed_app  # noqa: E402
from ..models import InstalledAppRecord, InstallPaths, PackageKind  # noqa: E402
from ..sysdeps import (  # noqa: E402
    collect_system_info,
    get_dependency_status,
    install_component_on_demand,
)


def _read_desktop_fields(desktop_file: str) -> dict:
    if not desktop_file or not Path(desktop_file).is_file():
        return {}
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    try:
        parser.read(desktop_file, encoding="utf-8")
        if "Desktop Entry" not in parser:
            return {}
        sec = parser["Desktop Entry"]
        cats = [c.strip() for c in sec.get("Categories", "").split(";") if c.strip()]
        return {
            "wm_class": sec.get("StartupWMClass", "").strip(),
            "categories": cats,
        }
    except Exception:
        return {}


def _open_uri(window: Gtk.Window, uri: str) -> None:
    try:
        launcher = Gtk.UriLauncher(uri=uri)
        launcher.launch(window, None, None)
    except Exception:
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except Exception:
            pass


class EditAppDialog(Adw.PreferencesDialog):
    """Edit an installed application's name, icon, location, binary, dock pin, and CLI."""

    def __init__(
        self,
        parent_window: Adw.ApplicationWindow,
        record: InstalledAppRecord,
        paths: Optional[InstallPaths] = None,
        on_saved: Optional[Callable[[InstalledAppRecord], None]] = None,
        on_toast: Optional[Callable[[str], None]] = None,
    ) -> None:
        super().__init__(title=t("edit.title", name=record.name), content_width=560, content_height=620)
        self._parent = parent_window
        self._record = record
        self._paths = paths or InstallPaths.default()
        self._on_saved = on_saved
        self._on_toast = on_toast

        self._new_base_dir: Optional[Path] = None
        self._new_exec_path: Optional[Path] = None
        self._custom_icon_path: Optional[Path] = None

        desktop_meta = _read_desktop_fields(record.desktop_file)
        is_appimage = record.package_kind == PackageKind.APPIMAGE.value

        page = Adw.PreferencesPage()
        self.add(page)

        # Header preview + icon change button
        preview_group = Adw.PreferencesGroup()
        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        hero.add_css_class("card")
        hero.add_css_class("hero-card")

        self._icon_img = Gtk.Image(pixel_size=56)
        self._icon_img.add_css_class("icon-rounded")
        loaded_icon = False
        for icon_str in record.icon_files:
            if Path(icon_str).is_file():
                self._icon_img.set_from_file(icon_str)
                loaded_icon = True
                break
        if not loaded_icon:
            self._icon_img.set_from_icon_name("application-x-executable-symbolic")
        hero.append(self._icon_img)

        hero_labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True, valign=Gtk.Align.CENTER)
        title_lbl = Gtk.Label(label=record.name, xalign=0, wrap=True)
        title_lbl.add_css_class("title-3")
        hero_labels.append(title_lbl)
        meta_lbl = Gtk.Label(
            label=f"{record.package_kind}" + (f" · v{record.version}" if record.version else ""),
            xalign=0,
        )
        meta_lbl.add_css_class("dim-label")
        hero_labels.append(meta_lbl)
        hero.append(hero_labels)

        icon_btn = Gtk.Button(label=t("config.change_icon"), valign=Gtk.Align.CENTER)
        icon_btn.add_css_class("pill")
        icon_btn.connect("clicked", self._on_pick_icon)
        hero.append(icon_btn)
        preview_group.add(hero)
        page.add(preview_group)

        # General group
        gen_group = Adw.PreferencesGroup(title=GLib.markup_escape_text(t("edit.general_group")))
        self._entry_name = Adw.EntryRow(title=GLib.markup_escape_text(t("config.name")))
        self._entry_name.set_text(record.name)
        self._entry_name.connect("changed", lambda _e: self._refresh_location_subtitle())
        gen_group.add(self._entry_name)

        self._cat_list = list(VALID_MAIN_CATEGORIES)
        cat_labels = Gtk.StringList.new([t(f"cat.{c}") for c in self._cat_list])
        self._combo_cat = Adw.ComboRow(title=GLib.markup_escape_text(t("config.category")), model=cat_labels)
        existing_cats = desktop_meta.get("categories", [])
        for c in existing_cats:
            if c in self._cat_list:
                self._combo_cat.set_selected(self._cat_list.index(c))
                break
        gen_group.add(self._combo_cat)

        self._entry_wm = Adw.EntryRow(title=GLib.markup_escape_text(t("config.wm_class")))
        self._entry_wm.set_text(desktop_meta.get("wm_class") or record.name)
        gen_group.add(self._entry_wm)
        page.add(gen_group)

        # Location & Executable group
        loc_group = Adw.PreferencesGroup(title=GLib.markup_escape_text(t("edit.location_group")))
        self._loc_row = Adw.ActionRow(title=GLib.markup_escape_text(t("edit.current_location")))
        self._refresh_location_subtitle()
        move_btn = Gtk.Button(label=t("edit.move_btn"), valign=Gtk.Align.CENTER)
        move_btn.connect("clicked", self._on_pick_move_folder)
        self._loc_row.add_suffix(move_btn)
        loc_group.add(self._loc_row)

        self._exec_row = Adw.ActionRow(
            title=GLib.markup_escape_text(t("edit.exec_row")),
            subtitle=GLib.markup_escape_text(record.exec_path or record.install_path),
            visible=not is_appimage,
        )
        exec_btn = Gtk.Button(label=t("edit.exec_choose"), valign=Gtk.Align.CENTER)
        exec_btn.connect("clicked", self._on_pick_executable)
        self._exec_row.add_suffix(exec_btn)
        loc_group.add(self._exec_row)
        page.add(loc_group)

        # Desktop & Shortcuts group
        int_group = Adw.PreferencesGroup(title=GLib.markup_escape_text(t("edit.integration_group")))
        self._switch_dock = Adw.SwitchRow(
            title=GLib.markup_escape_text(t("config.pin_dock")),
            subtitle=GLib.markup_escape_text(t("config.pin_dock_sub")),
            active=record.pinned_to_dock,
        )
        int_group.add(self._switch_dock)

        has_cli = bool(record.cli_symlink)
        self._switch_cli = Adw.SwitchRow(
            title=GLib.markup_escape_text(t("config.create_cli")),
            subtitle=GLib.markup_escape_text(t("config.create_cli_sub")),
            active=has_cli,
        )
        self._switch_cli.connect("notify::active", lambda sw, _p: self._entry_cli.set_visible(sw.get_active()))
        int_group.add(self._switch_cli)

        self._entry_cli = Adw.EntryRow(
            title=GLib.markup_escape_text(t("config.cli_name")),
            visible=has_cli,
        )
        self._entry_cli.set_text(Path(record.cli_symlink).name if has_cli else record.app_id)
        int_group.add(self._entry_cli)
        page.add(int_group)

        # Save button group
        save_group = Adw.PreferencesGroup()
        save_btn = Gtk.Button(label=t("edit.save_btn"), halign=Gtk.Align.END)
        save_btn.add_css_class("suggested-action")
        save_btn.add_css_class("pill")
        save_btn.connect("clicked", self._on_save_clicked)
        save_group.add(save_btn)
        page.add(save_group)

    def _refresh_location_subtitle(self) -> None:
        if self._new_base_dir is not None:
            name = self._entry_name.get_text().strip() or self._record.name
            if self._record.package_kind == PackageKind.APPIMAGE.value:
                preview = str(self._new_base_dir / f"{self._record.app_id}.AppImage")
            else:
                preview = str(self._new_base_dir / name)
        else:
            preview = self._record.install_path
        self._loc_row.set_subtitle(GLib.markup_escape_text(preview))

    def _on_pick_icon(self, _btn: Gtk.Button) -> None:
        dialog = Gtk.FileDialog(title=t("config.icon_custom"))
        flt = Gtk.FileFilter()
        flt.set_name(t("config.icon_filter"))
        for pat in ("*.png", "*.svg"):
            flt.add_pattern(pat)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(flt)
        dialog.set_filters(filters)
        dialog.set_default_filter(flt)
        dialog.open(self._parent, None, self._on_icon_picked)

    def _on_icon_picked(self, dialog: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
        try:
            gfile = dialog.open_finish(res)
        except GLib.Error:
            return
        if gfile and gfile.get_path():
            p = Path(gfile.get_path())
            self._custom_icon_path = p
            self._icon_img.set_from_file(str(p))

    def _on_pick_move_folder(self, _btn: Gtk.Button) -> None:
        dialog = Gtk.FileDialog(title=t("edit.move_choose"))
        parent_dir = Path(self._record.install_path).parent
        if parent_dir.is_dir():
            dialog.set_initial_folder(Gio.File.new_for_path(str(parent_dir)))
        dialog.select_folder(self._parent, None, self._on_move_folder_picked)

    def _on_move_folder_picked(self, dialog: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
        try:
            gfile = dialog.select_folder_finish(res)
        except GLib.Error:
            return
        if gfile and gfile.get_path():
            self._new_base_dir = Path(gfile.get_path())
            self._refresh_location_subtitle()

    def _on_pick_executable(self, _btn: Gtk.Button) -> None:
        dialog = Gtk.FileDialog(title=t("edit.exec_choose_title"))
        inst = Path(self._record.install_path)
        if inst.is_dir():
            dialog.set_initial_folder(Gio.File.new_for_path(str(inst)))
        dialog.open(self._parent, None, self._on_exec_picked)

    def _on_exec_picked(self, dialog: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
        try:
            gfile = dialog.open_finish(res)
        except GLib.Error:
            return
        if gfile and gfile.get_path():
            p = Path(gfile.get_path())
            self._new_exec_path = p
            self._exec_row.set_subtitle(GLib.markup_escape_text(str(p)))

    def _on_save_clicked(self, _btn: Gtk.Button) -> None:
        cat_idx = self._combo_cat.get_selected()
        category = self._cat_list[cat_idx] if 0 <= cat_idx < len(self._cat_list) else "Utility"
        name = self._entry_name.get_text().strip() or self._record.name
        try:
            updated = update_installed_app(
                record=self._record,
                name=name,
                new_base_dir=self._new_base_dir,
                new_exec_path=self._new_exec_path,
                custom_icon_path=self._custom_icon_path,
                categories=[category],
                startup_wm_class=self._entry_wm.get_text().strip() or name,
                pin_to_dock=self._switch_dock.get_active(),
                create_cli_symlink=self._switch_cli.get_active(),
                cli_name=self._entry_cli.get_text().strip() or self._record.app_id,
                paths=self._paths,
            )
        except Exception as exc:
            err = Adw.AlertDialog(heading=t("edit.error_title"), body=str(exc))
            err.add_response("ok", "OK")
            err.present(self._parent)
            return

        if self._on_saved:
            self._on_saved(updated)
        if self._on_toast:
            self._on_toast(t("edit.saved_toast", name=updated.name))
        self.close()


class BugReportDialog(Adw.Dialog):
    """Contact / Bug Report form opening GitHub Issues, mailto, or clipboard."""

    def __init__(
        self,
        parent_window: Adw.ApplicationWindow,
        on_toast: Optional[Callable[[str], None]] = None,
    ) -> None:
        super().__init__(title=t("bug.title"), content_width=560, content_height=600)
        self._parent = parent_window
        self._on_toast = on_toast
        self._sysinfo_text = collect_system_info()

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)

        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        clamp = Adw.Clamp(maximum_size=540, margin_top=16, margin_bottom=20, margin_start=18, margin_end=18)
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        clamp.set_child(vbox)
        scroll.set_child(clamp)
        toolbar.set_content(scroll)
        self.set_child(toolbar)

        sub_lbl = Gtk.Label(label=t("bug.subtitle"), xalign=0, wrap=True)
        sub_lbl.add_css_class("dim-label")
        vbox.append(sub_lbl)

        form_group = Adw.PreferencesGroup()
        self._categories = [
            t("bug.cat_bug"),
            t("bug.cat_compat"),
            t("bug.cat_feature"),
            t("bug.cat_other"),
        ]
        self._combo_cat = Adw.ComboRow(
            title=GLib.markup_escape_text(t("bug.category")),
            model=Gtk.StringList.new(self._categories),
        )
        form_group.add(self._combo_cat)

        self._entry_subject = Adw.EntryRow(title=GLib.markup_escape_text(t("bug.subject")))
        form_group.add(self._entry_subject)
        vbox.append(form_group)

        desc_lbl = Gtk.Label(label=t("bug.description"), xalign=0, wrap=True)
        desc_lbl.add_css_class("heading")
        vbox.append(desc_lbl)

        self._desc_buffer = Gtk.TextBuffer()
        desc_view = Gtk.TextView(buffer=self._desc_buffer, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        desc_view.set_margin_top(10)
        desc_view.set_margin_bottom(10)
        desc_view.set_margin_start(10)
        desc_view.set_margin_end(10)
        desc_scroll = Gtk.ScrolledWindow(min_content_height=130)
        desc_scroll.add_css_class("card")
        desc_scroll.set_child(desc_view)
        vbox.append(desc_scroll)

        diag_group = Adw.PreferencesGroup()
        self._switch_sysinfo = Adw.SwitchRow(
            title=GLib.markup_escape_text(t("bug.attach_sysinfo")),
            active=True,
        )
        diag_group.add(self._switch_sysinfo)
        vbox.append(diag_group)

        sys_lbl = Gtk.Label(label=self._sysinfo_text, xalign=0, wrap=True, selectable=True)
        sys_lbl.add_css_class("monospace")
        sys_lbl.add_css_class("caption")
        expander = Gtk.Expander(label="System Info")
        expander.set_child(sys_lbl)
        vbox.append(expander)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, halign=Gtk.Align.END)
        btn_row.set_margin_top(6)

        copy_btn = Gtk.Button(label=t("bug.copy"))
        copy_btn.add_css_class("pill")
        copy_btn.connect("clicked", self._on_copy)
        btn_row.append(copy_btn)

        gh_btn = Gtk.Button(label=t("bug.open_github"))
        gh_btn.add_css_class("suggested-action")
        gh_btn.add_css_class("pill")
        gh_btn.connect("clicked", self._on_github)
        btn_row.append(gh_btn)
        vbox.append(btn_row)

    def _compose_report(self) -> tuple[str, str]:
        cat_idx = self._combo_cat.get_selected()
        cat = self._categories[cat_idx] if 0 <= cat_idx < len(self._categories) else "Bug"
        subj = self._entry_subject.get_text().strip()
        start, end = self._desc_buffer.get_bounds()
        desc = self._desc_buffer.get_text(start, end, False).strip()

        title = f"[{cat}] {subj}".strip() if subj else f"[{cat}] PinguinInstaller Report"
        parts = [f"### Category\n{cat}"]
        if desc:
            parts.append(f"### Description\n{desc}")
        if self._switch_sysinfo.get_active():
            parts.append(f"### System Information\n{self._sysinfo_text}")
        return title, "\n\n".join(parts)

    def _has_content(self) -> bool:
        subj = self._entry_subject.get_text().strip()
        start, end = self._desc_buffer.get_bounds()
        desc = self._desc_buffer.get_text(start, end, False).strip()
        if not subj and not desc:
            dlg = Adw.AlertDialog(heading=t("bug.title"), body=t("bug.empty_error"))
            dlg.add_response("ok", "OK")
            dlg.present(self._parent)
            return False
        return True

    def _on_github(self, _btn: Gtk.Button) -> None:
        if not self._has_content():
            return
        title, body = self._compose_report()
        url = (
            f"{ISSUES_URL}/new?"
            f"title={urllib.parse.quote(title)}&"
            f"body={urllib.parse.quote(body)}"
        )
        _open_uri(self._parent, url)
        self.close()

    def _on_copy(self, _btn: Gtk.Button) -> None:
        title, body = self._compose_report()
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(f"# {title}\n\n{body}\n")
        if self._on_toast:
            self._on_toast(t("bug.copied_toast"))


class ComponentsDialog(Adw.PreferencesDialog):
    """Manage and install optional system components (Wine, FUSE2, 7z) on demand."""

    def __init__(
        self,
        parent_window: Adw.ApplicationWindow,
        on_toast: Optional[Callable[[str], None]] = None,
        on_changed: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(title=t("deps.title"), content_width=540, content_height=460)
        self._parent = parent_window
        self._on_toast = on_toast
        self._on_changed = on_changed
        self._rows: list[Gtk.Widget] = []

        page = Adw.PreferencesPage()
        self.add(page)

        self._group = Adw.PreferencesGroup(
            title=GLib.markup_escape_text(t("deps.title")),
            description=GLib.markup_escape_text(t("deps.subtitle")),
        )
        page.add(self._group)
        self._populate()

    def _populate(self) -> None:
        for row in self._rows:
            self._group.remove(row)
        self._rows.clear()

        status = get_dependency_status()
        items = [
            ("wine", t("deps.wine_title"), t("deps.wine_desc")),
            ("fuse2", t("deps.fuse2_title"), t("deps.fuse2_desc")),
            ("appimage_tools", t("deps.tools_title"), t("deps.tools_desc")),
        ]
        for key, title, desc in items:
            info = status.get(key, {})
            installed = bool(info.get("installed"))
            detail = str(info.get("detail", ""))

            row = Adw.ActionRow(
                title=GLib.markup_escape_text(title),
                subtitle=GLib.markup_escape_text(desc),
            )
            badge_text = t("deps.status_installed") + (f" ({detail})" if detail else "") if installed else t("deps.status_missing")
            badge = Gtk.Label(label=badge_text, valign=Gtk.Align.CENTER)
            badge.add_css_class("compat-pill")
            badge.add_css_class("compat-ok" if installed else "compat-warn")
            row.add_suffix(badge)

            if not installed:
                btn = Gtk.Button(label=t("deps.install_btn"), valign=Gtk.Align.CENTER)
                btn.add_css_class("suggested-action")
                btn.add_css_class("pill")
                btn.connect("clicked", lambda b, k=key: self._install_comp(k, b))
                row.add_suffix(btn)

            self._group.add(row)
            self._rows.append(row)

    def _install_comp(self, comp: str, btn: Gtk.Button) -> None:
        btn.set_sensitive(False)
        btn.set_label(t("deps.installing"))

        def worker() -> None:
            ok, msg = install_component_on_demand(comp)
            GLib.idle_add(self._on_install_done, ok, msg)

        threading.Thread(target=worker, daemon=True).start()

    def _on_install_done(self, ok: bool, msg: str) -> bool:
        self._populate()
        if self._on_changed:
            self._on_changed()
        if self._on_toast:
            self._on_toast(t("deps.installed_ok") if ok else t("deps.install_failed", error=msg))
        return False


class SupportDialog(Adw.Dialog):
    """Tasteful Buy Me a Coffee dialog with QR code and direct browser link."""

    def __init__(self, parent_window: Adw.ApplicationWindow) -> None:
        super().__init__(title=t("support.title"), content_width=380, content_height=450)
        self._parent = parent_window

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)

        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        clamp = Adw.Clamp(maximum_size=340, margin_top=18, margin_bottom=20, margin_start=18, margin_end=18)
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, halign=Gtk.Align.CENTER)
        clamp.set_child(vbox)
        scroll.set_child(clamp)
        toolbar.set_content(scroll)
        self.set_child(toolbar)

        body_lbl = Gtk.Label(label=t("support.body"), wrap=True, justify=Gtk.Justification.CENTER)
        body_lbl.add_css_class("dim-label")
        vbox.append(body_lbl)

        qr_path = Path(__file__).resolve().parents[1] / "assets" / "buymeacoffee_qr.png"
        if qr_path.is_file():
            qr_frame = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
            qr_frame.add_css_class("qr-frame")
            qr_pic = Gtk.Picture.new_for_filename(str(qr_path))
            qr_pic.set_size_request(180, 180)
            qr_pic.set_can_shrink(True)
            qr_pic.set_content_fit(Gtk.ContentFit.CONTAIN)
            qr_frame.append(qr_pic)
            vbox.append(qr_frame)

        cap_lbl = Gtk.Label(label=t("support.qr_caption"), wrap=True, justify=Gtk.Justification.CENTER)
        cap_lbl.add_css_class("caption")
        cap_lbl.add_css_class("dim-label")
        vbox.append(cap_lbl)

        open_btn = Gtk.Button(label=t("support.open_btn"), halign=Gtk.Align.CENTER)
        open_btn.add_css_class("pill")
        open_btn.add_css_class("suggested-action")
        open_btn.connect("clicked", lambda _b: _open_uri(self._parent, DONATE_URL))
        vbox.append(open_btn)
