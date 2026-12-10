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
    "1080p": 75.0,
    "4k": 140.0,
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
    "middle": "R3",
}

DEFAULT_KEY_BUTTON_MAP = {
    "enter": "A",
    "6": "X",
    "7": "Y",
    "8": "L3",
    "9": "START",
    "0": "BACK",
    "up": "DPAD_UP",
    "down": "DPAD_DOWN",
    "left": "DPAD_LEFT",
    "right": "DPAD_RIGHT",
}

# Timing & MetaShot swing integration constants
PRE_SWING_COMMIT_DELAY = 0.015       # 15 ms for shot modifier before stick push
SWING_WINDOW_SECONDS = 0.030         # 30 ms sliding velocity window
SWING_INTEGRATION_SECONDS = 0.030    # 30 ms integration window to find clean stroke vector
OK_JITTER_MUTE_SECONDS = 0.090       # Suppress gyro spike when physically pressing OK
QUICK_TAP_MAX_SECONDS = 0.45         # Legacy tap-A max hold when ok_action == tap_A_hold_loft
MIN_BUTTON_HOLD_DEFAULT = 0.12       # Minimum pulse width so remote taps register reliably
MIN_BUTTON_HOLD_OVERRIDES = {"A": 0.14}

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
_WM_MOUSEWHEEL = 0x020A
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


@dataclasses.dataclass(frozen=True)
class BatConfig:
    """Validated runtime settings and remote bindings for Cricket 26."""

    resolution_preset: str
    swing_threshold: float
    hold_time: float
    cooldown: float
    poll_hz: float
    ok_action: str
    ok_hold_modifier: str
    auto_power_loft: bool
    power_loft_multiplier: float
    suppress_game_inputs: bool
    scroll_action: str
    unmapped_keys: frozenset[str]
    shot_mode_keys: dict[str, str]
    mouse_button_map: dict[str, str]
    key_button_map: dict[str, str]
    preset_auto_applied: bool = False


