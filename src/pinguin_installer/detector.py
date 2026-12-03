"""Smart package analyzer for Linux archives and AppImages."""

from __future__ import annotations

import configparser
import ctypes.util
import io
import json
import os
import posixpath
import re
import shutil
import struct
import subprocess
import tarfile
import tempfile
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Set, Tuple

from .models import (
    DetectedApp,
    ExecutableCandidate,
    IconCandidate,
    InstallPaths,
    PackageKind,
)
from .registry import Registry

try:
    from PIL import Image
except Exception:  # pragma: no cover - Pillow is optional at runtime
    Image = None  # type: ignore[assignment]

try:
    from compression import zstd as _stdlib_zstd  # Python 3.14+
except Exception:  # pragma: no cover
    _stdlib_zstd = None


SUPPORTED_SUFFIXES: Tuple[Tuple[str, PackageKind], ...] = (
    (".tar.gz", PackageKind.TAR_GZ),
    (".tgz", PackageKind.TAR_GZ),
    (".tar.xz", PackageKind.TAR_XZ),
    (".txz", PackageKind.TAR_XZ),
    (".tar.bz2", PackageKind.TAR_BZ2),
    (".tbz2", PackageKind.TAR_BZ2),
    (".tar.zst", PackageKind.TAR_ZST),
    (".tzst", PackageKind.TAR_ZST),
    (".zip", PackageKind.ZIP),
    (".appimage", PackageKind.APPIMAGE),
    (".deb", PackageKind.DEB),
    (".exe", PackageKind.EXE),
)

VALID_MAIN_CATEGORIES = (
    "Development",
    "Utility",
    "Graphics",
    "Network",
    "AudioVideo",
    "Office",
    "Game",
    "System",
)

IGNORED_EXEC_NAMES = {
    "chrome-sandbox",
    "chrome_crashpad_handler",
    "crashpad_handler",
    "xdg-open",
    "xdg-mime",
    "uninstall",
    "uninstall.sh",
    "update",
    "nacl_helper",
    "nacl_helper_bootstrap",
    "libffmpeg.so",
    "fsnotifier",
    "inspect.sh",
    "format.sh",
    "restarter",
    "ltedit.sh",
    "profiler.sh",
    "game-tools.sh",
    "lldb",
    "version",
    "license",
    "copying",
    "readme",
    "changelog",
    "authors",
}

IGNORED_EXEC_SUFFIXES = (
    ".so",
    ".pak",
    ".dat",
    ".bin",
    ".json",
    ".txt",
    ".md",
    ".html",
    ".css",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".asar",
    ".png",
    ".svg",
    ".jpg",
    ".jpeg",
    ".ico",
    ".icns",
    ".desktop",
    ".xml",
    ".yml",
    ".yaml",
    ".map",
    ".wasm",
    ".node",
)


class UnsafeArchiveError(ValueError):
    """Raised when an archive contains path traversal or unsafe member paths."""


class UnsupportedPackageError(ValueError):
    """Raised when a file does not match any supported package format."""


@dataclass
class _MemberEntry:
    """Normalized in-memory description of a file inside an archive."""

    raw_name: str
    norm_path: str
    is_dir: bool
    is_symlink: bool
    is_executable: bool
    size: int = 0


def detect_package_kind(path: Path) -> PackageKind:
    """Determine package format from file extension."""
    lower_name = path.name.lower()
    for suffix, kind in SUPPORTED_SUFFIXES:
        if lower_name.endswith(suffix):
            return kind
    raise UnsupportedPackageError(f"Unsupported package format: {path.name}")


def is_supported_package(path: Path) -> bool:
    """Return True if path has a supported archive or AppImage suffix."""
    try:
        detect_package_kind(path)
        return True
    except UnsupportedPackageError:
        return False


