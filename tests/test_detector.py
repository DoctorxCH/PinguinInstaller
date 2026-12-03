"""Tests for archive and AppImage detection plus traversal safety."""

from __future__ import annotations

import io
import json
import struct
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image

from pinguin_installer.detector import (
    UnsafeArchiveError,
    analyze_package,
    parse_appimage_squashfs_offset,
    parse_pe_info,
)
from pinguin_installer.models import InstallPaths, PackageKind


def _make_png_bytes(size: int = 128) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (size, size), (30, 144, 255, 255)).save(buf, format="PNG")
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


def _add_tar_bytes(tf: tarfile.TarFile, name: str, data: bytes, mode: int = 0o644) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    tf.addfile(info, io.BytesIO(data))


class TestDetector(unittest.TestCase):
    def test_electron_style_tar_gz(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = _make_test_paths(root)
            archive = root / "CoolIDE.tar.gz"
            png_data = _make_png_bytes(256)

            with tarfile.open(archive, "w:gz") as tf:
                _add_tar_bytes(tf, "CoolIDE/cool-ide", b"#!/bin/sh\necho gui\n", mode=0o755)
                _add_tar_bytes(tf, "CoolIDE/chrome-sandbox", b"sandbox", mode=0o755)
                _add_tar_bytes(tf, "CoolIDE/bin/cool-ide", b"#!/bin/sh\necho cli\n", mode=0o755)
                _add_tar_bytes(
                    tf,
                    "CoolIDE/resources/app/package.json",
                    json.dumps({"name": "CoolIDE", "version": "1.0.0"}).encode(),
                )
                _add_tar_bytes(
                    tf,
                    "CoolIDE/resources/app/product.json",
                    json.dumps({
                        "nameLong": "Cool IDE",
                        "ideVersion": "3.4.5",
                        "applicationName": "cool-ide",
                        "urlProtocol": "cool-ide",
                    }).encode(),
                )
                _add_tar_bytes(tf, "CoolIDE/resources/app/resources/linux/code.png", png_data)

            det = analyze_package(archive, paths)
            self.assertEqual(det.package_kind, PackageKind.TAR_GZ)
            self.assertEqual(det.name, "Cool IDE")
            self.assertEqual(det.app_id, "cool-ide")
            self.assertEqual(det.version, "3.4.5")
            self.assertEqual(det.strip_top_dir, "CoolIDE")
            self.assertEqual(det.selected_executable, "cool-ide")
            self.assertEqual(det.cli_executable, "bin/cool-ide")
            self.assertEqual(det.url_protocol, "cool-ide")
            self.assertTrue(det.icons)
            self.assertEqual(det.icons[0].width, 256)
            self.assertNotIn("chrome-sandbox", [e.rel_path for e in det.executables])

    def test_zip_with_desktop_and_svg(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = _make_test_paths(root)
            archive = root / "notes-app-2.1.0-linux.zip"
            svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64"/></svg>'

            with zipfile.ZipFile(archive, "w") as zf:
                zi = zipfile.ZipInfo("notes-app-bin")
                zi.external_attr = (0o100755 & 0xFFFF) << 16
                zf.writestr(zi, b"#!/bin/sh\necho hi\n")
                zf.writestr(
                    "notes-app.desktop",
                    "[Desktop Entry]\nName=Notes App\nComment=Simple Notes\nExec=notes-app-bin\nCategories=Office;\n",
                )
                zf.writestr("notes-app.svg", svg)

            det = analyze_package(archive, paths)
            self.assertEqual(det.package_kind, PackageKind.ZIP)
            self.assertEqual(det.name, "Notes App")
            self.assertEqual(det.version, "2.1.0")
            self.assertIsNone(det.strip_top_dir)
            self.assertEqual(det.selected_executable, "notes-app-bin")
            self.assertEqual(det.categories, ["Office"])
            self.assertEqual(det.icons[0].extension, "svg")

    def test_tar_xz_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = _make_test_paths(root)
            archive = root / "PixelTool-1.8.0-x64.tar.xz"

            with tarfile.open(archive, "w:xz") as tf:
                _add_tar_bytes(tf, "PixelTool-x64/pixeltool", b"#!/bin/sh\n", mode=0o755)
                _add_tar_bytes(tf, "PixelTool-x64/version", b"1.8.0\n")

            det = analyze_package(archive, paths)
            self.assertEqual(det.package_kind, PackageKind.TAR_XZ)
            self.assertEqual(det.name, "PixelTool")
            self.assertEqual(det.version, "1.8.0")
            self.assertEqual(det.selected_executable, "pixeltool")

    def test_synthetic_type2_appimage_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = _make_test_paths(root)
            appimage = root / "MyTool-0.9.1-x86_64.AppImage"

            # Minimal ELF64 header pointing to e_shoff=64, e_shentsize=64, e_shnum=2 => offset 192
            elf = bytearray(192)
            elf[0:4] = b"\x7fELF"
            elf[4] = 2  # ELF64
            elf[5] = 1  # little-endian
            struct.pack_into("<Q", elf, 40, 64)
            struct.pack_into("<HH", elf, 58, 64, 2)
            appimage.write_bytes(bytes(elf) + b"hsqs" + b"\x00" * 64)

            offset = parse_appimage_squashfs_offset(appimage)
            self.assertEqual(offset, 192)

            det = analyze_package(appimage, paths)
            self.assertEqual(det.package_kind, PackageKind.APPIMAGE)
            self.assertEqual(det.name, "MyTool")
            self.assertEqual(det.version, "0.9.1")
            self.assertEqual(det.app_id, "mytool")

    def test_rejects_tar_slip_and_zip_slip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = _make_test_paths(root)

            evil_tar = root / "evil.tar.gz"
            with tarfile.open(evil_tar, "w:gz") as tf:
                _add_tar_bytes(tf, "../../etc/cron.d/pwn", b"bad")

            with self.assertRaises(UnsafeArchiveError):
                analyze_package(evil_tar, paths)

            evil_zip = root / "evil.zip"
            with zipfile.ZipFile(evil_zip, "w") as zf:
                zf.writestr("../outside.txt", b"bad")

            with self.assertRaises(UnsafeArchiveError):
                analyze_package(evil_zip, paths)

    def test_deb_detection_and_traversal_rejection(self) -> None:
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

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = _make_test_paths(root)
            deb_path = root / "deb-demo_1.5.0_amd64.deb"

            ctrl_buf = io.BytesIO()
            with tarfile.open(fileobj=ctrl_buf, mode="w:gz") as tf:
                _add_tar_bytes(
                    tf,
                    "control",
                    b"Package: deb-demo\nVersion: 1.5.0-1\nDepends: libc6\nDescription: Demo Deb App\n",
                )

            data_buf = io.BytesIO()
            with tarfile.open(fileobj=data_buf, mode="w:gz") as tf:
                _add_tar_bytes(tf, "opt/DebDemo/deb-demo", b"#!/bin/sh\necho deb\n", mode=0o755)
                _add_tar_bytes(tf, "usr/lib/libdemo.so.1", b"ELFSO", mode=0o644)
                sym = tarfile.TarInfo("usr/bin/deb-demo")
                sym.type = tarfile.SYMTYPE
                sym.linkname = "/opt/DebDemo/deb-demo"
                tf.addfile(sym)
                _add_tar_bytes(
                    tf,
                    "usr/share/applications/deb-demo.desktop",
                    b"[Desktop Entry]\nName=Deb Demo\nExec=/usr/bin/deb-demo %U\nIcon=deb-demo\nCategories=Development;\n",
                )
                _add_tar_bytes(
                    tf,
                    "usr/share/icons/hicolor/256x256/apps/deb-demo.png",
                    _make_png_bytes(256),
                )

            deb_bytes = (
                b"!<arch>\n"
                + make_ar_member("debian-binary", b"2.0\n")
                + make_ar_member("control.tar.gz", ctrl_buf.getvalue())
                + make_ar_member("data.tar.gz", data_buf.getvalue())
            )
            deb_path.write_bytes(deb_bytes)

            det = analyze_package(deb_path, paths)
            self.assertEqual(det.package_kind, PackageKind.DEB)
            self.assertEqual(det.name, "Deb Demo")
            self.assertEqual(det.app_id, "deb-demo")
            self.assertEqual(det.version, "1.5.0-1")
            self.assertEqual(det.selected_executable, "opt/DebDemo/deb-demo")
            self.assertEqual(det.cli_executable, "usr/bin/deb-demo")
            self.assertTrue(det.has_bundled_libs)
            self.assertEqual(det.missing_libs, [])
            self.assertTrue(det.icons)
            self.assertEqual(det.icons[0].width, 256)

            # Reject Tar-Slip inside .deb data.tar.gz
            evil_data = io.BytesIO()
            with tarfile.open(fileobj=evil_data, mode="w:gz") as tf:
                _add_tar_bytes(tf, "../../etc/evil", b"x")
            evil_deb = root / "evil.deb"
            evil_deb.write_bytes(
                b"!<arch>\n"
                + make_ar_member("debian-binary", b"2.0\n")
                + make_ar_member("control.tar.gz", ctrl_buf.getvalue())
                + make_ar_member("data.tar.gz", evil_data.getvalue())
            )
            with self.assertRaises(UnsafeArchiveError):
                analyze_package(evil_deb, paths)

    def test_jetbrains_jbr_jar_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = _make_test_paths(root)
            archive = root / "android-studio-linux.tar.gz"
            with tarfile.open(archive, "w:gz") as tf:
                _add_tar_bytes(tf, "android-studio/jbr/bin/jar", b"ELF", mode=0o755)
                _add_tar_bytes(tf, "android-studio/jbr/bin/java", b"ELF", mode=0o755)
                _add_tar_bytes(tf, "android-studio/bin/fsnotifier", b"ELF", mode=0o755)
                _add_tar_bytes(tf, "android-studio/bin/studio", b"ELF", mode=0o755)
                _add_tar_bytes(tf, "android-studio/bin/studio.svg", b'<svg xmlns="http://www.w3.org/2000/svg"/>')

            det = analyze_package(archive, paths)
            self.assertEqual(det.selected_executable, "bin/studio")
            rels = [e.rel_path for e in det.executables]
            self.assertNotIn("jbr/bin/jar", rels)
            self.assertNotIn("bin/fsnotifier", rels)

    def test_exe_pe_detection_portable_and_installer(self) -> None:
        def make_pe(machine: int, extra_payload: bytes = b"") -> bytes:
            pe_off = 0x80
            buf = bytearray(pe_off + 24)
            buf[0:2] = b"MZ"
            struct.pack_into("<I", buf, 60, pe_off)
            buf[pe_off : pe_off + 4] = b"PE\x00\x00"
            struct.pack_into("<H", buf, pe_off + 4, machine)
            return bytes(buf) + extra_payload

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = _make_test_paths(root)

            # Portable 64-bit .exe with VS_VERSION_INFO UTF-16LE strings
            vs_info = (
                "ProductName".encode("utf-16-le") + b"\x00\x00\x00\x00"
                + "CoolWinApp".encode("utf-16-le") + b"\x00\x00"
                + "FileVersion".encode("utf-16-le") + b"\x00\x00\x00\x00"
                + "4.2.1".encode("utf-16-le") + b"\x00\x00"
            )
            portable_exe = root / "CoolWinApp-4.2.1-x64.exe"
            portable_exe.write_bytes(make_pe(0x8664, vs_info))

            det1 = analyze_package(portable_exe, paths)
            self.assertEqual(det1.package_kind, PackageKind.EXE)
            self.assertEqual(det1.name, "CoolWinApp")
            self.assertEqual(det1.version, "4.2.1")
            self.assertEqual(det1.exe_arch, "win64")
            self.assertFalse(det1.exe_is_installer)

            # 32-bit Inno Setup / NSIS installer .exe (parse_pe_info sees win32, analyze_package defaults to win64 for WoW64)
            setup_exe = root / "MyEditor-Setup-1.0.exe"
            setup_exe.write_bytes(make_pe(0x014C, b"NullsoftInst"))
            pe2 = parse_pe_info(setup_exe)
            self.assertEqual(pe2["arch"], "win32")
            self.assertTrue(pe2["is_installer"])

            det2 = analyze_package(setup_exe, paths)
            self.assertEqual(det2.package_kind, PackageKind.EXE)
            self.assertEqual(det2.exe_arch, "win64")
            self.assertTrue(det2.exe_is_installer)
            self.assertEqual(det2.name, "MyEditor")

            # WiX Burn bootstrapper .exe
            wix_exe = root / "BundleApp11.exe"
            wix_exe.write_bytes(make_pe(0x8664, b".wixburn\x00WixBundle"))
            pe_wix = parse_pe_info(wix_exe)
            self.assertTrue(pe_wix["is_installer"])

            # Plain PE remains non-installer
            plain_exe = root / "PlainTool.exe"
            plain_exe.write_bytes(make_pe(0x8664, b"some_code_payload"))
            pe_plain = parse_pe_info(plain_exe)
            self.assertFalse(pe_plain["is_installer"])


if __name__ == "__main__":
    unittest.main()