def build_default_config_dict() -> dict:
    """Return default config.json values tuned for LG Magic Remote & Cricket 26."""
    return {
        "resolution_preset": "1080p",
        "swing_threshold": 75,
        "hold_time": 0.28,
        "cooldown": 0.55,
        "poll_hz": 100,
        "ok_action": "A",
        "ok_hold_modifier": "LT",
        "auto_power_loft": True,
        "power_loft_multiplier": 2.0,
        "suppress_game_inputs": True,
        "scroll_action": "cycle_shot_mode",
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

    hold_time = float(raw.get("hold_time", 0.28))
    cooldown = float(raw.get("cooldown", 0.55))
    poll_hz = float(raw.get("poll_hz", 100))
    ok_action = str(raw.get("ok_action", "A")).strip()
    if ok_action.lower() == "tap_a_hold_loft":
        ok_action = "tap_A_hold_loft"
    elif ok_action.upper() == "A":
        ok_action = "A"
    else:
        raise ValueError("ok_action must be 'A' or 'tap_A_hold_loft'.")

    ok_modifier = str(raw.get("ok_hold_modifier", "LT")).strip().upper()
    auto_power_loft = bool(raw.get("auto_power_loft", True))
    power_loft_multiplier = float(raw.get("power_loft_multiplier", 2.0))
    suppress_game_inputs = bool(raw.get("suppress_game_inputs", True))
    scroll_action = str(raw.get("scroll_action", "cycle_shot_mode")).strip().lower()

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
    if ok_modifier not in SHOT_MODE_PARTS or ok_modifier == "NONE":
        valid_mods = ", ".join(m for m in SHOT_MODE_ORDER if m != "NONE")
        raise ValueError(f"Invalid ok_hold_modifier '{ok_modifier}'. Choose one of: {valid_mods}")
    if scroll_action not in ("none", "cycle_shot_mode"):
        raise ValueError("scroll_action must be 'none' or 'cycle_shot_mode'.")

    raw_unmapped = raw.get("unmapped_keys", list(DEFAULT_UNMAPPED_KEYS))
    if not isinstance(raw_unmapped, list):
        raise ValueError("unmapped_keys must be a JSON array.")
    unmapped_keys = frozenset(str(k).strip().lower() for k in raw_unmapped if str(k).strip())

    shot_mode_keys = _validate_target_map(
        raw.get("shot_mode_keys", DEFAULT_SHOT_MODE_KEYS),
        "shot_mode_keys",
        frozenset(SHOT_MODE_ORDER),
        forbidden_keys=unmapped_keys,
    )
    mouse_button_map = _validate_target_map(
        raw.get("mouse_button_map", DEFAULT_MOUSE_BUTTON_MAP),
        "mouse_button_map",
        VALID_XBOX_TARGETS,
    )
    if "left" in mouse_button_map:
        raise ValueError("mouse_button_map cannot bind 'left' (controlled by ok_action).")

    key_button_map = _validate_target_map(
        raw.get("key_button_map", DEFAULT_KEY_BUTTON_MAP),
        "key_button_map",
        VALID_XBOX_TARGETS,
        forbidden_keys=unmapped_keys,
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
        ok_action=ok_action,
        ok_hold_modifier=ok_modifier,
        auto_power_loft=auto_power_loft,
        power_loft_multiplier=power_loft_multiplier,
        suppress_game_inputs=suppress_game_inputs,
        scroll_action=scroll_action,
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


class RawMouseMotionSource:
    """Reads edge-free Windows Raw Input mouse/gyro deltas with cursor-position fallback."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._accum_dx = 0.0
        self._accum_dy = 0.0
        self._saw_raw = False
        self._last_abs: Tuple[float, float] | None = None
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

    def reset(self, fallback_pos: Tuple[float, float] | None) -> None:
        """Discard buffered motion (used after swings and unpausing)."""
        with self._lock:
            self._accum_dx = 0.0
            self._accum_dy = 0.0
            self._last_abs = None
            self._fallback_prev = fallback_pos

    def drain_delta(self, fallback_pos: Tuple[float, float] | None) -> Tuple[float, float]:
        """Return accumulated (dx, dy) since last read, using Raw Input or cursor fallback."""
        with self._lock:
            if self._saw_raw:
                dx, dy = self._accum_dx, self._accum_dy
                self._accum_dx = 0.0
                self._accum_dy = 0.0
                self._fallback_prev = fallback_pos
                return dx, dy

            if fallback_pos is None:
                self._fallback_prev = None
                return 0.0, 0.0

            if self._fallback_prev is None:
                self._fallback_prev = fallback_pos
                return 0.0, 0.0

            dx = fallback_pos[0] - self._fallback_prev[0]
            dy = fallback_pos[1] - self._fallback_prev[1]
            self._fallback_prev = fallback_pos
            return dx, dy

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
                    if read_bytes != 0xFFFFFFFF and raw_buf.header.dwType == _RIM_TYPEMOUSE:
                        flags = raw_buf.mouse.usFlags
                        if flags & _MOUSE_MOVE_ABSOLUTE:
                            if flags & _MOUSE_VIRTUAL_DESKTOP:
                                w = max(1, user32.GetSystemMetrics(78))
                                h = max(1, user32.GetSystemMetrics(79))
                            else:
                                w = max(1, user32.GetSystemMetrics(0))
                                h = max(1, user32.GetSystemMetrics(1))
                            px = (raw_buf.mouse.lLastX / 65535.0) * w
                            py = (raw_buf.mouse.lLastY / 65535.0) * h
                            with self._lock:
                                self._saw_raw = True
                                if self._last_abs is not None:
                                    self._accum_dx += px - self._last_abs[0]
                                    self._accum_dy += py - self._last_abs[1]
                                self._last_abs = (px, py)
                        else:
                            dx = float(raw_buf.mouse.lLastX)
                            dy = float(raw_buf.mouse.lLastY)
                            with self._lock:
                                self._saw_raw = True
                                self._last_abs = None
                                self._accum_dx += dx
                                self._accum_dy += dy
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


def is_own_process_foreground() -> bool:
    """Return True if the active Windows foreground window belongs to this process."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value == os.getpid()
    except Exception:
        return False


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

        # Fast lock-free mirror for low-level Win32 hook filters
        self.active = True
        self.active_fast = True
        self._suppress_vks = self._build_suppress_vks(config)
        self._input_queue: queue.SimpleQueue[tuple] = queue.SimpleQueue()

        # Input/mode state protected by state_lock
        self.selected_shot_mode = "NONE"
        self.left_button_down = False
        self.left_press_time = 0.0
        self.swing_during_hold = False
        self.f8_down = False
        self.pressed_keys: set[str] = set()
        self.reset_pos_requested = False
        self._ignore_swing_until = 0.0

        # Virtual controller state protected by gamepad_lock
        self.held_buttons: set[str] = set()
        self.held_triggers: set[str] = set()
        self.tap_counts: dict[str, int] = {}
        self._target_press_times: dict[str, float] = {}
        self._target_tokens: dict[str, int] = {}
        self.shot_active = False
        self.shot_stick: Tuple[float, float] = (0.0, 0.0)
        self.shot_modifier = "NONE"
        self.last_shot_summary = "None yet"

        self.mouse_listener: mouse.Listener | None = None
        self.keyboard_listener: keyboard.Listener | None = None
        self.motion_source = RawMouseMotionSource()

    @staticmethod
    def _build_suppress_vks(cfg: BatConfig) -> frozenset[int]:
        vks: set[int] = set()
        for key_name in (*cfg.shot_mode_keys.keys(), *cfg.key_button_map.keys()):
            if key_name in cfg.unmapped_keys or key_name == "f8":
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
        self._emit_log(
            f"[CONFIG] Updated: threshold={new_config.swing_threshold:.1f}, "
            f"hold={new_config.hold_time:.2f}s, cooldown={new_config.cooldown:.2f}s, "
            f"poll={new_config.poll_hz:.0f} Hz, ok_action={new_config.ok_action}, "
            f"auto_loft={new_config.auto_power_loft}"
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
            self.left_button_down = False
            self.swing_during_hold = False
            self.pressed_keys.clear()
            if active:
                self.reset_pos_requested = True
            mode_label = SHOT_MODE_LABELS[self.selected_shot_mode]

        if active:
            self._emit_log(f"[STATUS] ACTIVE | Shot mode: {mode_label}")
        else:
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

    def _delayed_release(self, target: str, token: int) -> None:
        """Release a button once its minimum pulse floor has elapsed."""
        changed = False
        with self.gamepad_lock:
            if self._target_tokens.get(target) == token:
                if target in TRIGGER_XBOX_TARGETS:
                    self.held_triggers.discard(target)
                else:
                    self.held_buttons.discard(target)
                self._sync_gamepad_locked()
                changed = True
        if changed:
            self._notify_state()

    def _set_target_held(self, target: str, pressed: bool) -> None:
        """Hold or release an Xbox button/trigger with a minimum pulse floor for quick taps."""
        schedule_delay: float | None = None
        token = 0
        with self.gamepad_lock:
            if pressed:
                self._target_press_times[target] = time.monotonic()
                token = self._target_tokens.get(target, 0) + 1
                self._target_tokens[target] = token
                if target in TRIGGER_XBOX_TARGETS:
                    self.held_triggers.add(target)
                else:
                    self.held_buttons.add(target)
                self._sync_gamepad_locked()
            else:
                min_hold = MIN_BUTTON_HOLD_OVERRIDES.get(target, MIN_BUTTON_HOLD_DEFAULT)
                pressed_at = self._target_press_times.get(target, 0.0)
                elapsed = time.monotonic() - pressed_at
                token = self._target_tokens.get(target, 0)
                if elapsed < min_hold and (
                    target in self.held_buttons or target in self.held_triggers
                ):
                    schedule_delay = min_hold - elapsed
                else:
                    if target in TRIGGER_XBOX_TARGETS:
                        self.held_triggers.discard(target)
                    else:
                        self.held_buttons.discard(target)
                    self._sync_gamepad_locked()

        if schedule_delay is not None:
            threading.Timer(schedule_delay, self._delayed_release, args=(target, token)).start()
        else:
            self._notify_state()

    def _clear_all_inputs(self) -> None:
        """Release all virtual buttons, triggers, and shot state immediately."""
        with self.gamepad_lock:
            for key in list(self._target_tokens):
                self._target_tokens[key] += 1
            self.held_buttons.clear()
            self.held_triggers.clear()
            self.tap_counts.clear()
            self.shot_active = False
            self.shot_stick = (0.0, 0.0)
            self.shot_modifier = "NONE"
            self._sync_gamepad_locked()
        self._notify_state()

    def _tap_xbox_button(self, target: str, source_label: str) -> None:
        """Momentarily tap a virtual Xbox button with reliable frame-safe duration."""
        hold_sec = MIN_BUTTON_HOLD_OVERRIDES.get(target, MIN_BUTTON_HOLD_DEFAULT)
        with self.gamepad_lock:
            self.tap_counts[target] = self.tap_counts.get(target, 0) + 1
            self._sync_gamepad_locked()
        self._notify_state()
        self._emit_log(f"[ACTION] Tap Xbox {target} ({source_label})")
        time.sleep(hold_sec)
        with self.gamepad_lock:
            remaining = self.tap_counts.get(target, 1) - 1
            if remaining > 0:
                self.tap_counts[target] = remaining
            else:
                self.tap_counts.pop(target, None)
            self._sync_gamepad_locked()
        self._notify_state()

    def _handle_mouse_click(self, btn_name: str, pressed: bool) -> None:
        """Process a normalized mouse click event from hook filter or callback."""
        if btn_name == "left":
            with self.state_lock:
                ok_action = self.config.ok_action
                is_active = self.active
                if pressed and is_active:
                    # Mute gyro click-shake so pressing OK to run never misfires a bat swing
                    self._ignore_swing_until = time.monotonic() + OK_JITTER_MUTE_SECONDS

            if ok_action == "A":
                if pressed and not is_active:
                    return
                if not pressed:
                    with self.state_lock:
                        self._ignore_swing_until = time.monotonic() + (OK_JITTER_MUTE_SECONDS * 0.5)
                self._set_target_held("A", pressed)
                if pressed:
                    self._emit_log("[BUTTON] A (OK / Run)")
                return

            # Legacy mode: tap=A, hold+flick=ok_hold_modifier
            should_tap_a = False
            with self.state_lock:
                if pressed:
                    if not self.active:
                        return
                    self.left_button_down = True
                    self.left_press_time = time.monotonic()
                    self.swing_during_hold = False
                else:
                    was_down = self.left_button_down
                    self.left_button_down = False
                    held_for = time.monotonic() - self.left_press_time
                    if (
                        was_down
                        and self.active
                        and not self.swing_during_hold
                        and held_for <= QUICK_TAP_MAX_SECONDS
                    ):
                        should_tap_a = True

            if should_tap_a:
                threading.Thread(
                    target=self._tap_xbox_button,
                    args=("A", "OK quick tap"),
                    daemon=True,
                ).start()
            return

        target = self.config.mouse_button_map.get(btn_name)
        if not target:
            return
        with self.state_lock:
            is_active = self.active
        if pressed and not is_active:
            return
        self._set_target_held(target, pressed)
        if pressed:
            self._emit_log(f"[BUTTON] {target} (mouse:{btn_name})")

    def _handle_mouse_scroll(self, dy: int) -> None:
        if dy == 0 or self.config.scroll_action != "cycle_shot_mode":
            return
        step = -1 if dy > 0 else 1
        with self.state_lock:
            if not self.active:
                return
            idx = SHOT_MODE_ORDER.index(self.selected_shot_mode)
            self.selected_shot_mode = SHOT_MODE_ORDER[(idx + step) % len(SHOT_MODE_ORDER)]
            mode_label = SHOT_MODE_LABELS[self.selected_shot_mode]
        self._emit_log(f"[SHOT MODE] {mode_label}")
        self._notify_state()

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

        if key_name in self.config.unmapped_keys:
            return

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
                if button_target == "A":
                    self._ignore_swing_until = time.monotonic() + OK_JITTER_MUTE_SECONDS

            if shot_mode:
                self._emit_log(f"[SHOT MODE] {SHOT_MODE_LABELS[shot_mode]} (key:{key_name})")
                self._notify_state()
            elif button_target:
                self._set_target_held(button_target, True)
                self._emit_log(f"[BUTTON] {button_target} (key:{key_name})")
        else:
            with self.state_lock:
                was_pressed = key_name in self.pressed_keys
                self.pressed_keys.discard(key_name)
            if not was_pressed:
                return
            button_target = self.config.key_button_map.get(key_name)
            if button_target:
                self._set_target_held(button_target, False)

    # Low-level hook filters + pynput callbacks (mutually exclusive per event)
    def _mouse_event_filter(self, msg: int, data) -> bool:
        if not (
            self.config.suppress_game_inputs
            and self.active_fast
            and not is_own_process_foreground()
        ):
            return True

        btn_map = {
            _WM_LBUTTONDOWN: ("left", True),
            _WM_LBUTTONUP: ("left", False),
            _WM_RBUTTONDOWN: ("right", True),
            _WM_RBUTTONUP: ("right", False),
            _WM_MBUTTONDOWN: ("middle", True),
            _WM_MBUTTONUP: ("middle", False),
        }
        if msg in btn_map:
            btn_name, pressed = btn_map[msg]
            if btn_name == "left" or btn_name in self.config.mouse_button_map:
                self._input_queue.put_nowait(("mouse_click", btn_name, pressed))
                assert self.mouse_listener is not None
                self.mouse_listener.suppress_event()
        elif msg == _WM_MOUSEWHEEL and self.config.scroll_action == "cycle_shot_mode":
            dy = wintypes.SHORT(data.mouseData >> 16).value // 120
            if dy != 0:
                self._input_queue.put_nowait(("mouse_scroll", dy))
            assert self.mouse_listener is not None
            self.mouse_listener.suppress_event()
        return True

    def _keyboard_event_filter(self, msg: int, data) -> bool:
        if not (
            self.config.suppress_game_inputs
            and self.active_fast
            and not is_own_process_foreground()
        ):
            return True

        vk = int(data.vkCode)
        if vk not in self._suppress_vks:
            return True

        if msg in (_WM_KEYDOWN, _WM_SYSKEYDOWN):
            key_name = _VK_TO_NAME.get(vk)
            if key_name:
                self._input_queue.put_nowait(("key", key_name, True))
            assert self.keyboard_listener is not None
            self.keyboard_listener.suppress_event()
        elif msg in (_WM_KEYUP, _WM_SYSKEYUP):
            key_name = _VK_TO_NAME.get(vk)
            if key_name:
                self._input_queue.put_nowait(("key", key_name, False))
            assert self.keyboard_listener is not None
            self.keyboard_listener.suppress_event()
        return True

    def _on_click(self, _x: int, _y: int, button: mouse.Button, pressed: bool) -> None:
        if pressed and is_own_process_foreground():
            return
        btn_name = button.name.lower() if button.name else ""
        if btn_name:
            self._handle_mouse_click(btn_name, pressed)

    def _on_scroll(self, _x: int, _y: int, _dx: int, dy: int) -> None:
        if is_own_process_foreground():
            return
        self._handle_mouse_scroll(dy)

    def _on_key_press(self, key: keyboard.Key | keyboard.KeyCode | None) -> None:
        key_name = normalize_key(key)
        if key_name:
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
            elif kind == "mouse_scroll":
                self._handle_mouse_scroll(item[1])
            elif kind == "key":
                self._handle_key_name(item[1], item[2])

    def _sleep_interruptible(self, seconds: float) -> bool:
        """Sleep up to `seconds`; return False if stop_event was triggered."""
        if seconds <= 0:
            return not (self.stop_event and self.stop_event.is_set())
        if self.stop_event is not None:
            return not self.stop_event.wait(timeout=seconds)
        time.sleep(seconds)
        return True

    def _execute_shot(
        self,
        stick_x: float,
        stick_y: float,
        speed: float,
        shot_modifier: str,
        reason: str = "",
    ) -> None:
        """Apply shot modifier (if any), hold Right Stick for Pro Controls, and clear."""
        shot_label = SHOT_MODE_LABELS[shot_modifier]
        direction_str = describe_direction(stick_x, stick_y)
        tag = f" [{reason}]" if reason else ""
        summary = f"{shot_label}{tag} | {direction_str} | speed={speed:.0f}"
        self._emit_log(f"[SHOT] {shot_label}{tag} | speed={speed:.1f} | dir={direction_str}")

        with self.gamepad_lock:
            self.last_shot_summary = summary
            self.shot_modifier = shot_modifier
            if shot_modifier == "NONE":
                self.shot_stick = (stick_x, stick_y)
                self.shot_active = True
            else:
                self.shot_active = False
            self._sync_gamepad_locked()
        self._notify_state()

        if shot_modifier != "NONE":
            if self._sleep_interruptible(PRE_SWING_COMMIT_DELAY):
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
        self._sleep_interruptible(hold_time)

        with self.gamepad_lock:
            self.shot_active = False
            self.shot_stick = (0.0, 0.0)
            self.shot_modifier = "NONE"
            self._sync_gamepad_locked()
        self._notify_state()

    def _print_banner(self) -> None:
        cfg = self.config
        shot_keys = ", ".join(f"{k}={v}" for k, v in cfg.shot_mode_keys.items())
        mouse_keys = ", ".join(f"{k}={v}" for k, v in cfg.mouse_button_map.items())
        unmapped = ", ".join(sorted(cfg.unmapped_keys)) or "none"

        self._emit_log("=" * 68)
        self._emit_log("Cricket 26 MetaShot-Style Magic Remote Controller")
        self._emit_log("=" * 68)
        self._emit_log(
            f"Config: preset={cfg.resolution_preset} | threshold={cfg.swing_threshold:.0f} | "
            f"hold={cfg.hold_time:.2f}s | cooldown={cfg.cooldown:.2f}s | poll={cfg.poll_hz:.0f} Hz"
        )
        self._emit_log(
            f"        ok_action={cfg.ok_action} | auto_power_loft={cfg.auto_power_loft} "
            f"(x{cfg.power_loft_multiplier:.1f}) | suppress_game_inputs={cfg.suppress_game_inputs}"
        )
        self._emit_log("-" * 68)
        self._emit_log("Controls (Left Stick footwork & " + unmapped.upper() + " UNMAPPED):")
        self._emit_log("  Swing Remote       -> Right Stick direction (hard swing = Auto-Loft LT)")
        self._emit_log(f"  Shot Styles (1-5)  -> {shot_keys} (or Scroll Wheel)")
        self._emit_log(f"  OK (Click / Enter) -> Xbox A (Run / Confirm) | Mouse: {mouse_keys}")
        self._emit_log("  Remote 6-0 / Arrows-> X, Y, L3, Start, Back, D-Pad")
        self._emit_log("  F8                 -> Pause / Resume | Ctrl+C -> Exit")
        self._emit_log("=" * 68)
        self._emit_log(f"[STATUS] ACTIVE | Shot mode: {SHOT_MODE_LABELS[self.selected_shot_mode]}")

    def run(self) -> None:
        """Start Raw Input + hooks and run the MetaShot swing-detection loop."""
        self._print_banner()

        self.motion_source.start()
        self.motion_source.reset(self.mouse_ctrl.position)

        input_thread = threading.Thread(target=self._run_input_worker, daemon=True)
        input_thread.start()

        mouse_kwargs: dict = {"on_click": self._on_click, "on_scroll": self._on_scroll}
        kb_kwargs: dict = {"on_press": self._on_key_press, "on_release": self._on_key_release}
        if sys.platform == "win32":
            mouse_kwargs["win32_event_filter"] = self._mouse_event_filter
            kb_kwargs["win32_event_filter"] = self._keyboard_event_filter

        self.mouse_listener = mouse.Listener(**mouse_kwargs)
        self.keyboard_listener = keyboard.Listener(**kb_kwargs)
        self.mouse_listener.start()
        self.keyboard_listener.start()
        self._notify_state()

        last_shot_time = time.monotonic() - self.config.cooldown
        next_tick = time.perf_counter() + (1.0 / self.config.poll_hz)
        window: collections.deque[tuple[float, float, float]] = collections.deque()

        integrating = False
        int_start = 0.0
        int_dx = 0.0
        int_dy = 0.0
        int_peak_speed = 0.0

        try:
            while not (self.stop_event and self.stop_event.is_set()):
                with self.state_lock:
                    cfg = self.config
                poll_interval = 1.0 / cfg.poll_hz

                sleep_for = next_tick - time.perf_counter()
                if not self._sleep_interruptible(sleep_for):
                    break
                next_tick = time.perf_counter() + poll_interval
                now_mono = time.monotonic()

                fallback_pos = self.mouse_ctrl.position
                with self.state_lock:
                    if self.reset_pos_requested:
                        self.motion_source.reset(fallback_pos)
                        window.clear()
                        integrating = False
                        self.reset_pos_requested = False
                        continue
                    is_active = self.active
                    ignore_until = self._ignore_swing_until

                dx, dy = self.motion_source.drain_delta(fallback_pos)

                if not is_active or now_mono < ignore_until:
                    window.clear()
                    integrating = False
                    continue

                window.append((now_mono, dx, dy))
                while window and (now_mono - window[0][0]) > SWING_WINDOW_SECONDS:
                    window.popleft()

                sum_dx = sum(item[1] for item in window)
                sum_dy = sum(item[2] for item in window)
                span = max(0.015, now_mono - window[0][0]) if len(window) >= 2 else poll_interval
                speed = math.hypot(sum_dx, sum_dy) * (0.02 / span)

                if integrating:
                    int_dx += dx
                    int_dy += dy
                    if speed > int_peak_speed:
                        int_peak_speed = speed
                    if (now_mono - int_start) < SWING_INTEGRATION_SECONDS:
                        continue

                    integrating = False
                    net_mag = math.hypot(int_dx, int_dy)
                    int_span = max(0.015, now_mono - int_start)
                    net_speed = net_mag * (0.02 / int_span)
                    if net_mag < 5.0 or net_speed < (cfg.swing_threshold * 0.65):
                        window.clear()
                        continue

                    stick_x = clamp_unit(int_dx / net_mag)
                    stick_y = clamp_unit(-int_dy / net_mag)
                    peak_used = max(int_peak_speed, net_speed)

                    with self.state_lock:
                        if not self.active:
                            continue
                        if self.selected_shot_mode != "NONE":
                            shot_modifier = self.selected_shot_mode
                            reason = ""
                        elif cfg.ok_action == "tap_A_hold_loft" and self.left_button_down:
                            shot_modifier = cfg.ok_hold_modifier
                            self.swing_during_hold = True
                            reason = "OK hold"
                        elif (
                            cfg.auto_power_loft
                            and peak_used >= (cfg.swing_threshold * cfg.power_loft_multiplier)
                        ):
                            shot_modifier = "LT"
                            reason = "Power Loft"
                        else:
                            shot_modifier = "NONE"
                            reason = ""

                    self._execute_shot(stick_x, stick_y, peak_used, shot_modifier, reason=reason)
                    self.motion_source.reset(self.mouse_ctrl.position)
                    window.clear()
                    last_shot_time = time.monotonic()
                    next_tick = time.perf_counter() + poll_interval
                    continue

                if speed < cfg.swing_threshold:
                    continue
                if (now_mono - last_shot_time) < cfg.cooldown:
                    continue

                integrating = True
                int_start = now_mono
                int_dx = sum_dx
                int_dy = sum_dy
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

    poll_interval = 1.0 / poll_hz
    window: collections.deque[tuple[float, float, float]] = collections.deque()

    flick_peaks: list[float] = []
    raw_speeds: list[float] = []
    in_burst = False
    burst_peak = 0.0
    below_floor_since: float | None = None

    start_mono = time.monotonic()
    next_tick = time.perf_counter() + poll_interval
    last_announced_sec = int(duration)
    cancelled = False

    try:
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

            sleep_for = next_tick - time.perf_counter()
            if sleep_for > 0:
                if stop_event is not None:
                    if stop_event.wait(timeout=sleep_for):
                        cancelled = True
                        break
                else:
                    time.sleep(sleep_for)
            next_tick = time.perf_counter() + poll_interval
            now_mono = time.monotonic()

            dx, dy = motion_source.drain_delta(mouse_ctrl.position)
            window.append((now_mono, dx, dy))
            while window and (now_mono - window[0][0]) > SWING_WINDOW_SECONDS:
                window.popleft()

            sum_dx = sum(item[1] for item in window)
            sum_dy = sum(item[2] for item in window)
            span = max(0.015, now_mono - window[0][0]) if len(window) >= 2 else poll_interval
            speed = math.hypot(sum_dx, sum_dy) * (0.02 / span)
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
        "--inspect",
        action="store_true",
        help="Print detected mouse and keyboard key names without touching the gamepad.",
    )
    return parser.parse_args()


def main() -> int:
    """Entry point: load config, run utility mode, or start ViGEmBus gamepad loop."""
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
