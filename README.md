**English** · [Deutsch](README.de.md)

# PinguinInstaller

**Drop an archive, AppImage, `.deb`, or `.exe` — Linux handles the rest.**

PinguinInstaller is a modern **GTK4 + Libadwaita** installation wizard and application manager for Linux. It turns standalone downloads into clean, first-class desktop applications — without requiring `sudo`.

Created by **Martin Kurka ([DoctorxCH](https://github.com/DoctorxCH/PinguinInstaller))** · [☕ Buy Me a Coffee](https://buymeacoffee.com/doctorxch)

---

## About the Project

Installing software outside your distribution's official app store on Linux often feels fragmented: tarballs extract into nested folders with missing icons, `.desktop` files lack `StartupWMClass` (causing generic gear icons in the GNOME Dock), AppImages require manual `chmod +x` and FUSE2 checks, portable `.deb` downloads are tricky on Fedora/Arch, and Windows `.exe` tools require manual Wine prefixes.

**PinguinInstaller** solves all of that with a guided 3-step wizard and built-in app manager:
- **Zero root privileges required** for installing or managing apps (`~/Applications`, `~/.local/opt`, `~/.local/share/applications`, `~/.local/bin`).
- **Safe inspection before execution:** reads metadata, icons, PE headers, and `.deb` `ldd` dependencies without running untrusted binaries.
- **Full lifecycle management:** install, **update**, **downgrade**, **reinstall**, **move folders**, **swap icons**, toggle **GNOME Dock pins**, edit **CLI shortcuts**, or cleanly **uninstall** (including isolated Wine prefixes).
- **On-demand runtime components:** optional runtimes like **Wine**, **FUSE2**, and **7-Zip** are NOT forced upfront — PinguinInstaller installs them on demand via your distro's package manager (`pkexec`) only when you actually need them.

---

## How to Get PinguinInstaller

### Option A: Download ZIP from GitHub (no `git` required)
1. Open [https://github.com/DoctorxCH/PinguinInstaller](https://github.com/DoctorxCH/PinguinInstaller).
2. Click **Code → Download ZIP** (or download the latest release).
3. Extract the ZIP into any folder (e.g. `~/Downloads/PinguinInstaller`).

### Option B: Clone via Terminal
```bash
git clone https://github.com/DoctorxCH/PinguinInstaller.git
cd PinguinInstaller
```

### Option C: App Center / Flatpak (manifest included)
[`packaging/flatpak/io.github.doctorxch.PinguinInstaller.yml`](packaging/flatpak/io.github.doctorxch.PinguinInstaller.yml) and [AppStream metainfo](data/io.github.doctorxch.PinguinInstaller.metainfo.xml) are included for GNOME Software / Flathub packaging.

---

## System Requirements

On **Fedora Workstation**, the base UI libraries are already preinstalled. If anything is missing:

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

*(Wine, `icoextract`, and FUSE2 are **optional** and can be installed directly inside PinguinInstaller via the **System Components** menu or Step 2 whenever you install a `.exe` or older AppImage.)*

---

## Installing PinguinInstaller (no `sudo`)

```bash
cd PinguinInstaller
./install.sh
```

This installs PinguinInstaller into your home directory (`~/.local/share/pinguin-installer/app`, `~/.local/bin/pinguin-installer`, `.desktop` entry, and SVG icon). You can safely delete the downloaded source folder afterwards.

**Uninstall PinguinInstaller:**
```bash
./uninstall.sh
```
*(Apps you installed with PinguinInstaller remain untouched.)*

---

## How It Works

### Launching & Language Switcher
- Launch **PinguinInstaller** from the app menu, via `pinguin-installer`, or via right-click → **Open With…** on any package.
- Switch languages anytime directly in the top bar via the **flag button** (`🇬🇧 EN` / `🇩🇪 DE`).

### Step 1 — Drop or Pick a Package
Drag and drop `.tar.gz`, `.tar.xz`, `.tar.bz2`, `.tar.zst`, `.zip`, `.AppImage`, `.deb`, or `.exe` files onto the window, click **Choose File…**, or pick from **Recent Downloads**.

### Step 2 — Smart Auto-Detection & Linux Suggestions
- **Archives (`.tar.*`, `.zip`):** Extracts without double-nested folders, filters out helper binaries (`chrome-sandbox`, `jbr/bin/jar`), reads Electron/VS Code `.desktop`/JSON metadata, and exports crisp `hicolor` icons.
- **AppImage:** Reads SquashFS metadata safely, checks `libfuse.so.2`, and suggests `--appimage-extract-and-run` if FUSE2 is missing.
- **Portable `.deb`:** Pure-Python `ar` extraction without `sudo` or `dpkg`, runs an automatic `ldd` compatibility check, and generates an `LD_LIBRARY_PATH` wrapper when Debian system libraries are bundled.
- **Windows `.exe` (via Wine):**
  - Isolates each app in its own `wineprefix` inside `~/Applications/<App>/wineprefix` and extracts the Windows `.exe` icon automatically.
  - Supports **Portable Apps** and **Setup Installers** (auto-detecting the installed main `.exe` in `drive_c`).
  - **What works well:** Portable tools, editors (e.g. Notepad++), utilities, NSIS / Inno Setup installers.
  - **Partial:** Older .NET / Electron Windows apps (may require extra Wine components).
  - **Not supported:** Hardware drivers, system services, kernel anti-cheat games, MS Store UWP apps.
- **Update / Downgrade / Reinstall:** Automatically compares installed vs. package versions and shows the appropriate badge (`Update`, `Downgrade`, or `Reinstall`) with atomic rollback safety.

### Step 3 — Manage, Edit, Move & Uninstall
Open the **Installed Apps** tab to:
- **Launch** or **Open Folder**
- **Update / Downgrade** directly by picking a new package version
- **Edit Settings** anytime: rename the app, **move** its installation folder, change its **main executable**, replace its **app icon**, toggle **GNOME Dock pin**, or update its **CLI command** in `~/.local/bin`
- **Uninstall** cleanly (removes app folder/Wine prefix, `.desktop` files, icons, dock shortcut, and CLI link)

---

## CLI Options

```bash
pinguin-installer [FILE]               # Open GUI (or jump straight to Step 2 with FILE)
pinguin-installer --analyze-only FILE  # Print detected metadata as JSON
pinguin-installer --lang de            # Override UI language (e.g. de or en)
pinguin-installer --version             # Show version
```

---

## Adding a New Language

Translations live in `src/pinguin_installer/locales/<lang>.json` and are auto-discovered at startup:

1. Copy [`src/pinguin_installer/locales/en.json`](src/pinguin_installer/locales/en.json) to `src/pinguin_installer/locales/fr.json` (for example).
2. Set `"_language_name": "Français"` and `"_flag": "🇫🇷"`, then translate the values.
3. Restart PinguinInstaller — the new language appears automatically in the top-bar flag menu!

---

## Bug Reports & Contact

Use the built-in **Report Bug / Contact** button (envelope icon in the top bar) inside PinguinInstaller to compose a report with optional anonymized system diagnostics and send it directly via:
- **GitHub Issues:** [https://github.com/DoctorxCH/PinguinInstaller/issues](https://github.com/DoctorxCH/PinguinInstaller/issues)

---

## Packaging & Validation

```bash
desktop-file-validate data/io.github.doctorxch.PinguinInstaller.desktop
appstreamcli validate --no-net data/io.github.doctorxch.PinguinInstaller.metainfo.xml
```

## More Pinguin Apps by DoctorxCH

| App | Description | Repository |
| --- | --- | --- |
| **PinguinInstaller** | Drag & drop installer for archives, AppImages, `.deb`, and `.exe` | [GitHub](https://github.com/DoctorxCH/PinguinInstaller) |
| **PinguinManager** | Task Manager, performance graphs, and logical storage analyzer | [GitHub](https://github.com/DoctorxCH/PinguinManager) |
| **PinguinTerminal** | Beginner-friendly terminal with live explanations and 1-click commands | [GitHub](https://github.com/DoctorxCH/PinguinTerminal) |
| **PinguinPhone** | Android screen mirroring, control, and USB file transfer | [GitHub](https://github.com/DoctorxCH/PinguinPhone) |
| **PinguinShot** | Screenshot studio, annotation editor, and system shortcut manager | [GitHub](https://github.com/DoctorxCH/PinguinShot) |

---

## Support

PinguinInstaller is free and open source. If it saves you time, you can optionally support its development at [buymeacoffee.com/doctorxch](https://buymeacoffee.com/doctorxch) or via the QR code:

<a href="https://buymeacoffee.com/doctorxch"><img src="src/pinguin_installer/assets/buymeacoffee_qr.png" alt="Buy Me a Coffee QR Code" width="130" /></a>

---

## Author & License

- **Author:** Martin Kurka ([DoctorxCH](https://github.com/DoctorxCH/PinguinInstaller))
- **License:** MIT — see [LICENSE](LICENSE).
