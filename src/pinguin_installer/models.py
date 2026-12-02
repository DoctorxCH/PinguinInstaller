"""Data models for PinguinInstaller."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
import re
from typing import List, Optional, Tuple


class PackageKind(str, Enum):
    """Supported package formats."""

    TAR_GZ = "tar.gz"
    TAR_XZ = "tar.xz"
    TAR_BZ2 = "tar.bz2"
    TAR_ZST = "tar.zst"
    ZIP = "zip"
    APPIMAGE = "AppImage"
    DEB = "deb"
    EXE = "exe"

    @property
    def is_archive(self) -> bool:
        return self not in (PackageKind.APPIMAGE, PackageKind.DEB, PackageKind.EXE)

    @property
    def is_deb(self) -> bool:
        return self == PackageKind.DEB

    @property
    def is_exe(self) -> bool:
        return self == PackageKind.EXE


@dataclass
class IconCandidate:
    """An icon discovered inside a package."""

    source_path: str
    label: str
    extension: str  # "png" or "svg"
    data: bytes
    width: int = 0
    height: int = 0
    score: int = 0


@dataclass
class ExecutableCandidate:
    """An executable candidate discovered inside an archive."""

    rel_path: str
    label: str
    is_cli_wrapper: bool = False
    score: int = 0


@dataclass
class InstalledAppRecord:
    """Persisted record of an application installed via PinguinInstaller."""

    app_id: str
    name: str
    version: str
    package_kind: str
    install_path: str
    exec_path: str
    desktop_file: str = ""
    url_handler_desktop_file: str = ""
    icon_files: List[str] = field(default_factory=list)
    cli_symlink: str = ""
    pinned_to_dock: bool = False
    installed_at: str = ""
    source_archive: str = ""

    def to_dict(self) -> dict:
        return {
            "app_id": self.app_id,
            "name": self.name,
            "version": self.version,
            "package_kind": self.package_kind,
            "install_path": self.install_path,
            "exec_path": self.exec_path,
            "desktop_file": self.desktop_file,
            "url_handler_desktop_file": self.url_handler_desktop_file,
            "icon_files": list(self.icon_files),
            "cli_symlink": self.cli_symlink,
            "pinned_to_dock": self.pinned_to_dock,
            "installed_at": self.installed_at,
            "source_archive": self.source_archive,
        }

    @classmethod
    def from_dict(cls, raw: dict) -> "InstalledAppRecord":
        return cls(
            app_id=str(raw.get("app_id", "")),
            name=str(raw.get("name", "")),
            version=str(raw.get("version", "")),
            package_kind=str(raw.get("package_kind", "")),
            install_path=str(raw.get("install_path", "")),
            exec_path=str(raw.get("exec_path", "")),
            desktop_file=str(raw.get("desktop_file", "")),
            url_handler_desktop_file=str(raw.get("url_handler_desktop_file", "")),
            icon_files=[str(p) for p in raw.get("icon_files", [])],
            cli_symlink=str(raw.get("cli_symlink", "")),
            pinned_to_dock=bool(raw.get("pinned_to_dock", False)),
            installed_at=str(raw.get("installed_at", "")),
            source_archive=str(raw.get("source_archive", "")),
        )


@dataclass
class DetectedApp:
    """Result of inspecting an archive or AppImage before installation."""

    source_path: Path
    package_kind: PackageKind
    name: str
    app_id: str
    version: str = ""
    comment: str = ""
    categories: List[str] = field(default_factory=lambda: ["Utility"])
    startup_wm_class: str = ""
    url_protocol: str = ""
    strip_top_dir: Optional[str] = None
    executables: List[ExecutableCandidate] = field(default_factory=list)
    selected_executable: str = ""
    cli_executable: str = ""
    icons: List[IconCandidate] = field(default_factory=list)
    selected_icon_index: int = 0
    has_fuse2: bool = True
    existing_record: Optional[InstalledAppRecord] = None
    warnings: List[str] = field(default_factory=list)
    missing_libs: List[str] = field(default_factory=list)
    deb_depends: List[str] = field(default_factory=list)
    has_bundled_libs: bool = False
    has_wine: bool = True
    wine_version: str = ""
    exe_is_installer: bool = False
    exe_arch: str = "win64"


@dataclass
class InstallOptions:
    """User-confirmed installation options from Step 2 of the wizard."""

    name: str
    app_id: str
    version: str
    comment: str
    categories: List[str]
    startup_wm_class: str
    url_protocol: str
    install_base_dir: Path
    selected_executable: str = ""
    icon_bytes: Optional[bytes] = None
    icon_ext: str = ""
    custom_icon_path: Optional[Path] = None
    create_desktop: bool = True
    install_icons: bool = True
    pin_to_dock: bool = False
    create_cli_symlink: bool = False
    cli_name: str = ""
    cli_rel_path: str = ""
    appimage_extract_and_run: bool = False
    exe_mode: str = "portable"
    wine_arch: str = "win64"
    delete_archive: bool = False


@dataclass
class InstallPaths:
    """Filesystem roots used during installation (configurable for unit tests)."""

    home: Path
    applications_dir: Path
    local_apps_dir: Path
    local_icons_dir: Path
    local_bin_dir: Path
    registry_file: Path

    @classmethod
    def default(cls) -> "InstallPaths":
        home = Path.home()
        return cls(
            home=home,
            applications_dir=home / "Applications",
            local_apps_dir=home / ".local" / "share" / "applications",
            local_icons_dir=home / ".local" / "share" / "icons",
            local_bin_dir=home / ".local" / "bin",
            registry_file=home / ".local" / "share" / "pinguin-installer" / "installed.json",
        )


def _version_tuple(raw: str) -> Optional[Tuple[int, ...]]:
    cleaned = raw.strip().lstrip("vV")
    if not cleaned:
        return None
    core = cleaned.split("-", 1)[0]
    nums = re.findall(r"\d+", core)
    if not nums:
        return None
    return tuple(int(n) for n in nums)


def compare_versions(old_ver: str, new_ver: str) -> str:
    """Compare old vs new version strings -> 'upgrade', 'downgrade', 'reinstall', or 'update'."""
    old_t = _version_tuple(old_ver)
    new_t = _version_tuple(new_ver)
    if old_t is None or new_t is None:
        if old_ver.strip() and old_ver.strip() == new_ver.strip():
            return "reinstall"
        return "update"

    max_len = max(len(old_t), len(new_t))
    old_pad = old_t + (0,) * (max_len - len(old_t))
    new_pad = new_t + (0,) * (max_len - len(new_t))
    if new_pad > old_pad:
        return "upgrade"
    if new_pad < old_pad:
        return "downgrade"
    return "reinstall"
