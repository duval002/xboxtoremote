# XboxToRemote — Cricket 26 Magic Remote Bat Controller

Motion-controlled virtual Xbox 360 gamepad and input mapper for **Cricket 26** on Windows. Turns an **LG Magic Remote** (or any air-mouse over Sunshine / Moonlight) into responsive Right Stick batting shots, timing triggers/modifiers, and controller buttons while keeping **Left Stick foot movement** and **`I / J / K / L`** untouched.

---

## Download (Windows `.exe`)

Download the latest standalone **`Cricket26Bat.exe`** from the **[Releases](https://github.com/aryagowda002/xboxtoremote/releases)** page — no Python installation required (requires the **ViGEmBus** driver on Windows).

### Quick Start
1. Ensure **ViGEmBus** is installed (`ViGEmBusSetup_x64.msi` is also bundled in `vgamepad` if running from source).
2. Run **`Cricket26Bat.exe`** (click **Switch to Admin** inside the app if Cricket 26 runs as Administrator).
3. Click **Calibrate Flick (10s)** to tune `swing_threshold` for your TV resolution and remote speed, then click **Start Controller**.

---

## Remote Controls

| Remote Input | Action in Cricket 26 |
| --- | --- |
| **Flick Remote (Air-Mouse)** | Play shot (Right Stick direction) |
| **Remote `1` – `5`** | Select shot style: `1` Standard, `2` Lofted (`LT`), `3` Defensive (`RT`), `4` Unorthodox (`LB`), `5` Precision (`RB`) |
| **Scroll Wheel Up / Down** | Cycle all 6 shot styles (includes `LT+RB` Chip) |
| **OK (Left Click) — Quick Tap** | Xbox `A` (Run between wickets / Confirm) |
| **OK (Left Click) — Hold + Flick** | Play `ok_hold_modifier` (`LT` Lofted by default when in Standard mode) |
| **Yellow Button / Right Click** | Xbox `B` (Cancel run / Back) |
| **Middle Click** | Xbox `R3` |
| **Remote `6` / `7` / `8` / `9` / `0`** | Xbox `X` (Queue) / `Y` (Dive) / `L3` (Leave) / `Start` / `Back` |
| **Remote Arrow Ring** | Xbox `D-Pad` (`Up` / `Down` / `Left` / `Right`) |
| **`F8`** (or **Pause** button) | Pause / Resume controller safely for menus |
| **Left Stick & `I / J / K / L`** | **Unmapped** |

---

## Running from Source (Windows)

```powershell
git clone https://github.com/aryagowda002/xboxtoremote.git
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
