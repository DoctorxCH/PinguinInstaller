"""On-demand Linux system dependency detection, installation, and diagnostics."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from . import APP_NAME, __version__
from .detector import check_fuse2_available, detect_wine

LogCallback = Callable[[str], None]


def detect_distro(os_release_path: Optional[Path] = None) -> Tuple[str, str]:
    """Return (distro_family, pretty_name) parsed from /etc/os-release."""
    path = os_release_path or Path("/etc/os-release")
    if not path.is_file():
        return "unknown", "Linux"

    data: Dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        return "unknown", "Linux"

    pretty = data.get("PRETTY_NAME") or data.get("NAME") or "Linux"
    distro_id = data.get("ID", "").lower()
    id_like = data.get("ID_LIKE", "").lower()
    tokens = f"{distro_id} {id_like}".split()

    if any(t in tokens for t in ("fedora", "rhel", "centos", "rocky", "alma")):
        return "fedora", pretty
    if any(t in tokens for t in ("debian", "ubuntu", "linuxmint", "pop", "elementary", "zorin")):
        return "debian", pretty
    if any(t in tokens for t in ("arch", "manjaro", "endeavouros", "cachyos")):
        return "arch", pretty
    if any(t in tokens for t in ("opensuse", "suse", "sles", "opensuse-tumbleweed", "opensuse-leap")):
        return "suse", pretty
    return distro_id or "unknown", pretty


def get_install_command(component: str, distro_family: str) -> Optional[List[str]]:
    """Return a pkexec package-manager command for installing an optional runtime."""
    packages_by_distro: Dict[str, Dict[str, List[str]]] = {
        "fedora": {
            "wine": ["wine", "icoextract"],
            "fuse2": ["fuse-libs"],
            "appimage_tools": ["p7zip-plugins"],
        },
        "debian": {
            "wine": ["wine", "icoextract"],
            "fuse2": ["libfuse2"],
            "appimage_tools": ["p7zip-full"],
        },
        "arch": {
            "wine": ["wine", "icoutils"],
            "fuse2": ["fuse2"],
            "appimage_tools": ["p7zip"],
        },
        "suse": {
            "wine": ["wine", "icoutils"],
            "fuse2": ["libfuse2"],
            "appimage_tools": ["p7zip"],
        },
    }

    pkgs = packages_by_distro.get(distro_family, {}).get(component)
    if not pkgs:
        return None

    if distro_family == "fedora":
        return ["pkexec", "dnf", "install", "-y", *pkgs]
    if distro_family == "debian":
        return ["pkexec", "apt-get", "install", "-y", *pkgs]
    if distro_family == "arch":
        return ["pkexec", "pacman", "-S", "--noconfirm", *pkgs]
    if distro_family == "suse":
        return ["pkexec", "zypper", "--non-interactive", "install", *pkgs]
    return None


def get_dependency_status() -> Dict[str, dict]:
    """Check current availability of optional Linux runtime components."""
    has_wine, wine_ver = detect_wine()
    has_icoextract = bool(shutil.which("icoextract") or shutil.which("wrestool"))
    has_fuse2 = check_fuse2_available()
    has_7z = bool(shutil.which("7z") or shutil.which("7zz") or shutil.which("unsquashfs"))

    return {
        "wine": {
            "installed": has_wine,
            "detail": wine_ver if has_wine else "",
            "ico_helper": has_icoextract,
        },
        "fuse2": {
            "installed": has_fuse2,
            "detail": "libfuse.so.2" if has_fuse2 else "",
        },
        "appimage_tools": {
            "installed": has_7z,
            "detail": "7z / unsquashfs" if has_7z else "",
        },
    }


def install_component_on_demand(
    component: str,
    log_cb: Optional[LogCallback] = None,
) -> Tuple[bool, str]:
    """Install an optional system dependency via pkexec + native package manager."""
    if not shutil.which("pkexec"):
        return False, "pkexec is not available on this system."

    distro_family, pretty = detect_distro()
    cmd = get_install_command(component, distro_family)
    if not cmd:
        return False, f"No automatic package mapping for '{component}' on {pretty}."

    if log_cb:
        log_cb(f"$ {' '.join(cmd)}")

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
    except Exception as exc:
        return False, str(exc)

    output = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    if log_cb and output:
        for line in output.splitlines()[-15:]:
            log_cb(line)

    if proc.returncode == 0:
        return True, "OK"
    if proc.returncode in (126, 127):
        return False, "Authentication canceled or denied."
    return False, output.splitlines()[-1] if output else f"Exit code {proc.returncode}"


def collect_system_info() -> str:
    """Gather anonymized environment details for the Bug Report form."""
    _fam, pretty = detect_distro()
    deps = get_dependency_status()
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "unknown")
    session = os.environ.get("XDG_SESSION_TYPE", "unknown")

    gtk_ver = "unknown"
    adw_ver = "unknown"
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gtk

        gtk_ver = f"{Gtk.get_major_version()}.{Gtk.get_minor_version()}.{Gtk.get_micro_version()}"
        adw_ver = f"{Adw.get_major_version()}.{Adw.get_minor_version()}.{Adw.get_micro_version()}"
    except Exception:
        pass

    wine_info = deps["wine"]["detail"] if deps["wine"]["installed"] else "not installed"
    fuse_info = "available" if deps["fuse2"]["installed"] else "missing"
    tools_info = "available" if deps["appimage_tools"]["installed"] else "missing"

    return "\n".join([
        f"- App: {APP_NAME} {__version__}",
        f"- OS: {pretty} ({platform.machine()})",
        f"- Desktop: {desktop} ({session})",
        f"- Python: {platform.python_version()} | GTK {gtk_ver} | Libadwaita {adw_ver}",
        f"- Wine: {wine_info}",
        f"- FUSE2: {fuse_info} | AppImage tools: {tools_info}",
    ])
