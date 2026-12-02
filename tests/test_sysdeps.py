"""Tests for distro detection, on-demand install commands, diagnostics, and version comparison."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pinguin_installer.models import compare_versions
from pinguin_installer.sysdeps import collect_system_info, detect_distro, get_install_command


class TestSysDeps(unittest.TestCase):
    def test_detect_distro_families(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            os_rel = Path(tmp) / "os-release"

            os_rel.write_text('ID=fedora\nPRETTY_NAME="Fedora Linux 44 (Workstation Edition)"\n', encoding="utf-8")
            fam, pretty = detect_distro(os_rel)
            self.assertEqual(fam, "fedora")
            self.assertIn("Fedora", pretty)

            os_rel.write_text('ID=ubuntu\nID_LIKE=debian\nPRETTY_NAME="Ubuntu 24.04 LTS"\n', encoding="utf-8")
            fam, _ = detect_distro(os_rel)
            self.assertEqual(fam, "debian")

            os_rel.write_text('ID=endeavouros\nID_LIKE=arch\nPRETTY_NAME="EndeavourOS"\n', encoding="utf-8")
            fam, _ = detect_distro(os_rel)
            self.assertEqual(fam, "arch")

    def test_get_install_command(self) -> None:
        cmd_fed = get_install_command("wine", "fedora")
        self.assertEqual(cmd_fed, ["pkexec", "dnf", "install", "-y", "wine", "icoextract"])

        cmd_deb = get_install_command("fuse2", "debian")
        self.assertEqual(cmd_deb, ["pkexec", "apt-get", "install", "-y", "libfuse2"])

        cmd_arch = get_install_command("appimage_tools", "arch")
        self.assertEqual(cmd_arch, ["pkexec", "pacman", "-S", "--noconfirm", "p7zip"])

        self.assertIsNone(get_install_command("wine", "unknown_os"))

    def test_collect_system_info(self) -> None:
        info = collect_system_info()
        self.assertIn("PinguinInstaller", info)
        self.assertIn("Wine:", info)

    def test_compare_versions(self) -> None:
        self.assertEqual(compare_versions("1.0.0", "1.2.0"), "upgrade")
        self.assertEqual(compare_versions("2.9.0", "2.5.5"), "downgrade")
        self.assertEqual(compare_versions("v2.0", "2.0.0"), "reinstall")
        self.assertEqual(compare_versions("", "1.0.0"), "update")


if __name__ == "__main__":
    unittest.main()
