"""Showcase dialog & escaped About links for all DoctorxCH Pinguin apps."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Tuple

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from .. import APP_ID, APP_NAME  # noqa: E402
from ..i18n import t  # noqa: E402

PINGUIN_SUITE: Tuple[Tuple[str, str, str, str, str, str], ...] = (
    (
        "PinguinInstaller",
        "io.github.doctorxch.PinguinInstaller",
        "pinguin-installer",
        "suite.desc_installer",
        "about.suite_installer",
        "https://github.com/DoctorxCH/PinguinInstaller",
    ),
    (
        "PinguinManager",
        "io.github.doctorxch.PinguinManager",
        "pinguin-manager",
        "suite.desc_manager",
        "about.suite_manager",
        "https://github.com/DoctorxCH/PinguinManager",
    ),
    (
        "PinguinTerminal",
        "io.github.doctorxch.PinguinTerminal",
        "pinguin-terminal",
        "suite.desc_terminal",
        "about.suite_terminal",
        "https://github.com/DoctorxCH/PinguinTerminal",
    ),
    (
        "PinguinPhone",
        "io.github.doctorxch.PinguinPhone",
        "pinguin-phone",
        "suite.desc_phone",
        "about.suite_phone",
        "https://github.com/DoctorxCH/PinguinPhone",
    ),
    (
        "PinguinShot",
        "io.github.doctorxch.PinguinShot",
        "pinguin-shot",
        "suite.desc_shot",
        "about.suite_shot",
        "https://github.com/DoctorxCH/PinguinShot",
    ),
)


def _open_uri(window: Gtk.Window, uri: str) -> None:
    try:
        Gtk.UriLauncher(uri=uri).launch(window, None, None)
    except Exception:
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except Exception:
            pass


def _find_cli(cli_name: str) -> str:
    local_bin = Path.home() / ".local" / "bin" / cli_name
    if local_bin.is_file():
        return str(local_bin)
    return shutil.which(cli_name) or ""


def add_escaped_about_links(dlg: Adw.AboutDialog) -> None:
    """Populate escaped Pinguin app links inside an Adw.AboutDialog."""
    for name, _app_id, _cli, _desc_key, about_key, url in PINGUIN_SUITE:
        if name != APP_NAME:
            dlg.add_link(GLib.markup_escape_text(t(about_key)), url)
    dlg.add_link(
        GLib.markup_escape_text(t("about.suite_all")),
        "https://github.com/DoctorxCH?tab=repositories",
    )


class PinguinAppsDialog(Adw.Dialog):
    """Visual launcher & discovery dialog showing all 5 Pinguin apps with their icons."""

    def __init__(self, parent_window: Adw.ApplicationWindow) -> None:
        super().__init__(title=t("suite.title"), content_width=560, content_height=520)
        self._parent = parent_window

        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())

        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        clamp = Adw.Clamp(maximum_size=520, margin_top=16, margin_bottom=20, margin_start=18, margin_end=18)
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)

        sub = Gtk.Label(label=t("suite.subtitle"), xalign=0, wrap=True)
        sub.add_css_class("dim-label")
        vbox.append(sub)

        group = Adw.PreferencesGroup()
        icons_dir = Path(__file__).resolve().parents[1] / "assets" / "icons"

        for name, app_id, cli_name, desc_key, _about_key, url in PINGUIN_SUITE:
            row = Adw.ActionRow(
                title=GLib.markup_escape_text(name),
                subtitle=GLib.markup_escape_text(t(desc_key)),
            )

            svg_path = icons_dir / f"{app_id}.svg"
            if svg_path.is_file():
                pic = Gtk.Picture.new_for_filename(str(svg_path))
                pic.set_size_request(44, 44)
                pic.set_can_shrink(True)
                pic.set_content_fit(Gtk.ContentFit.CONTAIN)
                row.add_prefix(pic)
            else:
                img = Gtk.Image.new_from_icon_name(app_id)
                img.set_pixel_size(44)
                row.add_prefix(img)

            is_current = app_id == APP_ID
            if is_current:
                badge = Gtk.Label(label=t("suite.current"), valign=Gtk.Align.CENTER)
                badge.add_css_class("compat-pill")
                badge.add_css_class("compat-ok")
                row.add_suffix(badge)
            else:
                exe = _find_cli(cli_name)
                if exe:
                    open_btn = Gtk.Button(label=t("suite.open"), valign=Gtk.Align.CENTER)
                    open_btn.add_css_class("pill")
                    open_btn.add_css_class("suggested-action")
                    open_btn.connect(
                        "clicked",
                        lambda _b, cmd=exe: subprocess.Popen([cmd], start_new_session=True),
                    )
                    row.add_suffix(open_btn)

            gh_btn = Gtk.Button(label=t("suite.github"), valign=Gtk.Align.CENTER)
            gh_btn.add_css_class("pill")
            gh_btn.connect("clicked", lambda _b, u=url: _open_uri(self._parent, u))
            row.add_suffix(gh_btn)
            group.add(row)

        vbox.append(group)

        all_btn = Gtk.Button(label=t("suite.all_github"), halign=Gtk.Align.CENTER)
        all_btn.add_css_class("pill")
        all_btn.connect(
            "clicked",
            lambda _b: _open_uri(self._parent, "https://github.com/DoctorxCH?tab=repositories"),
        )
        vbox.append(all_btn)

        clamp.set_child(vbox)
        scroll.set_child(clamp)
        toolbar.set_content(scroll)
        self.set_child(toolbar)
