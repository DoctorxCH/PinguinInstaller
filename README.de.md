[English](README.md) · **Deutsch**

# PinguinInstaller

**Archiv, AppImage, `.deb` oder `.exe` ablegen — Linux erledigt den Rest.**

PinguinInstaller ist ein moderner, benutzerfreundlicher **GTK4 + Libadwaita**-Installationsassistent und App-Manager für Linux. Er verwandelt heruntergeladene Pakete in sauber integrierte Desktop-Apps — komplett ohne `sudo`.

Entwickelt von **Martin Kurka ([DoctorxCH](https://github.com/DoctorxCH/PinguinInstaller))** · [☕ Buy Me a Coffee](https://buymeacoffee.com/doctorxch)

---

## Über das Projekt

Software außerhalb des offiziellen App-Centers unter Linux zu installieren, ist oft umständlich: Archive entpacken sich doppelt verschachtelt ohne Icon, im GNOME-Dock erscheint nur ein blaues Zahnrad wegen fehlender `StartupWMClass`, AppImages brauchen `chmod +x` oder FUSE2, `.deb`-Downloads laufen auf Fedora/Arch nicht direkt und Windows-`.exe`-Programme erfordern manuelle Wine-Prefixes.

**PinguinInstaller** löst genau das mit einem klaren 3-Schritte-Assistenten und integrierter App-Verwaltung:
- **Komplett ohne Root-Rechte (`sudo`)** für alle installierten Apps (`~/Applications`, `~/.local/opt`, `~/.local/share/applications`, `~/.local/bin`).
- **Sichere Analyse vorab:** Liest Metadaten, Icons, PE-Header und `.deb`-`ldd`-Bibliotheken aus, ohne fremde Programme vorher auszuführen.
- **Volle Verwaltung nach der Installation:** **Updaten**, **Downgraden**, **Neu installieren**, **Ordner verschieben**, **Icon ändern**, im **GNOME-Dock anheften/entfernen**, **Terminal-Befehl** anpassen oder **sauber deinstallieren** (inkl. isoliertem Wine-Prefix).
- **Laufzeiten bei Bedarf (On-Demand):** **Wine**, **FUSE2** und **7-Zip** müssen nicht vorab installiert sein — PinguinInstaller kann sie bei Bedarf direkt per Knopfdruck über den System-Paketmanager (`pkexec`) nachinstallieren.

---

## Wie komme ich an PinguinInstaller?

### Option A: Über GitHub herunterladen (für Einsteiger ohne `git`)
1. Öffne [https://github.com/DoctorxCH/PinguinInstaller](https://github.com/DoctorxCH/PinguinInstaller).
2. Klicke auf **Code → Download ZIP** (oder lade das aktuelle Release herunter).
3. Entpacke die ZIP-Datei in einen beliebigen Ordner (z. B. `~/Downloads/PinguinInstaller`).

### Option B: Über Terminal mit `git`
```bash
git clone https://github.com/DoctorxCH/PinguinInstaller.git
cd PinguinInstaller
```

### Option C: App Center / Flatpak (Vorlage enthalten)
Im Verzeichnis [`packaging/flatpak/`](packaging/flatpak/io.github.doctorxch.PinguinInstaller.yml) liegt bereits ein fertiges Flatpak-Manifest inklusive [AppStream-Metadaten](data/io.github.doctorxch.PinguinInstaller.metainfo.xml) für GNOME Software / Flathub.

---

## Voraussetzungen (je Linux-Distribution)

Auf **Fedora Workstation** ist das Grundgerüst bereits vorinstalliert. Falls Pakete fehlen:

- **Fedora:**
  ```bash
  sudo dnf install python3-gobject gtk4 libadwaita python3-pillow p7zip-plugins
  ```
- **Ubuntu / Debian / Linux Mint:**
  ```bash
  sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 python3-pil p7zip-full
  ```
- **Arch Linux / Manjaro / EndeavourOS:**
  ```bash
  sudo pacman -S python-gobject gtk4 libadwaita python-pillow p7zip
  ```

*(Hinweis: **Wine**, `icoextract` und **FUSE2** sind **optional** — du kannst sie bei Bedarf direkt in PinguinInstaller über das Menü **„System-Komponenten“** oder in Schritt 2 mit einem Klick nachinstallieren.)*

---

## Selbst installieren (ohne `sudo`)

```bash
cd PinguinInstaller
./install.sh
```

Das Skript installiert PinguinInstaller vollständig in deinen Benutzerordner (`~/.local/share/pinguin-installer/app`, `~/.local/bin/pinguin-installer`, Menü-Eintrag und SVG-Icon). Den heruntergeladenen Quellordner kannst du danach löschen.

**Deinstallation von PinguinInstaller:**
```bash
./uninstall.sh
```
*(Deine über PinguinInstaller installierten Apps bleiben dabei vollständig erhalten.)*

---

## So funktioniert PinguinInstaller

### Starten & Sprachauswahl
- Starte **PinguinInstaller** über das Anwendungsmenü, per Terminal (`pinguin-installer`) oder per Rechtsklick auf ein Paket → **„Öffnen mit…“**.
- Oben rechts in der Titelleiste sitzt die **Flaggen-Sprachauswahl** (`🇩🇪 DE` / `🇬🇧 EN`) direkt griffbereit.

### Schritt 1 — Paket ablegen oder auswählen
Ziehe eine **`.tar.gz`**, **`.tar.xz`**, **`.tar.bz2`**, **`.tar.zst`**, **`.zip`**, **`.AppImage`**, **`.deb`** oder **`.exe`**-Datei per **Drag & Drop** ins Fenster, klicke auf **„Datei auswählen…“** oder wähle einen Eintrag aus **„Letzte Downloads“**.

### Schritt 2 — Automatische Erkennung & Linux-Vorschläge
- **Archive (`.tar.*`, `.zip`):** Vermeidet doppelte Ordnerverschachtelung, filtert Hilfsprogramme (`chrome-sandbox`, `jbr/bin/jar`) heraus und exportiert scharfe `hicolor`-Icons + `StartupWMClass`.
- **AppImage:** Liest SquashFS-Metadaten sicher aus, prüft `libfuse.so.2` und aktiviert bei Bedarf `--appimage-extract-and-run`.
- **Portable `.deb`:** Entpackt `.deb`-Dateien rein in Python ohne `sudo`/`dpkg`, prüft per `ldd` auf fehlende Fedora-/Systembibliotheken und erstellt bei Bedarf einen `LD_LIBRARY_PATH`-Starter.
- **Windows `.exe` (über Wine):**
  - Jede `.exe`-App erhält ihr **eigenes isoliertes Wine-Prefix** unter `~/Applications/<App>/wineprefix` samt automatisch extrahiertem Windows-Icon.
  - Unterstützt **Portable Apps** und **Setup-Installer** (erkennt die installierte Haupt-`.exe` in `drive_c` automatisch).
  - **Funktioniert gut:** Portable Tools, Editoren (z. B. Notepad++), Utilities, NSIS-/InnoSetup-Installer.
  - **Teilweise:** Ältere .NET- oder Electron-Windows-Apps (benötigen teils Zusatzkomponenten).
  - **Nicht unterstützt:** Hardware-Treiber, Systemdienste, Kernel-Anti-Cheat-Spiele, MS-Store-UWP-Apps.
- **Update / Downgrade / Neuinstallation:** Vergleicht automatisch die installierte Version mit dem Paket und zeigt den passenden Status (`Update`, `Downgrade` oder `Neu installieren`) samt Rollback-Schutz.

### Schritt 3 — Verwalten, Bearbeiten, Verschieben & Deinstallieren
Im Tab **„Installierte Apps“** stehen dir pro App alle Aktionen direkt zur Verfügung:
- **Starten** & **Ordner öffnen**
- **Update / Downgrade…** (neues Paket auswählen, Einstellungen werden übernommen)
- **Einstellungen bearbeiten:** App umbenennen, **Installationsordner verschieben**, **Hauptprogramm ändern**, **Icon austauschen**, **GNOME-Dock-Pin** an-/ausschalten oder **Terminal-Befehl** anpassen
- **Deinstallieren** (entfernt App-Ordner bzw. Wine-Prefix, Starter, Icons, Dock-Eintrag und CLI-Link rückstandsfrei)

---

## Nützliche Terminal-Optionen

```bash
pinguin-installer [DATEI]               # GUI starten (mit DATEI direkt zu Schritt 2)
pinguin-installer --analyze-only DATEI  # Erkannte Metadaten als JSON ausgeben
pinguin-installer --lang de             # Sprache erzwingen (z. B. de oder en)
pinguin-installer --version             # Version anzeigen
```

---

## Neue Sprache hinzufügen

Übersetzungen liegen unter `src/pinguin_installer/locales/<lang>.json` und werden beim Start automatisch erkannt:

1. [`src/pinguin_installer/locales/en.json`](src/pinguin_installer/locales/en.json) nach `src/pinguin_installer/locales/fr.json` kopieren.
2. `"_language_name": "Français"` und `"_flag": "🇫🇷"` setzen und Texte übersetzen.
3. PinguinInstaller neu starten — die neue Sprache erscheint sofort mit Flagge oben rechts!

---

## Fehler melden & Kontaktformular

Über das Brief-Symbol in der Titelleiste (oder im Menü **„Fehler melden / Kontakt“**) öffnet sich ein direktes Kontaktformular mit optionaler Systemdiagnose (OS, Desktop, GTK, Wine, FUSE2):
- **GitHub Issues:** [https://github.com/DoctorxCH/PinguinInstaller/issues](https://github.com/DoctorxCH/PinguinInstaller/issues)

---

## Weitere Pinguin-Apps von DoctorxCH

| App | Beschreibung | Repository |
| --- | --- | --- |
| **PinguinInstaller** | Drag-&-Drop-Installer für Archive, AppImages, `.deb` und `.exe` | [GitHub](https://github.com/DoctorxCH/PinguinInstaller) |
| **PinguinManager** | Task-Manager, Leistungsdiagramme und logische Speicheranalyse | [GitHub](https://github.com/DoctorxCH/PinguinManager) |
| **PinguinTerminal** | Einsteigerfreundliches Terminal mit Live-Erklärungen und 1-Klick-Befehlen | [GitHub](https://github.com/DoctorxCH/PinguinTerminal) |
| **PinguinPhone** | Android-Bildschirmspiegelung, Steuerung und USB-Dateitransfer | [GitHub](https://github.com/DoctorxCH/PinguinPhone) |
| **PinguinShot** | Screenshot-Studio, Anmerkungs-Editor und Tastenkürzel-Manager | [GitHub](https://github.com/DoctorxCH/PinguinShot) |

---

## Projekt unterstützen

PinguinInstaller ist kostenlos und Open Source. Wenn dir die App Zeit spart, kannst du die Entwicklung optional über [buymeacoffee.com/doctorxch](https://buymeacoffee.com/doctorxch) oder per QR-Code unterstützen:

<a href="https://buymeacoffee.com/doctorxch"><img src="src/pinguin_installer/assets/buymeacoffee_qr.png" alt="Buy Me a Coffee QR Code" width="130" /></a>

---

## Autor & Lizenz

- **Autor:** Martin Kurka ([DoctorxCH](https://github.com/DoctorxCH/PinguinInstaller))
- **Lizenz:** MIT — siehe [LICENSE](LICENSE).
