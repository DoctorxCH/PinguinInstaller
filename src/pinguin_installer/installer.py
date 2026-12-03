"""Atomic installation, desktop integration, and uninstallation logic."""

from __future__ import annotations

import ast
import io
import os
import posixpath
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional, Set, Tuple

from .detector import (
    UnsafeArchiveError,
    _open_tar_reader,
    extract_exe_icon,
    iter_deb_ar_members,
    open_tar_stream,
    parse_pe_info,
    slugify_app_id,
    validate_member_path,
)
from .i18n import t
from .models import (
    DetectedApp,
    InstalledAppRecord,
    InstallOptions,
    InstallPaths,
    PackageKind,
)
from .registry import Registry

try:
    from PIL import Image
except Exception:  # pragma: no cover
    Image = None  # type: ignore[assignment]


ProgressCallback = Callable[[float, str], None]
LogCallback = Callable[[str], None]


def _noop_progress(_fraction: float, _label: str) -> None:
    pass


def _noop_log(_line: str) -> None:
    pass


def _strip_top(norm_path: str, strip_top_dir: Optional[str]) -> str:
    if strip_top_dir and norm_path.startswith(strip_top_dir + "/"):
        return norm_path[len(strip_top_dir) + 1 :]
    if strip_top_dir and norm_path == strip_top_dir:
        return ""
    return norm_path


def _ensure_within_dest(dest_root: Path, candidate: Path) -> Path:
    resolved_root = dest_root.resolve()
    resolved_cand = candidate.resolve()
    if resolved_cand != resolved_root and resolved_root not in resolved_cand.parents:
        raise UnsafeArchiveError(f"Path escapes extraction root: {candidate}")
    return resolved_cand


def _validate_symlink_target(dest_root: Path, link_path: Path, link_target: str) -> None:
    if not link_target or "\x00" in link_target:
        raise UnsafeArchiveError(f"Invalid symlink target: {link_target!r}")
    if link_target.startswith("/"):
        raise UnsafeArchiveError(f"Absolute symlink target rejected: {link_target}")
    resolved_root = dest_root.resolve()
    # Evaluate symlink target relative to link_path's parent without requiring target to exist yet
    combined = os.path.normpath(os.path.join(str(link_path.parent), link_target))
    combined_path = Path(combined)
    if combined_path != resolved_root and resolved_root not in combined_path.parents:
        raise UnsafeArchiveError(f"Symlink escapes extraction root: {link_path} -> {link_target}")


def _extract_tar_stream(
    tf: tarfile.TarFile,
    dest_root: Path,
    strip_top_dir: Optional[str],
    allow_internal_abs_symlinks: bool,
    progress_cb: ProgressCallback,
    log_cb: LogCallback,
) -> None:
    """Safely extract members from an open TarFile into dest_root."""
    extracted_count = 0
    for member in tf:
        clean = validate_member_path(member.name)
        if not clean:
            continue
        rel = _strip_top(clean, strip_top_dir)
        if not rel:
            continue
        target = dest_root / rel
        _ensure_within_dest(dest_root, target)

        if member.isdir():
            target.mkdir(parents=True, exist_ok=True)
        elif member.issym():
            linkname = member.linkname
            if allow_internal_abs_symlinks and linkname.startswith("/"):
                abs_clean = validate_member_path(linkname.lstrip("/"))
                link_dest = (dest_root / abs_clean) if abs_clean else dest_root
                linkname = os.path.relpath(str(link_dest), str(target.parent))
            _validate_symlink_target(dest_root, target, linkname)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() or target.is_symlink():
                target.unlink()
            os.symlink(linkname, target)
        elif member.islnk():
            link_clean = validate_member_path(member.linkname)
            link_rel = _strip_top(link_clean, strip_top_dir)
            link_src = dest_root / link_rel
            _ensure_within_dest(dest_root, link_src)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() or target.is_symlink():
                target.unlink()
            if link_src.exists():
                os.link(link_src, target)
        elif member.isfile():
            target.parent.mkdir(parents=True, exist_ok=True)
            fobj = tf.extractfile(member)
            if fobj is not None:
                with fobj, target.open("wb") as dst:
                    shutil.copyfileobj(fobj, dst, length=256 * 1024)
                os.chmod(target, member.mode & 0o777)
        else:
            log_cb(f"Skipped special tar entry: {rel}")

        extracted_count += 1
        if extracted_count % 40 == 0:
            frac = 0.05 + 0.63 * (extracted_count / (extracted_count + 200))
            pct = min(99, int((frac - 0.05) / 0.65 * 100))
            progress_cb(frac, t("progress.step_extract", percent=pct))

    progress_cb(0.70, t("progress.step_extract", percent=100))


