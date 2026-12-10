"""MetaShot-style LG Magic Remote / air-mouse to virtual Xbox 360 bat controller for Cricket 26."""

from __future__ import annotations

import argparse
import collections
import ctypes
from ctypes import wintypes
import dataclasses
import json
import math
import os
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Tuple

from pynput import keyboard, mouse

APP_DIR = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
)
DEFAULT_CONFIG_PATH = APP_DIR / "config.json"

RESOLUTION_THRESHOLDS = {
    "1080p": 60.0,
    "4k": 115.0,
}

SHOT_MODE_ORDER = ("NONE", "LT", "RT", "LB", "RB", "LT+RB")

SHOT_MODE_LABELS = {
    "NONE": "Standard",
    "LT": "Aggressive / Lofted (LT)",
    "RT": "Defensive (RT)",
    "LB": "Unorthodox (LB)",
    "RB": "Precision (RB)",
    "LT+RB": "Chip (LT+RB)",
}

SHOT_MODE_PARTS = {
    "NONE": (),
    "LT": ("LT",),
    "RT": ("RT",),
    "LB": ("LB",),
    "RB": ("RB",),
    "LT+RB": ("LT", "RB"),
}

DIGITAL_XBOX_BUTTONS = (
    "A",
    "B",
    "X",
    "Y",
    "LB",
    "RB",
    "L3",
    "R3",
    "DPAD_UP",
    "DPAD_DOWN",
    "DPAD_LEFT",
    "DPAD_RIGHT",
    "START",
    "BACK",
)

TRIGGER_XBOX_TARGETS = ("LT", "RT")
VALID_XBOX_TARGETS = frozenset((*DIGITAL_XBOX_BUTTONS, *TRIGGER_XBOX_TARGETS))

DEFAULT_UNMAPPED_KEYS = ("i", "j", "k", "l")

DEFAULT_SHOT_MODE_KEYS = {
    "1": "NONE",
    "2": "LT",
    "3": "RT",
    "4": "LB",
    "5": "RB",
}

DEFAULT_MOUSE_BUTTON_MAP = {
    "right": "B",
}

DEFAULT_KEY_BUTTON_MAP = {
    "up": "Y",
    "down": "A",
    "left": "X",
    "right": "B",
    "6": "R3",
    "7": "DPAD_UP",
    "8": "L3",
    "9": "START",
    "0": "BACK",
}

BAT_ORIENTATION_PRESETS: dict[str, tuple[str, tuple[float, float], tuple[float, float]]] = {
    "standard": ("Standard (Tip Forward=Straight, Right=Off)", (0.0, -1.0), (1.0, 0.0)),
    "bat_flip_h": ("Bat Mirror L/R (Swap Off/Leg)", (0.0, -1.0), (-1.0, 0.0)),
    "bat_rot_90_cw": ("Bat Sideways 90 deg CW", (1.0, 0.0), (0.0, 1.0)),
    "bat_rot_90_ccw": ("Bat Sideways 90 deg CCW", (-1.0, 0.0), (0.0, -1.0)),
    "bat_flip_v": ("Bat Flip Up/Down", (0.0, 1.0), (1.0, 0.0)),
    "bat_flip_both": ("Bat Flipped 180 deg", (0.0, 1.0), (-1.0, 0.0)),
}

# Timing & MetaShot swing integration constants
PRE_SWING_COMMIT_DELAY = 0.010       # 10 ms lead only when modifier was not pre-committed
SWING_WINDOW_SECONDS = 0.032         # 32 ms active stroke lookback window
SWING_CONFIRM_SECONDS = 0.016        # 16 ms confirm with backlift-reversal guard
SWING_CONFIRM_MAX_SECONDS = 0.026    # Cap if stroke reverses onto stronger forward swing
ABS_TELEPORT_GAP_SECONDS = 0.450     # Only treat huge single-packet jumps as cursor wakeups
ABS_TELEPORT_MAX_PX = 380.0
MIN_NET_SWING_MAG = 2.5
FOLLOW_THROUGH_GUARD_SECONDS = 0.140 # Settling time after stick returns to neutral
ABORTABLE_SHOT_MIN_HOLD = 0.060      # Allow Run (A) / Cancel (B) to clear hold after 60 ms
MIN_BUTTON_HOLD_DEFAULT = 0.065      # 4 frames @ 60Hz so button taps register yet allow double-taps
MIN_BUTTON_HOLD_OVERRIDES = {"A": 0.075}
DOUBLE_TAP_RELEASE_GAP = 0.018       # Clean gap when re-tapping before a delayed release finishes

CALIBRATION_DURATION_SECONDS = 10.0
CALIBRATION_NOISE_FLOOR = 15.0
CALIBRATION_GAP_SECONDS = 0.14
CALIBRATION_TARGET_RATIO = 0.60
MIN_CALIBRATED_THRESHOLD = 20

COMPASS_SECTORS = (
    "Up",
    "Up-Right",
    "Right",
    "Down-Right",
    "Down",
    "Down-Left",
    "Left",
    "Up-Left",
)

# Win32 constants for hooks & raw mouse input
_WM_INPUT = 0x00FF
_WM_CLOSE = 0x0010
_WM_DESTROY = 0x0002
_WM_LBUTTONDOWN = 0x0201
_WM_LBUTTONUP = 0x0202
_WM_RBUTTONDOWN = 0x0204
_WM_RBUTTONUP = 0x0205
_WM_MBUTTONDOWN = 0x0207
_WM_MBUTTONUP = 0x0208
_WM_KEYDOWN = 0x0100
_WM_KEYUP = 0x0101
_WM_SYSKEYDOWN = 0x0104
_WM_SYSKEYUP = 0x0105

_RIM_TYPEMOUSE = 0
_RID_INPUT = 0x10000003
_RIDEV_INPUTSINK = 0x00000100
_MOUSE_MOVE_ABSOLUTE = 0x01
_MOUSE_VIRTUAL_DESKTOP = 0x02

_VK_TO_NAME = {
    0x0D: "enter",
    0x25: "left",
    0x26: "up",
    0x27: "right",
    0x28: "down",
    0x08: "backspace",
    0x1B: "esc",
    0x20: "space",
    0xBD: "-",
}
for _digit in range(10):
    _VK_TO_NAME[0x30 + _digit] = str(_digit)
    _VK_TO_NAME[96 + _digit] = str(_digit)
for _letter in range(26):
    _VK_TO_NAME[0x41 + _letter] = chr(ord("a") + _letter)
for _fn in range(1, 13):
    _VK_TO_NAME[0x70 + _fn - 1] = f"f{_fn}"

_NAME_TO_VKS: dict[str, tuple[int, ...]] = {}
for _vk_code, _kname in _VK_TO_NAME.items():
    _NAME_TO_VKS.setdefault(_kname, ())
    _NAME_TO_VKS[_kname] = (*_NAME_TO_VKS[_kname], _vk_code)


def _normalize_2d(vx: float, vy: float) -> Tuple[float, float]:
    """Normalize a 2D vector, raising ValueError if zero-length."""
    mag = math.hypot(vx, vy)
    if mag <= 1e-6:
        raise ValueError("Calibration vector cannot be zero length.")
    return (vx / mag, vy / mag)


def build_bat_basis_from_swings(
    forward_raw: Tuple[float, float],
    right_raw: Tuple[float, float],
) -> tuple[Tuple[float, float], Tuple[float, float]]:
    """Build orthonormal `(forward_vec, right_vec)` axes from Straight & Off-Cut swings."""
    fx, fy = _normalize_2d(float(forward_raw[0]), float(forward_raw[1]))
    rx, ry = _normalize_2d(float(right_raw[0]), float(right_raw[1]))
    dot = rx * fx + ry * fy
    ortho_x = rx - dot * fx
    ortho_y = ry - dot * fy
    ortho_mag = math.hypot(ortho_x, ortho_y)
    if ortho_mag < 0.25:
        raise ValueError(
            "Straight Drive and Off-Side swings were too similar in angle. "
            "Swing Straight forward for Step 1 and cleanly right/off-side for Step 2."
        )
    return (round(fx, 4), round(fy, 4)), (
        round(ortho_x / ortho_mag, 4),
        round(ortho_y / ortho_mag, 4),
    )


def project_bat_stick(
    dx: float,
    dy: float,
    forward_vec: Tuple[float, float],
    right_vec: Tuple[float, float],
) -> Tuple[float, float]:
    """Project raw sensor delta `(dx, dy)` onto calibrated `(stick_x, stick_y)` bat axes."""
    proj_x = dx * right_vec[0] + dy * right_vec[1]
    proj_y = dx * forward_vec[0] + dy * forward_vec[1]
    mag = math.hypot(proj_x, proj_y)
    if mag <= 1e-6:
        return (0.0, 0.0)
    return clamp_unit(proj_x / mag), clamp_unit(proj_y / mag)


@dataclasses.dataclass(frozen=True)
class BatConfig:
    """Validated runtime settings and remote bindings for Cricket 26."""

    resolution_preset: str
    swing_threshold: float
    hold_time: float
    cooldown: float
    poll_hz: float
    bat_orientation: str
    bat_forward_vec: Tuple[float, float]
    bat_right_vec: Tuple[float, float]
    auto_power_loft: bool
    power_loft_multiplier: float
    suppress_game_inputs: bool
    unmapped_keys: frozenset[str]
    shot_mode_keys: dict[str, str]
    mouse_button_map: dict[str, str]
    key_button_map: dict[str, str]
    preset_auto_applied: bool = False


def build_default_config_dict() -> dict:
    """Return default config.json values tuned for LG Magic Remote & Cricket 26."""
    _, fwd, right = BAT_ORIENTATION_PRESETS["standard"]
    return {
        "resolution_preset": "1080p",
        "swing_threshold": 60,
        "hold_time": 0.20,
        "cooldown": 0.35,
        "poll_hz": 125,
        "bat_orientation": "standard",
        "bat_forward_vec": [fwd[0], fwd[1]],
        "bat_right_vec": [right[0], right[1]],
        "auto_power_loft": True,
        "power_loft_multiplier": 2.0,
        "suppress_game_inputs": True,
        "unmapped_keys": list(DEFAULT_UNMAPPED_KEYS),
        "shot_mode_keys": dict(DEFAULT_SHOT_MODE_KEYS),
        "mouse_button_map": dict(DEFAULT_MOUSE_BUTTON_MAP),
        "key_button_map": dict(DEFAULT_KEY_BUTTON_MAP),
    }


def ensure_config_file(path: Path) -> bool:
    """Create a default config.json at `path` if missing; return True if created."""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(build_default_config_dict(), handle, indent=2)
        handle.write("\n")
    return True


