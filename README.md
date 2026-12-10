# XboxToRemote — Cricket 26 LG Magic Remote Bat Controller

Motion-controlled virtual Xbox 360 gamepad and input mapper for **Cricket 26** on Windows. Hold your **LG Magic Remote** hanging down like a real cricket bat (with the **button side as the bat face**), switch shots with `1`–`5`, and control **A / B / X / Y** cleanly using the middle 4 ring buttons while the **entire Wheel button** (`click`, `middle-click`, `Enter`, and `scroll`), **Left Stick footwork**, and **`I / J / K / L`** remain completely unmapped.

---

## Download (Windows `.exe`)

Download the latest standalone **`Cricket26Bat.exe`** from the **[Releases](https://github.com/duval002/xboxtoremote/releases)** page — no Python installation required (requires the **ViGEmBus** driver on Windows).

### Quick Start (Bat Grip Setup)
1. Ensure **ViGEmBus** is installed (`ViGEmBusSetup_x64.msi` is bundled in `.venv` if running from source).
2. Run **`Cricket26Bat.exe`** (click **Switch to Admin** inside the app if Cricket 26 runs as Administrator).
3. Stand holding the Magic Remote like a cricket bat (tip pointing down toward the floor, button surface facing the TV) and click **`Calibrate Bat Grip (2 Swings)`** so your **Straight Drive** and **Off-Side Cut** align 100% accurately to your exact stance.
4. Click **Start Controller**.

> **Moonlight Tip:** In Moonlight TV settings, disable **"Optimize mouse for remote desktop / Absolute mouse"** so swings send edge-free 360° relative gyro motion.

---

## Remote Controls (`v1.4.0`)

| Remote Input | Action in Cricket 26 |
| --- | --- |
| **Bat Swing (Remote held as bat, top/buttons = bat face)** | **Right Stick** shot direction (+ Auto-Power Loft `LT` when speed >= `2.0x` threshold) |
| **Middle Ring `UP` Arrow (Top)** | **Xbox `Y`** — Dive |
| **Middle Ring `DOWN` Arrow (Bottom)** | **Xbox `A`** — Run between wickets / Confirm (double-tap ready) |
| **Middle Ring `LEFT` Arrow (Left)** | **Xbox `X`** — Queue Run |
| **Middle Ring `RIGHT` Arrow (Right)** | **Xbox `B`** — Cancel Run / Back |
| **Whole Wheel Button (Click, Middle-Click, `Enter`, Scroll)** | **Unmapped & Unsuppressed** |
| **Remote `1` – `5`** | Shot styles: `1` Standard, `2` Lofted (`LT`), `3` Defensive (`RT`), `4` Unorthodox (`LB`), `5` Precision (`RB`) |
| **Remote `6` / `7` / `8` / `9` / `0`** | `R3` (Cam / Charge) / `D-Pad Up` / `L3` (Leave) / `Start` / `Back` |
| **Yellow Button (`Right Click`)** | **Xbox `B`** (Cancel / Back) |
| **`F8`** (or **Pause** button) | Pause / Resume controller safely for menus |
| **Left Stick (Foot movement) & `I / J / K / L`** | **Unmapped & Unsuppressed** |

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

# Or run CLI mode / 2-swing bat grip calibrator / speed calibrator
python -u cricket26_bat.py
python -u cricket26_bat.py --calibrate-bat
python -u cricket26_bat.py --calibrate
```

## Building `Cricket26Bat.exe`

```powershell
pip install pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --windowed --name Cricket26Bat --collect-data vgamepad --collect-submodules pynput cricket26_gui.py
```
