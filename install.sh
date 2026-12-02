#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_ID="io.github.doctorxch.PinguinInstaller"
APP_SHARE_DIR="${HOME}/.local/share/pinguin-installer/app"
LOCAL_BIN="${HOME}/.local/bin"
LOCAL_APPS="${HOME}/.local/share/applications"
LOCAL_ICON_DIR="${HOME}/.local/share/icons/hicolor/scalable/apps"

log() {
    printf '[PinguinInstaller] %s\n' "$*"
}

err() {
    printf '[PinguinInstaller] FEHLER / ERROR: %s\n' "$*" >&2
}

if ! command -v python3 >/dev/null 2>&1; then
    err "python3 wurde nicht gefunden / python3 was not found."
    exit 1
fi

if ! python3 -c "import gi; gi.require_version('Gtk','4.0'); gi.require_version('Adw','1'); from gi.repository import Gtk, Adw" >/dev/null 2>&1; then
    err "GTK4 / Libadwaita für Python (PyGObject) fehlt / GTK4 & Libadwaita Python bindings are missing."
    cat >&2 <<'EOF'

Installiere zuerst die Systempakete / Install system dependencies first:
  Fedora:
    sudo dnf install python3-gobject gtk4 libadwaita python3-pillow p7zip-plugins
  Ubuntu / Debian:
    sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 python3-pil p7zip-full
  Arch Linux:
    sudo pacman -S python-gobject gtk4 libadwaita python-pillow p7zip

EOF
    exit 1
fi

[[ -d "${SCRIPT_DIR}/src/pinguin_installer" ]] || {
    err "Quellverzeichnis nicht gefunden: ${SCRIPT_DIR}/src/pinguin_installer"
    exit 1
}

log "Installiere Programmdateien nach ${APP_SHARE_DIR} ..."
rm -rf "${APP_SHARE_DIR}"
mkdir -p "${APP_SHARE_DIR}"
cp -R "${SCRIPT_DIR}/src/pinguin_installer" "${APP_SHARE_DIR}/pinguin_installer"

log "Installiere Starter-Befehl nach ${LOCAL_BIN}/pinguin-installer ..."
mkdir -p "${LOCAL_BIN}"
cat > "${LOCAL_BIN}/pinguin-installer" <<EOF
#!/usr/bin/env bash
set -euo pipefail
PYTHONPATH="${APP_SHARE_DIR}\${PYTHONPATH:+:\$PYTHONPATH}" \\
  exec python3 -m pinguin_installer "\$@"
EOF
chmod +x "${LOCAL_BIN}/pinguin-installer"

log "Installiere SVG-Icon nach ${LOCAL_ICON_DIR} ..."
mkdir -p "${LOCAL_ICON_DIR}"
cp -f "${SCRIPT_DIR}/data/icons/hicolor/scalable/apps/${APP_ID}.svg" \
  "${LOCAL_ICON_DIR}/${APP_ID}.svg"

log "Installiere Desktop-Starter nach ${LOCAL_APPS}/${APP_ID}.desktop ..."
mkdir -p "${LOCAL_APPS}"
sed "s|^Exec=pinguin-installer %F$|Exec=\"${LOCAL_BIN}/pinguin-installer\" %F|" \
  "${SCRIPT_DIR}/data/${APP_ID}.desktop" > "${LOCAL_APPS}/${APP_ID}.desktop"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "${LOCAL_APPS}" >/dev/null 2>&1 || true
fi

log "Installation abgeschlossen! Du kannst den heruntergeladenen Quellordner bei Bedarf löschen."
log "Starte PinguinInstaller über das Anwendungsmenü oder per Terminal: pinguin-installer"

case ":${PATH}:" in
    *":${LOCAL_BIN}:"*) ;;
    *)
        printf '\nHinweis / Note: %s ist noch nicht in deinem PATH.\n' "${LOCAL_BIN}"
        printf 'Füge z. B. folgendes in ~/.bashrc ein:\n  export PATH="$HOME/.local/bin:$PATH"\n'
        ;;
esac
