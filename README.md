# XboxToRemote — Cricket 26 MetaShot-Style Magic Remote Controller

Motion-controlled virtual Xbox 360 gamepad and input mapper for **Cricket 26** on Windows. Turns an **LG Magic Remote** (or any air-mouse over Sunshine / Moonlight) into a MetaShot-style motion bat with **Raw Input** gyro tracking, smooth 30 ms swing integration, auto-power lofting, and zero game input conflicts — while keeping **Left Stick foot movement** and **`I / J / K / L`** untouched.

---

## Download (Windows `.exe`)

Download the latest standalone **`Cricket26Bat.exe`** from the **[Releases](https://github.com/duval002/xboxtoremote/releases)** page — no Python installation required (requires the **ViGEmBus** driver on Windows).

### Quick Start
1. Ensure **ViGEmBus** is installed (`ViGEmBusSetup_x64.msi` is bundled in `.venv` if running from source).
2. Run **`Cricket26Bat.exe`** (click **Switch to Admin** inside the app if Cricket 26 runs as Administrator).
3. Click **Calibrate Flick (10s)** to tune sensitivity for your TV and remote, then click **Start Controller**.

---

## Remote Controls (MetaShot-Style)

| Remote Input | Action in Cricket 26 |
| --- | --- |
| **Normal Swing (Air-Mouse)** | Grounded shot in swing direction (Right Stick, 0.28s hold) |
| **Hard Power Swing** | **Auto-Loft (`LT`)** for sixes when speed >= 2x threshold |
| **Remote `1` – `5`** | Select shot style: `1` Standard, `2` Lofted (`LT`), `3` Defensive (`RT`), `4` Unorthodox (`LB`), `5` Precision (`RB`) |
| **Scroll Wheel Up / Down** | Cycle all 6 shot styles (includes `LT+RB` Chip) |
| **OK (`Left Click` or `Enter`)** | **Xbox `A` — Run between wickets / Confirm** (instant 140 ms minimum pulse; click-jitter muted so pressing OK never misfires a swing) |
| **Yellow Button / Right Click** | Xbox `B` (Cancel run / Back) |
| **Middle Click** | Xbox `R3` |
| **Remote `6` / `7` / `8` / `9` / `0`** | Xbox `X` (Queue) / `Y` (Dive) / `L3` (Leave) / `Start` / `Back` |
| **Remote Arrow Ring** | Xbox `D-Pad` (`Up` / `Down` / `Left` / `Right`) |
| **`F8`** (or **Pause** button) | Pause / Resume controller safely for menus |
| **Left Stick & `I / J / K / L`** | **Unmapped** |

---

## Running from Source (Windows)

```powershell
git clone https://github.com/duval002/xboxtoremote.git
cd xboxtoremote

py -3 -m venv .venv
.\.venv\Scripts\activate.bat
set VGAMEPAD_SKIP_VIGEMBUS_INSTALL=true
pip install -r requirements.txt

# Launch GUI
python cricket26_gui.py

# Or run CLI mode / 10s calibration / remote key inspector
python -u cricket26_bat.py
python -u cricket26_bat.py --calibrate
python -u cricket26_bat.py --inspect
```

## Building `Cricket26Bat.exe`

```powershell
pip install pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --windowed --name Cricket26Bat --collect-data vgamepad --collect-submodules pynput cricket26_gui.py
```