def safe_extract_deb(
    deb_path: Path,
    dest_dir: Path,
    progress_cb: ProgressCallback = _noop_progress,
    log_cb: LogCallback = _noop_log,
) -> None:
    """Safely extract data.tar.* from a .deb archive into dest_dir."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_root = dest_dir.resolve()
    found_data = False
    with iter_deb_ar_members(deb_path) as members:
        for member_name, _size, stream in members:
            if not member_name.startswith("data.tar"):
                continue
            found_data = True
            tf, extra_handle = open_tar_stream(stream, member_name)
            try:
                _extract_tar_stream(
                    tf=tf,
                    dest_root=dest_root,
                    strip_top_dir=None,
                    allow_internal_abs_symlinks=True,
                    progress_cb=progress_cb,
                    log_cb=log_cb,
                )
            finally:
                tf.close()
                if extra_handle is not None and hasattr(extra_handle, "close"):
                    extra_handle.close()  # type: ignore[union-attr]
            break
    if not found_data:
        raise UnsafeArchiveError(f"No data.tar.* payload found in {deb_path.name}")


def safe_extract_archive(
    archive_path: Path,
    kind: PackageKind,
    dest_dir: Path,
    strip_top_dir: Optional[str] = None,
    progress_cb: ProgressCallback = _noop_progress,
    log_cb: LogCallback = _noop_log,
) -> None:
    """Safely extract a tar.* or zip archive into dest_dir with Tar-Slip/Zip-Slip protection."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_root = dest_dir.resolve()

    if kind == PackageKind.ZIP:
        with zipfile.ZipFile(archive_path, "r") as zf:
            infos = zf.infolist()
            total = max(len(infos), 1)
            for idx, info in enumerate(infos):
                clean = validate_member_path(info.filename)
                if not clean:
                    continue
                rel = _strip_top(clean, strip_top_dir)
                if not rel:
                    continue
                target = dest_root / rel
                _ensure_within_dest(dest_root, target)

                unix_mode = (info.external_attr >> 16) & 0o170000
                perm = (info.external_attr >> 16) & 0o777
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                elif unix_mode == 0o120000:
                    link_target = zf.read(info.filename).decode("utf-8", errors="strict")
                    _validate_symlink_target(dest_root, target, link_target)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if target.exists() or target.is_symlink():
                        target.unlink()
                    os.symlink(link_target, target)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst, length=256 * 1024)
                    if perm:
                        os.chmod(target, perm & 0o777)

                if idx % 25 == 0 or idx == total - 1:
                    frac = 0.05 + 0.65 * ((idx + 1) / total)
                    pct = int(((idx + 1) / total) * 100)
                    progress_cb(frac, t("progress.step_extract", percent=pct))
        return

    tf, extra_handle = _open_tar_reader(archive_path, kind)
    try:
        _extract_tar_stream(
            tf=tf,
            dest_root=dest_root,
            strip_top_dir=strip_top_dir,
            allow_internal_abs_symlinks=False,
            progress_cb=progress_cb,
            log_cb=log_cb,
        )
    finally:
        tf.close()
        if extra_handle is not None:
            if hasattr(extra_handle, "close"):
                extra_handle.close()  # type: ignore[union-attr]
            elif hasattr(extra_handle, "wait"):
                extra_handle.wait()  # type: ignore[union-attr]


def _sanitize_folder_name(name: str) -> str:
    cleaned = name.strip().replace("/", "-").replace("\\", "-")
    cleaned = cleaned.strip(".")
    return cleaned or "LinuxApp"


def _install_icons(
    options: InstallOptions,
    paths: InstallPaths,
    log_cb: LogCallback,
) -> List[str]:
    """Install SVG or resized PNG hicolor icons and return list of created paths."""
    icon_bytes = options.icon_bytes
    icon_ext = options.icon_ext.lower().lstrip(".")

    if options.custom_icon_path and options.custom_icon_path.is_file():
        icon_bytes = options.custom_icon_path.read_bytes()
        suf = options.custom_icon_path.suffix.lower().lstrip(".")
        icon_ext = "svg" if suf == "svg" else "png"

    if not icon_bytes:
        return []

    installed_files: List[str] = []
    hicolor = paths.local_icons_dir / "hicolor"

    if icon_ext == "svg" or icon_bytes.lstrip()[:200].lower().find(b"<svg") != -1:
        svg_dir = hicolor / "scalable" / "apps"
        svg_dir.mkdir(parents=True, exist_ok=True)
        svg_path = svg_dir / f"{options.app_id}.svg"
        svg_path.write_bytes(icon_bytes)
        installed_files.append(str(svg_path))

        fallback_svg = paths.local_icons_dir / f"{options.app_id}.svg"
        fallback_svg.parent.mkdir(parents=True, exist_ok=True)
        fallback_svg.write_bytes(icon_bytes)
        installed_files.append(str(fallback_svg))
    else:
        sizes = (512, 256, 128, 48)
        for sz in sizes:
            (hicolor / f"{sz}x{sz}" / "apps").mkdir(parents=True, exist_ok=True)

        if Image is not None:
            with Image.open(io.BytesIO(icon_bytes)) as img:
                rgba = img.convert("RGBA")
                for sz in sizes:
                    out = hicolor / f"{sz}x{sz}" / "apps" / f"{options.app_id}.png"
                    resized = rgba.resize((sz, sz), Image.Resampling.LANCZOS)
                    resized.save(out, format="PNG")
                    installed_files.append(str(out))
        else:
            out_512 = hicolor / "512x512" / "apps" / f"{options.app_id}.png"
            out_512.write_bytes(icon_bytes)
            installed_files.append(str(out_512))

        top_icon = paths.local_icons_dir / f"{options.app_id}.png"
        top_icon.parent.mkdir(parents=True, exist_ok=True)
        src_512 = hicolor / "512x512" / "apps" / f"{options.app_id}.png"
        shutil.copyfile(src_512, top_icon)
        installed_files.append(str(top_icon))

    cache_file = hicolor / "icon-theme.cache"
    if cache_file.exists():
        updater = shutil.which("gtk-update-icon-cache")
        if updater:
            subprocess.run(
                [updater, "-f", "-t", "--ignore-theme-index", str(hicolor)],
                capture_output=True,
                check=False,
            )

    log_cb(t("log.installed_icons", path=str(hicolor)))
    return installed_files


