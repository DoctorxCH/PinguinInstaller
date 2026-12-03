"""Main Libadwaita window and application entrypoint."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from .. import (  # noqa: E402
    APP_ID,
    APP_NAME,
    AUTHOR_NAME,
    DONATE_URL,
    ISSUES_URL,
    REPO_URL,
    __version__,
)
from ..i18n import (  # noqa: E402
    available_languages_detailed,
    get_language,
    get_language_flag,
    set_language,
    t,
)
from .dialogs import BugReportDialog, ComponentsDialog, SupportDialog  # noqa: E402
from .installed_view import InstalledAppsView  # noqa: E402
from .suite_dialog import PinguinAppsDialog, add_escaped_about_links  # noqa: E402
from .wizard import InstallWizardView  # noqa: E402

APP_CSS = """
.step-bar {
    padding: 10px 16px 4px 16px;
}
.step-pill {
    background-color: alpha(@window_fg_color, 0.06);
    color: alpha(@window_fg_color, 0.65);
    border-radius: 999px;
    padding: 5px 14px;
    font-size: 0.88em;
    font-weight: 600;
    transition: all 180ms ease;
}
.step-pill.step-active {
    background-color: @accent_bg_color;
    color: @accent_fg_color;
}
.step-pill.step-done {
    background-color: alpha(@success_color, 0.16);
    color: @success_color;
}
.drop-zone {
    border: 2px dashed alpha(@window_fg_color, 0.22);
    border-radius: 22px;
    background-color: alpha(@card_bg_color, 0.85);
    padding: 40px 28px;
    transition: all 200ms ease;
}
.drop-zone.drop-active {
    border-color: @accent_bg_color;
    background-color: alpha(@accent_bg_color, 0.10);
    box-shadow: 0 0 0 4px alpha(@accent_bg_color, 0.15);
}
.hero-card {
    border-radius: 16px;
    padding: 16px 18px;
}
.progress-card {
    border-radius: 18px;
    padding: 26px 24px;
}
.format-pill {
    background-color: alpha(@window_fg_color, 0.08);
    border-radius: 999px;
    padding: 3px 10px;
    font-size: 0.82em;
    font-weight: 600;
}
.compat-pill {
    border-radius: 999px;
    padding: 3px 11px;
    font-size: 0.82em;
    font-weight: 600;
}
.compat-ok {
    background-color: alpha(@success_color, 0.16);
    color: @success_color;
}
.compat-warn {
    background-color: alpha(@warning_color, 0.18);
    color: @warning_color;
}
.compat-update {
    background-color: alpha(@accent_bg_color, 0.16);
    color: @accent_color;
}
.icon-rounded {
    border-radius: 14px;
}
.lang-pill {
    font-weight: 600;
    padding-left: 8px;
    padding-right: 8px;
}
.qr-frame {
    background: #ffffff;
    border-radius: 14px;
    padding: 10px;
}
.support-subtle {
    font-size: 0.85em;
    opacity: 0.72;
}
.support-subtle:hover {
    opacity: 1.0;
}
"""


class PinguinWindow(Adw.ApplicationWindow):
    """Top-level PinguinInstaller window with ViewSwitcher, Flag Language Switcher, and menus."""

    def __init__(self, app: Adw.Application, initial_file: Optional[Path] = None) -> None:
        super().__init__(application=app, title=APP_NAME, default_width=880, default_height=760)
        self.set_icon_name(APP_ID)
        self._toast_overlay = Adw.ToastOverlay()
        self.set_content(self._toast_overlay)
        self._build_contents(initial_file)

    def _build_contents(self, initial_file: Optional[Path] = None) -> None:
        toolbar_view = Adw.ToolbarView()

        self._view_stack = Adw.ViewStack()
        self._installed_view = InstalledAppsView(
            self,
            on_toast=self._show_toast,
            on_open_package=self.open_package,
        )
        self._wizard_view = InstallWizardView(
            self,
            on_install_complete=lambda _rec: self._installed_view.refresh(),
            on_toast=self._show_toast,
            on_open_support=self.open_support,
        )

        self._view_stack.add_titled_with_icon(
            self._wizard_view,
            "install",
            t("nav.install"),
            "system-software-install-symbolic",
        )
        self._view_stack.add_titled_with_icon(
            self._installed_view,
            "installed",
            t("nav.installed"),
            "view-list-symbolic",
        )

        header = Adw.HeaderBar()
        switcher = Adw.ViewSwitcher(stack=self._view_stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(switcher)

        # Direct flag-based language selector in HeaderBar (not hidden in hamburger menu)
        lang_btn = self._build_language_button()
        header.pack_end(self._build_main_menu_button())
        header.pack_end(self._build_bug_button())
        header.pack_end(self._build_suite_button())
        header.pack_end(lang_btn)

        toolbar_view.add_top_bar(header)
        toolbar_view.set_content(self._view_stack)
        self._toast_overlay.set_child(toolbar_view)

        if initial_file is not None:
            self._wizard_view.open_package(initial_file)

    def _build_language_button(self) -> Gtk.MenuButton:
        current_code = get_language()
        current_flag = get_language_flag(current_code)

        btn = Gtk.MenuButton(tooltip_text=t("menu.language"))
        btn.add_css_class("flat")
        btn.add_css_class("lang-pill")
        btn.set_label(f"{current_flag} {current_code.upper()}")

        popover = Gtk.Popover()
        pop_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        pop_box.set_margin_top(6)
        pop_box.set_margin_bottom(6)
        pop_box.set_margin_start(6)
        pop_box.set_margin_end(6)

        for code, flag, name in available_languages_detailed():
            row_btn = Gtk.Button()
            row_btn.add_css_class("flat")
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            inner.append(Gtk.Label(label=flag))
            inner.append(Gtk.Label(label=name, xalign=0, hexpand=True))
            if code == current_code:
                check = Gtk.Image.new_from_icon_name("object-select-symbolic")
                inner.append(check)
            row_btn.set_child(inner)
            row_btn.connect("clicked", lambda _b, c=code, p=popover: self._select_language(c, p))
            pop_box.append(row_btn)

        popover.set_child(pop_box)
        btn.set_popover(popover)
        return btn

    def _select_language(self, code: str, popover: Gtk.Popover) -> None:
        popover.popdown()
        app = self.get_application()
        if app is not None:
            app.activate_action("set-language", GLib.Variant.new_string(code))

    def _build_bug_button(self) -> Gtk.Button:
        btn = Gtk.Button(
            icon_name="mail-send-symbolic",
            tooltip_text=t("menu.report_bug"),
        )
        btn.add_css_class("flat")
        btn.connect("clicked", lambda _b: self.open_bug_report())
        return btn

    def _build_suite_button(self) -> Gtk.Button:
        btn = Gtk.Button(
            icon_name="view-app-grid-symbolic",
            tooltip_text=t("suite.menu"),
        )
        btn.add_css_class("flat")
        btn.connect("clicked", lambda _b: self.open_suite())
        return btn

    def _build_main_menu_button(self) -> Gtk.MenuButton:
        menu = Gio.Menu()
        menu.append(t("menu.components"), "app.components")
        menu.append(t("suite.menu"), "app.suite")
        menu.append(t("menu.report_bug"), "app.report-bug")
        support_sec = Gio.Menu()
        support_sec.append(t("menu.support"), "app.support")
        support_sec.append(t("menu.about"), "app.about")
        menu.append_section(None, support_sec)
        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic")
        menu_btn.set_menu_model(menu)
        return menu_btn

    def open_bug_report(self) -> None:
        dlg = BugReportDialog(self, on_toast=self._show_toast)
        dlg.present(self)

    def open_support(self) -> None:
        dlg = SupportDialog(self)
        dlg.present(self)

    def open_suite(self) -> None:
        dlg = PinguinAppsDialog(self)
        dlg.present(self)

    def open_components(self) -> None:
        dlg = ComponentsDialog(
            self,
            on_toast=self._show_toast,
            on_changed=self._wizard_view.refresh_dependency_ui,
        )
        dlg.present(self)

    def rebuild_ui(self) -> None:
        """Refresh UI strings in place when language changes."""
        current_tab = self._view_stack.get_visible_child_name() or "install"
        detected = self._wizard_view._detected
        self._build_contents(None)
        if detected is not None:
            self._wizard_view._populate_configure_page(detected)
            self._wizard_view._go_to_step("configure")
        self._view_stack.set_visible_child_name(current_tab)

    def open_package(self, path: Path) -> None:
        """Switch to install tab and inspect the given package."""
        self._view_stack.set_visible_child_name("install")
        self._wizard_view.open_package(path)

    def _show_toast(self, text: str) -> None:
        self._toast_overlay.add_toast(Adw.Toast(title=text))


class PinguinInstallerApp(Adw.Application):
    """Libadwaita application supporting direct file opening."""

    def __init__(self, initial_file: Optional[Path] = None) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_OPEN,
        )
        self._initial_file = initial_file
        self._window: Optional[PinguinWindow] = None

    def do_startup(self) -> None:
        GLib.set_prgname(APP_ID)
        if GLib.get_application_name() != APP_NAME:
            GLib.set_application_name(APP_NAME)
        Adw.Application.do_startup(self)
        self._load_css_and_icons()

        about_action = Gio.SimpleAction.new("about", None)
        about_action.connect("activate", self._on_about)
        self.add_action(about_action)

        bug_action = Gio.SimpleAction.new("report-bug", None)
        bug_action.connect("activate", lambda _a, _p: self._window.open_bug_report() if self._window else None)
        self.add_action(bug_action)

        comp_action = Gio.SimpleAction.new("components", None)
        comp_action.connect("activate", lambda _a, _p: self._window.open_components() if self._window else None)
        self.add_action(comp_action)

        support_action = Gio.SimpleAction.new("support", None)
        support_action.connect("activate", lambda _a, _p: self._window.open_support() if self._window else None)
        self.add_action(support_action)

        suite_action = Gio.SimpleAction.new("suite", None)
        suite_action.connect("activate", lambda _a, _p: self._window.open_suite() if self._window else None)
        self.add_action(suite_action)

        lang_action = Gio.SimpleAction.new_stateful(
            "set-language",
            GLib.VariantType.new("s"),
            GLib.Variant.new_string(get_language()),
        )
        lang_action.connect("activate", self._on_set_language)
        self.add_action(lang_action)

    def _load_css_and_icons(self) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_data(APP_CSS.encode("utf-8"))
        Gtk.StyleContext.add_provider_for_display(
            display,
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        repo_icons = Path(__file__).resolve().parents[3] / "data" / "icons"
        if repo_icons.is_dir():
            theme = Gtk.IconTheme.get_for_display(display)
            theme.add_search_path(str(repo_icons))

    def do_activate(self) -> None:
        if self._window is None:
            self._window = PinguinWindow(self, initial_file=self._initial_file)
            self._initial_file = None
        self._window.present()

    def do_open(self, files: list, _n_files: int, _hint: str) -> None:
        target_path: Optional[Path] = None
        if files and files[0].get_path():
            target_path = Path(files[0].get_path())
        if self._window is None:
            self._window = PinguinWindow(self, initial_file=target_path)
        elif target_path is not None:
            self._window.open_package(target_path)
        self._window.present()

    def _on_set_language(self, action: Gio.SimpleAction, param: GLib.Variant) -> None:
        code = param.get_string()
        set_language(code)
        action.set_state(GLib.Variant.new_string(get_language()))
        if self._window is not None:
            self._window.rebuild_ui()

    def _on_about(self, _action: Gio.SimpleAction, _param: object) -> None:
        dlg = Adw.AboutDialog(
            application_name=APP_NAME,
            application_icon=APP_ID,
            version=__version__,
            developer_name=AUTHOR_NAME,
            developers=[AUTHOR_NAME],
            copyright=f"© 2026 {AUTHOR_NAME}",
            license_type=Gtk.License.MIT_X11,
            comments=t("about.comments"),
            website=REPO_URL,
            issue_url=ISSUES_URL,
        )
        dlg.add_link(t("about.donate_link"), DONATE_URL)
        add_escaped_about_links(dlg)
        if self._window is not None:
            dlg.present(self._window)
