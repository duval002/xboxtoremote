"""LG Magic Remote / air-mouse to virtual Xbox 360 bat controller for Cricket 26."""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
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

PRE_SWING_COMMIT_DELAY = 0.015  # 15 ms for shot modifier before stick flick
QUICK_TAP_MAX_SECONDS = 0.45    # Max OK hold duration to count as a quick A tap
TAP_HOLD_SECONDS = 0.06         # Duration to hold a tapped Xbox button

CALIBRATION_DURATION_SECONDS = 10.0
CALIBRATION_NOISE_FLOOR = 15.0  # Ignore slow drift below 15 px/tick during calibration
CALIBRATION_GAP_SECONDS = 0.12  # Idle gap separating distinct flick bursts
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


@dataclasses.dataclass(frozen=True)
class BatConfig:
    """Validated runtime settings and input bindings for the Cricket 26 controller."""

    resolution_preset: str
    swing_threshold: float
    hold_time: float
    cooldown: float
    poll_hz: float
    ok_hold_modifier: str
    scroll_action: str
    unmapped_keys: frozenset[str]
    shot_mode_keys: dict[str, str]
    mouse_button_map: dict[str, str]
    key_button_map: dict[str, str]
    preset_auto_applied: bool = False


def build_default_config_dict() -> dict:
    """Return a fresh dictionary representing default config.json settings."""
    return {
        "resolution_preset": "1080p",
        "swing_threshold": 75,
        "hold_time": 0.18,
        "cooldown": 0.35,
        "poll_hz": 50,
        "ok_hold_modifier": "LT",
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
    """Update top-level settings in config.json, validate, and return loaded BatConfig."""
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

    hold_time = float(raw.get("hold_time", 0.18))
    cooldown = float(raw.get("cooldown", 0.35))
    poll_hz = float(raw.get("poll_hz", 50))
    ok_modifier = str(raw.get("ok_hold_modifier", "LT")).strip().upper()
    scroll_action = str(raw.get("scroll_action", "cycle_shot_mode")).strip().lower()

    if swing_threshold <= 0:
        raise ValueError("swing_threshold must be > 0.")
    if hold_time <= 0:
        raise ValueError("hold_time must be > 0.")
    if cooldown < 0:
        raise ValueError("cooldown must be >= 0.")
    if poll_hz <= 0:
        raise ValueError("poll_hz must be > 0.")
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
        raise ValueError("mouse_button_map cannot bind 'left' (reserved for OK tap/hold).")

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
        ok_hold_modifier=ok_modifier,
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
        if isinstance(vk, int):
            if 0x30 <= vk <= 0x39:
                return chr(vk)
            if 96 <= vk <= 105:  # Numpad 0-9
                return chr(ord("0") + (vk - 96))
            if 0x41 <= vk <= 0x5A:
                return chr(vk).lower()
            if vk == 0xBD:  # OEM minus
                return "-"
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


class Cricket26BatController:
    """Maps mouse/air-mouse flicks and remote/keyboard buttons to an Xbox 360 controller."""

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

        # Input/mode state protected by state_lock
        self.active = True
        self.selected_shot_mode = "NONE"
        self.left_button_down = False
        self.left_press_time = 0.0
        self.swing_during_hold = False
        self.f8_down = False
        self.pressed_keys: set[str] = set()
        self.reset_pos_requested = False

        # Virtual controller state protected by gamepad_lock
        self.held_buttons: set[str] = set()
        self.held_triggers: set[str] = set()
        self.tap_counts: dict[str, int] = {}
        self.shot_active = False
        self.shot_stick: Tuple[float, float] = (0.0, 0.0)
        self.shot_modifier = "NONE"
        self.last_shot_summary = "None yet"

        self.mouse_listener: mouse.Listener | None = None
        self.keyboard_listener: keyboard.Listener | None = None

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
            self.reset_pos_requested = True
        self._emit_log(
            f"[CONFIG] Updated: threshold={new_config.swing_threshold:.1f}, "
            f"hold={new_config.hold_time:.2f}s, cooldown={new_config.cooldown:.2f}s, "
            f"poll={new_config.poll_hz:.0f} Hz, ok_hold={new_config.ok_hold_modifier}"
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

    def _set_target_held(self, target: str, pressed: bool) -> None:
        """Hold or release an Xbox button or trigger target."""
        with self.gamepad_lock:
            if target in TRIGGER_XBOX_TARGETS:
                if pressed:
                    self.held_triggers.add(target)
                else:
                    self.held_triggers.discard(target)
            else:
                if pressed:
                    self.held_buttons.add(target)
                else:
                    self.held_buttons.discard(target)
            self._sync_gamepad_locked()
        self._notify_state()

    def _clear_all_inputs(self) -> None:
        """Release all virtual buttons, triggers, and shot state immediately."""
        with self.gamepad_lock:
            self.held_buttons.clear()
            self.held_triggers.clear()
            self.tap_counts.clear()
            self.shot_active = False
            self.shot_stick = (0.0, 0.0)
            self.shot_modifier = "NONE"
            self._sync_gamepad_locked()
        self._notify_state()

    def _tap_xbox_button(self, target: str, source_label: str) -> None:
        """Momentarily tap a virtual Xbox button (e.g., quick OK tap -> A)."""
        with self.gamepad_lock:
            self.tap_counts[target] = self.tap_counts.get(target, 0) + 1
            self._sync_gamepad_locked()
        self._notify_state()
        self._emit_log(f"[ACTION] Tap Xbox {target} ({source_label})")
        time.sleep(TAP_HOLD_SECONDS)
        with self.gamepad_lock:
            remaining = self.tap_counts.get(target, 1) - 1
            if remaining > 0:
                self.tap_counts[target] = remaining
            else:
                self.tap_counts.pop(target, None)
            self._sync_gamepad_locked()
        self._notify_state()

    def _on_click(self, _x: int, _y: int, button: mouse.Button, pressed: bool) -> None:
        if button == mouse.Button.left:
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

        btn_name = button.name.lower() if button.name else ""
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

    def _on_scroll(self, _x: int, _y: int, _dx: int, dy: int) -> None:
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

    def _on_key_press(self, key: keyboard.Key | keyboard.KeyCode | None) -> None:
        key_name = normalize_key(key)
        if not key_name:
            return

        if key_name == "f8":
            with self.state_lock:
                if self.f8_down:
                    return
                self.f8_down = True
            self.toggle_pause()
            return

        if key_name in self.config.unmapped_keys:
            return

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
            self._set_target_held(button_target, True)
            self._emit_log(f"[BUTTON] {button_target} (key:{key_name})")

    def _on_key_release(self, key: keyboard.Key | keyboard.KeyCode | None) -> None:
        key_name = normalize_key(key)
        if not key_name:
            return

        if key_name == "f8":
            with self.state_lock:
                self.f8_down = False
            return

        if key_name in self.config.unmapped_keys:
            return

        with self.state_lock:
            was_pressed = key_name in self.pressed_keys
            self.pressed_keys.discard(key_name)

        if not was_pressed:
            return

        button_target = self.config.key_button_map.get(key_name)
        if button_target:
            self._set_target_held(button_target, False)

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
    ) -> None:
        """Apply shot modifier (if any), flick Right Stick, hold, and clear shot state."""
        shot_label = SHOT_MODE_LABELS[shot_modifier]
        direction_str = describe_direction(stick_x, stick_y)
        summary = f"{shot_label} | {direction_str} | {speed:.1f} px/tick"
        self._emit_log(f"[SHOT] {shot_label} | speed={speed:.1f} px/tick | dir={direction_str}")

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
        mod_desc = SHOT_MODE_LABELS[cfg.ok_hold_modifier]
        preset_note = " (auto-applied from preset)" if cfg.preset_auto_applied else ""
        shot_keys = ", ".join(f"{k}={v}" for k, v in cfg.shot_mode_keys.items())
        mouse_keys = ", ".join(f"{k}={v}" for k, v in cfg.mouse_button_map.items())
        unmapped = ", ".join(sorted(cfg.unmapped_keys)) or "none"

        self._emit_log("=" * 68)
        self._emit_log("Cricket 26 Virtual Bat Controller (LG Magic Remote / Air Mouse)")
        self._emit_log("=" * 68)
        self._emit_log(
            f"Config: preset={cfg.resolution_preset} | "
            f"swing_threshold={cfg.swing_threshold:.1f}{preset_note}"
        )
        self._emit_log(
            f"        hold_time={cfg.hold_time:.2f}s | cooldown={cfg.cooldown:.2f}s | "
            f"poll_hz={cfg.poll_hz:.0f} | ok_hold={mod_desc}"
        )
        self._emit_log("-" * 68)
        self._emit_log("Controls (Remote-only; Left Stick footwork & " + unmapped.upper() + " UNMAPPED):")
        self._emit_log("  Flick Remote       -> Play shot (Right Stick direction)")
        self._emit_log(f"  Shot Modes (1-5)   -> {shot_keys}")
        if cfg.scroll_action == "cycle_shot_mode":
            self._emit_log("  Scroll Wheel       -> Cycle shot modes (includes LT+RB Chip)")
        self._emit_log(f"  Hold OK + Flick    -> {mod_desc} (when shot mode is Standard)")
        self._emit_log(f"  Quick Tap OK       -> Xbox A (Run / Confirm) | Mouse: {mouse_keys}")
        self._emit_log("  Remote 6-0 / Arrows-> X, Y, L3, Start, Back, D-Pad (see config.json)")
        self._emit_log("  F8                 -> Toggle ACTIVE / PAUSED")
        self._emit_log("  Ctrl+C             -> Reset controller & exit")
        self._emit_log("=" * 68)
        self._emit_log(f"[STATUS] ACTIVE | Shot mode: {SHOT_MODE_LABELS[self.selected_shot_mode]}")

    def run(self) -> None:
        """Start input listeners and run the main polling loop until stopped or interrupted."""
        self._print_banner()

        self.mouse_listener = mouse.Listener(
            on_click=self._on_click,
            on_scroll=self._on_scroll,
        )
        self.keyboard_listener = keyboard.Listener(
            on_press=self._on_key_press,
            on_release=self._on_key_release,
        )
        self.mouse_listener.start()
        self.keyboard_listener.start()
        self._notify_state()

        prev_pos: Tuple[float, float] | None = self.mouse_ctrl.position
        last_shot_time = time.monotonic() - self.config.cooldown
        next_tick = time.perf_counter() + (1.0 / self.config.poll_hz)
        warned_cursor_unavailable = False

        try:
            while not (self.stop_event and self.stop_event.is_set()):
                with self.state_lock:
                    cfg = self.config
                poll_interval = 1.0 / cfg.poll_hz

                now_perf = time.perf_counter()
                sleep_for = next_tick - now_perf
                if not self._sleep_interruptible(sleep_for):
                    break
                next_tick = time.perf_counter() + poll_interval

                curr_pos = self.mouse_ctrl.position
                if curr_pos is None:
                    prev_pos = None
                    if not warned_cursor_unavailable:
                        self._emit_log(
                            "[WARN] Cursor position unavailable (secure desktop, lock screen, "
                            "or elevated window?). Waiting..."
                        )
                        warned_cursor_unavailable = True
                    continue

                if warned_cursor_unavailable:
                    self._emit_log("[STATUS] Cursor position restored.")
                    warned_cursor_unavailable = False

                with self.state_lock:
                    if self.reset_pos_requested:
                        prev_pos = curr_pos
                        self.reset_pos_requested = False
                        continue
                    is_active = self.active

                if prev_pos is None:
                    prev_pos = curr_pos
                    continue

                dx = curr_pos[0] - prev_pos[0]
                dy = curr_pos[1] - prev_pos[1]
                prev_pos = curr_pos

                if not is_active:
                    continue

                speed = math.hypot(dx, dy)
                if speed < cfg.swing_threshold:
                    continue

                now_mono = time.monotonic()
                if (now_mono - last_shot_time) < cfg.cooldown:
                    continue

                stick_x = clamp_unit(dx / speed)
                stick_y = clamp_unit(-dy / speed)

                with self.state_lock:
                    if not self.active:
                        continue
                    if self.selected_shot_mode != "NONE":
                        shot_modifier = self.selected_shot_mode
                    elif self.left_button_down:
                        shot_modifier = cfg.ok_hold_modifier
                        self.swing_during_hold = True
                    else:
                        shot_modifier = "NONE"

                self._execute_shot(stick_x, stick_y, speed, shot_modifier)

                # Reset cursor reference after follow-through so it never triggers a second shot.
                prev_pos = self.mouse_ctrl.position
                last_shot_time = time.monotonic()
                next_tick = time.perf_counter() + poll_interval
        except KeyboardInterrupt:
            self._emit_log("\n[EXIT] Ctrl+C detected. Resetting virtual controller...")
        finally:
            if self.mouse_listener is not None:
                self.mouse_listener.stop()
            if self.keyboard_listener is not None:
                self.keyboard_listener.stop()
            self._clear_all_inputs()
            self._emit_log("[EXIT] Controller reset to neutral. Goodbye.")


def save_swing_threshold(config_path: Path, new_threshold: int) -> None:
    """Persist a calibrated swing_threshold to config.json while keeping other settings."""
    ensure_config_file(config_path)
    with config_path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)

    updates = {"swing_threshold": int(new_threshold)}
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
    """Measure mouse flick burst peaks without touching the virtual gamepad."""
    emit = on_log if on_log is not None else print
    mouse_ctrl = mouse.Controller()
    poll_interval = 1.0 / poll_hz
    prev_pos: Tuple[float, float] | None = mouse_ctrl.position

    flick_peaks: list[float] = []
    raw_speeds: list[float] = []
    in_burst = False
    burst_peak = 0.0
    below_floor_since: float | None = None
    warned_cursor_unavailable = False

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

            curr_pos = mouse_ctrl.position
            if curr_pos is None:
                prev_pos = None
                if not warned_cursor_unavailable:
                    emit("[WARN] Cursor position unavailable; waiting for desktop access...")
                    warned_cursor_unavailable = True
                continue

            if warned_cursor_unavailable:
                emit("[STATUS] Cursor position restored.")
                warned_cursor_unavailable = False

            if prev_pos is None:
                prev_pos = curr_pos
                continue

            dx = curr_pos[0] - prev_pos[0]
            dy = curr_pos[1] - prev_pos[1]
            prev_pos = curr_pos

            speed = math.hypot(dx, dy)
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
                    emit(f"[FLICK #{len(flick_peaks)}] peak={burst_peak:.1f} px/tick")
                    in_burst = False
                    burst_peak = 0.0
                    below_floor_since = None

        if not cancelled and in_burst and burst_peak >= CALIBRATION_NOISE_FLOOR:
            flick_peaks.append(burst_peak)
            emit(f"[FLICK #{len(flick_peaks)}] peak={burst_peak:.1f} px/tick")
    except KeyboardInterrupt:
        cancelled = True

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
    print(f"Measuring mouse flick speeds for {duration:.0f}s at {config.poll_hz:.0f} Hz...")
    print("Perform 5-10 natural batting flicks now. No controller buttons will be pressed.")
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
            print("[CALIBRATE] No mouse movement detected during calibration.")
        else:
            formatted = ", ".join(f"{s:.1f}" for s in top_raw)
            print(
                f"[CALIBRATE] No intentional flicks (>= {CALIBRATION_NOISE_FLOOR:.0f} px/tick) "
                f"detected. Top raw speeds: [{formatted}] px/tick."
            )
            print("[CALIBRATE] Re-run --calibrate and try faster batting flicks.")
        return 0

    top_peaks, avg_speed, suggested = suggest_threshold_from_peaks(flick_peaks)
    print(f"Top {len(top_peaks)} flick speeds (px/tick):")
    for idx, val in enumerate(top_peaks, start=1):
        print(f"  #{idx}: {val:.1f} px/tick")
    print(f"Average intentional flick speed: {avg_speed:.1f} px/tick")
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
        description="LG Magic Remote virtual Xbox 360 bat controller for Cricket 26."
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
        help="Measure flick speeds for 10s without pressing buttons and suggest swing_threshold.",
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