def _write_desktop_files(
    options: InstallOptions,
    exec_path: Path,
    is_appimage: bool,
    has_icons: bool,
    paths: InstallPaths,
    log_cb: LogCallback,
) -> tuple[str, str]:
    """Create .desktop launcher (and optional URL handler) in local applications dir."""
    paths.local_apps_dir.mkdir(parents=True, exist_ok=True)
    desktop_path = paths.local_apps_dir / f"{options.app_id}.desktop"

    extra_flag = " --appimage-extract-and-run" if (is_appimage and options.appimage_extract_and_run) else ""
    exec_line = f'"{exec_path}"{extra_flag} %F' if not is_appimage else f'"{exec_path}"{extra_flag} %U'
    icon_name = options.app_id if has_icons else "application-x-executable"
    cats_list = [c.strip() for c in options.categories if c.strip()] or ["Utility"]
    if "Development" in cats_list and "IDE" not in cats_list:
        cats_list.append("IDE")
    categories_str = ";".join(cats_list) + ";"

    lines = [
        "[Desktop Entry]",
        f"Name={options.name}",
        f"Comment={options.comment or options.name}",
        f"Exec={exec_line}",
        f"Icon={icon_name}",
        "Type=Application",
        "StartupNotify=true",
    ]
    if options.startup_wm_class.strip():
        lines.append(f"StartupWMClass={options.startup_wm_class.strip()}")
    lines.append(f"Categories={categories_str}")
    if "Development" in cats_list:
        lines.append("MimeType=text/plain;inode/directory;")
    lines.append("")

    desktop_path.write_text("\n".join(lines), encoding="utf-8")
    log_cb(t("log.wrote_desktop", path=str(desktop_path)))

    url_desktop_path_str = ""
    if options.url_protocol.strip() and not is_appimage:
        url_desktop_path = paths.local_apps_dir / f"{options.app_id}-url-handler.desktop"
        url_lines = [
            "[Desktop Entry]",
            f"Name={options.name} - URL Handler",
            f"Comment={options.comment or options.name}",
            f'Exec="{exec_path}" --open-url %U',
            f"Icon={icon_name}",
            "Type=Application",
            "NoDisplay=true",
            "StartupNotify=true",
            "Categories=Utility;Development;",
            f"MimeType=x-scheme-handler/{options.url_protocol.strip()};",
            "",
        ]
        url_desktop_path.write_text("\n".join(url_lines), encoding="utf-8")
        url_desktop_path_str = str(url_desktop_path)
        log_cb(t("log.wrote_url_desktop", path=url_desktop_path_str))

    updater = shutil.which("update-desktop-database")
    if updater:
        subprocess.run([updater, str(paths.local_apps_dir)], capture_output=True, check=False)

    return str(desktop_path), url_desktop_path_str