def save_config_fields(config_path: Path, updates: dict) -> BatConfig:
    """Atomically update config.json, validate, and return loaded BatConfig."""
    ensure_config_file(config_path)
    with config_path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)

    candidate = dict(data)
    candidate.update(updates)
    temp_path = config_path.with_suffix(".json.tmp")
    with temp_path.open("w", encoding="utf-8") as handle:
        json.dump(candidate, handle, indent=2)
        handle.write("\n")
    try:
        validated = load_config(temp_path)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
    temp_path.replace(config_path)
    return validated


def _validate_target_map(
    raw_map: object,
    map_name: str,
    valid_targets: frozenset[str],
    forbidden_keys: frozenset[str] = frozenset(),
) -> dict[str, str]:
    """Normalize and validate a key/button -> target mapping dict."""
    if not isinstance(raw_map, dict):
        raise ValueError(f"{map_name} must be a JSON object.")
    cleaned: dict[str, str] = {}
    for raw_key, raw_target in raw_map.items():
        key = str(raw_key).strip().lower()
        target = str(raw_target).strip().upper()
        if not key:
            raise ValueError(f"{map_name} cannot contain an empty key.")
        if key == "f8":
            raise ValueError(f"{map_name} cannot bind 'f8' (reserved for Pause/Active toggle).")
        if key in forbidden_keys:
            raise ValueError(f"{map_name} cannot bind unmapped key '{key}'.")
        if target not in valid_targets:
            valid_list = ", ".join(sorted(valid_targets))
            raise ValueError(
                f"Invalid target '{target}' for '{key}' in {map_name}. "
                f"Valid targets: {valid_list}"
            )
        cleaned[key] = target
    return cleaned


def load_config(path: Path) -> BatConfig:
    """Load and validate configuration from a JSON file."""
    with path.open("r", encoding="utf-8") as handle:
        raw = json.load(handle)

    preset = str(raw.get("resolution_preset", "1080p")).strip().lower()
    if preset not in RESOLUTION_THRESHOLDS and preset != "custom":
        valid = ", ".join([*RESOLUTION_THRESHOLDS.keys(), "custom"])
        raise ValueError(f"Invalid resolution_preset '{preset}'. Choose one of: {valid}")

    raw_threshold = raw.get("swing_threshold")
    preset_auto_applied = False
    if raw_threshold is None:
        if preset == "custom":
            raise ValueError("swing_threshold is required when resolution_preset is 'custom'.")
        swing_threshold = RESOLUTION_THRESHOLDS[preset]
        preset_auto_applied = True
    elif preset == "4k" and float(raw_threshold) == RESOLUTION_THRESHOLDS["1080p"]:
        swing_threshold = RESOLUTION_THRESHOLDS["4k"]
        preset_auto_applied = True
    else:
        swing_threshold = float(raw_threshold)

    hold_time = float(raw.get("hold_time", 0.20))
    cooldown = float(raw.get("cooldown", 0.35))
    poll_hz = float(raw.get("poll_hz", 125))
    bat_orientation = str(raw.get("bat_orientation", "standard")).strip().lower()
    if bat_orientation in BAT_ORIENTATION_PRESETS:
        _, default_fwd, default_right = BAT_ORIENTATION_PRESETS[bat_orientation]
    elif bat_orientation == "custom":
        default_fwd, default_right = (0.0, -1.0), (1.0, 0.0)
    else:
        valid_orient = ", ".join([*BAT_ORIENTATION_PRESETS.keys(), "custom"])
        raise ValueError(f"Invalid bat_orientation '{bat_orientation}'. Choose one of: {valid_orient}")

    raw_fwd = raw.get("bat_forward_vec", list(default_fwd))
    raw_right = raw.get("bat_right_vec", list(default_right))
    if not (isinstance(raw_fwd, list) and len(raw_fwd) == 2):
        raise ValueError("bat_forward_vec must be a 2-element JSON array [x, y].")
    if not (isinstance(raw_right, list) and len(raw_right) == 2):
        raise ValueError("bat_right_vec must be a 2-element JSON array [x, y].")
    if bat_orientation in BAT_ORIENTATION_PRESETS and "bat_orientation" in raw and (
        "bat_forward_vec" not in raw or "bat_right_vec" not in raw
    ):
        bat_forward_vec, bat_right_vec = default_fwd, default_right
    else:
        bat_forward_vec, bat_right_vec = build_bat_basis_from_swings(
            (float(raw_fwd[0]), float(raw_fwd[1])),
            (float(raw_right[0]), float(raw_right[1])),
        )

    auto_power_loft = bool(raw.get("auto_power_loft", True))
    power_loft_multiplier = float(raw.get("power_loft_multiplier", 2.0))
    suppress_game_inputs = bool(raw.get("suppress_game_inputs", True))

    if swing_threshold <= 0:
        raise ValueError("swing_threshold must be > 0.")
    if hold_time <= 0:
        raise ValueError("hold_time must be > 0.")
    if cooldown < 0:
        raise ValueError("cooldown must be >= 0.")
    if poll_hz <= 0:
        raise ValueError("poll_hz must be > 0.")
    if power_loft_multiplier < 1.1:
        raise ValueError("power_loft_multiplier must be >= 1.1.")

    raw_unmapped = raw.get("unmapped_keys", list(DEFAULT_UNMAPPED_KEYS))
    if not isinstance(raw_unmapped, list):
        raise ValueError("unmapped_keys must be a JSON array.")
    unmapped_keys = frozenset(str(k).strip().lower() for k in raw_unmapped if str(k).strip())
    wheel_forbidden = frozenset({"enter"})

    shot_mode_keys = _validate_target_map(
        raw.get("shot_mode_keys", DEFAULT_SHOT_MODE_KEYS),
        "shot_mode_keys",
        frozenset(SHOT_MODE_ORDER),
        forbidden_keys=unmapped_keys | wheel_forbidden,
    )
    mouse_button_map = _validate_target_map(
        raw.get("mouse_button_map", DEFAULT_MOUSE_BUTTON_MAP),
        "mouse_button_map",
        VALID_XBOX_TARGETS,
        forbidden_keys=frozenset({"left", "middle"}),
    )

    key_button_map = _validate_target_map(
        raw.get("key_button_map", DEFAULT_KEY_BUTTON_MAP),
        "key_button_map",
        VALID_XBOX_TARGETS,
        forbidden_keys=unmapped_keys | wheel_forbidden,
    )
    overlap = set(shot_mode_keys) & set(key_button_map)
    if overlap:
        raise ValueError(
            f"Keys bound in both shot_mode_keys and key_button_map: {', '.join(sorted(overlap))}"
        )

    return BatConfig(
        resolution_preset=preset,
        swing_threshold=swing_threshold,
        hold_time=hold_time,
        cooldown=cooldown,
        poll_hz=poll_hz,
        bat_orientation=bat_orientation,
        bat_forward_vec=bat_forward_vec,
        bat_right_vec=bat_right_vec,
        auto_power_loft=auto_power_loft,
        power_loft_multiplier=power_loft_multiplier,
        suppress_game_inputs=suppress_game_inputs,
        unmapped_keys=unmapped_keys,
        shot_mode_keys=shot_mode_keys,
        mouse_button_map=mouse_button_map,
        key_button_map=key_button_map,
        preset_auto_applied=preset_auto_applied,
    )


def normalize_key(key: keyboard.Key | keyboard.KeyCode | None) -> str | None:
    """Convert a pynput key event into a lowercase config key name."""
    if key is None:
        return None
    if isinstance(key, keyboard.Key):
        return key.name.lower() if key.name else None
    if isinstance(key, keyboard.KeyCode):
        vk = getattr(key, "vk", None)
        if isinstance(vk, int) and vk in _VK_TO_NAME:
            return _VK_TO_NAME[vk]
        char = getattr(key, "char", None)
        if char and len(char) == 1 and ord(char) >= 32 and ord(char) != 127:
            return char.lower()
    return None


