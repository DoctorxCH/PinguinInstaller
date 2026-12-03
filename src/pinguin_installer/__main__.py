"""CLI & GUI entrypoint for PinguinInstaller."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from . import APP_ID, APP_NAME, __version__
from .detector import analyze_package
from .i18n import set_language


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pinguin-installer",
        description="Universal Linux Drag & Drop installer for archives and AppImages.",
    )
    parser.add_argument(
        "package",
        nargs="?",
        help="Optional archive (.tar.gz, .tar.xz, .tar.bz2, .tar.zst, .zip) or .AppImage to open.",
    )
    parser.add_argument(
        "--lang",
        help="Override UI language code (e.g. 'de' or 'en').",
    )
    parser.add_argument(
        "--analyze-only",
        metavar="FILE",
        help="Inspect a package headlessly and print detected metadata as JSON.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"{APP_NAME} {__version__}",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.lang:
        set_language(args.lang)

    if args.analyze_only:
        detected = analyze_package(Path(args.analyze_only))
        payload = {
            "source_path": str(detected.source_path),
            "package_kind": detected.package_kind.value,
            "name": detected.name,
            "app_id": detected.app_id,
            "version": detected.version,
            "comment": detected.comment,
            "categories": detected.categories,
            "startup_wm_class": detected.startup_wm_class,
            "url_protocol": detected.url_protocol,
            "strip_top_dir": detected.strip_top_dir,
            "selected_executable": detected.selected_executable,
            "cli_executable": detected.cli_executable,
            "executables": [
                {
                    "rel_path": e.rel_path,
                    "is_cli_wrapper": e.is_cli_wrapper,
                    "score": e.score,
                }
                for e in detected.executables
            ],
            "icons": [
                {
                    "source_path": i.source_path,
                    "extension": i.extension,
                    "width": i.width,
                    "height": i.height,
                    "score": i.score,
                }
                for i in detected.icons
            ],
            "has_fuse2": detected.has_fuse2,
            "missing_libs": detected.missing_libs,
            "deb_depends": detected.deb_depends,
            "has_bundled_libs": detected.has_bundled_libs,
            "has_wine": detected.has_wine,
            "wine_version": detected.wine_version,
            "exe_is_installer": detected.exe_is_installer,
            "exe_arch": detected.exe_arch,
            "warnings": detected.warnings,
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    from gi.repository import GLib
    from .ui.app import PinguinInstallerApp

    GLib.set_prgname(APP_ID)
    GLib.set_application_name(APP_NAME)

    initial_file = Path(args.package).expanduser().resolve() if args.package else None
    app = PinguinInstallerApp(initial_file=initial_file)
    # Pass APP_ID as argv[0] so Wayland/GTK4 sets prgname & app_id cleanly.
    return app.run([APP_ID])


if __name__ == "__main__":
    raise SystemExit(main())