def _update_gnome_dock(
    desktop_filename: str,
    pin: bool,
    paths: InstallPaths,
    log_cb: LogCallback,
) -> bool:
    """Pin or unpin a desktop ID in GNOME favorite-apps when running in real user session."""
    if paths.home.resolve() != Path.home().resolve():
        log_cb(t("log.dock_skipped", reason="isolated test environment"))
        return False

    gsettings = shutil.which("gsettings")
    if not gsettings:
        log_cb(t("log.dock_skipped", reason="gsettings not found"))
        return False

    try:
        proc = subprocess.run(
            [gsettings, "get", "org.gnome.shell", "favorite-apps"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode != 0:
            log_cb(t("log.dock_skipped", reason="GNOME Shell schema unavailable"))
            return False
        apps = ast.literal_eval(proc.stdout.strip())
        if not isinstance(apps, list):
            return False
    except Exception:
        log_cb(t("log.dock_skipped", reason="could not read favorite-apps"))
        return False

    if pin:
        if desktop_filename in apps:
            log_cb(t("log.dock_pinned", desktop=desktop_filename))
            return True
        new_apps = [*apps, desktop_filename]
    else:
        if desktop_filename not in apps:
            return False
        new_apps = [item for item in apps if item != desktop_filename]

    res = subprocess.run(
        [gsettings, "set", "org.gnome.shell", "favorite-apps", repr(new_apps)],
        capture_output=True,
        text=True,
        timeout=3,
        check=False,
    )
    if res.returncode == 0 and pin:
        log_cb(t("log.dock_pinned", desktop=desktop_filename))
        return True
    return False


def _create_deb_launcher_wrapper(
    target_dir: Path,
    rel_exec: str,
    log_cb: LogCallback,
) -> Optional[Path]:
    """Create a portable LD_LIBRARY_PATH wrapper if bundled .deb system libs exist."""
    lib_dirs: List[str] = []
    seen = set()
    for lib_root_rel in ("usr/lib", "usr/lib64", "lib", "lib64"):
        lib_root = target_dir / lib_root_rel
        if not lib_root.is_dir():
            continue
        for root, _dirs, files in os.walk(lib_root):
            if any(f.endswith(".so") or ".so." in f for f in files):
                rel_dir = Path(root).relative_to(target_dir).as_posix()
                entry = f"$APP_ROOT/{rel_dir}"
                if entry not in seen:
                    seen.add(entry)
                    lib_dirs.append(entry)

    if not lib_dirs:
        return None

    wrapper = target_dir / ".pinguin-launch.sh"
    joined_libs = ":".join(lib_dirs)
    wrapper.write_text(
        "#!/usr/bin/env sh\n"
        'APP_ROOT="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"\n'
        f'export LD_LIBRARY_PATH="{joined_libs}${{LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}}"\n'
        f'exec "$APP_ROOT/{rel_exec}" "$@"\n',
        encoding="utf-8",
    )
    os.chmod(wrapper, 0o755)
    log_cb(t("log.deb_wrapper", path=str(wrapper)))
    return wrapper


def _snapshot_drive_c_exes(prefix_dir: Path) -> Set[str]:
    drive_c = prefix_dir / "drive_c"
    if not drive_c.is_dir():
        return set()
    found: Set[str] = set()
    for p in drive_c.rglob("*"):
        if p.is_file() and p.suffix.lower() == ".exe":
            found.add(p.relative_to(prefix_dir).as_posix())
    return found


def _norm_83_token(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _resolve_windows_path_in_prefix(prefix_dir: Path, win_path: str) -> Optional[Path]:
    """Resolve a Windows path (including Wine 8.3 short names) inside prefix_dir/drive_c."""
    drive_c = prefix_dir / "drive_c"
    if not drive_c.is_dir():
        return None
    cleaned = win_path.strip().strip('"')
    cleaned = re.sub(r"^[A-Za-z]:[\\/]+", "", cleaned)
    parts = [p for p in re.split(r"[\\/]+", cleaned) if p and p != "."]
    if not parts:
        return None

    def _walk(cur: Path, idx: int) -> Optional[Path]:
        if idx == len(parts):
            return cur if cur.exists() else None
        if not cur.is_dir():
            return None
        part = parts[idx]
        part_lower = part.lower()
        is_last = idx == len(parts) - 1

        try:
            entries = sorted(cur.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return None

        # 1. Exact case-insensitive match first
        for entry in entries:
            if entry.name.lower() == part_lower:
                if is_last and entry.is_file():
                    return entry
                if not is_last and entry.is_dir():
                    res = _walk(entry, idx + 1)
                    if res is not None:
                        return res

        # 2. Wine 8.3 short-name fallback (e.g. PROG~FBU, PDF_~VHK, PXCE~QZ3.EXE)
        if "~" in part:
            if "." in part:
                short_stem, short_ext = part.rsplit(".", 1)
                short_ext = "." + short_ext.lower()
            else:
                short_stem, short_ext = part, ""
            prefix_tok = _norm_83_token(short_stem.split("~", 1)[0])
            if prefix_tok:
                for entry in entries:
                    if is_last:
                        if not entry.is_file():
                            continue
                        if short_ext and entry.suffix.lower() != short_ext:
                            continue
                        if _norm_83_token(entry.stem).startswith(prefix_tok):
                            return entry
                    else:
                        if not entry.is_dir():
                            continue
                        if _norm_83_token(entry.name).startswith(prefix_tok):
                            res = _walk(entry, idx + 1)
                            if res is not None:
                                return res
        return None

    return _walk(drive_c, 0)


def _extract_wine_lnk_targets(prefix_dir: Path) -> List[Tuple[str, Path]]:
    """Extract and resolve target .exe paths referenced by Windows .lnk shortcuts."""
    drive_c = prefix_dir / "drive_c"
    if not drive_c.is_dir():
        return []

    lnk_files: List[Path] = []
    for p in drive_c.rglob("*"):
        if p.is_file() and p.suffix.lower() == ".lnk":
            lnk_files.append(p)

    # Prioritize Start Menu and Desktop shortcuts first
    lnk_files.sort(
        key=lambda p: (
            0 if ("start menu" in p.as_posix().lower() or "/desktop/" in p.as_posix().lower()) else 1,
            str(p).lower(),
        )
    )

    results: List[Tuple[str, Path]] = []
    exe_re_ascii = re.compile(rb"[A-Za-z]:\\[^\x00\"<>|*?\r\n]{3,240}\.exe", re.IGNORECASE)
    exe_re_text = re.compile(r"[A-Za-z]:\\[^\x00\"<>|*?\r\n]{3,240}\.exe", re.IGNORECASE)

    for lnk in lnk_files:
        try:
            raw = lnk.read_bytes()
        except OSError:
            continue
        raw_paths: List[str] = []
        for match in exe_re_ascii.findall(raw):
            cand = match.decode("latin1", errors="ignore")
            if cand not in raw_paths:
                raw_paths.append(cand)
        for off in (0, 1):
            utf16_text = raw[off:].decode("utf-16-le", errors="ignore")
            for cand in exe_re_text.findall(utf16_text):
                if cand not in raw_paths:
                    raw_paths.append(cand)

        for win_path in raw_paths:
            resolved = _resolve_windows_path_in_prefix(prefix_dir, win_path)
            if resolved is not None and resolved.is_file():
                results.append((lnk.stem, resolved.resolve()))
                break

    return results


def _slug_word_overlap(slug_a: str, slug_b: str) -> int:
    words_a = {w for w in slug_a.split("-") if len(w) >= 3}
    words_b = {w for w in slug_b.split("-") if len(w) >= 3}
    return len(words_a & words_b)


def _find_wine_installed_exe(
    prefix_dir: Path,
    before_exes: Set[str],
    preferred_slug: str,
) -> Optional[Path]:
    """Locate the primary application .exe installed inside a Wine prefix."""
    drive_c = prefix_dir / "drive_c"
    if not drive_c.is_dir():
        return None

    skip_prefixes = ("unins", "uninstall", "setup", "update", "crash", "vc_redist", "vcredist", "dxsetup", "redist")
    skip_tokens = (
        "unins",
        "uninstall",
        "setup",
        "installer",
        "updater",
        "reghelper",
        "nativemessaginghost",
        "crash",
        "vcredist",
        "vc_redist",
        "dxsetup",
        "redist",
        "processpool",
        "worker",
        "host32",
        "host64",
        "prninstaller",
    )

    lnk_bonuses: dict[Path, int] = {}
    for lnk_stem, resolved_exe in _extract_wine_lnk_targets(prefix_dir):
        bonus = 120
        lnk_slug = slugify_app_id(lnk_stem)
        if preferred_slug and lnk_slug == preferred_slug:
            bonus += 250
        elif preferred_slug and _slug_word_overlap(preferred_slug, lnk_slug) > 0:
            bonus += 100
        prev = lnk_bonuses.get(resolved_exe, 0)
        if bonus > prev:
            lnk_bonuses[resolved_exe] = bonus

    candidates: List[tuple[int, Path]] = []

    for p in drive_c.rglob("*"):
        if not p.is_file() or p.suffix.lower() != ".exe":
            continue
        rel = p.relative_to(prefix_dir).as_posix()
        rel_lower = rel.lower()
        if (
            rel in before_exes
            or rel_lower.startswith("drive_c/windows/")
            or rel_lower.startswith("drive_c/programdata/package cache/")
            or "/appdata/local/temp/" in rel_lower
        ):
            continue
        stem_lower = p.stem.lower()
        if any(stem_lower.startswith(pref) for pref in skip_prefixes):
            continue
        if any(tok in stem_lower for tok in skip_tokens):
            continue

        score = 0
        resolved_p = p.resolve()
        if resolved_p in lnk_bonuses:
            score += lnk_bonuses[resolved_p]

        in_prog_files = "program files" in rel_lower
        in_appdata_local = "appdata/local" in rel_lower
        if in_prog_files:
            score += 60
        elif in_appdata_local:
            score += 40

        stem_slug = slugify_app_id(p.stem)
        if preferred_slug and stem_slug == preferred_slug:
            score += 100
        elif preferred_slug and preferred_slug in stem_slug:
            score += 50

        if (in_prog_files or in_appdata_local) and preferred_slug:
            pe = parse_pe_info(p)
            for pe_str in (pe.get("product_name", ""), pe.get("description", "")):
                if not pe_str:
                    continue
                pe_slug = slugify_app_id(pe_str)
                if pe_slug == preferred_slug:
                    score += 150
                    break
                if _slug_word_overlap(preferred_slug, pe_slug) > 0:
                    score += 70
                    break

        try:
            if p.stat().st_size > 100 * 1024:
                score += 20
        except OSError:
            pass
        score -= rel.count("/") * 4
        candidates.append((score, p))

    if not candidates:
        return None
    candidates.sort(key=lambda item: (-item[0], str(item[1])))
    return candidates[0][1]


def _write_wine_launcher(
    target_dir: Path,
    rel_exe_path: str,
    wine_arch: str,
    log_cb: LogCallback,
) -> Path:
    """Create a launcher script that runs the Windows .exe inside its isolated Wine prefix."""
    wrapper = target_dir / ".pinguin-wine-launch.sh"
    arch = "win32" if wine_arch == "win32" else "win64"
    escaped_rel = rel_exe_path.replace('"', '\\"')
    wrapper.write_text(
        "#!/usr/bin/env sh\n"
        'APP_ROOT="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"\n'
        'export WINEPREFIX="$APP_ROOT/wineprefix"\n'
        f'export WINEARCH="{arch}"\n'
        'export WINEDEBUG="-all"\n'
        'export WINEDLLOVERRIDES="winemenubuilder.exe=d${WINEDLLOVERRIDES:+;$WINEDLLOVERRIDES}"\n'
        f'EXE_PATH="$APP_ROOT/{escaped_rel}"\n'
        'cd "$(dirname -- "$EXE_PATH")" || exit 1\n'
        'exec wine "$EXE_PATH" "$@"\n',
        encoding="utf-8",
    )
    os.chmod(wrapper, 0o755)
    log_cb(t("log.wine_wrapper", path=str(wrapper)))
    return wrapper


def install_app(
    detected: DetectedApp,
    options: InstallOptions,
    paths: Optional[InstallPaths] = None,
    progress_cb: ProgressCallback = _noop_progress,
    log_cb: LogCallback = _noop_log,
) -> InstalledAppRecord:
    """Install or update an application atomically with desktop integration."""
    resolved_paths = paths or InstallPaths.default()
    registry = Registry(resolved_paths.registry_file)
    base_dir = options.install_base_dir.expanduser().resolve()
    base_dir.mkdir(parents=True, exist_ok=True)

    log_cb(t("log.detected_kind", kind=detected.package_kind.value))
    progress_cb(0.03, t("progress.step_prepare"))

    is_appimage = detected.package_kind == PackageKind.APPIMAGE
    is_deb = detected.package_kind == PackageKind.DEB
    is_exe = detected.package_kind == PackageKind.EXE
    uses_wrapper = False

    if is_appimage:
        progress_cb(0.25, t("progress.step_copy_appimage"))
        target_appimage = base_dir / f"{options.app_id}.AppImage"
        staging_file = Path(
            tempfile.mktemp(prefix=f".{options.app_id}-", suffix=".AppImage.tmp", dir=str(base_dir))
        )
        try:
            shutil.copy2(detected.source_path, staging_file)
            os.chmod(staging_file, 0o755)
            progress_cb(0.68, t("progress.step_swap"))
            os.replace(staging_file, target_appimage)
        except Exception:
            if staging_file.exists():
                staging_file.unlink(missing_ok=True)
            raise
        install_path = target_appimage
        exec_path = target_appimage
    elif is_exe:
        folder_name = _sanitize_folder_name(options.name)
        target_dir = base_dir / folder_name
        staging_dir = Path(tempfile.mkdtemp(prefix=".pinguin-wine-staging-", dir=str(base_dir)))
        backup_dir = base_dir / f".pinguin-backup-{os.getpid()}"
        prefix_dir = staging_dir / "wineprefix"
        prefix_dir.mkdir(parents=True, exist_ok=True)
        log_cb(t("log.wine_prefix", path=str(target_dir / "wineprefix")))

        wine_bin = shutil.which("wine")
        wineserver_bin = shutil.which("wineserver")
        in_real_home = resolved_paths.home.resolve() == Path.home().resolve()
        effective_arch = "win32" if options.wine_arch == "win32" else "win64"
        wine_env = os.environ.copy()
        wine_env["WINEPREFIX"] = str(prefix_dir)
        wine_env["WINEARCH"] = effective_arch
        wine_env["WINEDEBUG"] = "-all"
        prev_overrides = wine_env.get("WINEDLLOVERRIDES", "")
        wine_env["WINEDLLOVERRIDES"] = (
            f"winemenubuilder.exe=d;{prev_overrides}" if prev_overrides else "winemenubuilder.exe=d"
        )

        def _run_wine_cmd(cmd: List[str], timeout: Optional[int] = None) -> subprocess.CompletedProcess[str]:
            nonlocal effective_arch
            proc = subprocess.run(
                cmd,
                env=wine_env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
            if "not supported in wow64 mode" in combined.lower() and effective_arch == "win32":
                log_cb("Wine WoW64 mode detected — switching WINEARCH from win32 to win64.")
                effective_arch = "win64"
                wine_env["WINEARCH"] = "win64"
                proc = subprocess.run(
                    cmd,
                    env=wine_env,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
                combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
            if proc.returncode != 0:
                err_lines = [ln.strip() for ln in combined.splitlines() if ln.strip()][:5]
                if err_lines:
                    log_cb("Wine output: " + " | ".join(err_lines))
            return proc

        rel_exec = ""
        try:
            if options.exe_mode == "installer" and in_real_home:
                if not wine_bin:
                    raise RuntimeError("Wine is required to run Windows .exe setup installers.")
                before_exes = _snapshot_drive_c_exes(prefix_dir)
                progress_cb(0.25, t("progress.step_wine_installer"))
                log_cb(t("log.wine_running_setup", path=str(detected.source_path)))
                _run_wine_cmd([wine_bin, str(detected.source_path)])
                installed_exe = _find_wine_installed_exe(prefix_dir, before_exes, options.app_id)
                if wineserver_bin:
                    try:
                        subprocess.run(
                            [wineserver_bin, "-w"],
                            env=wine_env,
                            capture_output=True,
                            timeout=5 if installed_exe is not None else 300,
                            check=False,
                        )
                    except subprocess.TimeoutExpired:
                        pass
                if installed_exe is None:
                    installed_exe = _find_wine_installed_exe(prefix_dir, before_exes, options.app_id)
                if installed_exe is not None:
                    rel_exec = installed_exe.relative_to(staging_dir).as_posix()
                    options.startup_wm_class = installed_exe.name
                    log_cb(t("log.wine_found_exe", path=rel_exec))
                    if not options.custom_icon_path:
                        cand_icon = extract_exe_icon(installed_exe)
                        if cand_icon is not None:
                            options.icon_bytes = cand_icon.data
                            options.icon_ext = cand_icon.extension

            if not rel_exec:
                progress_cb(0.30, t("progress.step_wine_init"))
                app_dir = staging_dir / "app"
                app_dir.mkdir(parents=True, exist_ok=True)
                copied_exe = app_dir / detected.source_path.name
                shutil.copy2(detected.source_path, copied_exe)
                rel_exec = copied_exe.relative_to(staging_dir).as_posix()
                if wine_bin and in_real_home:
                    wineboot = shutil.which("wineboot")
                    if wineboot:
                        _run_wine_cmd([wineboot, "--init"], timeout=45)
                    if wineserver_bin:
                        try:
                            subprocess.run(
                                [wineserver_bin, "-w"],
                                env=wine_env,
                                capture_output=True,
                                timeout=15,
                                check=False,
                            )
                        except subprocess.TimeoutExpired:
                            pass

            _write_wine_launcher(staging_dir, rel_exec, effective_arch, log_cb)
            progress_cb(0.72, t("progress.step_swap"))

            if backup_dir.exists():
                shutil.rmtree(backup_dir)
            if target_dir.exists():
                os.replace(target_dir, backup_dir)
            try:
                os.replace(staging_dir, target_dir)
            except Exception:
                if backup_dir.exists() and not target_dir.exists():
                    os.replace(backup_dir, target_dir)
                raise
            if backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)
        finally:
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)

        install_path = target_dir
        exec_path = target_dir / ".pinguin-wine-launch.sh"
        uses_wrapper = True
    else:
        folder_name = _sanitize_folder_name(options.name)
        target_dir = base_dir / folder_name
        staging_dir = Path(tempfile.mkdtemp(prefix=".pinguin-staging-", dir=str(base_dir)))
        backup_dir = base_dir / f".pinguin-backup-{os.getpid()}"
        log_cb(t("log.extracting_to", path=str(staging_dir)))
        try:
            if is_deb:
                safe_extract_deb(
                    detected.source_path,
                    staging_dir,
                    progress_cb=progress_cb,
                    log_cb=log_cb,
                )
            else:
                safe_extract_archive(
                    detected.source_path,
                    detected.package_kind,
                    staging_dir,
                    strip_top_dir=detected.strip_top_dir,
                    progress_cb=progress_cb,
                    log_cb=log_cb,
                )
            progress_cb(0.72, t("progress.step_swap"))

            if backup_dir.exists():
                shutil.rmtree(backup_dir)
            if target_dir.exists():
                os.replace(target_dir, backup_dir)
            try:
                os.replace(staging_dir, target_dir)
            except Exception:
                if backup_dir.exists() and not target_dir.exists():
                    os.replace(backup_dir, target_dir)
                raise
            if backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)
        finally:
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)

        install_path = target_dir
        rel_exec = options.selected_executable.strip() or detected.selected_executable
        exec_path = (target_dir / rel_exec) if rel_exec else target_dir
        if exec_path.is_file():
            try:
                current_mode = exec_path.stat().st_mode
                if not (current_mode & 0o111):
                    os.chmod(exec_path, current_mode | 0o755)
            except OSError:
                pass
        if is_deb and rel_exec and exec_path.is_file():
            wrapper = _create_deb_launcher_wrapper(target_dir, rel_exec, log_cb)
            if wrapper is not None:
                exec_path = wrapper
                uses_wrapper = True

    # Icons
    icon_files: List[str] = []
    if options.install_icons:
        progress_cb(0.78, t("progress.step_icons"))
        icon_files = _install_icons(options, resolved_paths, log_cb)

    # Desktop entries
    desktop_file = ""
    url_desktop_file = ""
    if options.create_desktop:
        progress_cb(0.85, t("progress.step_desktop"))
        desktop_file, url_desktop_file = _write_desktop_files(
            options=options,
            exec_path=exec_path,
            is_appimage=is_appimage,
            has_icons=bool(icon_files),
            paths=resolved_paths,
            log_cb=log_cb,
        )

    # CLI symlink
    cli_symlink = ""
    if options.create_cli_symlink and options.cli_name.strip():
        progress_cb(0.90, t("progress.step_cli"))
        cli_target = exec_path
        if not is_appimage and not uses_wrapper and options.cli_rel_path:
            cand = install_path / options.cli_rel_path
            if cand.exists():
                cli_target = cand
        resolved_paths.local_bin_dir.mkdir(parents=True, exist_ok=True)
        link_name = posixpath.basename(options.cli_name.strip())
        link_path = resolved_paths.local_bin_dir / link_name
        if link_path.exists() or link_path.is_symlink():
            link_path.unlink()
        os.symlink(cli_target, link_path)
        cli_symlink = str(link_path)
        log_cb(t("log.cli_linked", src=cli_symlink, dst=str(cli_target)))

    # GNOME Dock
    pinned = False
    if options.pin_to_dock and desktop_file:
        progress_cb(0.95, t("progress.step_dock"))
        pinned = _update_gnome_dock(
            f"{options.app_id}.desktop",
            pin=True,
            paths=resolved_paths,
            log_cb=log_cb,
        )

    # Save record
    progress_cb(0.98, t("progress.step_registry"))
    record = InstalledAppRecord(
        app_id=options.app_id,
        name=options.name,
        version=options.version,
        package_kind=detected.package_kind.value,
        install_path=str(install_path),
        exec_path=str(exec_path),
        desktop_file=desktop_file,
        url_handler_desktop_file=url_desktop_file,
        icon_files=icon_files,
        cli_symlink=cli_symlink,
        pinned_to_dock=pinned,
        installed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        source_archive=str(detected.source_path),
    )
    registry.upsert(record)

    if options.delete_archive and detected.source_path.is_file():
        # Only delete source archive if it wasn't just moved into install_path
        if detected.source_path.resolve() != install_path.resolve():
            detected.source_path.unlink(missing_ok=True)
            log_cb(t("log.deleted_archive", path=str(detected.source_path)))

    progress_cb(1.0, t("progress.step_done"))
    return record


def uninstall_app(
    record: InstalledAppRecord,
    paths: Optional[InstallPaths] = None,
    log_cb: LogCallback = _noop_log,
) -> None:
    """Cleanly remove an installed app, its desktop files, icons, CLI link, and dock pin."""
    resolved_paths = paths or InstallPaths.default()
    registry = Registry(resolved_paths.registry_file)

    install_path = Path(record.install_path).expanduser().resolve()
    home_resolved = resolved_paths.home.resolve()
    protected = {
        Path("/"),
        home_resolved,
        resolved_paths.applications_dir.resolve(),
        resolved_paths.local_apps_dir.resolve(),
        resolved_paths.local_icons_dir.resolve(),
        resolved_paths.local_bin_dir.resolve(),
    }
    if install_path not in protected and home_resolved in install_path.parents:
        if install_path.is_dir():
            shutil.rmtree(install_path, ignore_errors=True)
        elif install_path.is_file() or install_path.is_symlink():
            install_path.unlink(missing_ok=True)

    for path_str in (record.desktop_file, record.url_handler_desktop_file, record.cli_symlink):
        if not path_str:
            continue
        p = Path(path_str)
        if p.exists() or p.is_symlink():
            p.unlink(missing_ok=True)

    for icon_str in record.icon_files:
        p = Path(icon_str)
        if p.exists() or p.is_symlink():
            p.unlink(missing_ok=True)

    if record.desktop_file:
        _update_gnome_dock(
            Path(record.desktop_file).name,
            pin=False,
            paths=resolved_paths,
            log_cb=log_cb,
        )

    updater = shutil.which("update-desktop-database")
    if updater and resolved_paths.local_apps_dir.is_dir():
        subprocess.run([updater, str(resolved_paths.local_apps_dir)], capture_output=True, check=False)

    registry.remove(record.app_id)
    log_cb(t("log.uninstalled", name=record.name))


def update_installed_app(
    record: InstalledAppRecord,
    name: str,
    new_base_dir: Optional[Path] = None,
    new_exec_path: Optional[Path] = None,
    custom_icon_path: Optional[Path] = None,
    categories: Optional[List[str]] = None,
    startup_wm_class: str = "",
    pin_to_dock: bool = False,
    create_cli_symlink: bool = False,
    cli_name: str = "",
    paths: Optional[InstallPaths] = None,
    log_cb: LogCallback = _noop_log,
) -> InstalledAppRecord:
    """Edit, move, re-icon, or update shortcuts for an already-installed app."""
    resolved_paths = paths or InstallPaths.default()
    registry = Registry(resolved_paths.registry_file)

    clean_name = name.strip() or record.name
    old_install = Path(record.install_path).expanduser().resolve()
    old_exec = Path(record.exec_path).expanduser().resolve() if record.exec_path else old_install
    is_appimage = record.package_kind == PackageKind.APPIMAGE.value
    is_exe = record.package_kind == PackageKind.EXE.value

    new_install = old_install
    new_exec = old_exec
    effective_wm_class = startup_wm_class
    extracted_icon_bytes: Optional[bytes] = None
    extracted_icon_ext: str = "png"

    # 1. Handle folder/file relocation if requested
    if new_base_dir is not None and old_install.exists():
        target_base = new_base_dir.expanduser().resolve()
        target_base.mkdir(parents=True, exist_ok=True)
        if is_appimage:
            candidate_install = target_base / f"{record.app_id}.AppImage"
        else:
            candidate_install = target_base / _sanitize_folder_name(clean_name)

        if candidate_install != old_install:
            if candidate_install.exists():
                raise FileExistsError(f"Target already exists: {candidate_install}")
            shutil.move(str(old_install), str(candidate_install))
            new_install = candidate_install
            if old_exec == old_install:
                new_exec = new_install
            elif old_install in old_exec.parents:
                new_exec = new_install / old_exec.relative_to(old_install)
            else:
                new_exec = new_install

    if new_exec_path is not None and not is_appimage:
        cand_exec = new_exec_path.expanduser().resolve()
        if old_install != new_install and old_install in cand_exec.parents:
            cand_exec = new_install / cand_exec.relative_to(old_install)
        if cand_exec.exists():
            if is_exe and cand_exec.suffix.lower() == ".exe" and new_install in cand_exec.parents:
                launcher = new_install / ".pinguin-wine-launch.sh"
                wine_arch = "win64"
                old_exe_basename = ""
                if launcher.is_file():
                    try:
                        launcher_text = launcher.read_text(encoding="utf-8", errors="ignore")
                        m_arch = re.search(r'WINEARCH="(win32|win64)"', launcher_text)
                        if m_arch:
                            wine_arch = m_arch.group(1)
                        m_exe = re.search(r'EXE_PATH="\$APP_ROOT/([^"]+)"', launcher_text)
                        if m_exe:
                            old_exe_basename = posixpath.basename(m_exe.group(1))
                    except OSError:
                        pass
                rel_wine_exe = cand_exec.relative_to(new_install).as_posix()
                new_exec = _write_wine_launcher(new_install, rel_wine_exe, wine_arch, log_cb)
                if not effective_wm_class or (old_exe_basename and effective_wm_class == old_exe_basename):
                    effective_wm_class = cand_exec.name
                if custom_icon_path is None:
                    cand_icon = extract_exe_icon(cand_exec)
                    if cand_icon is not None:
                        extracted_icon_bytes = cand_icon.data
                        extracted_icon_ext = cand_icon.extension
            else:
                new_exec = cand_exec

    # 2. Preserve existing AppImage extract-and-run flag if present
    appimage_extract_and_run = False
    if is_appimage and record.desktop_file and Path(record.desktop_file).is_file():
        try:
            if "--appimage-extract-and-run" in Path(record.desktop_file).read_text(encoding="utf-8"):
                appimage_extract_and_run = True
        except OSError:
            pass

    # 3. Replace icons if a new custom icon was picked or extracted from updated .exe
    icon_files = [p for p in record.icon_files if Path(p).exists()]
    if (custom_icon_path is not None and custom_icon_path.is_file()) or extracted_icon_bytes is not None:
        for old_icon in record.icon_files:
            p = Path(old_icon)
            if p.exists() or p.is_symlink():
                p.unlink(missing_ok=True)
        icon_opts = InstallOptions(
            name=clean_name,
            app_id=record.app_id,
            version=record.version,
            comment=clean_name,
            categories=categories or ["Utility"],
            startup_wm_class=effective_wm_class or clean_name,
            url_protocol="",
            install_base_dir=new_install.parent,
            icon_bytes=extracted_icon_bytes or b"",
            icon_ext=extracted_icon_ext,
            custom_icon_path=custom_icon_path if (custom_icon_path and custom_icon_path.is_file()) else None,
        )
        icon_files = _install_icons(icon_opts, resolved_paths, log_cb)

    # 4. Regenerate .desktop file
    desktop_file = record.desktop_file
    if desktop_file or True:
        desk_opts = InstallOptions(
            name=clean_name,
            app_id=record.app_id,
            version=record.version,
            comment=clean_name,
            categories=categories or ["Utility"],
            startup_wm_class=effective_wm_class or clean_name,
            url_protocol="",
            install_base_dir=new_install.parent,
            appimage_extract_and_run=appimage_extract_and_run,
        )
        desktop_file, _ = _write_desktop_files(
            options=desk_opts,
            exec_path=new_exec,
            is_appimage=is_appimage,
            has_icons=bool(icon_files),
            paths=resolved_paths,
            log_cb=log_cb,
        )

    # 5. Sync GNOME Dock pin
    pinned = False
    if desktop_file:
        res_pin = _update_gnome_dock(
            Path(desktop_file).name,
            pin=pin_to_dock,
            paths=resolved_paths,
            log_cb=log_cb,
        )
        pinned = bool(pin_to_dock and res_pin)

    # 6. Sync CLI symlink
    old_cli = Path(record.cli_symlink) if record.cli_symlink else None
    new_cli_str = ""
    if create_cli_symlink and cli_name.strip():
        resolved_paths.local_bin_dir.mkdir(parents=True, exist_ok=True)
        link_name = posixpath.basename(cli_name.strip())
        new_cli_path = resolved_paths.local_bin_dir / link_name
        if old_cli and old_cli != new_cli_path and (old_cli.exists() or old_cli.is_symlink()):
            old_cli.unlink(missing_ok=True)
        if new_cli_path.exists() or new_cli_path.is_symlink():
            new_cli_path.unlink()
        os.symlink(new_exec, new_cli_path)
        new_cli_str = str(new_cli_path)
    elif old_cli and (old_cli.exists() or old_cli.is_symlink()):
        old_cli.unlink(missing_ok=True)

    updated = InstalledAppRecord(
        app_id=record.app_id,
        name=clean_name,
        version=record.version,
        package_kind=record.package_kind,
        install_path=str(new_install),
        exec_path=str(new_exec),
        desktop_file=desktop_file,
        url_handler_desktop_file=record.url_handler_desktop_file,
        icon_files=icon_files,
        cli_symlink=new_cli_str,
        pinned_to_dock=pinned,
        installed_at=record.installed_at,
        source_archive=record.source_archive,
    )
    registry.upsert(updated)
    return updated


def launch_app(record: InstalledAppRecord) -> None:
    """Launch an installed application detached from the installer process."""
    if record.desktop_file and Path(record.desktop_file).is_file():
        gtk_launch = shutil.which("gtk4-launch") or shutil.which("gtk-launch")
        if gtk_launch:
            subprocess.Popen(
                [gtk_launch, Path(record.desktop_file).name],
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return

    exec_path = Path(record.exec_path)
    if not exec_path.exists():
        raise FileNotFoundError(f"Executable not found: {exec_path}")
    subprocess.Popen(
        [str(exec_path)],
        cwd=str(exec_path.parent),
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def open_folder(path: Path | str) -> None:
    """Open a folder in the user's file manager."""
    target = Path(path)
    if target.is_file():
        target = target.parent
    xdg_open = shutil.which("xdg-open")
    if xdg_open and target.exists():
        subprocess.Popen(
            [xdg_open, str(target)],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