def describe_direction(stick_x: float, stick_y: float) -> str:
    """Describe unit stick coordinates as a compass label and numeric pair."""
    angle = math.degrees(math.atan2(stick_x, stick_y)) % 360.0
    sector_idx = int((angle + 22.5) // 45.0) % 8
    return f"{COMPASS_SECTORS[sector_idx]} (x={stick_x:+.2f}, y={stick_y:+.2f})"


def clamp_unit(value: float) -> float:
    """Clamp a normalized stick axis to [-1.0, 1.0] to prevent short overflow."""
    return max(-1.0, min(1.0, value))


class _RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [
        ("dwType", wintypes.DWORD),
        ("dwSize", wintypes.DWORD),
        ("hDevice", wintypes.HANDLE),
        ("wParam", wintypes.WPARAM),
    ]


class _RAWMOUSE_BUTTONS(ctypes.Structure):
    _fields_ = [
        ("usButtonFlags", wintypes.USHORT),
        ("usButtonData", wintypes.USHORT),
    ]


class _RAWMOUSE_UNION(ctypes.Union):
    _fields_ = [
        ("ulButtons", wintypes.ULONG),
        ("buttons", _RAWMOUSE_BUTTONS),
    ]


class _RAWMOUSE(ctypes.Structure):
    _fields_ = [
        ("usFlags", wintypes.USHORT),
        ("u", _RAWMOUSE_UNION),
        ("ulRawButtons", wintypes.ULONG),
        ("lLastX", wintypes.LONG),
        ("lLastY", wintypes.LONG),
        ("ulExtraInformation", wintypes.ULONG),
    ]


class _RAWINPUT_MOUSE(ctypes.Structure):
    _fields_ = [
        ("header", _RAWINPUTHEADER),
        ("mouse", _RAWMOUSE),
    ]


class _RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [
        ("usUsagePage", wintypes.USHORT),
        ("usUsage", wintypes.USHORT),
        ("dwFlags", wintypes.DWORD),
        ("hwndTarget", wintypes.HWND),
    ]


def enable_dpi_awareness() -> None:
    """Enable DPI awareness so CLI and GUI compute identical screen-space motion."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class _HighResTimer:
    """Temporarily request 1 ms Windows scheduler resolution for low-latency timing."""

    def __init__(self, period_ms: int = 1) -> None:
        self._period_ms = period_ms
        self._active = False

    def __enter__(self) -> "_HighResTimer":
        if sys.platform == "win32":
            try:
                winmm = ctypes.windll.winmm
                winmm.timeBeginPeriod.argtypes = (wintypes.UINT,)
                winmm.timeBeginPeriod.restype = wintypes.UINT
                if winmm.timeBeginPeriod(self._period_ms) == 0:
                    self._active = True
            except Exception:
                pass
        return self

    def __exit__(self, *_args) -> None:
        if self._active and sys.platform == "win32":
            try:
                winmm = ctypes.windll.winmm
                winmm.timeEndPeriod.argtypes = (wintypes.UINT,)
                winmm.timeEndPeriod.restype = wintypes.UINT
                winmm.timeEndPeriod(self._period_ms)
            except Exception:
                pass
            self._active = False


def _configure_win32_window_apis():
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    if not getattr(user32, "_c26_configured", False):
        user32.GetForegroundWindow.argtypes = ()
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.WindowFromPoint.argtypes = (wintypes.POINT,)
        user32.WindowFromPoint.restype = wintypes.HWND
        user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        user32.GetClassNameW.restype = ctypes.c_int
        user32._c26_configured = True
    return user32, kernel32


def is_own_process_foreground() -> bool:
    """Return True if the active Windows foreground window belongs to this process."""
    if sys.platform != "win32":
        return False
    try:
        user32, _ = _configure_win32_window_apis()
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value == os.getpid()
    except Exception:
        return False


def is_point_on_own_or_shell(pt_x: int, pt_y: int) -> bool:
    """Return True if screen coordinates hit this app's GUI or the Windows shell taskbar."""
    if sys.platform != "win32":
        return False
    try:
        user32, _ = _configure_win32_window_apis()
        hwnd = user32.WindowFromPoint(wintypes.POINT(int(pt_x), int(pt_y)))
        if not hwnd:
            return False
        root = user32.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT = 2
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(root, ctypes.byref(pid))
        if pid.value == os.getpid():
            return True
        cls_buf = ctypes.create_unicode_buffer(64)
        if user32.GetClassNameW(root, cls_buf, 64) > 0:
            if cls_buf.value in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd", "NotifyIconOverflowWindow"):
                return True
        return False
    except Exception:
        return False


def is_process_admin() -> bool:
    """Return True if the current process runs with Administrator privileges."""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def is_foreground_process_elevated() -> bool:
    """Return True if the foreground window's process is running elevated (Admin)."""
    if sys.platform != "win32":
        return False
    try:
        user32, _ = _configure_win32_window_apis()
        kernel32 = ctypes.windll.kernel32
        advapi32 = ctypes.windll.advapi32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value or pid.value == os.getpid():
            return False

        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        advapi32.OpenProcessToken.argtypes = (
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        )
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = (
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        )
        advapi32.GetTokenInformation.restype = wintypes.BOOL

        proc = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not proc:
            return True  # Access denied from non-admin strongly indicates elevated target
        token = wintypes.HANDLE()
        try:
            if not advapi32.OpenProcessToken(proc, 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
                return False
            elevation = wintypes.DWORD(0)
            ret_len = wintypes.DWORD(0)
            if advapi32.GetTokenInformation(
                token, 20, ctypes.byref(elevation), ctypes.sizeof(elevation), ctypes.byref(ret_len)
            ):
                return bool(elevation.value)
            return False
        finally:
            if token.value:
                kernel32.CloseHandle(token)
            kernel32.CloseHandle(proc)
    except Exception:
        return False


class RawMouseMotionSource:
    """Reads event-driven Windows Raw Input mouse/gyro deltas with cursor fallback."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._samples: collections.deque[tuple[float, float, float]] = collections.deque(maxlen=512)
        self._motion_event = threading.Event()
        self._last_raw_perf = 0.0
        self._last_abs: Tuple[float, float] | None = None
        self._last_abs_perf = 0.0
        self._ignore_abs_until = 0.0
        self._last_mode = "fallback"
        self._fallback_prev: Tuple[float, float] | None = None
        self._thread: threading.Thread | None = None
        self._hwnd: wintypes.HWND | None = None
        self._ready = threading.Event()
        self._started = False

    def start(self) -> None:
        """Start the hidden Win32 Raw Input message loop if on Windows."""
        if sys.platform != "win32" or self._started:
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=1.5)
        self._started = True

    def stop(self) -> None:
        """Close the Raw Input message window cleanly."""
        self._motion_event.set()
        if not self._started:
            return
        self._started = False
        if self._hwnd:
            try:
                user32 = ctypes.windll.user32
                user32.PostMessageW(self._hwnd, _WM_CLOSE, 0, 0)
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._hwnd = None
        self._thread = None

    def wake(self) -> None:
        """Wake any thread waiting in wait_motion."""
        self._motion_event.set()

    def wait_motion(self, timeout: float) -> bool:
        """Sleep up to `timeout` seconds, returning early as soon as Raw Input arrives."""
        triggered = self._motion_event.wait(timeout=max(0.0, timeout))
        if triggered:
            self._motion_event.clear()
        return triggered

    def get_input_mode(self) -> str:
        """Return latest detected motion mode ('relative', 'absolute', or 'fallback')."""
        with self._lock:
            return self._last_mode

    def reset(self, fallback_pos: Tuple[float, float] | None, ignore_abs_sec: float = 0.04) -> None:
        """Discard buffered motion (used after swings, OK clicks, and unpausing)."""
        now_perf = time.perf_counter()
        with self._lock:
            self._samples.clear()
            self._last_abs = None
            self._last_abs_perf = 0.0
            self._ignore_abs_until = now_perf + max(0.0, ignore_abs_sec)
            self._fallback_prev = fallback_pos
        self._motion_event.clear()

    def drain_samples(
        self, fallback_pos: Tuple[float, float] | None, now_perf: float | None = None
    ) -> list[tuple[float, float, float]]:
        """Return timestamped `(t_perf, dx, dy)` samples since last drain."""
        now = time.perf_counter() if now_perf is None else now_perf
        with self._lock:
            has_recent_raw = (now - self._last_raw_perf) <= 0.12
            if self._samples or has_recent_raw:
                drained = list(self._samples)
                self._samples.clear()
                self._fallback_prev = fallback_pos
                return drained

            self._last_mode = "fallback"
            if fallback_pos is None:
                self._fallback_prev = None
                return []
            if self._fallback_prev is None:
                self._fallback_prev = fallback_pos
                return []

            dx = fallback_pos[0] - self._fallback_prev[0]
            dy = fallback_pos[1] - self._fallback_prev[1]
            self._fallback_prev = fallback_pos
            if dx == 0.0 and dy == 0.0:
                return []
            return [(now, dx, dy)]

    def drain_delta(self, fallback_pos: Tuple[float, float] | None) -> Tuple[float, float]:
        """Sum available deltas into `(dx, dy)` for legacy callers."""
        samples = self.drain_samples(fallback_pos)
        if not samples:
            return 0.0, 0.0
        return sum(s[1] for s in samples), sum(s[2] for s in samples)

    def _run_loop(self) -> None:
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            wndproc_type = ctypes.WINFUNCTYPE(
                ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
            )

            class WNDCLASSEXW(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.UINT),
                    ("style", wintypes.UINT),
                    ("lpfnWndProc", wndproc_type),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR),
                    ("hIconSm", wintypes.HICON),
                ]

            user32.DefWindowProcW.argtypes = (
                wintypes.HWND,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
            )
            user32.DefWindowProcW.restype = ctypes.c_ssize_t
            user32.RegisterClassExW.argtypes = (ctypes.POINTER(WNDCLASSEXW),)
            user32.RegisterClassExW.restype = wintypes.ATOM
            user32.UnregisterClassW.argtypes = (wintypes.LPCWSTR, wintypes.HINSTANCE)
            user32.UnregisterClassW.restype = wintypes.BOOL
            user32.CreateWindowExW.argtypes = (
                wintypes.DWORD,
                wintypes.LPCWSTR,
                wintypes.LPCWSTR,
                wintypes.DWORD,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.HWND,
                wintypes.HMENU,
                wintypes.HINSTANCE,
                wintypes.LPVOID,
            )
            user32.CreateWindowExW.restype = wintypes.HWND
            user32.DestroyWindow.argtypes = (wintypes.HWND,)
            user32.DestroyWindow.restype = wintypes.BOOL
            user32.PostMessageW.argtypes = (
                wintypes.HWND,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
            )
            user32.PostMessageW.restype = wintypes.BOOL
            user32.PostQuitMessage.argtypes = (ctypes.c_int,)
            user32.PostQuitMessage.restype = None
            user32.GetMessageW.argtypes = (
                ctypes.POINTER(wintypes.MSG),
                wintypes.HWND,
                wintypes.UINT,
                wintypes.UINT,
            )
            user32.GetMessageW.restype = wintypes.BOOL
            user32.RegisterRawInputDevices.argtypes = (
                ctypes.POINTER(_RAWINPUTDEVICE),
                wintypes.UINT,
                wintypes.UINT,
            )
            user32.RegisterRawInputDevices.restype = wintypes.BOOL
            user32.GetRawInputData.argtypes = (
                wintypes.HANDLE,
                wintypes.UINT,
                ctypes.c_void_p,
                ctypes.POINTER(wintypes.UINT),
                wintypes.UINT,
            )
            user32.GetRawInputData.restype = wintypes.UINT
            user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
            user32.GetSystemMetrics.restype = ctypes.c_int
            kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
            kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

            hinst = kernel32.GetModuleHandleW(None)
            raw_buf = _RAWINPUT_MOUSE()
            buf_size = wintypes.UINT(ctypes.sizeof(_RAWINPUT_MOUSE))
            hdr_size = ctypes.sizeof(_RAWINPUTHEADER)

            @wndproc_type
            def wnd_proc(hwnd, msg, wparam, lparam):
                if msg == _WM_INPUT:
                    size_var = wintypes.UINT(buf_size.value)
                    read_bytes = user32.GetRawInputData(
                        wintypes.HANDLE(lparam),
                        _RID_INPUT,
                        ctypes.byref(raw_buf),
                        ctypes.byref(size_var),
                        hdr_size,
                    )
                    if (
                        read_bytes != 0xFFFFFFFF
                        and read_bytes >= hdr_size
                        and raw_buf.header.dwType == _RIM_TYPEMOUSE
                    ):
                        now_perf = time.perf_counter()
                        flags = raw_buf.mouse.usFlags
                        if flags & _MOUSE_MOVE_ABSOLUTE:
                            if flags & _MOUSE_VIRTUAL_DESKTOP:
                                ox = user32.GetSystemMetrics(76)
                                oy = user32.GetSystemMetrics(77)
                                w = max(1, user32.GetSystemMetrics(78))
                                h = max(1, user32.GetSystemMetrics(79))
                            else:
                                ox, oy = 0, 0
                                w = max(1, user32.GetSystemMetrics(0))
                                h = max(1, user32.GetSystemMetrics(1))
                            px = ox + (raw_buf.mouse.lLastX / 65535.0) * w
                            py = oy + (raw_buf.mouse.lLastY / 65535.0) * h
                            emitted = False
                            with self._lock:
                                self._last_raw_perf = now_perf
                                self._last_mode = "absolute"
                                gap = now_perf - self._last_abs_perf
                                if (
                                    self._last_abs is not None
                                    and now_perf >= self._ignore_abs_until
                                ):
                                    dx = px - self._last_abs[0]
                                    dy = py - self._last_abs[1]
                                    jump_mag = math.hypot(dx, dy)
                                    # Keep swings after holding still; only skip huge pointer wakeups
                                    is_wakeup_teleport = (
                                        gap > ABS_TELEPORT_GAP_SECONDS
                                        and jump_mag > ABS_TELEPORT_MAX_PX
                                    )
                                    if not is_wakeup_teleport and (dx != 0.0 or dy != 0.0):
                                        self._samples.append((now_perf, dx, dy))
                                        emitted = True
                                self._last_abs = (px, py)
                                self._last_abs_perf = now_perf
                            if emitted:
                                self._motion_event.set()
                        else:
                            dx = float(raw_buf.mouse.lLastX)
                            dy = float(raw_buf.mouse.lLastY)
                            emitted = False
                            with self._lock:
                                self._last_raw_perf = now_perf
                                self._last_mode = "relative"
                                self._last_abs = None
                                self._last_abs_perf = 0.0
                                if dx != 0.0 or dy != 0.0:
                                    self._samples.append((now_perf, dx, dy))
                                    emitted = True
                            if emitted:
                                self._motion_event.set()
                    return 0
                if msg == _WM_CLOSE:
                    user32.DestroyWindow(hwnd)
                    return 0
                if msg == _WM_DESTROY:
                    user32.PostQuitMessage(0)
                    return 0
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            cls_name = f"Cricket26RawInput_{time.monotonic_ns()}"
            wc = WNDCLASSEXW(
                cbSize=ctypes.sizeof(WNDCLASSEXW),
                lpfnWndProc=wnd_proc,
                hInstance=hinst,
                lpszClassName=cls_name,
            )
            if not user32.RegisterClassExW(ctypes.byref(wc)):
                self._ready.set()
                return

            hwnd = user32.CreateWindowExW(
                0, cls_name, "c26raw", 0, 0, 0, 0, 0, wintypes.HWND(-3), None, hinst, None
            )
            if not hwnd:
                user32.UnregisterClassW(cls_name, hinst)
                self._ready.set()
                return

            rid = _RAWINPUTDEVICE(
                usUsagePage=0x01,
                usUsage=0x02,
                dwFlags=_RIDEV_INPUTSINK,
                hwndTarget=hwnd,
            )
            if not user32.RegisterRawInputDevices(
                ctypes.byref(rid), 1, ctypes.sizeof(_RAWINPUTDEVICE)
            ):
                user32.DestroyWindow(hwnd)
                user32.UnregisterClassW(cls_name, hinst)
                self._ready.set()
                return

            self._hwnd = hwnd
            self._ready.set()

            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

            user32.UnregisterClassW(cls_name, hinst)
        except Exception:
            self._ready.set()


def find_peak_window_burst(
    window: collections.deque[tuple[float, float, float]],
    now_perf: float,
    fallback_interval: float,
) -> tuple[int, float]:
    """Return `(start_idx, peak_speed_px_per_20ms)` across contiguous suffixes.

    Evaluating suffixes isolates true stroke onset from minor resting tremor.
    """
    n = len(window)
    if n == 0:
        return 0, 0.0
    best_idx = 0
    best_speed = 0.0
    sum_dx = 0.0
    sum_dy = 0.0
    min_span = max(0.015, fallback_interval)
    for idx in range(n - 1, -1, -1):
        t_i, dx, dy = window[idx]
        sum_dx += dx
        sum_dy += dy
        span = max(0.015, now_perf - t_i) if (n - idx) >= 2 else min_span
        speed = math.hypot(sum_dx, sum_dy) * (0.02 / span)
        if speed > best_speed:
            best_speed = speed
            best_idx = idx
    return best_idx, best_speed


def extract_surge_vector(
    samples: collections.deque[tuple[float, float, float]] | list[tuple[float, float, float]],
) -> tuple[float, float]:
    """Extract the dominant forward stroke direction, discarding pre-swing opposite drift."""
    if not samples:
        return 0.0, 0.0
    mags = [math.hypot(dx, dy) for _, dx, dy in samples]
    max_mag = max(mags)
    if max_mag <= 0.0:
        return 0.0, 0.0

    cutoff = max_mag * 0.35
    ref_dx = sum(item[1] for item, m in zip(samples, mags) if m >= cutoff)
    ref_dy = sum(item[2] for item, m in zip(samples, mags) if m >= cutoff)
    if ref_dx == 0.0 and ref_dy == 0.0:
        ref_dx = sum(item[1] for item in samples)
        ref_dy = sum(item[2] for item in samples)

    vec_dx = 0.0
    vec_dy = 0.0
    for _, dx, dy in samples:
        if (dx * ref_dx + dy * ref_dy) > 0.0:
            vec_dx += dx
            vec_dy += dy
    if vec_dx == 0.0 and vec_dy == 0.0:
        return ref_dx, ref_dy
    return vec_dx, vec_dy


def _resolve_vk_key_name(vk: int, scan_code: int = 0) -> str | None:
    """Resolve a Win32 virtual key code (including VK_PACKET Unicode) to config key name."""
    if vk == 0xE7 and scan_code:  # VK_PACKET
        try:
            ch = chr(scan_code).lower()
            return ch if ch in _NAME_TO_VKS else None
        except ValueError:
            return None
    return _VK_TO_NAME.get(vk)


class Cricket26BatController:
    """Maps MetaShot-style remote swings & remote buttons to a virtual Xbox 360 gamepad."""

    def __init__(
        self,
        config: BatConfig,
        gamepad,
        xusb_button,
        stop_event: threading.Event | None = None,
        on_log: Callable[[str], None] | None = None,
        on_state_change: Callable[[dict], None] | None = None,
    ) -> None:
        self.config = config
        self.gamepad = gamepad
        self.mouse_ctrl = mouse.Controller()
        self.stop_event = stop_event
        self.on_log = on_log
        self.on_state_change = on_state_change

        self._xusb_map = {
            "A": xusb_button.XUSB_GAMEPAD_A,
            "B": xusb_button.XUSB_GAMEPAD_B,
            "X": xusb_button.XUSB_GAMEPAD_X,
            "Y": xusb_button.XUSB_GAMEPAD_Y,
            "LB": xusb_button.XUSB_GAMEPAD_LEFT_SHOULDER,
            "RB": xusb_button.XUSB_GAMEPAD_RIGHT_SHOULDER,
            "L3": xusb_button.XUSB_GAMEPAD_LEFT_THUMB,
            "R3": xusb_button.XUSB_GAMEPAD_RIGHT_THUMB,
            "DPAD_UP": xusb_button.XUSB_GAMEPAD_DPAD_UP,
            "DPAD_DOWN": xusb_button.XUSB_GAMEPAD_DPAD_DOWN,
            "DPAD_LEFT": xusb_button.XUSB_GAMEPAD_DPAD_LEFT,
            "DPAD_RIGHT": xusb_button.XUSB_GAMEPAD_DPAD_RIGHT,
            "START": xusb_button.XUSB_GAMEPAD_START,
            "BACK": xusb_button.XUSB_GAMEPAD_BACK,
        }

        self.state_lock = threading.Lock()
        self.gamepad_lock = threading.Lock()

        # Fast lock-free mirrors for low-level Win32 hook filters
        self.active = True
        self.active_fast = True
        self._suppress_vks = self._build_suppress_vks(config)
        self._suppressed_mouse_down: set[str] = set()
        self._suppressed_keys_down: set[int] = set()
        self._input_queue: queue.SimpleQueue[tuple] = queue.SimpleQueue()

        # Input/mode state protected by state_lock
        self.selected_shot_mode = "NONE"
        self.f8_down = False
        self.pressed_keys: set[str] = set()
        self.reset_pos_requested = False

        # Virtual controller state protected by gamepad_lock
        self.held_buttons: set[str] = set()
        self.held_triggers: set[str] = set()
        self.tap_counts: dict[str, int] = {}
        self._target_sources: dict[str, set[str]] = {}
        self._target_press_times: dict[str, float] = {}
        self._target_tokens: dict[str, int] = {}
        self._pending_release_targets: set[str] = set()
        self.shot_active = False
        self.shot_started_at = 0.0
        self.shot_stick: Tuple[float, float] = (0.0, 0.0)
        self.shot_modifier = "NONE"
        self.last_shot_summary = "None yet"
        self._shot_abort_event = threading.Event()

        self.mouse_listener: mouse.Listener | None = None
        self.keyboard_listener: keyboard.Listener | None = None
        self.motion_source = RawMouseMotionSource()

    @staticmethod
    def _build_suppress_vks(cfg: BatConfig) -> frozenset[int]:
        vks: set[int] = set()
        for key_name in (*cfg.shot_mode_keys.keys(), *cfg.key_button_map.keys()):
            if key_name in cfg.unmapped_keys or key_name in ("f8", "enter"):
                continue
            vks.update(_NAME_TO_VKS.get(key_name, ()))
        return frozenset(vks)

    def _emit_log(self, message: str) -> None:
        if self.on_log is not None:
            self.on_log(message)
        else:
            print(message)

    def get_snapshot(self) -> dict:
        """Return a thread-safe snapshot of controller and virtual gamepad state."""
        with self.state_lock:
            active = self.active
            selected_shot_mode = self.selected_shot_mode
        input_mode = self.motion_source.get_input_mode()
        with self.gamepad_lock:
            pressed = set(self.held_buttons) | {
                name for name, count in self.tap_counts.items() if count > 0
            }
            triggers = set(self.held_triggers)
            for part in SHOT_MODE_PARTS[self.shot_modifier]:
                if part in TRIGGER_XBOX_TARGETS:
                    triggers.add(part)
                else:
                    pressed.add(part)
            return {
                "active": active,
                "selected_shot_mode": selected_shot_mode,
                "pressed_buttons": sorted(pressed),
                "pressed_triggers": sorted(triggers),
                "shot_active": self.shot_active,
                "shot_stick": self.shot_stick,
                "shot_modifier": self.shot_modifier,
                "last_shot_summary": self.last_shot_summary,
                "input_mode": input_mode,
            }

    def _notify_state(self) -> None:
        if self.on_state_change is not None:
            self.on_state_change(self.get_snapshot())

    def update_config(self, new_config: BatConfig) -> None:
        """Apply updated runtime settings safely."""
        with self.state_lock:
            self.config = new_config
            self._suppress_vks = self._build_suppress_vks(new_config)
            self.reset_pos_requested = True
        self.motion_source.wake()
        self._emit_log(
            f"[CONFIG] Updated: threshold={new_config.swing_threshold:.1f}, "
            f"hold={new_config.hold_time:.2f}s, cooldown={new_config.cooldown:.2f}s, "
            f"grip={new_config.bat_orientation}, auto_loft={new_config.auto_power_loft}"
        )
        self._notify_state()

    def set_shot_mode(self, mode: str, source: str = "ui") -> None:
        """Set the active shot modifier mode cleanly."""
        normalized = mode.strip().upper()
        if normalized not in SHOT_MODE_PARTS:
            raise ValueError(f"Unknown shot mode: {mode}")
        with self.state_lock:
            self.selected_shot_mode = normalized
        self._emit_log(f"[SHOT MODE] {SHOT_MODE_LABELS[normalized]} ({source})")
        self._notify_state()

    def set_active(self, active: bool) -> bool:
        """Enable or pause controller output cleanly."""
        with self.state_lock:
            self.active = active
            self.active_fast = active
            self.pressed_keys.clear()
            if active:
                self.reset_pos_requested = True
            mode_label = SHOT_MODE_LABELS[self.selected_shot_mode]

        if active:
            self.motion_source.wake()
            self._emit_log(f"[STATUS] ACTIVE | Shot mode: {mode_label}")
        else:
            self._shot_abort_event.set()
            self._clear_all_inputs()
            self._emit_log("[STATUS] PAUSED (menus safe - press F8 to resume)")
        self._notify_state()
        return active

    def toggle_pause(self) -> bool:
        """Toggle between ACTIVE and PAUSED modes."""
        with self.state_lock:
            target_state = not self.active
        return self.set_active(target_state)

    def _sync_gamepad_locked(self) -> None:
        """Rebuild the virtual Xbox 360 state cleanly without moving Left Stick."""
        self.gamepad.reset()

        buttons_to_press = set(self.held_buttons) | {
            name for name, count in self.tap_counts.items() if count > 0
        }
        triggers_to_hold = set(self.held_triggers)

        for part in SHOT_MODE_PARTS[self.shot_modifier]:
            if part in TRIGGER_XBOX_TARGETS:
                triggers_to_hold.add(part)
            else:
                buttons_to_press.add(part)

        if self.shot_active:
            self.gamepad.right_joystick_float(
                x_value_float=self.shot_stick[0],
                y_value_float=self.shot_stick[1],
            )

        for btn_name in buttons_to_press:
            self.gamepad.press_button(self._xusb_map[btn_name])

        if "LT" in triggers_to_hold:
            self.gamepad.left_trigger_float(1.0)
        if "RT" in triggers_to_hold:
            self.gamepad.right_trigger_float(1.0)

        self.gamepad.update()

    def _set_raw_target_locked(self, target: str, active: bool) -> None:
        if target in TRIGGER_XBOX_TARGETS:
            if active:
                self.held_triggers.add(target)
            else:
                self.held_triggers.discard(target)
        else:
            if active:
                self.held_buttons.add(target)
            else:
                self.held_buttons.discard(target)

    def _is_raw_target_held_locked(self, target: str) -> bool:
        if target in TRIGGER_XBOX_TARGETS:
            return target in self.held_triggers
        return target in self.held_buttons

    def _delayed_release(self, target: str, token: int) -> None:
        """Release a button once its minimum pulse floor has elapsed."""
        changed = False
        with self.gamepad_lock:
            if self._target_tokens.get(target) == token and not self._target_sources.get(target):
                self._pending_release_targets.discard(target)
                self._set_raw_target_locked(target, False)
                self._sync_gamepad_locked()
                changed = True
        if changed:
            self._notify_state()

    def _delayed_repress(self, target: str, token: int) -> None:
        """Complete a clean release-gap -> re-press for rapid double-taps."""
        changed = False
        with self.gamepad_lock:
            if self._target_tokens.get(target) == token and self._target_sources.get(target):
                self._target_press_times[target] = time.monotonic()
                self._set_raw_target_locked(target, True)
                self._sync_gamepad_locked()
                changed = True
        if changed:
            self._notify_state()

    def _set_source_target_held(self, source_id: str, target: str, pressed: bool) -> None:
        """Reference-counted press/release with pulse floor and crisp double-tap gaps."""
        release_delay: float | None = None
        repress_gap = False
        token = 0

        with self.gamepad_lock:
            sources = self._target_sources.setdefault(target, set())
            if pressed:
                # Let Run (A) or Cancel (B) break out of lingering shot hold cleanly
                if (
                    target in ("A", "B")
                    and self.shot_active
                    and (time.monotonic() - self.shot_started_at) >= ABORTABLE_SHOT_MIN_HOLD
                ):
                    self.shot_active = False
                    self.shot_stick = (0.0, 0.0)
                    self.shot_modifier = "NONE"
                    self._shot_abort_event.set()

                was_empty = not sources
                sources.add(source_id)
                token = self._target_tokens.get(target, 0) + 1
                self._target_tokens[target] = token

                if was_empty and target in self._pending_release_targets:
                    # User re-tapped before previous pulse finished: send clean release gap first
                    self._pending_release_targets.discard(target)
                    self._set_raw_target_locked(target, False)
                    self._sync_gamepad_locked()
                    repress_gap = True
                elif not self._is_raw_target_held_locked(target):
                    self._pending_release_targets.discard(target)
                    self._target_press_times[target] = time.monotonic()
                    self._set_raw_target_locked(target, True)
                    self._sync_gamepad_locked()
            else:
                sources.discard(source_id)
                if sources:
                    return
                if not self._is_raw_target_held_locked(target):
                    self._pending_release_targets.discard(target)
                    return

                min_hold = MIN_BUTTON_HOLD_OVERRIDES.get(target, MIN_BUTTON_HOLD_DEFAULT)
                pressed_at = self._target_press_times.get(target, 0.0)
                elapsed = time.monotonic() - pressed_at
                token = self._target_tokens.get(target, 0)
                if elapsed < min_hold:
                    self._pending_release_targets.add(target)
                    release_delay = min_hold - elapsed
                else:
                    self._pending_release_targets.discard(target)
                    self._set_raw_target_locked(target, False)
                    self._sync_gamepad_locked()

        if repress_gap:
            threading.Timer(DOUBLE_TAP_RELEASE_GAP, self._delayed_repress, args=(target, token)).start()
        elif release_delay is not None:
            threading.Timer(release_delay, self._delayed_release, args=(target, token)).start()
        else:
            self._notify_state()

    def _set_target_held(self, target: str, pressed: bool) -> None:
        """Backward-compatible wrapper for direct single-source callers."""
        self._set_source_target_held(f"direct:{target}", target, pressed)

    def _clear_all_inputs(self) -> None:
        """Release all virtual buttons, triggers, and shot state immediately."""
        with self.gamepad_lock:
            for key in list(self._target_tokens):
                self._target_tokens[key] += 1
            self._target_sources.clear()
            self._pending_release_targets.clear()
            self.held_buttons.clear()
            self.held_triggers.clear()
            self.tap_counts.clear()
            self.shot_active = False
            self.shot_stick = (0.0, 0.0)
            self.shot_modifier = "NONE"
            self._sync_gamepad_locked()
        self._notify_state()

    def _handle_mouse_click(self, btn_name: str, pressed: bool) -> None:
        """Process a mapped mouse button event (whole Wheel left/middle stay unmapped)."""
        if btn_name in ("left", "middle"):
            return
        target = self.config.mouse_button_map.get(btn_name)
        if not target:
            return
        with self.state_lock:
            is_active = self.active
        if pressed and not is_active:
            return
        self._set_source_target_held(f"mouse:{btn_name}", target, pressed)
        if pressed:
            self._emit_log(f"[BUTTON] {target} (mouse:{btn_name})")

    def _handle_key_name(self, key_name: str, pressed: bool) -> None:
        if key_name == "f8":
            if pressed:
                with self.state_lock:
                    if self.f8_down:
                        return
                    self.f8_down = True
                self.toggle_pause()
            else:
                with self.state_lock:
                    self.f8_down = False
            return

        if key_name in self.config.unmapped_keys or key_name == "enter":
            return

        source_id = f"key:{key_name}"
        if pressed:
            shot_mode = self.config.shot_mode_keys.get(key_name)
            button_target = self.config.key_button_map.get(key_name)
            if not shot_mode and not button_target:
                return

            with self.state_lock:
                if not self.active or key_name in self.pressed_keys:
                    return
                self.pressed_keys.add(key_name)
                if shot_mode:
                    self.selected_shot_mode = shot_mode

            if shot_mode:
                self._emit_log(f"[SHOT MODE] {SHOT_MODE_LABELS[shot_mode]} (key:{key_name})")
                self._notify_state()
            elif button_target:
                self._set_source_target_held(source_id, button_target, True)
                self._emit_log(f"[BUTTON] {button_target} (key:{key_name})")
        else:
            with self.state_lock:
                was_pressed = key_name in self.pressed_keys
                self.pressed_keys.discard(key_name)
            if not was_pressed:
                return
            button_target = self.config.key_button_map.get(key_name)
            if button_target:
                self._set_source_target_held(source_id, button_target, False)

    # Low-level hook filters + pynput callbacks (mutually exclusive per event)
    def _mouse_event_filter(self, msg: int, data) -> bool:
        btn_map = {
            _WM_RBUTTONDOWN: ("right", True),
            _WM_RBUTTONUP: ("right", False),
        }
        info = btn_map.get(msg)
        if info is None:
            return True

        btn_name, pressed = info
        if btn_name not in self.config.mouse_button_map:
            return True

        if not pressed:
            if btn_name in self._suppressed_mouse_down:
                self._suppressed_mouse_down.discard(btn_name)
                self._input_queue.put_nowait(("mouse_click", btn_name, False))
                listener = self.mouse_listener
                if listener is not None:
                    listener.suppress_event()
            return True

        if not (self.config.suppress_game_inputs and self.active_fast):
            return True
        if is_own_process_foreground() or is_point_on_own_or_shell(data.pt.x, data.pt.y):
            return True

        self._suppressed_mouse_down.add(btn_name)
        self._input_queue.put_nowait(("mouse_click", btn_name, True))
        listener = self.mouse_listener
        if listener is not None:
            listener.suppress_event()
        return True

    def _keyboard_event_filter(self, msg: int, data) -> bool:
        if msg in (_WM_KEYDOWN, _WM_SYSKEYDOWN):
            pressed = True
        elif msg in (_WM_KEYUP, _WM_SYSKEYUP):
            pressed = False
        else:
            return True

        vk = int(data.vkCode)
        scan_code = int(data.scanCode)
        key_name = _resolve_vk_key_name(vk, scan_code)
        if not key_name or key_name in self.config.unmapped_keys or key_name in ("f8", "enter"):
            return True

        if not pressed:
            if vk in self._suppressed_keys_down:
                self._suppressed_keys_down.discard(vk)
                self._input_queue.put_nowait(("key", key_name, False))
                listener = self.keyboard_listener
                if listener is not None:
                    listener.suppress_event()
            return True

        is_mapped = (
            vk in self._suppress_vks
            or key_name in self.config.shot_mode_keys
            or key_name in self.config.key_button_map
        )
        if not is_mapped:
            return True
        if not (self.config.suppress_game_inputs and self.active_fast):
            return True
        if is_own_process_foreground():
            return True

        self._suppressed_keys_down.add(vk)
        self._input_queue.put_nowait(("key", key_name, True))
        listener = self.keyboard_listener
        if listener is not None:
            listener.suppress_event()
        return True

    def _on_click(self, x: int, y: int, button: mouse.Button, pressed: bool) -> None:
        btn_name = button.name.lower() if button.name else ""
        if not btn_name:
            return
        if pressed and (is_own_process_foreground() or is_point_on_own_or_shell(x, y)):
            return
        self._handle_mouse_click(btn_name, pressed)

    def _on_key_press(self, key: keyboard.Key | keyboard.KeyCode | None) -> None:
        key_name = normalize_key(key)
        if not key_name:
            return
        if key_name != "f8" and is_own_process_foreground():
            return
        self._handle_key_name(key_name, True)

    def _on_key_release(self, key: keyboard.Key | keyboard.KeyCode | None) -> None:
        key_name = normalize_key(key)
        if key_name:
            self._handle_key_name(key_name, False)

    def _run_input_worker(self) -> None:
        """Process suppressed Win32 hook events off the hook thread so hooks never stall."""
        while not (self.stop_event and self.stop_event.is_set()):
            try:
                item = self._input_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            kind = item[0]
            if kind == "stop":
                break
            if kind == "mouse_click":
                self._handle_mouse_click(item[1], item[2])
            elif kind == "key":
                self._handle_key_name(item[1], item[2])

    def _sleep_interruptible(
        self, seconds: float, abort_event: threading.Event | None = None
    ) -> bool:
        """Sleep up to `seconds`; return False if stop_event or abort_event triggers."""
        if seconds <= 0:
            return not (self.stop_event and self.stop_event.is_set())
        if abort_event is not None:
            deadline = time.perf_counter() + seconds
            while True:
                if self.stop_event and self.stop_event.is_set():
                    return False
                if abort_event.is_set():
                    return False
                rem = deadline - time.perf_counter()
                if rem <= 0:
                    return True
                abort_event.wait(timeout=min(rem, 0.015))
        if self.stop_event is not None:
            return not self.stop_event.wait(timeout=seconds)
        time.sleep(seconds)
        return True

    def _pre_commit_modifier(self, shot_modifier: str) -> None:
        """Assert shot modifier ahead of Right Stick during confirmation to cut lag."""
        if shot_modifier == "NONE":
            return
        with self.gamepad_lock:
            self.shot_modifier = shot_modifier
            self._sync_gamepad_locked()

    def _clear_pre_commit_modifier(self) -> None:
        with self.gamepad_lock:
            if not self.shot_active and self.shot_modifier != "NONE":
                self.shot_modifier = "NONE"
                self._sync_gamepad_locked()

    def _execute_shot(
        self,
        stick_x: float,
        stick_y: float,
        speed: float,
        shot_modifier: str,
        reason: str = "",
        already_committed_sec: float = 0.0,
    ) -> None:
        """Apply shot modifier (if any), hold Right Stick for Pro Controls, and clear."""
        shot_label = SHOT_MODE_LABELS[shot_modifier]
        direction_str = describe_direction(stick_x, stick_y)
        tag = f" [{reason}]" if reason else ""
        summary = f"{shot_label}{tag} | {direction_str} | speed={speed:.0f}"
        self._emit_log(f"[SHOT] {shot_label}{tag} | speed={speed:.1f} | dir={direction_str}")

        self._shot_abort_event.clear()
        remaining_commit = 0.0
        if shot_modifier != "NONE" and already_committed_sec < PRE_SWING_COMMIT_DELAY:
            remaining_commit = PRE_SWING_COMMIT_DELAY - already_committed_sec

        with self.gamepad_lock:
            self.last_shot_summary = summary
            self.shot_started_at = time.monotonic()
            self.shot_modifier = shot_modifier
            if remaining_commit <= 0.0:
                self.shot_stick = (stick_x, stick_y)
                self.shot_active = True
            else:
                self.shot_active = False
            self._sync_gamepad_locked()
        self._notify_state()

        if remaining_commit > 0.0:
            if self._sleep_interruptible(remaining_commit, self._shot_abort_event):
                with self.state_lock:
                    still_active = self.active
                if still_active:
                    with self.gamepad_lock:
                        self.shot_stick = (stick_x, stick_y)
                        self.shot_active = True
                        self._sync_gamepad_locked()
                    self._notify_state()

        with self.state_lock:
            hold_time = self.config.hold_time
        self._sleep_interruptible(hold_time, self._shot_abort_event)

        with self.gamepad_lock:
            self.shot_active = False
            self.shot_stick = (0.0, 0.0)
            self.shot_modifier = "NONE"
            self._sync_gamepad_locked()
        self._notify_state()

    def _print_banner(self) -> None:
        cfg = self.config
        shot_keys = ", ".join(f"{k}={v}" for k, v in cfg.shot_mode_keys.items())
        mouse_keys = ", ".join(f"{k}={v}" for k, v in cfg.mouse_button_map.items()) or "none"
        unmapped = ", ".join(sorted(cfg.unmapped_keys)) or "none"

        self._emit_log("=" * 68)
        self._emit_log("Cricket 26 MetaShot-Style Magic Remote Controller")
        self._emit_log("=" * 68)
        self._emit_log(
            f"Config: preset={cfg.resolution_preset} | threshold={cfg.swing_threshold:.0f} | "
            f"hold={cfg.hold_time:.2f}s | cooldown={cfg.cooldown:.2f}s | grip={cfg.bat_orientation}"
        )
        self._emit_log(
            f"        fwd={cfg.bat_forward_vec} | right={cfg.bat_right_vec} | "
            f"auto_loft={cfg.auto_power_loft} (x{cfg.power_loft_multiplier:.1f})"
        )
        self._emit_log("-" * 68)
        self._emit_log(f"Controls (Left Stick, Whole Wheel, & {unmapped.upper()} UNMAPPED):")
        self._emit_log("  Bat Swing (Top=Face)-> Right Stick direction (hard swing = Auto-Loft LT)")
        self._emit_log("  Middle 4 Buttons    -> Up=Y (Dive) | Down=A (Run) | Left=X | Right=B")
        self._emit_log(f"  Shot Styles (1-5)   -> {shot_keys}")
        self._emit_log(f"  Remote 6-0          -> 6=R3, 7=D-Up, 8=L3, 9=Start, 0=Back | Mouse: {mouse_keys}")
        self._emit_log("  F8                  -> Pause / Resume | Ctrl+C -> Exit")
        self._emit_log("=" * 68)
        self._emit_log(f"[STATUS] ACTIVE | Shot mode: {SHOT_MODE_LABELS[self.selected_shot_mode]}")

    def run(self) -> None:
        """Start Raw Input + hooks and run the low-latency MetaShot swing-detection loop."""
        self._print_banner()

        self.motion_source.start()
        self.motion_source.reset(self.mouse_ctrl.position)

        input_thread = threading.Thread(target=self._run_input_worker, daemon=True)
        input_thread.start()

        mouse_kwargs: dict = {"on_click": self._on_click}
        kb_kwargs: dict = {"on_press": self._on_key_press, "on_release": self._on_key_release}
        if sys.platform == "win32":
            mouse_kwargs["win32_event_filter"] = self._mouse_event_filter
            kb_kwargs["win32_event_filter"] = self._keyboard_event_filter

        self.mouse_listener = mouse.Listener(**mouse_kwargs)
        self.keyboard_listener = keyboard.Listener(**kb_kwargs)
        self.mouse_listener.start()
        self.keyboard_listener.start()
        self._notify_state()

        running_as_admin = is_process_admin()
        last_elevated_warn_at = 0.0
        last_admin_check = 0.0

        last_shot_start = time.monotonic() - self.config.cooldown
        last_shot_end = time.monotonic() - FOLLOW_THROUGH_GUARD_SECONDS
        window: collections.deque[tuple[float, float, float]] = collections.deque()

        integrating = False
        int_start_perf = 0.0
        int_confirm_end = 0.0
        int_init_speed = 0.0
        int_dx = 0.0
        int_dy = 0.0
        int_peak_speed = 0.0
        pre_commit_mod = "NONE"
        pre_commit_perf = 0.0

        try:
            with _HighResTimer(1):
                while not (self.stop_event and self.stop_event.is_set()):
                    with self.state_lock:
                        cfg = self.config
                    poll_interval = min(1.0 / cfg.poll_hz, 0.015)

                    if integrating:
                        rem = int_confirm_end - time.perf_counter()
                        if rem > 0.0:
                            self.motion_source.wait_motion(timeout=min(rem, poll_interval))
                    else:
                        self.motion_source.wait_motion(timeout=poll_interval)

                    if self.stop_event and self.stop_event.is_set():
                        break

                    now_mono = time.monotonic()
                    now_perf = time.perf_counter()

                    if not running_as_admin and (now_mono - last_admin_check) >= 1.5:
                        last_admin_check = now_mono
                        if is_foreground_process_elevated() and (now_mono - last_elevated_warn_at) >= 30.0:
                            last_elevated_warn_at = now_mono
                            self._emit_log(
                                "[WARN] Focused app/game is running as Administrator — click "
                                "'Switch to Admin' (or launch start_bat_admin.bat) so remote "
                                "buttons & suppression work inside the game."
                            )

                    fallback_pos = self.mouse_ctrl.position
                    with self.state_lock:
                        if self.reset_pos_requested:
                            self.motion_source.reset(fallback_pos)
                            window.clear()
                            integrating = False
                            if pre_commit_mod != "NONE":
                                pre_commit_mod = "NONE"
                                self._clear_pre_commit_modifier()
                            self.reset_pos_requested = False
                            continue
                        is_active = self.active

                    samples = self.motion_source.drain_samples(fallback_pos, now_perf)

                    if not is_active:
                        window.clear()
                        integrating = False
                        if pre_commit_mod != "NONE":
                            pre_commit_mod = "NONE"
                            self._clear_pre_commit_modifier()
                        continue

                    for sample in samples:
                        window.append(sample)
                    while window and (now_perf - window[0][0]) > SWING_WINDOW_SECONDS:
                        window.popleft()

                    best_idx, speed = find_peak_window_burst(window, now_perf, poll_interval)

                    if integrating:
                        # Guard against initial backlift: if stronger forward burst arrives, switch onto it
                        opp_dx, opp_dy = extract_surge_vector(list(window)[best_idx:])
                        opp_mag = math.hypot(opp_dx, opp_dy)
                        if (
                            opp_mag >= MIN_NET_SWING_MAG
                            and (opp_dx * int_dx + opp_dy * int_dy) < 0.0
                            and speed >= max(cfg.swing_threshold, int_init_speed * 1.10)
                        ):
                            int_dx = opp_dx
                            int_dy = opp_dy
                            int_init_speed = speed
                            int_confirm_end = min(
                                int_start_perf + SWING_CONFIRM_MAX_SECONDS,
                                now_perf + 0.010,
                            )
                        else:
                            for _, sdx, sdy in samples:
                                if (sdx * int_dx + sdy * int_dy) > 0.0:
                                    int_dx += sdx
                                    int_dy += sdy
                        if speed > int_peak_speed:
                            int_peak_speed = speed
                        if now_perf < int_confirm_end:
                            continue

                        integrating = False
                        net_mag = math.hypot(int_dx, int_dy)
                        if net_mag < MIN_NET_SWING_MAG:
                            if pre_commit_mod != "NONE":
                                pre_commit_mod = "NONE"
                                self._clear_pre_commit_modifier()
                            window.clear()
                            continue

                        stick_x, stick_y = project_bat_stick(
                            int_dx, int_dy, cfg.bat_forward_vec, cfg.bat_right_vec
                        )
                        if stick_x == 0.0 and stick_y == 0.0:
                            if pre_commit_mod != "NONE":
                                pre_commit_mod = "NONE"
                                self._clear_pre_commit_modifier()
                            window.clear()
                            continue

                        peak_used = max(int_peak_speed, speed)

                        with self.state_lock:
                            if not self.active:
                                if pre_commit_mod != "NONE":
                                    pre_commit_mod = "NONE"
                                    self._clear_pre_commit_modifier()
                                continue
                            if self.selected_shot_mode != "NONE":
                                shot_modifier = self.selected_shot_mode
                                reason = ""
                            elif (
                                cfg.auto_power_loft
                                and peak_used >= (cfg.swing_threshold * cfg.power_loft_multiplier)
                            ):
                                shot_modifier = "LT"
                                reason = "Power Loft"
                            else:
                                shot_modifier = "NONE"
                                reason = ""

                        committed_elapsed = (
                            (now_perf - pre_commit_perf)
                            if (pre_commit_mod != "NONE" and pre_commit_mod == shot_modifier)
                            else 0.0
                        )
                        pre_commit_mod = "NONE"
                        last_shot_start = time.monotonic()
                        self._execute_shot(
                            stick_x,
                            stick_y,
                            peak_used,
                            shot_modifier,
                            reason=reason,
                            already_committed_sec=committed_elapsed,
                        )
                        last_shot_end = time.monotonic()
                        self.motion_source.reset(self.mouse_ctrl.position, ignore_abs_sec=0.0)
                        window.clear()
                        continue

                    if speed < cfg.swing_threshold:
                        continue
                    if (now_mono - last_shot_start) < cfg.cooldown:
                        continue
                    if (now_mono - last_shot_end) < FOLLOW_THROUGH_GUARD_SECONDS:
                        continue

                    surge_dx, surge_dy = extract_surge_vector(list(window)[best_idx:])
                    if math.hypot(surge_dx, surge_dy) <= 0.0:
                        continue

                    with self.state_lock:
                        if not self.active:
                            continue
                        if self.selected_shot_mode != "NONE":
                            pre_commit_mod = self.selected_shot_mode
                        else:
                            pre_commit_mod = "NONE"

                    if pre_commit_mod != "NONE":
                        pre_commit_perf = now_perf
                        self._pre_commit_modifier(pre_commit_mod)

                    integrating = True
                    int_start_perf = now_perf
                    int_confirm_end = now_perf + SWING_CONFIRM_SECONDS
                    int_init_speed = speed
                    int_dx = surge_dx
                    int_dy = surge_dy
                    int_peak_speed = speed
        except KeyboardInterrupt:
            self._emit_log("\n[EXIT] Ctrl+C detected. Resetting virtual controller...")
        finally:
            self._input_queue.put_nowait(("stop",))
            if self.mouse_listener is not None:
                self.mouse_listener.stop()
            if self.keyboard_listener is not None:
                self.keyboard_listener.stop()
            self.motion_source.stop()
            self._clear_all_inputs()
            self._emit_log("[EXIT] Controller reset to neutral. Goodbye.")


def save_swing_threshold(config_path: Path, new_threshold: int) -> None:
    """Persist a calibrated swing_threshold to config.json while keeping other settings."""
    ensure_config_file(config_path)
    with config_path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)

    updates: dict = {"swing_threshold": int(new_threshold)}
    preset = str(data.get("resolution_preset", "")).strip().lower()
    if preset == "4k" and int(new_threshold) == int(RESOLUTION_THRESHOLDS["1080p"]):
        updates["resolution_preset"] = "custom"
    save_config_fields(config_path, updates)


def suggest_threshold_from_peaks(peaks: list[float]) -> tuple[list[float], float, int]:
    """Return (top_5_peaks, average_speed, suggested_threshold)."""
    top_peaks = sorted(peaks, reverse=True)[:5]
    avg_speed = sum(top_peaks) / len(top_peaks)
    suggested = max(MIN_CALIBRATED_THRESHOLD, round(avg_speed * CALIBRATION_TARGET_RATIO))
    return top_peaks, avg_speed, suggested


def measure_flicks(
    poll_hz: float,
    duration: float = CALIBRATION_DURATION_SECONDS,
    stop_event: threading.Event | None = None,
    on_log: Callable[[str], None] | None = None,
    on_progress: Callable[[float], None] | None = None,
) -> tuple[list[float], list[float], bool]:
    """Measure normalized flick burst peaks (px / 20ms) without touching the gamepad."""
    emit = on_log if on_log is not None else print
    mouse_ctrl = mouse.Controller()
    motion_source = RawMouseMotionSource()
    motion_source.start()
    motion_source.reset(mouse_ctrl.position)

    poll_interval = min(1.0 / poll_hz, 0.015)
    window: collections.deque[tuple[float, float, float]] = collections.deque()

    flick_peaks: list[float] = []
    raw_speeds: list[float] = []
    in_burst = False
    burst_peak = 0.0
    below_floor_since: float | None = None

    start_mono = time.monotonic()
    last_announced_sec = int(duration)
    cancelled = False

    try:
        with _HighResTimer(1):
            while True:
                if stop_event is not None and stop_event.is_set():
                    cancelled = True
                    break

                now_mono = time.monotonic()
                elapsed = now_mono - start_mono
                if elapsed >= duration:
                    break

                if on_progress is not None:
                    on_progress(min(1.0, elapsed / duration))

                remaining = int(math.ceil(duration - elapsed))
                if remaining != last_announced_sec and remaining in (5, 3, 2, 1):
                    emit(f"[CALIBRATE] {remaining}s remaining...")
                    last_announced_sec = remaining

                motion_source.wait_motion(timeout=poll_interval)
                if stop_event is not None and stop_event.is_set():
                    cancelled = True
                    break

                now_mono = time.monotonic()
                now_perf = time.perf_counter()
                samples = motion_source.drain_samples(mouse_ctrl.position, now_perf)
                for sample in samples:
                    window.append(sample)
                while window and (now_perf - window[0][0]) > SWING_WINDOW_SECONDS:
                    window.popleft()

                _, speed = find_peak_window_burst(window, now_perf, poll_interval)
                raw_speeds.append(speed)

                if speed >= CALIBRATION_NOISE_FLOOR:
                    in_burst = True
                    below_floor_since = None
                    if speed > burst_peak:
                        burst_peak = speed
                elif in_burst:
                    if below_floor_since is None:
                        below_floor_since = now_mono
                    elif (now_mono - below_floor_since) >= CALIBRATION_GAP_SECONDS:
                        flick_peaks.append(burst_peak)
                        emit(f"[FLICK #{len(flick_peaks)}] peak={burst_peak:.1f}")
                        in_burst = False
                        burst_peak = 0.0
                        below_floor_since = None

        if not cancelled and in_burst and burst_peak >= CALIBRATION_NOISE_FLOOR:
            flick_peaks.append(burst_peak)
            emit(f"[FLICK #{len(flick_peaks)}] peak={burst_peak:.1f}")
    except KeyboardInterrupt:
        cancelled = True
    finally:
        motion_source.stop()

    if on_progress is not None and not cancelled:
        on_progress(1.0)
    return flick_peaks, raw_speeds, cancelled


def capture_single_bat_swing(
    poll_hz: float,
    step_prompt: str,
    min_speed: float = 24.0,
    timeout: float = 8.0,
    settle_sec: float = 0.55,
    stop_event: threading.Event | None = None,
    on_log: Callable[[str], None] | None = None,
    on_progress: Callable[[float], None] | None = None,
) -> tuple[Tuple[float, float] | None, float, bool]:
    """Capture one bat swing burst `(raw_vec, peak_speed, cancelled)` in actual grip."""
    emit = on_log if on_log is not None else print
    emit(step_prompt)

    mouse_ctrl = mouse.Controller()
    motion_source = RawMouseMotionSource()
    motion_source.start()

    poll_interval = min(1.0 / poll_hz, 0.015)
    window: collections.deque[tuple[float, float, float]] = collections.deque()

    best_vec: Tuple[float, float] | None = None
    best_speed = 0.0
    trig_at: float | None = None
    cancelled = False

    try:
        with _HighResTimer(1):
            settle_end = time.monotonic() + settle_sec
            while time.monotonic() < settle_end:
                if stop_event is not None and stop_event.is_set():
                    return None, 0.0, True
                time.sleep(0.02)

            motion_source.reset(mouse_ctrl.position)
            start_mono = time.monotonic()

            while True:
                if stop_event is not None and stop_event.is_set():
                    cancelled = True
                    break

                now_mono = time.monotonic()
                elapsed = now_mono - start_mono
                if elapsed >= timeout:
                    break
                if trig_at is not None and (now_mono - trig_at) >= 0.16:
                    break

                if on_progress is not None and trig_at is None:
                    on_progress(min(1.0, elapsed / timeout))

                motion_source.wait_motion(timeout=poll_interval)
                if stop_event is not None and stop_event.is_set():
                    cancelled = True
                    break

                now_mono = time.monotonic()
                now_perf = time.perf_counter()
                samples = motion_source.drain_samples(mouse_ctrl.position, now_perf)
                for sample in samples:
                    window.append(sample)
                while window and (now_perf - window[0][0]) > SWING_WINDOW_SECONDS:
                    window.popleft()

                best_idx, speed = find_peak_window_burst(window, now_perf, poll_interval)
                if speed >= min_speed:
                    if trig_at is None:
                        trig_at = now_mono
                    if speed > best_speed:
                        vx, vy = extract_surge_vector(list(window)[best_idx:])
                        if math.hypot(vx, vy) > 1.0:
                            best_speed = speed
                            best_vec = (vx, vy)
    except KeyboardInterrupt:
        cancelled = True
    finally:
        motion_source.stop()

    return best_vec, best_speed, cancelled


def calibrate_bat_direction(
    poll_hz: float,
    stop_event: threading.Event | None = None,
    on_log: Callable[[str], None] | None = None,
    on_stage: Callable[[str, float], None] | None = None,
) -> tuple[Tuple[float, float] | None, Tuple[float, float] | None, int | None, bool]:
    """Run 2-swing Straight Drive + Off-Side Cut calibration and return orthonormal axes."""
    emit = on_log if on_log is not None else print

    if on_stage:
        on_stage("Step 1/2: Swing a STRAIGHT DRIVE in your bat grip...", 0.05)
    fwd_vec, fwd_speed, cancelled = capture_single_bat_swing(
        poll_hz=poll_hz,
        step_prompt="[BAT CAL 1/2] Hold remote as a bat (tip down, buttons = bat face). Swing ONE STRAIGHT DRIVE now...",
        stop_event=stop_event,
        on_log=emit,
        on_progress=(lambda p: on_stage("Step 1/2: Swing a STRAIGHT DRIVE...", 0.05 + 0.40 * p))
        if on_stage
        else None,
    )
    if cancelled or fwd_vec is None:
        return None, None, None, cancelled

    emit(f"[BAT CAL 1/2] Straight Drive locked: raw=({fwd_vec[0]:+.1f}, {fwd_vec[1]:+.1f}) speed={fwd_speed:.1f}")
    if on_stage:
        on_stage("Hold steady 1s before Step 2 (Off-Side Cut)...", 0.50)

    pause_end = time.monotonic() + 1.1
    while time.monotonic() < pause_end:
        if stop_event is not None and stop_event.is_set():
            return None, None, None, True
        time.sleep(0.03)

    if on_stage:
        on_stage("Step 2/2: Swing a SQUARE CUT / OFF-SIDE shot (to your right)...", 0.55)
    right_vec, right_speed, cancelled = capture_single_bat_swing(
        poll_hz=poll_hz,
        step_prompt="[BAT CAL 2/2] Now swing ONE SQUARE CUT / OFF-SIDE shot (to your right)...",
        stop_event=stop_event,
        on_log=emit,
        on_progress=(lambda p: on_stage("Step 2/2: Swing OFF-SIDE / SQUARE CUT...", 0.55 + 0.40 * p))
        if on_stage
        else None,
    )
    if cancelled or right_vec is None:
        return None, None, None, cancelled

    emit(f"[BAT CAL 2/2] Off-Side Cut locked: raw=({right_vec[0]:+.1f}, {right_vec[1]:+.1f}) speed={right_speed:.1f}")
    norm_fwd, norm_right = build_bat_basis_from_swings(fwd_vec, right_vec)
    avg_peak = (fwd_speed + right_speed) * 0.5
    suggested_thresh = max(MIN_CALIBRATED_THRESHOLD, round(avg_peak * CALIBRATION_TARGET_RATIO))
    if on_stage:
        on_stage("Bat direction calibration complete!", 1.0)
    return norm_fwd, norm_right, suggested_thresh, False


def run_bat_calibration(config: BatConfig, config_path: Path) -> int:
    """CLI flow for 2-swing Bat Direction & Orientation calibration."""
    print("=" * 64)
    print("Cricket 26 Bat Grip Orientation Calibration (2 Swings)")
    print("=" * 64)
    try:
        norm_fwd, norm_right, suggested, cancelled = calibrate_bat_direction(config.poll_hz)
    except Exception as exc:
        print(f"[BAT CAL ERROR] {exc}")
        return 1

    if cancelled or norm_fwd is None or norm_right is None:
        print("[BAT CAL] Could not capture both swings (cancelled or no swing detected).")
        return 0

    print("-" * 64)
    print(f"Calibrated bat axes -> forward={norm_fwd}, right={norm_right}")
    print(f"Suggested speed threshold: {suggested} (current: {config.swing_threshold:.0f})")
    try:
        answer = input(f"Save bat direction & threshold={suggested} to {config_path.name}? [y/N]: ")
    except (EOFError, KeyboardInterrupt):
        print("\n[BAT CAL] Cancelled.")
        return 0

    if answer.strip().lower() in ("y", "yes"):
        save_config_fields(
            config_path,
            {
                "bat_orientation": "custom",
                "bat_forward_vec": [norm_fwd[0], norm_fwd[1]],
                "bat_right_vec": [norm_right[0], norm_right[1]],
                "swing_threshold": int(suggested),
                "resolution_preset": "custom",
            },
        )
        print(f"[SAVED] Updated bat direction in {config_path}")
    return 0


def run_calibration(
    config: BatConfig,
    config_path: Path,
    duration: float = CALIBRATION_DURATION_SECONDS,
) -> int:
    """Measure peak flick speeds for `duration` seconds without touching the gamepad."""
    print("=" * 64)
    print("Cricket 26 Calibration Mode (Virtual Controller Disabled)")
    print("=" * 64)
    print(f"Measuring swing speeds for {duration:.0f}s at {config.poll_hz:.0f} Hz...")
    print("Perform 5-10 natural batting swings now. No controller buttons will be pressed.")
    print("-" * 64)

    flick_peaks, raw_speeds, cancelled = measure_flicks(
        poll_hz=config.poll_hz,
        duration=duration,
    )
    if cancelled:
        print("\n[CALIBRATE] Cancelled before completion.")
        return 0

    print("-" * 64)
    if not flick_peaks:
        top_raw = sorted((s for s in raw_speeds if s > 0), reverse=True)[:5]
        if not top_raw:
            print("[CALIBRATE] No remote movement detected during calibration.")
        else:
            formatted = ", ".join(f"{s:.1f}" for s in top_raw)
            print(
                f"[CALIBRATE] No intentional swings (>= {CALIBRATION_NOISE_FLOOR:.0f}) "
                f"detected. Top speeds: [{formatted}]."
            )
            print("[CALIBRATE] Re-run --calibrate and try faster swings.")
        return 0

    top_peaks, avg_speed, suggested = suggest_threshold_from_peaks(flick_peaks)
    print(f"Top {len(top_peaks)} swing speeds:")
    for idx, val in enumerate(top_peaks, start=1):
        print(f"  #{idx}: {val:.1f}")
    print(f"Average intentional swing speed: {avg_speed:.1f}")
    print(
        f"Suggested swing_threshold (~60% of average): {suggested} "
        f"(current: {config.swing_threshold:.0f})"
    )
    print("-" * 64)

    try:
        answer = input(f"Save swing_threshold={suggested} to {config_path.name}? [y/N]: ")
    except (EOFError, KeyboardInterrupt):
        print("\n[CALIBRATE] No input received; kept existing config.json unchanged.")
        return 0

    if answer.strip().lower() in ("y", "yes"):
        save_swing_threshold(config_path, suggested)
        print(f"[SAVED] Updated swing_threshold={suggested} in {config_path}")
    else:
        print("[CALIBRATE] Kept existing config.json unchanged.")
    return 0


def run_inspect() -> int:
    """Print raw key and mouse button events so remote buttons can be verified."""
    print("Inspect mode active (virtual controller disabled). Press remote/keyboard buttons.")
    print("Press Ctrl+C to exit.")

    def on_click(_x: int, _y: int, button: mouse.Button, pressed: bool) -> None:
        state = "DOWN" if pressed else "UP"
        print(f"[MOUSE] {button.name} {state}")

    def on_scroll(_x: int, _y: int, _dx: int, dy: int) -> None:
        if dy:
            print(f"[SCROLL] {'UP' if dy > 0 else 'DOWN'} (dy={dy})")

    def on_press(key: keyboard.Key | keyboard.KeyCode | None) -> None:
        print(f"[KEY] {normalize_key(key)!r} (raw={key!r})")

    m_listener = mouse.Listener(on_click=on_click, on_scroll=on_scroll)
    k_listener = keyboard.Listener(on_press=on_press)
    m_listener.start()
    k_listener.start()
    try:
        while True:
            time.sleep(0.2)
    except KeyboardInterrupt:
        print("\n[INSPECT] Exiting.")
    finally:
        m_listener.stop()
        k_listener.stop()
    return 0


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="MetaShot-style LG Magic Remote virtual Xbox 360 bat controller for Cricket 26."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help=f"Path to JSON config file (default: {DEFAULT_CONFIG_PATH})",
    )
    parser.add_argument(
        "--calibrate",
        action="store_true",
        help="Measure swing speeds for 10s without pressing buttons and suggest swing_threshold.",
    )
    parser.add_argument(
        "--calibrate-bat",
        action="store_true",
        help="Run 2-swing guided calibration (Straight Drive + Off Cut) for your bat grip.",
    )
    parser.add_argument(
        "--inspect",
        action="store_true",
        help="Print detected mouse and keyboard key names without touching the gamepad.",
    )
    return parser.parse_args()


def main() -> int:
    """Entry point: load config, run utility mode, or start ViGEmBus gamepad loop."""
    enable_dpi_awareness()
    args = parse_args()
    if args.inspect:
        return run_inspect()

    if args.config == DEFAULT_CONFIG_PATH:
        ensure_config_file(args.config)

    try:
        config = load_config(args.config)
    except Exception as exc:
        print(f"[ERROR] Failed to load config '{args.config}': {exc}", file=sys.stderr)
        return 1

    if args.calibrate:
        return run_calibration(config=config, config_path=args.config)
    if args.calibrate_bat:
        return run_bat_calibration(config=config, config_path=args.config)

    try:
        import vgamepad as vg
    except Exception as exc:
        print(
            "[ERROR] Failed to initialize ViGEmBus / vgamepad. "
            "Ensure ViGEmBus is installed (run ViGEmBusSetup_x64.msi as Administrator) "
            f"and try running via start_bat_admin.bat.\nDetails: {exc}",
            file=sys.stderr,
        )
        return 1

    try:
        gamepad = vg.VX360Gamepad()
    except Exception as exc:
        print(f"[ERROR] Could not create virtual Xbox 360 controller: {exc}", file=sys.stderr)
        return 1

    controller = Cricket26BatController(config=config, gamepad=gamepad, xusb_button=vg.XUSB_BUTTON)
    controller.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
