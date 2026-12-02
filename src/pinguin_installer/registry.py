"""Persistence registry for applications managed by PinguinInstaller."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional

from .models import InstalledAppRecord, InstallPaths


class Registry:
    """Stores installed application records in a JSON manifest."""

    def __init__(self, registry_file: Optional[Path] = None) -> None:
        self.registry_file = registry_file or InstallPaths.default().registry_file

    def _load_raw(self) -> Dict[str, dict]:
        if not self.registry_file.is_file():
            return {}
        try:
            with self.registry_file.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
        except Exception:
            return {}

        if isinstance(data, dict) and isinstance(data.get("apps"), dict):
            return dict(data["apps"])
        if isinstance(data, dict):
            return {
                str(k): v for k, v in data.items() if isinstance(v, dict)
            }
        if isinstance(data, list):
            result: Dict[str, dict] = {}
            for item in data:
                if isinstance(item, dict) and item.get("app_id"):
                    result[str(item["app_id"])] = item
            return result
        return {}

    def _save_raw(self, apps: Dict[str, dict]) -> None:
        self.registry_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.registry_file.with_suffix(".json.tmp")
        payload = {"version": 1, "apps": apps}
        with tmp.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        tmp.replace(self.registry_file)

    def list_apps(self) -> List[InstalledAppRecord]:
        """Return all registered applications sorted alphabetically by name."""
        raw = self._load_raw()
        records = [InstalledAppRecord.from_dict(v) for v in raw.values()]
        records.sort(key=lambda r: r.name.lower())
        return records

    def get(self, app_id: str) -> Optional[InstalledAppRecord]:
        """Look up an application record by its app_id."""
        raw = self._load_raw()
        item = raw.get(app_id)
        return InstalledAppRecord.from_dict(item) if item else None

    def find_existing(
        self,
        app_id: str,
        name: str,
        install_base_dir: Optional[Path] = None,
    ) -> Optional[InstalledAppRecord]:
        """Find an existing record by app_id, name, or existing disk directory."""
        raw = self._load_raw()
        if app_id in raw:
            return InstalledAppRecord.from_dict(raw[app_id])

        name_lower = name.strip().lower()
        for item in raw.values():
            if str(item.get("name", "")).strip().lower() == name_lower:
                return InstalledAppRecord.from_dict(item)

        if install_base_dir is not None and name.strip():
            candidate_dir = install_base_dir / name.strip()
            if candidate_dir.is_dir():
                version = _probe_version_on_disk(candidate_dir)
                return InstalledAppRecord(
                    app_id=app_id,
                    name=name,
                    version=version,
                    package_kind="existing",
                    install_path=str(candidate_dir),
                    exec_path="",
                )
            candidate_appimage = install_base_dir / f"{app_id}.AppImage"
            if candidate_appimage.is_file():
                return InstalledAppRecord(
                    app_id=app_id,
                    name=name,
                    version="",
                    package_kind="AppImage",
                    install_path=str(candidate_appimage),
                    exec_path=str(candidate_appimage),
                )
        return None

    def upsert(self, record: InstalledAppRecord) -> None:
        """Insert or update an application record."""
        raw = self._load_raw()
        raw[record.app_id] = record.to_dict()
        self._save_raw(raw)

    def remove(self, app_id: str) -> bool:
        """Delete an application record by app_id."""
        raw = self._load_raw()
        if app_id not in raw:
            return False
        del raw[app_id]
        self._save_raw(raw)
        return True


def _probe_version_on_disk(app_dir: Path) -> str:
    """Best-effort version lookup for pre-existing unmanaged directories."""
    for rel in (
        "resources/app/product.json",
        "resources/app/package.json",
        "package.json",
    ):
        for root in (app_dir, app_dir / app_dir.name):
            p = root / rel
            if p.is_file():
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    ver = data.get("ideVersion") or data.get("version")
                    if ver:
                        return str(ver)
                except Exception:
                    pass
    for root in (app_dir, app_dir / app_dir.name):
        ver_file = root / "version"
        if ver_file.is_file():
            try:
                return ver_file.read_text(encoding="utf-8").strip().splitlines()[0]
            except Exception:
                pass
    return ""
