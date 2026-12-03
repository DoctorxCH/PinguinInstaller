"""End-to-end installation, update, and uninstallation tests."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from pinguin_installer.detector import analyze_package
from pinguin_installer.installer import (
    _find_wine_installed_exe,
    install_app,
    uninstall_app,
    update_installed_app,
)
from pinguin_installer.models import InstallOptions, InstallPaths
from pinguin_installer.registry import Registry


def _make_png(size: int = 256) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (size, size), (46, 194, 126, 255)).save(buf, format="PNG")
    return buf.getvalue()


def _make_test_paths(root: Path) -> InstallPaths:
    return InstallPaths(
        home=root,
        applications_dir=root / "Applications",
        local_apps_dir=root / ".local" / "share" / "applications",
        local_icons_dir=root / ".local" / "share" / "icons",
        local_bin_dir=root / ".local" / "bin",
        registry_file=root / ".local" / "share" / "pinguin-installer" / "installed.json",
    )


def _build_sample_tar_gz(path: Path, version: str) -> None:
    with tarfile.open(path, "w:gz") as tf:
        for rel, data, mode in (
            ("DemoApp/demo-app", f"#!/bin/sh\necho {version}\n".encode(), 0o755),
            ("DemoApp/bin/demo-app", f"#!/bin/sh\necho cli-{version}\n".encode(), 0o755),
            (
                "DemoApp/resources/app/product.json",
                json.dumps({
                    "nameLong": "Demo App",
                    "ideVersion": version,
                    "applicationName": "demo-app",
                    "urlProtocol": "demo-app",
                }).encode(),
                0o644,
            ),
            ("DemoApp/resources/app/resources/linux/code.png", _make_png(256), 0o644),
        ):
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            info.mode = mode
            tf.addfile(info, io.BytesIO(data))


class TestInstallerEndToEnd(unittest.TestCase):
    def test_install_update_and_uninstall_archive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = _make_test_paths(root)

            v1_tar = root / "DemoApp-1.0.0.tar.gz"
            _build_sample_tar_gz(v1_tar, "1.0.0")

            det1 = analyze_package(v1_tar, paths)
            opts1 = InstallOptions(
                name=det1.name,
                app_id=det1.app_id,
                version=det1.version,
                comment="Demo Editor",
                categories=["Development"],
                startup_wm_class="Demo App",
                url_protocol=det1.url_protocol,
                install_base_dir=paths.applications_dir,
                selected_executable=det1.selected_executable,
                icon_bytes=det1.icons[0].data,
                icon_ext=det1.icons[0].extension,
                create_desktop=True,
                install_icons=True,
                pin_to_dock=False,
                create_cli_symlink=True,
                cli_name="demo-app",
                cli_rel_path=det1.cli_executable,
            )

            rec1 = install_app(det1, opts1, paths=paths)
            install_dir = Path(rec1.install_path)
            self.assertTrue((install_dir / "demo-app").is_file())
            self.assertFalse((install_dir / "DemoApp").exists(), "Should not double-nest top dir")

            # Verify desktop file & validate via desktop-file-validate if present
            desktop_file = Path(rec1.desktop_file)
            self.assertTrue(desktop_file.is_file())
            validator = shutil.which("desktop-file-validate")
            if validator:
                res = subprocess.run([validator, str(desktop_file)], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

            # Verify icons and CLI symlink
            self.assertTrue((paths.local_icons_dir / "hicolor" / "512x512" / "apps" / "demo-app.png").is_file())
            self.assertTrue((paths.local_icons_dir / "hicolor" / "48x48" / "apps" / "demo-app.png").is_file())
            cli_link = Path(rec1.cli_symlink)
            self.assertTrue(cli_link.is_symlink())
            self.assertEqual(cli_link.resolve(), (install_dir / "bin" / "demo-app").resolve())

            # Update to v2.0.0
            v2_tar = root / "DemoApp-2.0.0.tar.gz"
            _build_sample_tar_gz(v2_tar, "2.0.0")
            det2 = analyze_package(v2_tar, paths)
            self.assertIsNotNone(det2.existing_record)
            self.assertEqual(det2.existing_record.version, "1.0.0")  # type: ignore[union-attr]

            opts2 = InstallOptions(**{**opts1.__dict__, "version": "2.0.0"})
            rec2 = install_app(det2, opts2, paths=paths)
            self.assertEqual(rec2.version, "2.0.0")
            self.assertIn("2.0.0", (install_dir / "demo-app").read_text(encoding="utf-8"))

            # Uninstall cleanly
            uninstall_app(rec2, paths=paths)
            self.assertFalse(install_dir.exists())
            self.assertFalse(desktop_file.exists())
            self.assertFalse(cli_link.exists())
            self.assertEqual(Registry(paths.registry_file).list_apps(), [])

    def test_install_and_uninstall_appimage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = _make_test_paths(root)

            src_ai = root / "SampleTool-1.2.3.AppImage"
            src_ai.write_bytes(b"\x7fELF" + b"\x00" * 128)

            det = analyze_package(src_ai, paths)
            opts = InstallOptions(
                name="Sample Tool",
                app_id="sample-tool",
                version="1.2.3",
                comment="Sample AppImage",
                categories=["Utility"],
                startup_wm_class="Sample Tool",
                url_protocol="",
                install_base_dir=paths.applications_dir,
                icon_bytes=_make_png(128),
                icon_ext="png",
                create_desktop=True,
                install_icons=True,
                pin_to_dock=False,
                create_cli_symlink=True,
                cli_name="sample-tool",
                appimage_extract_and_run=True,
            )

            rec = install_app(det, opts, paths=paths)
            installed_ai = Path(rec.install_path)
            self.assertTrue(installed_ai.is_file())
            self.assertTrue(bool(installed_ai.stat().st_mode & 0o111))
            desktop_text = Path(rec.desktop_file).read_text(encoding="utf-8")
            self.assertIn("--appimage-extract-and-run", desktop_text)

            uninstall_app(rec, paths=paths)
            self.assertFalse(installed_ai.exists())
            self.assertFalse(Path(rec.desktop_file).exists())

    def test_install_and_uninstall_deb(self) -> None:
        def make_ar_member(name: str, payload: bytes) -> bytes:
            hdr = (
                f"{name:<16}"
                f"{0:<12}"
                f"{0:<6}"
                f"{0:<6}"
                f"{100644:<8}"
                f"{len(payload):<10}"
                "`\n"
            ).encode("ascii")
            pad = b"\n" if len(payload) % 2 == 1 else b""
            return hdr + payload + pad

        def add_bytes(tf: tarfile.TarFile, rel: str, data: bytes, mode: int = 0o644) -> None:
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            info.mode = mode
            tf.addfile(info, io.BytesIO(data))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = _make_test_paths(root)
            deb_path = root / "deb-demo_2.0_amd64.deb"

            ctrl_buf = io.BytesIO()
            with tarfile.open(fileobj=ctrl_buf, mode="w:gz") as tf:
                add_bytes(tf, "control", b"Package: deb-demo\nVersion: 2.0\nDescription: Deb Demo\n")

            data_buf = io.BytesIO()
            with tarfile.open(fileobj=data_buf, mode="w:gz") as tf:
                add_bytes(tf, "opt/DebDemo/deb-demo", b"#!/bin/sh\necho deb-ok\n", mode=0o755)
                add_bytes(tf, "usr/lib/libdemo.so.1", b"ELFSO", mode=0o644)
                sym = tarfile.TarInfo("usr/bin/deb-demo")
                sym.type = tarfile.SYMTYPE
                sym.linkname = "/opt/DebDemo/deb-demo"
                tf.addfile(sym)
                add_bytes(
                    tf,
                    "usr/share/applications/deb-demo.desktop",
                    b"[Desktop Entry]\nName=Deb Demo\nExec=/usr/bin/deb-demo\nIcon=deb-demo\n",
                )
                add_bytes(tf, "usr/share/icons/hicolor/256x256/apps/deb-demo.png", _make_png(256))

            deb_path.write_bytes(
                b"!<arch>\n"
                + make_ar_member("debian-binary", b"2.0\n")
                + make_ar_member("control.tar.gz", ctrl_buf.getvalue())
                + make_ar_member("data.tar.gz", data_buf.getvalue())
            )

            det = analyze_package(deb_path, paths)
            opts = InstallOptions(
                name=det.name,
                app_id=det.app_id,
                version=det.version,
                comment=det.comment,
                categories=det.categories,
                startup_wm_class=det.startup_wm_class,
                url_protocol="",
                install_base_dir=paths.applications_dir,
                selected_executable=det.selected_executable,
                icon_bytes=det.icons[0].data,
                icon_ext=det.icons[0].extension,
                create_desktop=True,
                install_icons=True,
                pin_to_dock=False,
                create_cli_symlink=True,
                cli_name="deb-demo",
                cli_rel_path=det.cli_executable,
            )

            rec = install_app(det, opts, paths=paths)
            install_dir = Path(rec.install_path)
            wrapper = install_dir / ".pinguin-launch.sh"
            self.assertTrue(wrapper.is_file())
            self.assertEqual(Path(rec.exec_path), wrapper)
            self.assertIn("LD_LIBRARY_PATH", wrapper.read_text(encoding="utf-8"))

            # Internal symlink should be converted safely to a relative symlink inside install_dir
            deb_sym = install_dir / "usr" / "bin" / "deb-demo"
            self.assertTrue(deb_sym.is_symlink())
            self.assertEqual(deb_sym.resolve(), (install_dir / "opt" / "DebDemo" / "deb-demo").resolve())

            validator = shutil.which("desktop-file-validate")
            if validator:
                res = subprocess.run([validator, rec.desktop_file], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

            uninstall_app(rec, paths=paths)
            self.assertFalse(install_dir.exists())
            self.assertFalse(Path(rec.desktop_file).exists())

    def test_deb_opt_only_no_ld_wrapper(self) -> None:
        def make_ar_member(name: str, payload: bytes) -> bytes:
            hdr = (
                f"{name:<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(payload):<10}`\n"
            ).encode("ascii")
            pad = b"\n" if len(payload) % 2 == 1 else b""
            return hdr + payload + pad

        def add_bytes(tf: tarfile.TarFile, rel: str, data: bytes, mode: int = 0o644) -> None:
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            info.mode = mode
            tf.addfile(info, io.BytesIO(data))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = _make_test_paths(root)
            deb_path = root / "opt-only_1.0_amd64.deb"

            ctrl_buf = io.BytesIO()
            with tarfile.open(fileobj=ctrl_buf, mode="w:gz") as tf:
                add_bytes(tf, "control", b"Package: opt-only\nVersion: 1.0\nDescription: Opt App\n")

            data_buf = io.BytesIO()
            with tarfile.open(fileobj=data_buf, mode="w:gz") as tf:
                add_bytes(tf, "opt/OptApp/opt-app", b"#!/bin/sh\necho ok\n", mode=0o755)
                add_bytes(tf, "opt/OptApp/libvulkan.so.1", b"ELFSO", mode=0o644)

            deb_path.write_bytes(
                b"!<arch>\n"
                + make_ar_member("debian-binary", b"2.0\n")
                + make_ar_member("control.tar.gz", ctrl_buf.getvalue())
                + make_ar_member("data.tar.gz", data_buf.getvalue())
            )

            det = analyze_package(deb_path, paths)
            self.assertFalse(det.has_bundled_libs)
            opts = InstallOptions(
                name=det.name,
                app_id=det.app_id,
                version=det.version,
                comment="Opt App",
                categories=["Utility"],
                startup_wm_class=det.name,
                url_protocol="",
                install_base_dir=paths.applications_dir,
                selected_executable=det.selected_executable,
                create_desktop=True,
                install_icons=False,
                pin_to_dock=False,
            )
            rec = install_app(det, opts, paths=paths)
            install_dir = Path(rec.install_path)
            self.assertFalse((install_dir / ".pinguin-launch.sh").exists())
            self.assertEqual(Path(rec.exec_path), install_dir / "opt" / "OptApp" / "opt-app")

    def test_install_and_uninstall_exe_portable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = _make_test_paths(root)

            exe_path = root / "WinPad-1.0.exe"
            exe_path.write_bytes(b"MZ" + b"\x00" * 128)

            det = analyze_package(exe_path, paths)
            opts = InstallOptions(
                name="WinPad",
                app_id="winpad",
                version="1.0",
                comment="Portable Windows App",
                categories=["Utility"],
                startup_wm_class="WinPad-1.0.exe",
                url_protocol="",
                install_base_dir=paths.applications_dir,
                icon_bytes=_make_png(128),
                icon_ext="png",
                create_desktop=True,
                install_icons=True,
                pin_to_dock=False,
                create_cli_symlink=True,
                cli_name="winpad",
                exe_mode="portable",
                wine_arch="win64",
            )

            rec = install_app(det, opts, paths=paths)
            install_dir = Path(rec.install_path)
            launcher = install_dir / ".pinguin-wine-launch.sh"
            self.assertTrue(launcher.is_file())
            self.assertTrue((install_dir / "app" / "WinPad-1.0.exe").is_file())
            self.assertTrue((install_dir / "wineprefix").is_dir())

            launcher_text = launcher.read_text(encoding="utf-8")
            self.assertIn("WINEPREFIX=", launcher_text)
            self.assertIn('WINEARCH="win64"', launcher_text)
            self.assertIn("exec wine ", launcher_text)

            validator = shutil.which("desktop-file-validate")
            if validator:
                res = subprocess.run([validator, rec.desktop_file], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

            uninstall_app(rec, paths=paths)
            self.assertFalse(install_dir.exists())
            self.assertFalse(Path(rec.desktop_file).exists())
            self.assertFalse(Path(rec.cli_symlink).exists())

    def test_update_installed_app_move_icon_and_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = _make_test_paths(root)

            tar_path = root / "DemoApp-1.0.0.tar.gz"
            _build_sample_tar_gz(tar_path, "1.0.0")
            det = analyze_package(tar_path, paths)
            opts = InstallOptions(
                name=det.name,
                app_id=det.app_id,
                version=det.version,
                comment="Demo Editor",
                categories=["Development"],
                startup_wm_class="Demo App",
                url_protocol="",
                install_base_dir=paths.applications_dir,
                selected_executable=det.selected_executable,
                icon_bytes=det.icons[0].data,
                icon_ext=det.icons[0].extension,
                create_desktop=True,
                install_icons=True,
                pin_to_dock=False,
                create_cli_symlink=True,
                cli_name="demo-old",
            )
            rec = install_app(det, opts, paths=paths)
            old_dir = Path(rec.install_path)
            self.assertTrue(old_dir.is_dir())

            # Create a custom SVG icon and new parent folder
            new_parent = root / ".local" / "opt"
            new_svg = root / "new-icon.svg"
            new_svg.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><circle cx="32" cy="32" r="28"/></svg>')

            updated = update_installed_app(
                record=rec,
                name="Demo Renamed",
                new_base_dir=new_parent,
                custom_icon_path=new_svg,
                categories=["Utility"],
                startup_wm_class="DemoRenamedClass",
                pin_to_dock=False,
                create_cli_symlink=True,
                cli_name="demo-new",
                paths=paths,
            )

            new_dir = Path(updated.install_path)
            self.assertEqual(new_dir, new_parent / "Demo Renamed")
            self.assertFalse(old_dir.exists())
            self.assertTrue((new_dir / "demo-app").is_file())
            self.assertEqual(Path(updated.exec_path), new_dir / "demo-app")
            self.assertFalse((paths.local_bin_dir / "demo-old").exists())
            self.assertTrue((paths.local_bin_dir / "demo-new").is_symlink())
            self.assertTrue(any(p.endswith(".svg") and Path(p).is_file() for p in updated.icon_files))

            desktop_text = Path(updated.desktop_file).read_text(encoding="utf-8")
            self.assertIn("Name=Demo Renamed", desktop_text)
            self.assertIn("StartupWMClass=DemoRenamedClass", desktop_text)

            validator = shutil.which("desktop-file-validate")
            if validator:
                res = subprocess.run([validator, updated.desktop_file], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_wine_find_installed_exe_via_lnk_and_skip_helpers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp) / "wineprefix"
            drive_c = prefix / "drive_c"
            (drive_c / "Program Files (x86)").mkdir(parents=True)
            editor_dir = drive_c / "Program Files" / "PDF Editor"
            printer_dir = drive_c / "Program Files" / "PDF Printer Lite"
            updater_dir = drive_c / "Program Files" / "Updater"
            cache_dir = drive_c / "ProgramData" / "Package Cache" / "{D81AE040-1234}"
            lnk_dir = (
                drive_c
                / "users"
                / "tester"
                / "AppData"
                / "Roaming"
                / "Microsoft"
                / "Windows"
                / "Start Menu"
                / "Programs"
                / "PDF-XChange"
            )
            for d in (editor_dir, printer_dir, updater_dir, cache_dir, lnk_dir):
                d.mkdir(parents=True, exist_ok=True)

            target_exe = editor_dir / "PXCEditor.exe"
            target_exe.write_bytes(b"MZ" + b"\x00" * 1024)
            (printer_dir / "pdfSaverL.exe").write_bytes(b"MZ" + b"\x00" * 2048)
            (updater_dir / "PXCUpdater.exe").write_bytes(b"MZ" + b"\x00" * 2048)
            (cache_dir / "PDFXVE11.exe").write_bytes(b"MZ" + b"\x00" * 4096)

            # Simulated Wine 8.3 short path inside Start Menu .lnk
            (lnk_dir / "PDF-XChange Editor.lnk").write_bytes(
                b"L\x00\x00\x00dummy" + rb"C:\PROG~FBU\PDF_~VHK\PXCE~QZ3.EXE" + b"\x00"
            )

            chosen = _find_wine_installed_exe(prefix, set(), "pdf-xchange-editor")
            self.assertEqual(chosen, target_exe)

    def test_update_installed_app_wine_executable_rewrites_launcher(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = _make_test_paths(root)

            exe_path = root / "CoolApp.exe"
            pe_payload = bytearray(0x80 + 24)
            pe_payload[0:2] = b"MZ"
            pe_payload[60:64] = (0x80).to_bytes(4, "little")
            pe_payload[0x80 : 0x84] = b"PE\x00\x00"
            pe_payload[0x84 : 0x86] = (0x8664).to_bytes(2, "little")
            exe_path.write_bytes(bytes(pe_payload))

            det = analyze_package(exe_path, paths)
            opts = InstallOptions(
                name="CoolApp",
                app_id="coolapp",
                version="1.0",
                comment="CoolApp",
                categories=["Utility"],
                startup_wm_class="CoolApp.exe",
                url_protocol="",
                install_base_dir=paths.applications_dir,
                icon_bytes=_make_png(128),
                icon_ext="png",
                create_desktop=True,
                install_icons=True,
                pin_to_dock=False,
                create_cli_symlink=False,
                cli_name="",
                exe_mode="portable",
                wine_arch="win64",
            )
            rec = install_app(det, opts, paths=paths)
            install_dir = Path(rec.install_path)
            real_exe = install_dir / "wineprefix" / "drive_c" / "Program Files" / "Cool" / "RealCool.exe"
            real_exe.parent.mkdir(parents=True, exist_ok=True)
            real_exe.write_bytes(bytes(pe_payload))

            updated = update_installed_app(
                record=rec,
                name="CoolApp",
                new_exec_path=real_exe,
                categories=["Office"],
                startup_wm_class="CoolApp.exe",
                pin_to_dock=False,
                create_cli_symlink=False,
                cli_name="",
                paths=paths,
            )

            launcher = install_dir / ".pinguin-wine-launch.sh"
            self.assertEqual(Path(updated.exec_path), launcher)
            launcher_text = launcher.read_text(encoding="utf-8")
            self.assertIn("wineprefix/drive_c/Program Files/Cool/RealCool.exe", launcher_text)
            self.assertIn('WINEDLLOVERRIDES="winemenubuilder.exe=d', launcher_text)
            desktop_text = Path(updated.desktop_file).read_text(encoding="utf-8")
            self.assertIn(".pinguin-wine-launch.sh", desktop_text)


if __name__ == "__main__":
    unittest.main()