def validate_member_path(raw_path: str) -> str:
    """Validate and normalize an archive member path, rejecting traversal."""
    if not raw_path or "\x00" in raw_path:
        raise UnsafeArchiveError(f"Invalid archive member path: {raw_path!r}")

    normalized_slashes = raw_path.replace("\\", "/")
    if normalized_slashes.startswith("/"):
        raise UnsafeArchiveError(f"Absolute archive member path rejected: {raw_path}")

    # Strip leading "./" segments safely
    trimmed = normalized_slashes
    while trimmed.startswith("./"):
        trimmed = trimmed[2:]
    if not trimmed or trimmed == ".":
        return ""

    parts = [p for p in trimmed.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise UnsafeArchiveError(f"Path traversal in archive rejected: {raw_path}")

    clean = posixpath.normpath("/".join(parts))
    if clean == "." or clean.startswith("../") or clean.startswith("/"):
        raise UnsafeArchiveError(f"Unsafe archive member path rejected: {raw_path}")
    return clean


def slugify_app_id(name: str) -> str:
    """Convert an application display name into a clean lowercase Linux ID."""
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", name.strip().lower()).strip("-")
    return cleaned or "linux-app"


def clean_app_name(raw: str) -> str:
    """Strip common archive version and architecture suffixes from a name."""
    stem = raw.strip()
    for suffix, _ in SUPPORTED_SUFFIXES:
        if stem.lower().endswith(suffix):
            stem = stem[: -len(suffix)]
            break

    # Remove trailing arch/os/version tokens like -x64, -linux-x86_64, -1.2.3
    patterns = [
        r"[-_ ]+(?:linux|x86_64|x64|amd64|arm64|aarch64|x86|portable|bin|release)+$",
        r"[-_ ]+v?\d+(?:\.\d+)+(?:[-_.][a-zA-Z0-9]+)*$",
    ]
    prev = None
    while prev != stem:
        prev = stem
        for pat in patterns:
            updated = re.sub(pat, "", stem, flags=re.IGNORECASE).strip(" -_")
            if updated:
                stem = updated
    stem = re.sub(r"[_]+", " ", stem).strip()
    return stem or raw.strip()


def extract_version_from_name(raw: str) -> str:
    """Extract semantic version from a filename or folder name if present."""
    stem = raw.strip()
    for suffix, _ in SUPPORTED_SUFFIXES:
        if stem.lower().endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    match = re.search(
        r"(?:^|[-_ ])v?(\d+\.\d+(?:\.\d+)?(?:[-._](?:alpha|beta|rc|dev)\d*)?)(?=$|[-_ ])",
        stem,
        flags=re.IGNORECASE,
    )
    return match.group(1) if match else ""


def check_fuse2_available() -> bool:
    """Check whether libfuse.so.2 is available for Type 2 AppImages."""
    if ctypes.util.find_library("fuse"):
        return True
    ldconfig = shutil.which("ldconfig")
    if ldconfig:
        try:
            proc = subprocess.run(
                [ldconfig, "-p"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if "libfuse.so.2" in proc.stdout:
                return True
        except Exception:
            pass
    for candidate in ("/lib64/libfuse.so.2", "/usr/lib64/libfuse.so.2", "/usr/lib/x86_64-linux-gnu/libfuse.so.2"):
        if os.path.exists(candidate):
            return True
    return False


def parse_appimage_squashfs_offset(path: Path) -> Optional[int]:
    """Compute Type 2 AppImage SquashFS offset from ELF64/ELF32 section headers."""
    with path.open("rb") as handle:
        head = handle.read(64)
        if len(head) < 52 or head[:4] != b"\x7fELF":
            return None

        ei_class = head[4]
        ei_data = head[5]
        endian = "<" if ei_data == 1 else ">" if ei_data == 2 else ""
        if not endian:
            return None

        if ei_class == 2:  # ELF64
            e_shoff = struct.unpack(endian + "Q", head[40:48])[0]
            e_shentsize, e_shnum = struct.unpack(endian + "HH", head[58:62])
        elif ei_class == 1:  # ELF32
            e_shoff = struct.unpack(endian + "I", head[32:36])[0]
            e_shentsize, e_shnum = struct.unpack(endian + "HH", head[46:50])
        else:
            return None

        if e_shoff == 0 or e_shnum == 0:
            return None

        offset = e_shoff + (e_shentsize * e_shnum)
        handle.seek(offset)
        magic = handle.read(4)
        if magic == b"hsqs":
            return offset

        # Some AppImages align or pad slightly; scan near ELF end
        handle.seek(max(0, offset - 16))
        window = handle.read(4096)
        idx = window.find(b"hsqs")
        if idx != -1:
            return max(0, offset - 16) + idx
    return None


def _read_png_dimensions(data: bytes) -> Tuple[int, int]:
    """Read PNG width/height from IHDR header or Pillow."""
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        try:
            w, h = struct.unpack(">II", data[16:24])
            return int(w), int(h)
        except Exception:
            pass
    if Image is not None:
        try:
            with Image.open(io.BytesIO(data)) as img:
                return int(img.width), int(img.height)
        except Exception:
            pass
    return 0, 0


def _score_icon(rel_path: str, ext: str, data: bytes, width: int, height: int, app_slug: str) -> int:
    """Rank icon candidates; higher is better."""
    lower = rel_path.lower()
    if "node_modules/" in lower or "/test/" in lower or "/tests/" in lower:
        return -1000
    if ext == "png" and width > 0 and (width < 32 or height < 32):
        return -500

    score = 0
    base = posixpath.basename(lower)
    if base in (".diricon", f"{app_slug}.svg", f"{app_slug}.png"):
        score += 120
    if app_slug and app_slug in base:
        score += 50
    if ext == "svg":
        score += 90
    elif ext == "png":
        if width == height and width >= 128:
            score += 80
        elif width >= 64:
            score += 55
        else:
            score += 20
        if width >= 512:
            score += 15

    if "/resources/linux/" in f"/{lower}":
        score += 75
    if "/hicolor/" in lower or "/icons/" in lower or "/pixmaps/" in lower:
        score += 45
    if "scalable" in lower or "512x512" in lower or "256x256" in lower:
        score += 25
    if lower.count("/") <= 1:
        score += 40
    if "tray" in base or "symbolic" in base or "favicon" in base:
        score -= 40
    # Penalize deep paths slightly
    score -= min(lower.count("/") * 3, 25)
    return score


def _parse_desktop_text(text: str) -> dict:
    """Parse key metadata fields from a .desktop entry without interpolation errors."""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str  # preserve case
    try:
        parser.read_string(text)
    except Exception:
        return {}
    if "Desktop Entry" not in parser:
        return {}
    sec = parser["Desktop Entry"]
    cats_raw = sec.get("Categories", "")
    cats = [c.strip() for c in cats_raw.split(";") if c.strip()]
    return {
        "name": sec.get("Name", "").strip(),
        "comment": sec.get("Comment", "").strip(),
        "exec": sec.get("Exec", "").strip(),
        "icon": sec.get("Icon", "").strip(),
        "wm_class": sec.get("StartupWMClass", "").strip(),
        "categories": cats,
        "version": sec.get("X-AppImage-Version", "").strip(),
    }


def _pick_main_category(categories: Iterable[str], comment: str = "", name: str = "") -> str:
    """Choose one primary desktop category from parsed metadata or hints."""
    for cat in categories:
        if cat in VALID_MAIN_CATEGORIES:
            return cat
    joined = f"{' '.join(categories)} {comment} {name}".lower()
    if any(k in joined for k in ("ide", "code", "editor", "dev", "studio", "git", "sdk")):
        return "Development"
    if any(k in joined for k in ("browser", "mail", "chat", "network", "ftp", "ssh")):
        return "Network"
    if any(k in joined for k in ("image", "photo", "paint", "draw", "blender", "gimp", "svg")):
        return "Graphics"
    if any(k in joined for k in ("audio", "video", "music", "player", "obs", "media")):
        return "AudioVideo"
    if any(k in joined for k in ("game", "steam", "emulator")):
        return "Game"
    if any(k in joined for k in ("office", "pdf", "writer", "calc", "note", "markdown")):
        return "Office"
    return "Utility"


def _score_executable(rel_path: str, is_exec_bit: bool, app_slug: str, top_name_slug: str) -> Optional[ExecutableCandidate]:
    """Return an ExecutableCandidate if rel_path looks runnable, else None."""
    lower = rel_path.lower()
    base = posixpath.basename(rel_path)
    base_lower = base.lower()

    if base_lower in IGNORED_EXEC_NAMES:
        return None
    if any(lower.endswith(suf) for suf in IGNORED_EXEC_SUFFIXES) or ".so." in base_lower:
        return None
    if any(seg in lower for seg in (
        "node_modules/", "/locales/", "/resources/app/", "/lib/", "/lib64/",
        "jbr/bin/", "jre/bin/", "jdk/bin/", "runtime/bin/",
    )):
        # Allow resources/app/bin only if explicitly needed, generally skip internal libs
        if not lower.startswith("bin/"):
            return None

    depth = rel_path.count("/")
    is_cli_wrapper = lower.startswith("bin/") or lower.startswith("usr/bin/")

    if not is_exec_bit and not is_cli_wrapper and depth > 1:
        return None
    if not is_exec_bit and "." in base and not base_lower.endswith((".sh", ".py", ".appimage")):
        return None

    score = 0
    if is_exec_bit:
        score += 60
    if depth == 0:
        score += 70
    elif depth == 1:
        score += 30
    else:
        score -= depth * 10

    base_slug = slugify_app_id(posixpath.splitext(base)[0])
    if app_slug and base_slug == app_slug:
        score += 80
    elif top_name_slug and base_slug == top_name_slug:
        score += 65
    elif app_slug and app_slug in base_slug:
        score += 35

    if is_cli_wrapper:
        # Prefer actual GUI binary at root over bin/ CLI wrapper for Desktop Exec
        score -= 25
    if base_lower.endswith(".sh") and depth > 0:
        score -= 10
    if "helper" in base_lower or "crash" in base_lower or "sandbox" in base_lower:
        score -= 100

    return ExecutableCandidate(
        rel_path=rel_path,
        label=rel_path,
        is_cli_wrapper=is_cli_wrapper,
        score=score,
    )


def open_tar_stream(fileobj: io.BufferedIOBase | io.RawIOBase, tar_name: str) -> Tuple[tarfile.TarFile, Optional[object]]:
    """Open a possibly-compressed tar stream (tar, gz, xz, bz2, zst) from a seekable fileobj."""
    lower = tar_name.lower()
    if lower.endswith((".tar.gz", ".tgz")):
        return tarfile.open(fileobj=fileobj, mode="r:gz"), None
    if lower.endswith((".tar.xz", ".txz")):
        return tarfile.open(fileobj=fileobj, mode="r:xz"), None
    if lower.endswith((".tar.bz2", ".tbz2")):
        return tarfile.open(fileobj=fileobj, mode="r:bz2"), None
    if lower.endswith((".tar.zst", ".tzst")):
        if _stdlib_zstd is not None:
            zf = _stdlib_zstd.open(fileobj, "rb")
            return tarfile.open(fileobj=zf, mode="r:"), zf
        raise RuntimeError("No zstd decompression backend available for embedded tar stream.")
    if lower.endswith(".tar"):
        return tarfile.open(fileobj=fileobj, mode="r:"), None
    raise UnsupportedPackageError(f"Unsupported embedded tar format: {tar_name}")


class _BoundedFileSlice(io.RawIOBase):
    """Read-only, seekable view over a byte range within an open binary file."""

    def __init__(self, base: io.BufferedReader, start: int, size: int) -> None:
        super().__init__()
        self._base = base
        self._start = start
        self._size = size
        self._pos = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            target = offset
        elif whence == io.SEEK_CUR:
            target = self._pos + offset
        elif whence == io.SEEK_END:
            target = self._size + offset
        else:
            raise ValueError(f"Invalid whence: {whence}")
        self._pos = max(0, min(self._size, target))
        return self._pos

    def read(self, size: int = -1) -> bytes:
        remaining = self._size - self._pos
        if remaining <= 0:
            return b""
        to_read = remaining if size is None or size < 0 else min(size, remaining)
        self._base.seek(self._start + self._pos)
        chunk = self._base.read(to_read)
        self._pos += len(chunk)
        return chunk

    def readinto(self, b: bytearray | memoryview) -> int:
        data = self.read(len(b))
        n = len(data)
        b[:n] = data
        return n


@contextmanager
def iter_deb_ar_members(deb_path: Path) -> Iterator[Tuple[str, int, io.BufferedReader]]:
    """Yield (member_name, size, buffered_slice) for each member of an ar (.deb) archive."""
    with deb_path.open("rb") as raw:
        magic = raw.read(8)
        if magic != b"!<arch>\n":
            raise UnsupportedPackageError(f"Invalid .deb ar header: {deb_path.name}")

        def _gen() -> Iterator[Tuple[str, int, io.BufferedReader]]:
            while True:
                hdr = raw.read(60)
                if not hdr:
                    break
                if len(hdr) < 60 or hdr[58:60] != b"`\n":
                    raise UnsupportedPackageError(f"Corrupt .deb ar member header in {deb_path.name}")
                raw_name = hdr[0:16].decode("ascii", errors="replace").rstrip(" ")
                size = int(hdr[48:58].decode("ascii", errors="strict").strip())
                data_start = raw.tell()

                # Handle BSD extended filenames (#1/<len>) if ever encountered
                name = raw_name.rstrip("/")
                payload_start = data_start
                payload_size = size
                if raw_name.startswith("#1/"):
                    ext_len = int(raw_name[3:])
                    name = raw.read(ext_len).decode("utf-8", errors="replace").rstrip("\x00/")
                    payload_start = data_start + ext_len
                    payload_size = max(0, size - ext_len)

                slice_reader = io.BufferedReader(_BoundedFileSlice(raw, payload_start, payload_size))
                yield name, payload_size, slice_reader

                next_offset = data_start + size + (size % 2)
                raw.seek(next_offset)

        yield _gen()


def _open_tar_reader(archive_path: Path, kind: PackageKind) -> Tuple[tarfile.TarFile, Optional[object]]:
    """Open a tar archive safely across gz, xz, bz2, and zst."""
    if kind == PackageKind.TAR_GZ:
        return tarfile.open(archive_path, "r:gz"), None
    if kind == PackageKind.TAR_XZ:
        return tarfile.open(archive_path, "r:xz"), None
    if kind == PackageKind.TAR_BZ2:
        return tarfile.open(archive_path, "r:bz2"), None
    if kind == PackageKind.TAR_ZST:
        if _stdlib_zstd is not None:
            zf = _stdlib_zstd.open(archive_path, "rb")
            return tarfile.open(fileobj=zf, mode="r:"), zf
        # Fallback to bsdtar subprocess stream if Python < 3.14
        bsdtar = shutil.which("bsdtar")
        if bsdtar:
            proc = subprocess.Popen(
                [bsdtar, "-cf", "-", f"@{archive_path}"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            assert proc.stdout is not None
            return tarfile.open(fileobj=proc.stdout, mode="r|*"), proc
        raise RuntimeError("No zstd decompression backend available.")
    raise UnsupportedPackageError(f"Not a tar archive: {archive_path}")


def _inspect_archive_members(
    archive_path: Path,
    kind: PackageKind,
) -> Tuple[List[_MemberEntry], Dict[str, bytes]]:
    """Read archive member list and selected metadata/icon file bytes safely."""
    entries: List[_MemberEntry] = []
    wanted_bytes: Dict[str, bytes] = {}

    def _is_interesting_file(norm_path: str) -> bool:
        lower = norm_path.lower()
        base = posixpath.basename(lower)
        if "node_modules/" in lower:
            return False
        if lower.endswith(".desktop"):
            return True
        if base in ("version", "package.json", "product.json") and lower.count("/") <= 3:
            return True
        if lower.endswith((".png", ".svg")) and (
            base == ".diricon"
            or lower.count("/") <= 3
            or "/linux/" in lower
            or "/icons/" in lower
            or "/pixmaps/" in lower
        ):
            return True
        return False

    if kind == PackageKind.ZIP:
        with zipfile.ZipFile(archive_path, "r") as zf:
            for info in zf.infolist():
                clean = validate_member_path(info.filename)
                if not clean:
                    continue
                is_dir = info.is_dir()
                unix_mode = (info.external_attr >> 16) & 0o170000
                is_symlink = unix_mode == 0o120000
                perm = (info.external_attr >> 16) & 0o777
                is_exec = bool(perm & 0o111) and not is_dir and not is_symlink
                entries.append(
                    _MemberEntry(
                        raw_name=info.filename,
                        norm_path=clean,
                        is_dir=is_dir,
                        is_symlink=is_symlink,
                        is_executable=is_exec,
                        size=info.file_size,
                    )
                )
                if not is_dir and not is_symlink and info.file_size <= 5 * 1024 * 1024 and _is_interesting_file(clean):
                    wanted_bytes[clean] = zf.read(info.filename)
        return entries, wanted_bytes

    tf, extra_handle = _open_tar_reader(archive_path, kind)
    try:
        for member in tf:
            clean = validate_member_path(member.name)
            if not clean:
                continue
            is_dir = member.isdir()
            is_symlink = member.issym() or member.islnk()
            is_exec = member.isfile() and bool(member.mode & 0o111)
            entries.append(
                _MemberEntry(
                    raw_name=member.name,
                    norm_path=clean,
                    is_dir=is_dir,
                    is_symlink=is_symlink,
                    is_executable=is_exec,
                    size=member.size,
                )
            )
            if member.isfile() and member.size <= 5 * 1024 * 1024 and _is_interesting_file(clean):
                fobj = tf.extractfile(member)
                if fobj is not None:
                    wanted_bytes[clean] = fobj.read()
    finally:
        tf.close()
        if extra_handle is not None:
            if hasattr(extra_handle, "close"):
                extra_handle.close()  # type: ignore[union-attr]
            elif hasattr(extra_handle, "wait"):
                extra_handle.wait()  # type: ignore[union-attr]

    return entries, wanted_bytes


def _detect_strip_top_dir(entries: List[_MemberEntry]) -> Optional[str]:
    """Return single common top-level directory name if all files live inside it."""
    top_segments = {e.norm_path.split("/", 1)[0] for e in entries if e.norm_path}
    if len(top_segments) != 1:
        return None
    top = next(iter(top_segments))
    # Ensure there are nested entries under top (not just a single file)
    if any("/" in e.norm_path for e in entries):
        return top
    return None


def _strip_prefix(norm_path: str, top_dir: Optional[str]) -> str:
    if top_dir and norm_path.startswith(top_dir + "/"):
        return norm_path[len(top_dir) + 1 :]
    if top_dir and norm_path == top_dir:
        return ""
    return norm_path


def _analyze_archive(
    archive_path: Path,
    kind: PackageKind,
    paths: InstallPaths,
    registry: Registry,
) -> DetectedApp:
    entries, files_bytes = _inspect_archive_members(archive_path, kind)
    strip_top_dir = _detect_strip_top_dir(entries)

    # Normalize paths relative to the extracted root (after stripping top_dir)
    rel_bytes: Dict[str, bytes] = {}
    for p, data in files_bytes.items():
        rel = _strip_prefix(p, strip_top_dir)
        if rel:
            rel_bytes[rel] = data

    # Base name/version from archive filename & top-level directory
    fallback_raw = strip_top_dir or archive_path.name
    name = clean_app_name(fallback_raw)
    version = extract_version_from_name(archive_path.name) or extract_version_from_name(strip_top_dir or "")
    comment = ""
    categories: List[str] = []
    startup_wm_class = ""
    url_protocol = ""
    app_id = ""
    desktop_exec_hint = ""
    desktop_icon_hint = ""

    # 1. Check Electron/VS Code product.json & package.json (non-node_modules)
    product_json = None
    for cand in ("resources/app/product.json", "product.json"):
        if cand in rel_bytes:
            try:
                product_json = json.loads(rel_bytes[cand].decode("utf-8"))
                break
            except Exception:
                pass

    package_json = None
    for cand in ("resources/app/package.json", "package.json"):
        if cand in rel_bytes:
            try:
                package_json = json.loads(rel_bytes[cand].decode("utf-8"))
                break
            except Exception:
                pass

    if isinstance(package_json, dict):
        pkg_name = package_json.get("productName") or package_json.get("name")
        if pkg_name and isinstance(pkg_name, str):
            name = pkg_name.strip()
        if package_json.get("description") and isinstance(package_json["description"], str):
            comment = package_json["description"].strip()
        if package_json.get("version") and isinstance(package_json["version"], str):
            version = package_json["version"].strip()

    if isinstance(product_json, dict):
        prod_name = product_json.get("nameLong") or product_json.get("nameShort")
        if prod_name and isinstance(prod_name, str):
            name = prod_name.strip()
            startup_wm_class = prod_name.strip()
        if product_json.get("ideVersion"):
            version = str(product_json["ideVersion"]).strip()
        if product_json.get("applicationName"):
            app_id = slugify_app_id(str(product_json["applicationName"]))
        if product_json.get("urlProtocol"):
            url_protocol = str(product_json["urlProtocol"]).strip()
        if not comment:
            comment = "Agentic Development Platform" if "antigravity" in name.lower() else ""
        if not categories:
            categories = ["Development", "IDE"]

    # 2. Check top-level `version` file if still missing or overridden by app
    if "version" in rel_bytes:
        try:
            ver_text = rel_bytes["version"].decode("utf-8", errors="ignore").strip()
            if ver_text and len(ver_text.splitlines()[0]) <= 40:
                version = ver_text.splitlines()[0].strip()
        except Exception:
            pass

    # 3. Check embedded .desktop files
    desktop_files = [p for p in rel_bytes if p.lower().endswith(".desktop")]
    desktop_files.sort(key=lambda p: p.count("/"))
    for df in desktop_files:
        parsed = _parse_desktop_text(rel_bytes[df].decode("utf-8", errors="ignore"))
        if parsed.get("name"):
            name = parsed["name"]
        if parsed.get("comment") and not comment:
            comment = parsed["comment"]
        if parsed.get("categories"):
            categories = parsed["categories"]
        if parsed.get("wm_class") and not startup_wm_class:
            startup_wm_class = parsed["wm_class"]
        if parsed.get("exec"):
            desktop_exec_hint = parsed["exec"].split()[0].strip("\"'")
        if parsed.get("icon"):
            desktop_icon_hint = parsed["icon"]
        if parsed.get("version") and not version:
            version = parsed["version"]
        break

    if not app_id:
        app_id = slugify_app_id(name)
    if not startup_wm_class:
        startup_wm_class = name

    main_cat = _pick_main_category(categories, comment, name)
    if not categories:
        categories = [main_cat]

    # 4. Rank executable candidates
    top_slug = slugify_app_id(clean_app_name(strip_top_dir)) if strip_top_dir else ""
    exec_candidates: List[ExecutableCandidate] = []
    for entry in entries:
        if entry.is_dir or entry.is_symlink:
            continue
        rel = _strip_prefix(entry.norm_path, strip_top_dir)
        if not rel:
            continue
        cand = _score_executable(rel, entry.is_executable, app_id, top_slug)
        if cand is not None:
            if desktop_exec_hint and posixpath.basename(rel) == posixpath.basename(desktop_exec_hint):
                cand.score += 90
            exec_candidates.append(cand)

    exec_candidates.sort(key=lambda c: (-c.score, c.rel_path.count("/"), c.rel_path))
    gui_execs = [c for c in exec_candidates if not c.is_cli_wrapper]
    cli_execs = [c for c in exec_candidates if c.is_cli_wrapper]
    selected_exec = (
        gui_execs[0].rel_path
        if gui_execs
        else (exec_candidates[0].rel_path if exec_candidates else "")
    )
    cli_exec = cli_execs[0].rel_path if cli_execs else ""

    # 5. Rank icon candidates
    icon_candidates: List[IconCandidate] = []
    for rel, data in rel_bytes.items():
        lower = rel.lower()
        if not lower.endswith((".png", ".svg")):
            continue
        ext = "svg" if lower.endswith(".svg") else "png"
        w, h = _read_png_dimensions(data) if ext == "png" else (0, 0)
        score = _score_icon(rel, ext, data, w, h, app_id)
        if desktop_icon_hint and desktop_icon_hint.lower() in posixpath.basename(lower):
            score += 40
        if score <= -200:
            continue
        dim_label = f" ({w}×{h})" if w and h else (" (SVG)" if ext == "svg" else "")
        icon_candidates.append(
            IconCandidate(
                source_path=rel,
                label=f"{rel}{dim_label}",
                extension=ext,
                data=data,
                width=w,
                height=h,
                score=score,
            )
        )

    icon_candidates.sort(key=lambda i: (-i.score, -i.width, i.source_path))
    icon_candidates = icon_candidates[:8]

    existing = registry.find_existing(app_id, name, paths.applications_dir)

    return DetectedApp(
        source_path=archive_path,
        package_kind=kind,
        name=name,
        app_id=app_id,
        version=version,
        comment=comment,
        categories=[main_cat],
        startup_wm_class=startup_wm_class,
        url_protocol=url_protocol,
        strip_top_dir=strip_top_dir,
        executables=exec_candidates[:12],
        selected_executable=selected_exec,
        cli_executable=cli_exec,
        icons=icon_candidates,
        selected_icon_index=0,
        has_fuse2=True,
        existing_record=existing,
    )


def _extract_appimage_metadata_files(appimage_path: Path, tmp_dir: Path) -> Dict[str, bytes]:
    """Inspect SquashFS metadata inside an AppImage without executing it."""
    collected: Dict[str, bytes] = {}
    offset = parse_appimage_squashfs_offset(appimage_path)

    unsquashfs = shutil.which("unsquashfs")
    seven_z = shutil.which("7z") or shutil.which("7zz")

    # Prefer unsquashfs with exact SquashFS offset
    if unsquashfs and offset is not None:
        try:
            list_proc = subprocess.run(
                [unsquashfs, "-l", "-o", str(offset), str(appimage_path)],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if list_proc.returncode == 0:
                targets: List[str] = []
                for line in list_proc.stdout.splitlines():
                    line = line.strip()
                    if not line.startswith("squashfs-root/"):
                        continue
                    rel = line[len("squashfs-root/") :]
                    if not rel or "/" in rel and not rel.startswith("usr/share/icons"):
                        if not rel.endswith(".desktop"):
                            continue
                    if (
                        rel.endswith(".desktop")
                        or rel == ".DirIcon"
                        or rel.endswith((".png", ".svg"))
                    ):
                        targets.append(rel)
                if targets:
                    subprocess.run(
                        [unsquashfs, "-f", "-o", str(offset), "-d", str(tmp_dir), str(appimage_path), *targets[:25]],
                        capture_output=True,
                        timeout=20,
                        check=False,
                    )
        except Exception:
            pass

    # Fallback: 7z can read SquashFS images (either directly or at offset? 7z handles AppImage ELF+SquashFS or sliced SquashFS)
    if not any(tmp_dir.rglob("*")) and seven_z:
        target_image = appimage_path
        sliced_sqfs = None
        if offset is not None:
            # Feed only the SquashFS payload or inspect directly
            sliced_sqfs = tmp_dir / "_payload.sqfs"
            with appimage_path.open("rb") as src, sliced_sqfs.open("wb") as dst:
                src.seek(offset)
                shutil.copyfileobj(src, dst, length=1024 * 1024)
            target_image = sliced_sqfs

        extract_dir = tmp_dir / "extracted"
        extract_dir.mkdir(exist_ok=True)
        try:
            subprocess.run(
                [
                    seven_z,
                    "x",
                    f"-o{extract_dir}",
                    "-y",
                    str(target_image),
                    "*.desktop",
                    ".DirIcon",
                    "*.png",
                    "*.svg",
                    "usr/share/icons/*",
                ],
                capture_output=True,
                timeout=20,
                check=False,
            )
            tmp_dir = extract_dir
        except Exception:
            pass
        finally:
            if sliced_sqfs and sliced_sqfs.exists():
                sliced_sqfs.unlink(missing_ok=True)

    for root, _, filenames in os.walk(tmp_dir):
        for fname in filenames:
            fpath = Path(root) / fname
            if fpath.is_symlink():
                # Follow symlink inside extracted metadata only if it stays in tmp_dir
                try:
                    resolved = fpath.resolve()
                    resolved.relative_to(tmp_dir.resolve())
                except Exception:
                    continue
                if not resolved.is_file():
                    continue
                read_path = resolved
            elif fpath.is_file():
                read_path = fpath
            else:
                continue

            if read_path.stat().st_size > 5 * 1024 * 1024:
                continue
            rel = fpath.relative_to(tmp_dir).as_posix()
            if rel.endswith(".desktop") or fname == ".DirIcon" or rel.lower().endswith((".png", ".svg")):
                collected[rel] = read_path.read_bytes()

    return collected


def _analyze_appimage(
    appimage_path: Path,
    paths: InstallPaths,
    registry: Registry,
) -> DetectedApp:
    name = clean_app_name(appimage_path.name)
    version = extract_version_from_name(appimage_path.name)
    comment = ""
    categories: List[str] = []
    startup_wm_class = ""
    desktop_icon_hint = ""
    warnings: List[str] = []

    has_fuse2 = check_fuse2_available()
    if not has_fuse2:
        warnings.append("libfuse.so.2 not found")

    with tempfile.TemporaryDirectory(prefix="pinguin-appimage-meta-") as tmp:
        meta_files = _extract_appimage_metadata_files(appimage_path, Path(tmp))

    desktop_files = sorted([p for p in meta_files if p.lower().endswith(".desktop")], key=lambda p: p.count("/"))
    for df in desktop_files:
        parsed = _parse_desktop_text(meta_files[df].decode("utf-8", errors="ignore"))
        if parsed.get("name"):
            name = parsed["name"]
        if parsed.get("comment"):
            comment = parsed["comment"]
        if parsed.get("categories"):
            categories = parsed["categories"]
        if parsed.get("wm_class"):
            startup_wm_class = parsed["wm_class"]
        if parsed.get("icon"):
            desktop_icon_hint = parsed["icon"]
        if parsed.get("version") and not version:
            version = parsed["version"]
        break

    app_id = slugify_app_id(name)
    if not startup_wm_class:
        startup_wm_class = name

    main_cat = _pick_main_category(categories, comment, name)

    icon_candidates: List[IconCandidate] = []
    for rel, data in meta_files.items():
        lower = rel.lower()
        if lower.endswith(".desktop"):
            continue
        is_svg = data.lstrip()[:200].lower().find(b"<svg") != -1 or lower.endswith(".svg")
        is_png = data[:8] == b"\x89PNG\r\n\x1a\n"
        if not is_svg and not is_png:
            continue
        ext = "svg" if is_svg else "png"
        w, h = _read_png_dimensions(data) if ext == "png" else (0, 0)
        score = _score_icon(rel, ext, data, w, h, app_id)
        if desktop_icon_hint and desktop_icon_hint.lower() in posixpath.basename(lower):
            score += 40
        if score <= -200:
            continue
        dim_label = f" ({w}×{h})" if w and h else (" (SVG)" if ext == "svg" else "")
        icon_candidates.append(
            IconCandidate(
                source_path=rel,
                label=f"{rel}{dim_label}",
                extension=ext,
                data=data,
                width=w,
                height=h,
                score=score,
            )
        )

    icon_candidates.sort(key=lambda i: (-i.score, -i.width, i.source_path))
    icon_candidates = icon_candidates[:8]

    existing = registry.find_existing(app_id, name, paths.applications_dir)

    return DetectedApp(
        source_path=appimage_path,
        package_kind=PackageKind.APPIMAGE,
        name=name,
        app_id=app_id,
        version=version,
        comment=comment,
        categories=[main_cat],
        startup_wm_class=startup_wm_class,
        url_protocol="",
        strip_top_dir=None,
        executables=[],
        selected_executable=appimage_path.name,
        cli_executable="",
        icons=icon_candidates,
        selected_icon_index=0,
        has_fuse2=has_fuse2,
        existing_record=existing,
        warnings=warnings,
    )


def _parse_deb_control(text: str) -> dict:
    """Parse Debian control file fields into a dictionary."""
    fields: Dict[str, str] = {}
    current_key: Optional[str] = None
    for line in text.splitlines():
        if not line.strip():
            continue
        if line[0] in (" ", "\t") and current_key is not None:
            fields[current_key] = fields[current_key] + "\n" + line.strip()
        elif ":" in line:
            k, v = line.split(":", 1)
            current_key = k.strip()
            fields[current_key] = v.strip()
    return fields


def _resolve_deb_symlink(path: str, symlinks: Dict[str, str]) -> str:
    """Follow internal symlinks inside a .deb data.tar.* up to 5 hops."""
    cur = path.lstrip("/")
    for _ in range(5):
        target = symlinks.get(cur)
        if not target:
            break
        if target.startswith("/"):
            cur = posixpath.normpath(target.lstrip("/"))
        else:
            cur = posixpath.normpath(posixpath.join(posixpath.dirname(cur), target))
    return cur


def _check_elf_missing_libs(binary_bytes: bytes, bundled_so_names: Set[str]) -> List[str]:
    """Run ldd on an ELF binary and filter out libraries bundled inside the package."""
    if len(binary_bytes) < 4 or binary_bytes[:4] != b"\x7fELF":
        return []
    ldd_bin = shutil.which("ldd")
    if not ldd_bin:
        return []
    with tempfile.TemporaryDirectory(prefix="pinguin-ldd-") as tmp:
        bin_path = Path(tmp) / "target_bin"
        bin_path.write_bytes(binary_bytes)
        os.chmod(bin_path, 0o755)
        try:
            proc = subprocess.run(
                [ldd_bin, str(bin_path)],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
        except Exception:
            return []

    missing: Set[str] = set()
    for line in (proc.stdout + "\n" + proc.stderr).splitlines():
        if "=> not found" in line:
            lib = line.split("=>", 1)[0].strip()
            if lib and lib not in bundled_so_names:
                missing.add(lib)
    return sorted(missing)


def _analyze_deb(
    deb_path: Path,
    paths: InstallPaths,
    registry: Registry,
) -> DetectedApp:
    control_data: dict = {}
    entries: List[_MemberEntry] = []
    symlinks: Dict[str, str] = {}
    files_bytes: Dict[str, bytes] = {}
    bundled_so_names: Set[str] = set()
    has_bundled_libs = False

    with iter_deb_ar_members(deb_path) as members:
        for member_name, _size, stream in members:
            if member_name.startswith("control.tar"):
                tf, extra = open_tar_stream(stream, member_name)
                try:
                    for m in tf:
                        clean = validate_member_path(m.name)
                        if clean == "control" and m.isfile() and m.size <= 1024 * 1024:
                            fobj = tf.extractfile(m)
                            if fobj is not None:
                                control_data = _parse_deb_control(
                                    fobj.read().decode("utf-8", errors="ignore")
                                )
                finally:
                    tf.close()
                    if extra is not None and hasattr(extra, "close"):
                        extra.close()  # type: ignore[union-attr]

            elif member_name.startswith("data.tar"):
                tf, extra = open_tar_stream(stream, member_name)
                try:
                    for m in tf:
                        clean = validate_member_path(m.name)
                        if not clean:
                            continue
                        is_dir = m.isdir()
                        is_sym = m.issym() or m.islnk()
                        is_exec = m.isfile() and bool(m.mode & 0o111)
                        entries.append(
                            _MemberEntry(
                                raw_name=m.name,
                                norm_path=clean,
                                is_dir=is_dir,
                                is_symlink=is_sym,
                                is_executable=is_exec,
                                size=m.size,
                            )
                        )
                        base = posixpath.basename(clean)
                        lower = clean.lower()
                        if ".so" in base and (base.endswith(".so") or ".so." in base):
                            bundled_so_names.add(base)
                            if lower.startswith(("usr/lib", "lib")):
                                has_bundled_libs = True
                        if m.issym():
                            symlinks[clean] = m.linkname
                        elif m.isfile() and m.size <= 5 * 1024 * 1024:
                            if (
                                lower.endswith(".desktop")
                                or base in ("package.json", "product.json") and "node_modules/" not in lower and lower.count("/") <= 5
                                or (
                                    lower.endswith((".png", ".svg"))
                                    and "node_modules/" not in lower
                                    and (
                                        lower.startswith(("usr/share/icons/", "usr/share/pixmaps/"))
                                        or "/linux/" in lower
                                        or "/icons/" in lower
                                    )
                                )
                            ):
                                fobj = tf.extractfile(m)
                                if fobj is not None:
                                    files_bytes[clean] = fobj.read()
                finally:
                    tf.close()
                    if extra is not None and hasattr(extra, "close"):
                        extra.close()  # type: ignore[union-attr]

    # Parse metadata
    pkg_raw = control_data.get("Package", "").strip()
    name = pkg_raw.replace("-", " ").title() if pkg_raw else clean_app_name(deb_path.name)
    app_id = slugify_app_id(pkg_raw or name)
    version = control_data.get("Version", "").strip() or extract_version_from_name(deb_path.name)
    desc_raw = control_data.get("Description", "").strip()
    comment = desc_raw.splitlines()[0].strip() if desc_raw else ""
    deb_depends = [
        d.strip()
        for d in control_data.get("Depends", "").split(",")
        if d.strip()
    ]
    categories: List[str] = []
    startup_wm_class = ""
    url_protocol = ""
    desktop_exec_hint = ""
    desktop_icon_hint = ""

    # Check Electron/VS Code metadata inside opt/ or usr/lib/
    for rel, data in files_bytes.items():
        if rel.endswith("resources/app/package.json"):
            try:
                pj = json.loads(data.decode("utf-8"))
                if isinstance(pj.get("productName") or pj.get("name"), str):
                    name = str(pj.get("productName") or pj.get("name")).strip()
                if isinstance(pj.get("description"), str) and pj["description"].strip():
                    comment = pj["description"].strip()
            except Exception:
                pass
        elif rel.endswith("resources/app/product.json"):
            try:
                pr = json.loads(data.decode("utf-8"))
                if isinstance(pr.get("nameLong") or pr.get("nameShort"), str):
                    name = str(pr.get("nameLong") or pr.get("nameShort")).strip()
                    startup_wm_class = name
                if pr.get("ideVersion"):
                    version = str(pr["ideVersion"]).strip()
                if pr.get("applicationName"):
                    app_id = slugify_app_id(str(pr["applicationName"]))
                if pr.get("urlProtocol"):
                    url_protocol = str(pr["urlProtocol"]).strip()
            except Exception:
                pass

    # Check embedded .desktop files
    desktop_files = sorted(
        [p for p in files_bytes if p.lower().endswith(".desktop")],
        key=lambda p: (0 if p.startswith("usr/share/applications/") else 1, p.count("/")),
    )
    for df in desktop_files:
        parsed = _parse_desktop_text(files_bytes[df].decode("utf-8", errors="ignore"))
        if parsed.get("name"):
            name = parsed["name"]
        if parsed.get("comment") and not comment:
            comment = parsed["comment"]
        if parsed.get("categories"):
            categories = parsed["categories"]
        if parsed.get("wm_class") and not startup_wm_class:
            startup_wm_class = parsed["wm_class"]
        if parsed.get("exec"):
            desktop_exec_hint = parsed["exec"].split()[0].strip("\"'")
        if parsed.get("icon"):
            desktop_icon_hint = parsed["icon"]
        break

    if not startup_wm_class:
        startup_wm_class = name
    main_cat = _pick_main_category(categories, comment, name)

    # Resolve .desktop Exec= target (following internal Debian symlinks)
    resolved_exec_hint = ""
    if desktop_exec_hint:
        hint_clean = desktop_exec_hint.lstrip("/")
        resolved_exec_hint = _resolve_deb_symlink(hint_clean, symlinks)
        if resolved_exec_hint == hint_clean and not any(e.norm_path == hint_clean for e in entries):
            # Try common usr/bin/<cmd> -> symlink
            resolved_exec_hint = _resolve_deb_symlink(f"usr/bin/{posixpath.basename(hint_clean)}", symlinks)

    # Rank executables inside data.tar.*
    exec_candidates: List[ExecutableCandidate] = []
    entry_paths = {e.norm_path for e in entries if not e.is_dir and not e.is_symlink}
    if resolved_exec_hint and resolved_exec_hint in entry_paths:
        exec_candidates.append(
            ExecutableCandidate(
                rel_path=resolved_exec_hint,
                label=resolved_exec_hint,
                is_cli_wrapper=False,
                score=260,
            )
        )

    for entry in entries:
        if entry.is_dir or entry.is_symlink:
            continue
        rel = entry.norm_path
        if rel == resolved_exec_hint:
            continue
        if rel.startswith(("usr/share/", "etc/", "var/")):
            continue
        cand = _score_executable(rel, entry.is_executable, app_id, slugify_app_id(name))
        if cand is not None:
            if rel.startswith("opt/") and rel.count("/") <= 2:
                cand.score += 60
            elif rel.startswith("usr/bin/"):
                cand.score += 45
                cand.is_cli_wrapper = False
            exec_candidates.append(cand)

    # Also detect usr/bin symlink as CLI wrapper if main binary is in opt/
    cli_exec = ""
    for sym_path in sorted(symlinks):
        if sym_path.startswith("usr/bin/"):
            target = _resolve_deb_symlink(sym_path, symlinks)
            if target in entry_paths:
                cli_exec = sym_path
                break

    exec_candidates.sort(key=lambda c: (-c.score, c.rel_path.count("/"), c.rel_path))
    selected_exec = exec_candidates[0].rel_path if exec_candidates else ""

    # Run ldd compatibility check on selected executable
    missing_libs: List[str] = []
    warnings: List[str] = []
    if selected_exec:
        with iter_deb_ar_members(deb_path) as members:
            for member_name, _size, stream in members:
                if member_name.startswith("data.tar"):
                    tf, extra = open_tar_stream(stream, member_name)
                    try:
                        for m in tf:
                            if m.isfile() and validate_member_path(m.name) == selected_exec:
                                if m.size <= 250 * 1024 * 1024:
                                    fobj = tf.extractfile(m)
                                    if fobj is not None:
                                        missing_libs = _check_elf_missing_libs(
                                            fobj.read(),
                                            bundled_so_names,
                                        )
                                break
                    finally:
                        tf.close()
                        if extra is not None and hasattr(extra, "close"):
                            extra.close()  # type: ignore[union-attr]
                    break

    if missing_libs:
        warnings.append(f"Missing libraries: {', '.join(missing_libs)}")

    # Rank icon candidates
    icon_candidates: List[IconCandidate] = []
    for rel, data in files_bytes.items():
        lower = rel.lower()
        if not lower.endswith((".png", ".svg")):
            continue
        ext = "svg" if lower.endswith(".svg") else "png"
        w, h = _read_png_dimensions(data) if ext == "png" else (0, 0)
        score = _score_icon(rel, ext, data, w, h, app_id)
        if desktop_icon_hint and desktop_icon_hint.lower() in posixpath.basename(lower):
            score += 55
        if score <= -200:
            continue
        dim_label = f" ({w}×{h})" if w and h else (" (SVG)" if ext == "svg" else "")
        icon_candidates.append(
            IconCandidate(
                source_path=rel,
                label=f"{rel}{dim_label}",
                extension=ext,
                data=data,
                width=w,
                height=h,
                score=score,
            )
        )

    icon_candidates.sort(key=lambda i: (-i.score, -i.width, i.source_path))
    icon_candidates = icon_candidates[:8]

    existing = registry.find_existing(app_id, name, paths.applications_dir)

    return DetectedApp(
        source_path=deb_path,
        package_kind=PackageKind.DEB,
        name=name,
        app_id=app_id,
        version=version,
        comment=comment,
        categories=[main_cat],
        startup_wm_class=startup_wm_class,
        url_protocol=url_protocol,
        strip_top_dir=None,
        executables=exec_candidates[:12],
        selected_executable=selected_exec,
        cli_executable=cli_exec,
        icons=icon_candidates,
        selected_icon_index=0,
        has_fuse2=True,
        existing_record=existing,
        warnings=warnings,
        missing_libs=missing_libs,
        deb_depends=deb_depends,
        has_bundled_libs=has_bundled_libs,
    )


def detect_wine() -> Tuple[bool, str]:
    """Check whether Wine is available and return (is_available, version_string)."""
    wine_bin = shutil.which("wine")
    if not wine_bin:
        return False, ""
    try:
        proc = subprocess.run(
            [wine_bin, "--version"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        ver = (proc.stdout or proc.stderr or "").strip().splitlines()[0].strip()
        return True, ver or "wine"
    except Exception:
        return True, "wine"


def _extract_utf16le_pe_string(blob: bytes, key: str) -> str:
    """Best-effort extraction of a UTF-16LE VS_VERSION_INFO string value."""
    needle = key.encode("utf-16-le") + b"\x00\x00"
    idx = blob.find(needle)
    if idx == -1:
        return ""
    pos = idx + len(needle)
    # Skip 2-byte / 4-byte alignment padding nulls
    while pos + 1 < len(blob) and blob[pos : pos + 2] == b"\x00\x00" and pos - (idx + len(needle)) < 8:
        pos += 2
    end = pos
    while end + 1 < len(blob) and end - pos < 256:
        if blob[end : end + 2] == b"\x00\x00":
            break
        end += 2
    if end <= pos:
        return ""
    try:
        val = blob[pos:end].decode("utf-16-le", errors="ignore").strip()
        # Reject garbage non-printable strings
        if val and all(ch.isprintable() for ch in val):
            return val
    except Exception:
        pass
    return ""


def parse_pe_info(exe_path: Path) -> dict:
    """Inspect Windows PE header and version strings safely without executing."""
    info = {
        "is_pe": False,
        "arch": "win64",
        "is_installer": False,
        "product_name": "",
        "file_version": "",
        "description": "",
    }
    try:
        file_size = exe_path.stat().st_size
        with exe_path.open("rb") as handle:
            head = handle.read(64)
            if len(head) >= 64 and head[:2] == b"MZ":
                pe_off = struct.unpack("<I", head[60:64])[0]
                if pe_off + 6 <= file_size:
                    handle.seek(pe_off)
                    pe_hdr = handle.read(6)
                    if len(pe_hdr) == 6 and pe_hdr[:4] == b"PE\x00\x00":
                        info["is_pe"] = True
                        machine = struct.unpack("<H", pe_hdr[4:6])[0]
                        if machine == 0x014C:
                            info["arch"] = "win32"
                        elif machine in (0x8664, 0xAA64):
                            info["arch"] = "win64"

            # Read bounded chunks for markers and VS_VERSION_INFO
            handle.seek(0)
            if file_size <= 4 * 1024 * 1024:
                scan_blob = handle.read()
            else:
                first = handle.read(2 * 1024 * 1024)
                handle.seek(max(0, file_size - 2 * 1024 * 1024))
                last = handle.read(2 * 1024 * 1024)
                scan_blob = first + last
    except OSError:
        return info

    lower_name = exe_path.name.lower()
    if any(tok in lower_name for tok in ("setup", "install", "installer", "unins", "update")):
        info["is_installer"] = True

    for marker in (
        b"NullsoftInst",
        b"NSIS Error",
        b"Inno Setup",
        b"Squirrel",
        b"InstallShield",
        b"WiX Burn",
        b".wixburn",
        b"WixBundle",
        b"BootstrapperApplication",
        b"Advanced Installer",
        b"InstallAware",
        b"Wise Installation",
        b"7zS.sfx",
    ):
        if marker in scan_blob:
            info["is_installer"] = True
            break

    info["product_name"] = _extract_utf16le_pe_string(scan_blob, "ProductName")
    info["file_version"] = _extract_utf16le_pe_string(scan_blob, "FileVersion")
    info["description"] = _extract_utf16le_pe_string(scan_blob, "FileDescription")
    return info


def extract_exe_icon(exe_path: Path) -> Optional[IconCandidate]:
    """Extract the highest-resolution icon from a Windows .exe as PNG bytes."""
    icoextract = shutil.which("icoextract")
    wrestool = shutil.which("wrestool")
    if not icoextract and not wrestool:
        return None

    with tempfile.TemporaryDirectory(prefix="pinguin-exe-icon-") as tmp:
        tmp_dir = Path(tmp)
        ico_file = tmp_dir / "app.ico"
        if icoextract:
            subprocess.run(
                [icoextract, str(exe_path), str(ico_file)],
                capture_output=True,
                timeout=8,
                check=False,
            )
        if (not ico_file.is_file() or ico_file.stat().st_size == 0) and wrestool:
            proc = subprocess.run(
                [wrestool, "-x", "-t", "14", str(exe_path)],
                capture_output=True,
                timeout=8,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout:
                ico_file.write_bytes(proc.stdout)

        if not ico_file.is_file() or ico_file.stat().st_size == 0:
            return None

        raw_ico = ico_file.read_bytes()
        if Image is not None:
            try:
                with Image.open(io.BytesIO(raw_ico)) as img:
                    best_frame = img.convert("RGBA")
                    best_w = best_frame.width
                    n_frames = getattr(img, "n_frames", 1)
                    for idx in range(n_frames):
                        img.seek(idx)
                        if img.width >= best_w:
                            best_w = img.width
                            best_frame = img.convert("RGBA")
                    out_buf = io.BytesIO()
                    best_frame.save(out_buf, format="PNG")
                    png_bytes = out_buf.getvalue()
                    return IconCandidate(
                        source_path=exe_path.name,
                        label=f"{exe_path.name} ({best_frame.width}×{best_frame.height})",
                        extension="png",
                        data=png_bytes,
                        width=best_frame.width,
                        height=best_frame.height,
                        score=120,
                    )
            except Exception:
                return None
    return None


def _clean_exe_name(raw: str) -> str:
    stem = re.sub(r"[-_ ]+(?:setup|installer|install|win64|win32|win)\b", "", raw, flags=re.IGNORECASE)
    cleaned = clean_app_name(stem)
    return cleaned or clean_app_name(raw)


def _analyze_exe(
    exe_path: Path,
    paths: InstallPaths,
    registry: Registry,
) -> DetectedApp:
    pe = parse_pe_info(exe_path)
    has_wine, wine_ver = detect_wine()

    raw_name = pe["product_name"] or _clean_exe_name(exe_path.name)
    # Strip trailing Setup/Installer from ProductName if present
    name = re.sub(r"\s+(?:setup|installer)$", "", raw_name, flags=re.IGNORECASE).strip() or _clean_exe_name(exe_path.name)
    version = pe["file_version"] or extract_version_from_name(exe_path.name)
    comment = pe["description"] or ""
    app_id = slugify_app_id(name)
    main_cat = _pick_main_category([], comment, name)

    icons: List[IconCandidate] = []
    icon = extract_exe_icon(exe_path)
    if icon is not None:
        icons.append(icon)

    warnings: List[str] = []
    if not has_wine:
        warnings.append("Wine is not installed")

    existing = registry.find_existing(app_id, name, paths.applications_dir)

    return DetectedApp(
        source_path=exe_path,
        package_kind=PackageKind.EXE,
        name=name,
        app_id=app_id,
        version=version,
        comment=comment,
        categories=[main_cat],
        startup_wm_class=exe_path.name,
        url_protocol="",
        strip_top_dir=None,
        executables=[],
        selected_executable=exe_path.name,
        cli_executable="",
        icons=icons,
        selected_icon_index=0,
        has_fuse2=True,
        existing_record=existing,
        warnings=warnings,
        has_wine=has_wine,
        wine_version=wine_ver,
        exe_is_installer=bool(pe["is_installer"]),
        exe_arch="win64",
    )


def analyze_package(
    package_path: Path | str,
    paths: Optional[InstallPaths] = None,
) -> DetectedApp:
    """Inspect a supported archive, AppImage, .deb, or Windows .exe package."""
    path = Path(package_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Package not found: {path}")

    resolved_paths = paths or InstallPaths.default()
    registry = Registry(resolved_paths.registry_file)
    kind = detect_package_kind(path)

    if kind == PackageKind.APPIMAGE:
        return _analyze_appimage(path, resolved_paths, registry)
    if kind == PackageKind.DEB:
        return _analyze_deb(path, resolved_paths, registry)
    if kind == PackageKind.EXE:
        return _analyze_exe(path, resolved_paths, registry)
    return _analyze_archive(path, kind, resolved_paths, registry)


def find_recent_packages(limit: int = 4, search_dirs: Optional[List[Path]] = None) -> List[Path]:
    """Find newest supported packages in ~/Downloads and ~/Applications."""
    dirs = search_dirs or [Path.home() / "Downloads", Path.home() / "Applications"]
    found: List[Tuple[float, Path]] = []
    for folder in dirs:
        if not folder.is_dir():
            continue
        try:
            for item in folder.iterdir():
                if item.is_file() and is_supported_package(item):
                    found.append((item.stat().st_mtime, item))
        except OSError:
            continue
    found.sort(key=lambda pair: pair[0], reverse=True)
    return [p for _, p in found[:limit]]
