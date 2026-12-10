"""Clean, user-friendly Tkinter desktop GUI for the Cricket 26 Magic Remote Controller."""

from __future__ import annotations

import argparse
import ctypes
import gc
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from pynput import keyboard, mouse

import cricket26_bat as cb

MAX_LOG_LINES = 400
DIAL_SIZE = 152
DIAL_CENTER = DIAL_SIZE // 2
DIAL_RADIUS = 56

# Cohesive dark-slate palette designed for readability on monitors and living-room TVs
BG_APP = "#0b1120"
BG_CARD = "#131c31"
BG_SURFACE = "#1b2742"
BG_INPUT = "#0f172a"
BORDER_SUBTLE = "#263554"
TEXT_PRIMARY = "#f8fafc"
TEXT_MUTED = "#94a3b8"
TEXT_DIM = "#64748b"
ACCENT_BLUE = "#2563eb"
ACCENT_GREEN = "#16a34a"
ACCENT_AMBER = "#d97706"
ACCENT_RED = "#dc2626"
ACCENT_PURPLE = "#7c3aed"

SHOT_TILES = (
    ("NONE", "1", "Standard", "Ground shot"),
    ("LT", "2", "Lofted", "Power / Sixes (LT)"),
    ("RT", "3", "Defensive", "Block / Leave (RT)"),
    ("LB", "4", "Unorthodox", "Scoop / Sweep (LB)"),
    ("RB", "5", "Precision", "Gap placement (RB)"),
    ("LT+RB", "Click", "Chip", "Loft infield (LT+RB)"),
)

FRIENDLY_ORIENTATION_OPTIONS: list[tuple[str, str]] = [
    (code, label) for code, (label, _, _) in cb.BAT_ORIENTATION_PRESETS.items()
] + [("custom", "Custom (2-Swing Calibrated)")]

PRIMARY_BADGES = (
    ("A", "A  Run"),
    ("B", "B  Cancel"),
    ("X", "X  Queue"),
    ("Y", "Y  Dive"),
    ("L3", "L3  Leave"),
    ("R3", "R3  Cam"),
)

SECONDARY_BADGES = (
    ("LT", "LT"),
    ("RT", "RT"),
    ("LB", "LB"),
    ("RB", "RB"),
    ("START", "Start"),
    ("BACK", "Back"),
)

DPAD_BADGES = (
    ("DPAD_UP", "▲"),
    ("DPAD_LEFT", "◄"),
    ("DPAD_DOWN", "▼"),
    ("DPAD_RIGHT", "►"),
)


def is_admin() -> bool:
    """Return True if running with Windows Administrator privileges."""
    return cb.is_process_admin()


def enable_dpi_awareness() -> None:
    """Enable sharp DPI scaling on Windows 1080p/4K screens."""
    cb.enable_dpi_awareness()


def launch_elevated_self(config_path: Path) -> bool:
    """Relaunch the GUI (exe or script) with Windows UAC Administrator elevation."""
    args = f'--config "{config_path}"'
    if getattr(sys, "frozen", False):
        exe_path = str(Path(sys.executable).resolve())
        params = args
        work_dir = str(Path(exe_path).parent)
    else:
        exe_path = str(Path(sys.executable).resolve())
        script_path = str(Path(__file__).resolve())
        params = f'"{script_path}" {args}'
        work_dir = str(Path(script_path).parent)

    shell32 = ctypes.windll.shell32
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    rc = shell32.ShellExecuteW(None, "runas", exe_path, params, work_dir, 1)
    return int(rc or 0) > 32


class Cricket26BatGUI:
    """Desktop GUI for the Cricket 26 LG Magic Remote virtual controller."""

    def __init__(self, root: tk.Tk, config_path: Path) -> None:
        self.root = root
        self.config_path = config_path
        self.config = self._load_or_recover_config()

        self.ui_queue: queue.SimpleQueue[tuple[str, object]] = queue.SimpleQueue()
        self.controller: cb.Cricket26BatController | None = None
        self.controller_thread: threading.Thread | None = None
        self.controller_stop: threading.Event | None = None
        self._gamepad = None
        self._session_id = 0
        self._pending_shot_mode = "NONE"

        self.cal_thread: threading.Thread | None = None
        self.cal_stop: threading.Event | None = None

        self.inspect_active = False
        self.inspect_mouse: mouse.Listener | None = None
        self.inspect_key: keyboard.Listener | None = None
        self._closing = False
        self._log_visible = True
        self._syncing_form = False

        self.nav_buttons: dict[str, tk.Button] = {}
        self.views: dict[str, tk.Frame] = {}
        self.mode_tiles: dict[str, tuple[tk.Frame, tk.Label, tk.Label, tk.Label]] = {}
        self.preset_pills: dict[str, tk.Button] = {}
        self.badge_labels: dict[str, tk.Label] = {}

        self._setup_window()
        self._build_ui()
        self._populate_settings_form(self.config)
        self._refresh_guide_view()
        self._show_view("play")
        self._set_status_pill("Stopped", "#334155", "#94a3b8")

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(50, self._drain_queue)

    def _load_or_recover_config(self) -> cb.BatConfig:
        """Load config.json or offer to reset defaults if malformed."""
        cb.ensure_config_file(self.config_path)
        try:
            return cb.load_config(self.config_path)
        except Exception as exc:
            if messagebox.askyesno(
                "Config Error",
                f"Could not read {self.config_path.name}:\n{exc}\n\n"
                "Reset config.json to default remote-only settings?",
                parent=self.root,
            ):
                self.config_path.unlink(missing_ok=True)
                cb.ensure_config_file(self.config_path)
                return cb.load_config(self.config_path)
            raise SystemExit(1) from exc

    def _setup_window(self) -> None:
        self.root.title("Cricket 26 Magic Remote (MetaShot Mode)")
        self.root.geometry("940x730")
        self.root.minsize(840, 640)
        self.root.configure(bg=BG_APP)

        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Clean.Horizontal.TProgressbar",
            troughcolor=BG_INPUT,
            background=ACCENT_BLUE,
            bordercolor=BG_INPUT,
            lightcolor=ACCENT_BLUE,
            darkcolor=ACCENT_BLUE,
            thickness=6,
        )
        style.configure(
            "Clean.TCombobox",
            fieldbackground=BG_INPUT,
            background=BG_SURFACE,
            foreground=TEXT_PRIMARY,
            arrowcolor=TEXT_PRIMARY,
            borderwidth=0,
        )

    @staticmethod
    def _card(parent: tk.Widget, padx: int = 16, pady: int = 14) -> tk.Frame:
        return tk.Frame(
            parent,
            bg=BG_CARD,
            padx=padx,
            pady=pady,
            highlightthickness=1,
            highlightbackground=BORDER_SUBTLE,
        )

    @staticmethod
    def _btn(
        parent: tk.Widget,
        text: str,
        command,
        bg: str,
        fg: str = TEXT_PRIMARY,
        padx: int = 14,
        pady: int = 7,
        font_size: int = 9,
        state: str = "normal",
    ) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=bg,
            activeforeground=fg,
            disabledforeground=TEXT_DIM,
            relief="flat",
            bd=0,
            font=("Segoe UI", font_size, "bold"),
            padx=padx,
            pady=pady,
            cursor="hand2",
            state=state,
        )

    def _build_ui(self) -> None:
        shell = tk.Frame(self.root, bg=BG_APP, padx=18, pady=14)
        shell.pack(fill="both", expand=True)

        # Top Hero Card
        hero = self._card(shell, padx=18, pady=14)
        hero.pack(fill="x", pady=(0, 12))

        hero_left = tk.Frame(hero, bg=BG_CARD)
        hero_left.pack(side="left", fill="x", expand=True)

        title_row = tk.Frame(hero_left, bg=BG_CARD)
        title_row.pack(anchor="w")
        tk.Label(
            title_row,
            text="Cricket 26 Magic Remote",
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 15, "bold"),
        ).pack(side="left")

        if is_admin():
            tk.Label(
                title_row,
                text="ADMIN",
                bg="#14532d",
                fg="#86efac",
                font=("Segoe UI", 8, "bold"),
                padx=8,
                pady=2,
            ).pack(side="left", padx=(10, 0))
        else:
            tk.Button(
                title_row,
                text="Standard User  •  Switch to Admin",
                command=self._restart_as_admin,
                bg=BG_SURFACE,
                fg="#cbd5e1",
                activebackground=BG_SURFACE,
                activeforeground=TEXT_PRIMARY,
                relief="flat",
                font=("Segoe UI", 8, "bold"),
                padx=8,
                pady=2,
                cursor="hand2",
            ).pack(side="left", padx=(10, 0))

        tk.Label(
            hero_left,
            text="MetaShot-style Raw Input gyro  •  Right Stick shots  •  Footwork & I/J/K/L untouched",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(3, 0))

        hero_right = tk.Frame(hero, bg=BG_CARD)
        hero_right.pack(side="right")

        self.status_pill = tk.Frame(hero_right, bg="#334155", padx=12, pady=6)
        self.status_pill.pack(side="left", padx=(0, 10))
        self.status_dot = tk.Label(
            self.status_pill, text="●", bg="#334155", fg="#94a3b8", font=("Segoe UI", 10)
        )
        self.status_dot.pack(side="left", padx=(0, 5))
        self.status_lbl = tk.Label(
            self.status_pill,
            text="Stopped",
            bg="#334155",
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 10, "bold"),
        )
        self.status_lbl.pack(side="left")

        self.btn_pause = self._btn(
            hero_right,
            "Pause (F8)",
            self._on_pause_click,
            BG_SURFACE,
            padx=12,
            pady=8,
            state="disabled",
        )
        self.btn_pause.pack(side="left", padx=(0, 8))

        self.btn_start_stop = self._btn(
            hero_right,
            "Start Controller",
            self._toggle_start_stop,
            ACCENT_GREEN,
            padx=18,
            pady=8,
            font_size=10,
        )
        self.btn_start_stop.pack(side="left")

        # Clean Segmented Navigation Bar
        nav = tk.Frame(shell, bg=BG_APP)
        nav.pack(fill="x", pady=(0, 10))
        for key, label in (
            ("play", "Play & Monitor"),
            ("settings", "Settings"),
            ("guide", "Remote Guide"),
        ):
            btn = tk.Button(
                nav,
                text=label,
                command=lambda k=key: self._show_view(k),
                bg=BG_CARD,
                fg=TEXT_MUTED,
                activebackground=ACCENT_BLUE,
                activeforeground=TEXT_PRIMARY,
                relief="flat",
                font=("Segoe UI", 10, "bold"),
                padx=16,
                pady=7,
                cursor="hand2",
            )
            btn.pack(side="left", padx=(0, 6))
            self.nav_buttons[key] = btn

        # View container
        self.view_host = tk.Frame(shell, bg=BG_APP)
        self.view_host.pack(fill="both", expand=True)

        self.views["play"] = self._build_play_view(self.view_host)
        self.views["settings"] = self._build_settings_view(self.view_host)
        self.views["guide"] = self._build_guide_view(self.view_host)

    def _show_view(self, view_key: str) -> None:
        for key, frame in self.views.items():
            if key == view_key:
                frame.pack(fill="both", expand=True)
                self.nav_buttons[key].configure(bg=ACCENT_BLUE, fg=TEXT_PRIMARY)
            else:
                frame.pack_forget()
                self.nav_buttons[key].configure(bg=BG_CARD, fg=TEXT_MUTED)

    def _build_play_view(self, parent: tk.Frame) -> tk.Frame:
        root_view = tk.Frame(parent, bg=BG_APP)

        # Card 1: Shot Style selector tiles
        shot_card = self._card(root_view, padx=16, pady=12)
        shot_card.pack(fill="x", pady=(0, 10))

        shot_hdr = tk.Frame(shot_card, bg=BG_CARD)
        shot_hdr.pack(fill="x", pady=(0, 8))
        tk.Label(
            shot_hdr,
            text="Shot Style",
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 11, "bold"),
        ).pack(side="left")
        tk.Label(
            shot_hdr,
            text="Press 1–5 on the remote or click any tile to switch shot style",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
        ).pack(side="right")

        tiles_row = tk.Frame(shot_card, bg=BG_CARD)
        tiles_row.pack(fill="x")
        for idx, (mode_code, badge, title, subtitle) in enumerate(SHOT_TILES):
            tiles_row.columnconfigure(idx, weight=1)
            tile = tk.Frame(
                tiles_row,
                bg=BG_SURFACE,
                padx=10,
                pady=8,
                cursor="hand2",
                highlightthickness=1,
                highlightbackground=BORDER_SUBTLE,
            )
            tile.grid(row=0, column=idx, sticky="nsew", padx=(0 if idx == 0 else 6, 0))

            lbl_key = tk.Label(
                tile,
                text=badge,
                bg="#0f172a",
                fg="#93c5fd",
                font=("Segoe UI", 8, "bold"),
                padx=6,
                pady=1,
            )
            lbl_key.pack(anchor="w")
            lbl_title = tk.Label(
                tile,
                text=title,
                bg=BG_SURFACE,
                fg=TEXT_PRIMARY,
                font=("Segoe UI", 10, "bold"),
            )
            lbl_title.pack(anchor="w", pady=(4, 0))
            lbl_sub = tk.Label(
                tile,
                text=subtitle,
                bg=BG_SURFACE,
                fg=TEXT_MUTED,
                font=("Segoe UI", 8),
            )
            lbl_sub.pack(anchor="w")

            for widget in (tile, lbl_key, lbl_title, lbl_sub):
                widget.bind("<Button-1>", lambda _e, m=mode_code: self._on_mode_btn_click(m))
            self.mode_tiles[mode_code] = (tile, lbl_key, lbl_title, lbl_sub)

        self._highlight_shot_mode("NONE")

        # Card 2: Live Direction Dial + Remote Activity
        live_row = tk.Frame(root_view, bg=BG_APP)
        live_row.pack(fill="x", pady=(0, 10))

        dial_card = self._card(live_row, padx=16, pady=12)
        dial_card.pack(side="left", fill="y", padx=(0, 10))

        tk.Label(
            dial_card,
            text="Shot Direction",
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w", pady=(0, 6))

        self.stick_canvas = tk.Canvas(
            dial_card,
            width=DIAL_SIZE,
            height=DIAL_SIZE,
            bg=BG_INPUT,
            highlightthickness=1,
            highlightbackground=BORDER_SUBTLE,
        )
        self.stick_canvas.pack()
        self.stick_canvas.create_oval(
            DIAL_CENTER - DIAL_RADIUS,
            DIAL_CENTER - DIAL_RADIUS,
            DIAL_CENTER + DIAL_RADIUS,
            DIAL_CENTER + DIAL_RADIUS,
            outline="#334155",
            width=2,
        )
        self.stick_canvas.create_line(
            DIAL_CENTER, DIAL_CENTER - DIAL_RADIUS,
            DIAL_CENTER, DIAL_CENTER + DIAL_RADIUS,
            fill="#1e293b",
        )
        self.stick_canvas.create_line(
            DIAL_CENTER - DIAL_RADIUS, DIAL_CENTER,
            DIAL_CENTER + DIAL_RADIUS, DIAL_CENTER,
            fill="#1e293b",
        )
        self.stick_line = self.stick_canvas.create_line(
            DIAL_CENTER, DIAL_CENTER, DIAL_CENTER, DIAL_CENTER, fill="#22c55e", width=3
        )
        self.stick_dot = self.stick_canvas.create_oval(
            DIAL_CENTER - 8,
            DIAL_CENTER - 8,
            DIAL_CENTER + 8,
            DIAL_CENTER + 8,
            fill="#38bdf8",
            outline="#ffffff",
            width=1,
        )
        self.lbl_stick_coords = tk.Label(
            dial_card,
            text="Center (ready)",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
        )
        self.lbl_stick_coords.pack(pady=(6, 0))

        # Right card: Last shot summary & friendly button activity
        act_card = self._card(live_row, padx=16, pady=12)
        act_card.pack(side="left", fill="both", expand=True)

        tk.Label(
            act_card,
            text="Remote Activity",
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w", pady=(0, 8))

        last_box = tk.Frame(act_card, bg=BG_INPUT, padx=12, pady=8)
        last_box.pack(fill="x", pady=(0, 10))
        last_hdr = tk.Frame(last_box, bg=BG_INPUT)
        last_hdr.pack(fill="x")
        tk.Label(
            last_hdr,
            text="LAST SHOT",
            bg=BG_INPUT,
            fg="#60a5fa",
            font=("Segoe UI", 8, "bold"),
        ).pack(side="left")
        self.lbl_input_mode = tk.Label(
            last_hdr,
            text="Gyro: Idle",
            bg=BG_INPUT,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
        )
        self.lbl_input_mode.pack(side="right")
        self.lbl_last_shot = tk.Label(
            last_box,
            text="Waiting for your first flick...",
            bg=BG_INPUT,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 10, "bold"),
        )
        self.lbl_last_shot.pack(anchor="w", pady=(2, 0))

        row1 = tk.Frame(act_card, bg=BG_CARD)
        row1.pack(fill="x", pady=(0, 6))
        for code, text in PRIMARY_BADGES:
            lbl = tk.Label(
                row1,
                text=text,
                bg=BG_INPUT,
                fg=TEXT_DIM,
                font=("Segoe UI", 9, "bold"),
                padx=9,
                pady=5,
            )
            lbl.pack(side="left", padx=(0, 6))
            self.badge_labels[code] = lbl

        row2 = tk.Frame(act_card, bg=BG_CARD)
        row2.pack(fill="x")
        for code, text in SECONDARY_BADGES:
            lbl = tk.Label(
                row2,
                text=text,
                bg=BG_INPUT,
                fg=TEXT_DIM,
                font=("Segoe UI", 9, "bold"),
                padx=9,
                pady=4,
            )
            lbl.pack(side="left", padx=(0, 5))
            self.badge_labels[code] = lbl

        dpad_lbl = tk.Label(
            row2, text="D-Pad:", bg=BG_CARD, fg=TEXT_MUTED, font=("Segoe UI", 8, "bold")
        )
        dpad_lbl.pack(side="left", padx=(8, 4))
        for code, sym in DPAD_BADGES:
            lbl = tk.Label(
                row2,
                text=sym,
                bg=BG_INPUT,
                fg=TEXT_DIM,
                font=("Segoe UI", 9, "bold"),
                padx=6,
                pady=4,
            )
            lbl.pack(side="left", padx=(0, 3))
            self.badge_labels[code] = lbl

        # Quick Actions & Progress bar
        tools_row = tk.Frame(act_card, bg=BG_CARD)
        tools_row.pack(fill="x", pady=(12, 0))

        self.btn_calibrate = self._btn(
            tools_row, "Calibrate Speed (10s)", self._toggle_calibration, ACCENT_BLUE, padx=10, pady=6
        )
        self.btn_calibrate.pack(side="left", padx=(0, 6))

        self.btn_calibrate_bat = self._btn(
            tools_row, "Calibrate Bat Grip (2 Swings)", self._toggle_bat_calibration, ACCENT_GREEN, padx=10, pady=6
        )
        self.btn_calibrate_bat.pack(side="left", padx=(0, 6))

        self.btn_inspect = self._btn(
            tools_row, "Test Buttons", self._toggle_inspect, ACCENT_PURPLE, padx=10, pady=6
        )
        self.btn_inspect.pack(side="left", padx=(0, 6))

        self.btn_joy = self._btn(
            tools_row, "joy.cpl", self._open_joy_cpl, BG_SURFACE, padx=10, pady=6
        )
        self.btn_joy.pack(side="left")

        self.cal_progress_var = tk.DoubleVar(value=0.0)
        self.cal_progress = ttk.Progressbar(
            act_card,
            variable=self.cal_progress_var,
            maximum=1.0,
            mode="determinate",
            style="Clean.Horizontal.TProgressbar",
        )
        self.cal_progress.pack(fill="x", pady=(10, 0))

        # Card 3: Collapsible Activity Log
        self.log_card = self._card(root_view, padx=14, pady=10)
        self.log_card.pack(fill="both", expand=True)

        log_hdr = tk.Frame(self.log_card, bg=BG_CARD)
        log_hdr.pack(fill="x")
        tk.Label(
            log_hdr,
            text="Activity Log",
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 10, "bold"),
        ).pack(side="left")

        self.btn_toggle_log = self._btn(
            log_hdr, "Hide", self._toggle_log_panel, BG_SURFACE, padx=8, pady=2, font_size=8
        )
        self.btn_toggle_log.pack(side="right")

        self._btn(
            log_hdr, "Clear", self._clear_log, BG_SURFACE, padx=8, pady=2, font_size=8
        ).pack(side="right", padx=(0, 6))

        self.log_body = tk.Frame(self.log_card, bg=BG_INPUT)
        self.log_body.pack(fill="both", expand=True, pady=(6, 0))

        scroll = ttk.Scrollbar(self.log_body, orient="vertical")
        scroll.pack(side="right", fill="y")

        self.log_text = tk.Text(
            self.log_body,
            bg=BG_INPUT,
            fg="#cbd5e1",
            insertbackground=TEXT_PRIMARY,
            font=("Consolas", 9),
            relief="flat",
            wrap="word",
            state="disabled",
            yscrollcommand=scroll.set,
            height=6,
            padx=8,
            pady=6,
        )
        self.log_text.pack(side="left", fill="both", expand=True)
        scroll.config(command=self.log_text.yview)

        return root_view

    def _build_settings_view(self, parent: tk.Frame) -> tk.Frame:
        root_view = tk.Frame(parent, bg=BG_APP)
        card = self._card(root_view, padx=20, pady=18)
        card.pack(fill="x")

        self.var_preset = tk.StringVar()
        self.var_threshold = tk.StringVar()
        self.var_hold_time = tk.StringVar()
        self.var_cooldown = tk.StringVar()
        self.var_poll_hz = tk.StringVar()
        self.var_orient = tk.StringVar()
        self.var_auto_loft = tk.BooleanVar(value=True)
        self.var_loft_mult = tk.StringVar()
        self.var_suppress = tk.BooleanVar(value=True)

        # Display Resolution Preset Pills
        tk.Label(
            card,
            text="TV / Stream Resolution",
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor="w")
        tk.Label(
            card,
            text="Automatically sets a starting sensitivity for your screen size.",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(1, 8))

        preset_row = tk.Frame(card, bg=BG_CARD)
        preset_row.pack(fill="x", pady=(0, 14))
        for code, title in (
            ("1080p", f"1080p HD  (Threshold {int(cb.RESOLUTION_THRESHOLDS['1080p'])})"),
            ("4k", f"4K UHD  (Threshold {int(cb.RESOLUTION_THRESHOLDS['4k'])})"),
            ("custom", "Custom Sensitivity"),
        ):
            pill = self._btn(
                preset_row,
                title,
                lambda c=code: self._choose_preset(c),
                BG_SURFACE,
                padx=14,
                pady=7,
            )
            pill.pack(side="left", padx=(0, 8))
            self.preset_pills[code] = pill

        # Flick Sensitivity Slider + Number Box
        tk.Label(
            card,
            text="Flick Sensitivity (Swing Threshold)",
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor="w")

        thresh_row = tk.Frame(card, bg=BG_CARD)
        thresh_row.pack(fill="x", pady=(4, 14))

        tk.Label(
            thresh_row, text="Light flick (25)", bg=BG_CARD, fg=TEXT_MUTED, font=("Segoe UI", 8)
        ).pack(side="left")

        self.threshold_slider = tk.Scale(
            thresh_row,
            from_=25,
            to=250,
            resolution=5,
            orient="horizontal",
            showvalue=False,
            command=self._on_slider_move,
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            troughcolor=BG_INPUT,
            activebackground=ACCENT_BLUE,
            highlightthickness=0,
            bd=0,
            length=300,
        )
        self.threshold_slider.pack(side="left", padx=10)

        tk.Label(
            thresh_row, text="Hard flick (250)", bg=BG_CARD, fg=TEXT_MUTED, font=("Segoe UI", 8)
        ).pack(side="left")

        self.entry_threshold = tk.Entry(
            thresh_row,
            textvariable=self.var_threshold,
            width=7,
            bg=BG_INPUT,
            fg=TEXT_PRIMARY,
            insertbackground=TEXT_PRIMARY,
            relief="flat",
            font=("Segoe UI", 10, "bold"),
            justify="center",
        )
        self.entry_threshold.pack(side="left", padx=(14, 8), ipady=4)

        self._btn(
            thresh_row,
            "Auto-Calibrate (10s)",
            self._start_cal_from_settings,
            ACCENT_BLUE,
            padx=12,
            pady=5,
        ).pack(side="left")

        # Bat Orientation / Grip Setup
        beh_row = tk.Frame(card, bg=BG_CARD)
        beh_row.pack(fill="x", pady=(0, 12))

        col_orient = tk.Frame(beh_row, bg=BG_CARD)
        col_orient.pack(side="left", fill="x", expand=True)
        tk.Label(
            col_orient,
            text="Bat Grip Axis Orientation (Button Side = Bat Face)",
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor="w", pady=(0, 4))
        orient_combo_row = tk.Frame(col_orient, bg=BG_CARD)
        orient_combo_row.pack(fill="x")
        ttk.Combobox(
            orient_combo_row,
            textvariable=self.var_orient,
            values=[label for _, label in FRIENDLY_ORIENTATION_OPTIONS],
            state="readonly",
            style="Clean.TCombobox",
            width=42,
        ).pack(side="left")
        self._btn(
            orient_combo_row,
            "2-Swing Bat Calibrate",
            self._start_bat_cal_from_settings,
            ACCENT_GREEN,
            padx=12,
            pady=4,
        ).pack(side="left", padx=(10, 0))

        # MetaShot Smart Bat Options
        meta_row = tk.Frame(card, bg=BG_CARD)
        meta_row.pack(fill="x", pady=(0, 12))

        tk.Checkbutton(
            meta_row,
            text="MetaShot Auto-Loft (Hard swings automatically hit Lofted LT)",
            variable=self.var_auto_loft,
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            selectcolor=BG_INPUT,
            activebackground=BG_CARD,
            activeforeground=TEXT_PRIMARY,
            font=("Segoe UI", 9, "bold"),
        ).pack(side="left")

        tk.Label(
            meta_row, text="Power multiplier:", bg=BG_CARD, fg=TEXT_MUTED, font=("Segoe UI", 9)
        ).pack(side="left", padx=(14, 6))
        tk.Entry(
            meta_row,
            textvariable=self.var_loft_mult,
            width=6,
            bg=BG_INPUT,
            fg=TEXT_PRIMARY,
            insertbackground=TEXT_PRIMARY,
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            justify="center",
        ).pack(side="left", ipady=3)

        sup_row = tk.Frame(card, bg=BG_CARD)
        sup_row.pack(fill="x", pady=(0, 12))
        tk.Checkbutton(
            sup_row,
            text="Block raw remote clicks/arrows from conflicting with Cricket 26 (Recommended)",
            variable=self.var_suppress,
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            selectcolor=BG_INPUT,
            activebackground=BG_CARD,
            activeforeground=TEXT_PRIMARY,
            font=("Segoe UI", 9, "bold"),
        ).pack(side="left")

        # Advanced Timing Row
        tk.Label(
            card,
            text="Shot Timing",
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor="w", pady=(0, 6))

        timing_row = tk.Frame(card, bg=BG_CARD)
        timing_row.pack(fill="x", pady=(0, 16))
        for label, var in (
            ("Stick Hold (sec)", self.var_hold_time),
            ("Cooldown (sec)", self.var_cooldown),
            ("Poll Rate (Hz)", self.var_poll_hz),
        ):
            box = tk.Frame(timing_row, bg=BG_CARD)
            box.pack(side="left", padx=(0, 18))
            tk.Label(box, text=label, bg=BG_CARD, fg=TEXT_MUTED, font=("Segoe UI", 9)).pack(
                anchor="w"
            )
            tk.Entry(
                box,
                textvariable=var,
                width=9,
                bg=BG_INPUT,
                fg=TEXT_PRIMARY,
                insertbackground=TEXT_PRIMARY,
                relief="flat",
                font=("Segoe UI", 10),
            ).pack(anchor="w", pady=(3, 0), ipady=4)

        # Save Row
        save_row = tk.Frame(card, bg=BG_CARD)
        save_row.pack(fill="x")
        self._btn(
            save_row, "Save & Apply", self._save_settings, ACCENT_GREEN, padx=16, pady=8
        ).pack(side="left", padx=(0, 8))
        self._btn(
            save_row, "Reset Defaults", self._reset_defaults, BG_SURFACE, padx=14, pady=8
        ).pack(side="left")

        self.lbl_saved_toast = tk.Label(
            save_row, text="", bg=BG_CARD, fg="#4ade80", font=("Segoe UI", 9, "bold")
        )
        self.lbl_saved_toast.pack(side="left", padx=(14, 0))

        return root_view

    def _build_guide_view(self, parent: tk.Frame) -> tk.Frame:
        root_view = tk.Frame(parent, bg=BG_APP)

        cols = tk.Frame(root_view, bg=BG_APP)
        cols.pack(fill="both", expand=True)

        self.guide_left = self._card(cols, padx=16, pady=14)
        self.guide_left.pack(side="left", fill="both", expand=True, padx=(0, 10))

        self.guide_right = self._card(cols, padx=16, pady=14)
        self.guide_right.pack(side="left", fill="both", expand=True)

        return root_view

    def _refresh_guide_view(self) -> None:
        for container in (self.guide_left, self.guide_right):
            for child in container.winfo_children():
                child.destroy()

        cfg = self.config

        tk.Label(
            self.guide_left,
            text="Batting & Shot Controls",
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w", pady=(0, 10))

        orient_label = next(
            (lbl for code, lbl in FRIENDLY_ORIENTATION_OPTIONS if code == cfg.bat_orientation),
            cfg.bat_orientation,
        )
        left_items = [
            ("Swing Bat Remote", "Right Stick shot (Top/button side = bat face)"),
            ("Bat Grip Axes", orient_label),
            (
                "Hard Power Swing",
                f"Auto-Loft (LT) when speed >= {cfg.power_loft_multiplier:.1f}x threshold"
                if cfg.auto_power_loft
                else "Disabled (always uses selected style)",
            ),
            ("Chip Tile (GUI)", "Chip shot (LT+RB) via Play tab tile"),
        ]
        for key, mode in cfg.shot_mode_keys.items():
            left_items.append((f"Remote '{key.upper()}'", cb.SHOT_MODE_LABELS[mode]))

        for key_txt, desc_txt in left_items:
            row = tk.Frame(self.guide_left, bg=BG_INPUT, padx=10, pady=6)
            row.pack(fill="x", pady=(0, 5))
            tk.Label(
                row,
                text=key_txt,
                bg=BG_INPUT,
                fg="#93c5fd",
                font=("Segoe UI", 9, "bold"),
                width=18,
                anchor="w",
            ).pack(side="left")
            tk.Label(row, text=desc_txt, bg=BG_INPUT, fg=TEXT_PRIMARY, font=("Segoe UI", 9)).pack(
                side="left"
            )

        tk.Label(
            self.guide_right,
            text="Middle 4 ABXY Ring & Extras",
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w", pady=(0, 10))

        right_items = [
            ("Top Ring (Up)", "Xbox Y — Dive"),
            ("Bottom Ring (Down)", "Xbox A — Run / Confirm"),
            ("Left Ring (Left)", "Xbox X — Queue Run"),
            ("Right Ring (Right)", "Xbox B — Cancel Run / Back"),
        ]
        for key, target in cfg.key_button_map.items():
            if key in ("up", "down", "left", "right"):
                continue
            right_items.append((f"Remote '{key.upper()}'", f"Xbox {target}"))
        for mbtn, target in cfg.mouse_button_map.items():
            label = "Yellow / Right Click" if mbtn == "right" else f"Mouse {mbtn.title()}"
            right_items.append((label, f"Xbox {target}"))
        right_items.append(("F8 / Pause Button", "Pause or Resume controller"))

        for key_txt, desc_txt in right_items:
            row = tk.Frame(self.guide_right, bg=BG_INPUT, padx=10, pady=5)
            row.pack(fill="x", pady=(0, 5))
            tk.Label(
                row,
                text=key_txt,
                bg=BG_INPUT,
                fg="#86efac",
                font=("Segoe UI", 9, "bold"),
                width=18,
                anchor="w",
            ).pack(side="left")
            tk.Label(row, text=desc_txt, bg=BG_INPUT, fg=TEXT_PRIMARY, font=("Segoe UI", 9)).pack(
                side="left"
            )

        excl = tk.Frame(self.guide_right, bg="#2b1d1d", padx=10, pady=7)
        excl.pack(fill="x", pady=(6, 0))
        unmapped = ", ".join(sorted(k.upper() for k in cfg.unmapped_keys))
        tk.Label(
            excl,
            text=f"Unmapped: Whole Wheel (Click/Scroll/Enter), Left Stick, {unmapped}, WASD",
            bg="#2b1d1d",
            fg="#fca5a5",
            font=("Segoe UI", 8, "bold"),
        ).pack(anchor="w")

        tip = tk.Frame(self.guide_right, bg="#172554", padx=10, pady=7)
        tip.pack(fill="x", pady=(6, 0))
        tk.Label(
            tip,
            text="Bat Tip: Use 'Calibrate Bat Grip (2 Swings)' while holding the remote hanging down like a bat, and disable 'Optimize mouse for remote desktop / Absolute mouse' in Moonlight TV.",
            bg="#172554",
            fg="#bfdbfe",
            font=("Segoe UI", 8),
            wraplength=390,
            justify="left",
        ).pack(anchor="w")

    def _choose_preset(self, preset: str) -> None:
        self.var_preset.set(preset)
        self._highlight_preset_pills(preset)
        if preset in cb.RESOLUTION_THRESHOLDS:
            val = int(cb.RESOLUTION_THRESHOLDS[preset])
            self.var_threshold.set(str(val))
            self.threshold_slider.set(val)

    def _on_preset_selected(self, _event=None) -> None:
        self._choose_preset(self.var_preset.get().strip().lower())

    def _on_slider_move(self, value: str) -> None:
        if self._syncing_form:
            return
        num = int(float(value))
        self.var_threshold.set(str(num))
        if num == int(cb.RESOLUTION_THRESHOLDS["1080p"]):
            self._highlight_preset_pills("1080p")
            self.var_preset.set("1080p")
        elif num == int(cb.RESOLUTION_THRESHOLDS["4k"]):
            self._highlight_preset_pills("4k")
            self.var_preset.set("4k")
        else:
            self._highlight_preset_pills("custom")
            self.var_preset.set("custom")

    def _highlight_preset_pills(self, active: str) -> None:
        for code, btn in self.preset_pills.items():
            if code == active:
                btn.configure(bg=ACCENT_BLUE, fg=TEXT_PRIMARY)
            else:
                btn.configure(bg=BG_SURFACE, fg=TEXT_MUTED)

    def _populate_settings_form(self, cfg: cb.BatConfig) -> None:
        self._syncing_form = True
        try:
            self.var_preset.set(cfg.resolution_preset)
            self._highlight_preset_pills(cfg.resolution_preset)
            thresh_str = str(
                int(cfg.swing_threshold)
                if cfg.swing_threshold.is_integer()
                else cfg.swing_threshold
            )
            self.var_threshold.set(thresh_str)
            try:
                self.threshold_slider.set(max(25, min(250, round(cfg.swing_threshold))))
            except Exception:
                pass
            self.var_hold_time.set(str(cfg.hold_time))
            self.var_cooldown.set(str(cfg.cooldown))
            self.var_poll_hz.set(
                str(int(cfg.poll_hz) if cfg.poll_hz.is_integer() else cfg.poll_hz)
            )
            self.var_auto_loft.set(cfg.auto_power_loft)
            self.var_loft_mult.set(str(cfg.power_loft_multiplier))
            self.var_suppress.set(cfg.suppress_game_inputs)

            orient_label = next(
                (lbl for code, lbl in FRIENDLY_ORIENTATION_OPTIONS if code == cfg.bat_orientation),
                FRIENDLY_ORIENTATION_OPTIONS[0][1],
            )
            self.var_orient.set(orient_label)
        finally:
            self.root.after_idle(lambda: setattr(self, "_syncing_form", False))

    def _save_settings(self) -> None:
        orient_raw = self.var_orient.get().strip()
        orient_code = next(
            (c for c, l in FRIENDLY_ORIENTATION_OPTIONS if l == orient_raw), "standard"
        )

        try:
            thresh_val = float(self.var_threshold.get().strip())
            if thresh_val == cb.RESOLUTION_THRESHOLDS["1080p"]:
                preset_val = "1080p"
            elif thresh_val == cb.RESOLUTION_THRESHOLDS["4k"]:
                preset_val = "4k"
            else:
                preset_val = "custom"

            if orient_code in cb.BAT_ORIENTATION_PRESETS:
                _, fwd_vec, right_vec = cb.BAT_ORIENTATION_PRESETS[orient_code]
            else:
                fwd_vec = self.config.bat_forward_vec
                right_vec = self.config.bat_right_vec

            updates = {
                "resolution_preset": preset_val,
                "swing_threshold": thresh_val,
                "hold_time": float(self.var_hold_time.get().strip()),
                "cooldown": float(self.var_cooldown.get().strip()),
                "poll_hz": float(self.var_poll_hz.get().strip()),
                "bat_orientation": orient_code,
                "bat_forward_vec": [fwd_vec[0], fwd_vec[1]],
                "bat_right_vec": [right_vec[0], right_vec[1]],
                "auto_power_loft": bool(self.var_auto_loft.get()),
                "power_loft_multiplier": float(self.var_loft_mult.get().strip()),
                "suppress_game_inputs": bool(self.var_suppress.get()),
            }
            new_cfg = cb.save_config_fields(self.config_path, updates)
        except Exception as exc:
            messagebox.showerror("Invalid Settings", str(exc), parent=self.root)
            return

        self.config = new_cfg
        self._populate_settings_form(new_cfg)
        self._refresh_guide_view()
        if self.controller is not None:
            self.controller.update_config(new_cfg)
        self._append_log("[CONFIG] Saved settings to config.json.")
        self.lbl_saved_toast.configure(text="Saved & applied!")
        self.root.after(2500, lambda: self.lbl_saved_toast.configure(text=""))

    def _reset_defaults(self) -> None:
        if not messagebox.askyesno(
            "Reset Defaults",
            "Reset all settings and remote mappings to defaults?",
            parent=self.root,
        ):
            return
        defaults = cb.build_default_config_dict()
        new_cfg = cb.save_config_fields(self.config_path, defaults)
        self.config = new_cfg
        self._populate_settings_form(new_cfg)
        self._refresh_guide_view()
        if self.controller is not None:
            self.controller.update_config(new_cfg)
        self._append_log("[CONFIG] Restored default remote-only settings.")
        self.lbl_saved_toast.configure(text="Defaults restored!")
        self.root.after(2500, lambda: self.lbl_saved_toast.configure(text=""))

    def _toggle_log_panel(self) -> None:
        self._log_visible = not self._log_visible
        if self._log_visible:
            self.log_body.pack(fill="both", expand=True, pady=(6, 0))
            self.btn_toggle_log.configure(text="Hide")
        else:
            self.log_body.pack_forget()
            self.btn_toggle_log.configure(text="Show")

    def _append_log(self, msg: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", msg.rstrip() + "\n")
        line_count = int(self.log_text.index("end-1c").split(".")[0])
        if line_count > MAX_LOG_LINES:
            self.log_text.delete("1.0", f"{line_count - MAX_LOG_LINES + 1}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _set_status_pill(self, text: str, bg: str, dot_color: str) -> None:
        self.status_pill.configure(bg=bg)
        self.status_dot.configure(bg=bg, fg=dot_color)
        self.status_lbl.configure(text=text, bg=bg)

    def _highlight_shot_mode(self, active_mode: str) -> None:
        for mode_code, (tile, lbl_key, lbl_title, lbl_sub) in self.mode_tiles.items():
            if mode_code == active_mode:
                tile.configure(bg=ACCENT_BLUE, highlightbackground="#60a5fa")
                lbl_key.configure(bg="#1d4ed8", fg="#ffffff")
                lbl_title.configure(bg=ACCENT_BLUE, fg="#ffffff")
                lbl_sub.configure(bg=ACCENT_BLUE, fg="#dbeafe")
            else:
                tile.configure(bg=BG_SURFACE, highlightbackground=BORDER_SUBTLE)
                lbl_key.configure(bg="#0f172a", fg="#93c5fd")
                lbl_title.configure(bg=BG_SURFACE, fg=TEXT_PRIMARY)
                lbl_sub.configure(bg=BG_SURFACE, fg=TEXT_MUTED)

    def _apply_snapshot(self, snap: dict) -> None:
        if self.controller is not None:
            if snap["active"]:
                self._set_status_pill("Active", "#14532d", "#4ade80")
                self.btn_pause.configure(text="Pause (F8)", state="normal")
            else:
                self._set_status_pill("Paused (F8)", "#78350f", "#fbbf24")
                self.btn_pause.configure(text="Resume (F8)", state="normal")

        mode_names = {
            "relative": ("Gyro: Raw Relative", "#4ade80"),
            "absolute": ("Gyro: Absolute Pointer", "#fbbf24"),
            "fallback": ("Gyro: Cursor Fallback", TEXT_MUTED),
        }
        mode_text, mode_color = mode_names.get(
            snap.get("input_mode", "fallback"), ("Gyro: Idle", TEXT_MUTED)
        )
        if self.controller is None:
            self.lbl_input_mode.configure(text="Gyro: Stopped", fg=TEXT_MUTED)
        else:
            self.lbl_input_mode.configure(text=mode_text, fg=mode_color)

        self._pending_shot_mode = snap["selected_shot_mode"]
        self._highlight_shot_mode(snap["selected_shot_mode"])
        if snap["last_shot_summary"] != "None yet":
            self.lbl_last_shot.configure(text=snap["last_shot_summary"])

        if snap["shot_active"]:
            sx, sy = snap["shot_stick"]
            dx = sx * DIAL_RADIUS
            dy = -sy * DIAL_RADIUS
            self.stick_canvas.coords(
                self.stick_line, DIAL_CENTER, DIAL_CENTER, DIAL_CENTER + dx, DIAL_CENTER + dy
            )
            self.stick_canvas.coords(
                self.stick_dot,
                DIAL_CENTER + dx - 8,
                DIAL_CENTER + dy - 8,
                DIAL_CENTER + dx + 8,
                DIAL_CENTER + dy + 8,
            )
            self.stick_canvas.itemconfig(self.stick_dot, fill="#22c55e")
            self.lbl_stick_coords.configure(
                text=cb.describe_direction(sx, sy), fg="#4ade80"
            )
        else:
            self.stick_canvas.coords(
                self.stick_line, DIAL_CENTER, DIAL_CENTER, DIAL_CENTER, DIAL_CENTER
            )
            self.stick_canvas.coords(
                self.stick_dot,
                DIAL_CENTER - 8,
                DIAL_CENTER - 8,
                DIAL_CENTER + 8,
                DIAL_CENTER + 8,
            )
            self.stick_canvas.itemconfig(self.stick_dot, fill="#38bdf8")
            self.lbl_stick_coords.configure(text="Center (ready)", fg=TEXT_MUTED)

        active_items = set(snap["pressed_buttons"]) | set(snap["pressed_triggers"])
        for name, lbl in self.badge_labels.items():
            if name in active_items:
                lbl.configure(bg="#22c55e", fg="#052e16")
            else:
                lbl.configure(bg=BG_INPUT, fg=TEXT_DIM)

    def _toggle_start_stop(self) -> None:
        if self.controller_thread is not None and self.controller_thread.is_alive():
            self._stop_controller()
        else:
            self._start_controller()

    def _start_controller(self) -> None:
        if self.cal_thread is not None and self.cal_thread.is_alive():
            messagebox.showinfo(
                "Calibration Running",
                "Finish or cancel calibration before starting the controller.",
                parent=self.root,
            )
            return
        if self.inspect_active:
            self._stop_inspect()

        try:
            self.config = cb.load_config(self.config_path)
            self._populate_settings_form(self.config)
            self._refresh_guide_view()
        except Exception as exc:
            messagebox.showerror("Config Error", str(exc), parent=self.root)
            return

        try:
            import vgamepad as vg

            gamepad = vg.VX360Gamepad()
        except Exception as exc:
            meipass = getattr(sys, "_MEIPASS", None)
            candidates = [
                cb.APP_DIR
                / ".venv"
                / "Lib"
                / "site-packages"
                / "vgamepad"
                / "win"
                / "vigem"
                / "install"
                / "x64"
                / "ViGEmBusSetup_x64.msi",
            ]
            if meipass:
                candidates.append(
                    Path(meipass)
                    / "vgamepad"
                    / "win"
                    / "vigem"
                    / "install"
                    / "x64"
                    / "ViGEmBusSetup_x64.msi"
                )
            bundled_msi = next((p for p in candidates if p.exists()), candidates[0])
            msg = (
                "Could not start virtual Xbox 360 controller (ViGEmBus).\n\n"
                "Make sure ViGEmBus driver is installed or click 'Switch to Admin'.\n\n"
                f"Details: {exc}"
            )
            if bundled_msi.exists():
                msg += f"\n\nInstaller path:\n{bundled_msi}"
            messagebox.showerror("ViGEmBus Error", msg, parent=self.root)
            self._append_log(f"[ERROR] Failed to start ViGEmBus: {exc}")
            return

        self._gamepad = gamepad
        self._session_id += 1
        session_id = self._session_id
        self.controller_stop = threading.Event()
        self.controller = cb.Cricket26BatController(
            config=self.config,
            gamepad=gamepad,
            xusb_button=vg.XUSB_BUTTON,
            stop_event=self.controller_stop,
            on_log=lambda m: self.ui_queue.put(("log", m)),
            on_state_change=lambda s: self.ui_queue.put(("state", s)),
        )
        if self._pending_shot_mode != "NONE":
            self.controller.set_shot_mode(self._pending_shot_mode, source="gui")

        def runner() -> None:
            try:
                assert self.controller is not None
                self.controller.run()
            except Exception as err:
                self.ui_queue.put(("log", f"[ERROR] Controller stopped: {err}"))
            finally:
                self.ui_queue.put(("stopped", session_id))

        self.controller_thread = threading.Thread(target=runner, daemon=True)
        self.controller_thread.start()

        self.btn_start_stop.configure(text="Stop Controller", bg=ACCENT_RED)
        self.btn_pause.configure(text="Pause (F8)", state="normal")
        self.btn_calibrate.configure(state="disabled")
        self.btn_calibrate_bat.configure(state="disabled")
        self.btn_inspect.configure(state="disabled")
        self._set_status_pill("Active", "#14532d", "#4ade80")

    def _stop_controller(self) -> None:
        if self.controller_stop is not None:
            self.controller_stop.set()
        if self.controller_thread is not None and self.controller_thread.is_alive():
            self.controller_thread.join(timeout=1.5)
        self._cleanup_controller_refs()

    def _cleanup_controller_refs(self) -> None:
        self._session_id += 1
        self.controller = None
        self.controller_thread = None
        self.controller_stop = None
        if self._gamepad is not None:
            self._gamepad = None
            gc.collect()
        if self._closing:
            return

        self.btn_start_stop.configure(text="Start Controller", bg=ACCENT_GREEN)
        self.btn_pause.configure(text="Pause (F8)", state="disabled")
        self.btn_calibrate.configure(state="normal")
        self.btn_calibrate_bat.configure(state="normal")
        self.btn_inspect.configure(state="normal")
        self._set_status_pill("Stopped", "#334155", "#94a3b8")
        self._apply_snapshot(
            {
                "active": False,
                "selected_shot_mode": self._pending_shot_mode,
                "pressed_buttons": [],
                "pressed_triggers": [],
                "shot_active": False,
                "shot_stick": (0.0, 0.0),
                "shot_modifier": "NONE",
                "last_shot_summary": "None yet",
            }
        )

    def _on_pause_click(self) -> None:
        if self.controller is not None:
            self.controller.toggle_pause()

    def _on_mode_btn_click(self, mode: str) -> None:
        self._pending_shot_mode = mode
        if self.controller is not None:
            self.controller.set_shot_mode(mode, source="gui")
        else:
            self._highlight_shot_mode(mode)
            self._append_log(
                f"[INFO] Selected {cb.SHOT_MODE_LABELS[mode]} (will apply on Start)."
            )

    def _start_cal_from_settings(self) -> None:
        self._show_view("play")
        if self.controller_thread is not None and self.controller_thread.is_alive():
            messagebox.showinfo(
                "Stop Controller First",
                "Stop the controller before running 10s calibration.",
                parent=self.root,
            )
            return
        self._toggle_calibration()

    def _start_bat_cal_from_settings(self) -> None:
        self._show_view("play")
        if self.controller_thread is not None and self.controller_thread.is_alive():
            messagebox.showinfo(
                "Stop Controller First",
                "Stop the controller before calibrating bat grip direction.",
                parent=self.root,
            )
            return
        self._toggle_bat_calibration()

    def _toggle_calibration(self) -> None:
        if self.cal_thread is not None and self.cal_thread.is_alive():
            if self.cal_stop is not None:
                self.cal_stop.set()
            return

        if self.inspect_active:
            self._stop_inspect()

        self.cal_stop = threading.Event()
        self.cal_progress_var.set(0.0)
        self.btn_calibrate.configure(text="Cancel Calibrate", bg=ACCENT_RED)
        self.btn_calibrate_bat.configure(state="disabled")
        self.btn_start_stop.configure(state="disabled")
        self.btn_inspect.configure(state="disabled")
        self._set_status_pill("Calibrating", "#1e3a8a", "#60a5fa")
        self._append_log(
            f"[CALIBRATE] Swing your remote bat 5–10 times over {cb.CALIBRATION_DURATION_SECONDS:.0f}s..."
        )

        poll_hz = self.config.poll_hz
        stop_ev = self.cal_stop

        def worker() -> None:
            peaks, raw, cancelled = cb.measure_flicks(
                poll_hz=poll_hz,
                duration=cb.CALIBRATION_DURATION_SECONDS,
                stop_event=stop_ev,
                on_log=lambda m: self.ui_queue.put(("log", m)),
                on_progress=lambda p: self.ui_queue.put(("cal_progress", p)),
            )
            self.ui_queue.put(("cal_done", (peaks, raw, cancelled)))

        self.cal_thread = threading.Thread(target=worker, daemon=True)
        self.cal_thread.start()

    def _finish_calibration(self, payload: tuple[list[float], list[float], bool]) -> None:
        peaks, raw, cancelled = payload
        self.cal_thread = None
        self.cal_stop = None
        self.btn_calibrate.configure(text="Calibrate Speed (10s)", bg=ACCENT_BLUE)
        self.btn_calibrate_bat.configure(state="normal")
        self.btn_start_stop.configure(state="normal")
        self.btn_inspect.configure(state="normal")
        self._set_status_pill("Stopped", "#334155", "#94a3b8")

        if cancelled:
            self.cal_progress_var.set(0.0)
            self._append_log("[CALIBRATE] Cancelled.")
            return

        if not peaks:
            top_raw = sorted((s for s in raw if s > 0), reverse=True)[:5]
            if not top_raw:
                msg = "No remote movement detected during calibration."
            else:
                formatted = ", ".join(f"{s:.0f}" for s in top_raw)
                msg = (
                    f"No strong flicks (>= {cb.CALIBRATION_NOISE_FLOOR:.0f}) detected.\n"
                    f"Highest speeds seen: [{formatted}]."
                )
            self._append_log(f"[CALIBRATE] {msg}")
            messagebox.showinfo("Calibration Result", msg, parent=self.root)
            return

        top5, avg_speed, suggested = cb.suggest_threshold_from_peaks(peaks)
        top_lines = "\n".join(f"  #{i}: {v:.0f}" for i, v in enumerate(top5, start=1))
        prompt_msg = (
            f"Top {len(top5)} flick speeds:\n{top_lines}\n\n"
            f"Average flick speed: {avg_speed:.0f}\n"
            f"Recommended threshold (60%): {suggested} "
            f"(currently {self.config.swing_threshold:.0f})\n\n"
            "Save this sensitivity to config.json?"
        )
        if messagebox.askyesno("Calibration Complete", prompt_msg, parent=self.root):
            cb.save_swing_threshold(self.config_path, suggested)
            self.config = cb.load_config(self.config_path)
            self._populate_settings_form(self.config)
            self._append_log(f"[SAVED] Swing threshold set to {suggested}.")

    def _toggle_bat_calibration(self) -> None:
        if self.cal_thread is not None and self.cal_thread.is_alive():
            if self.cal_stop is not None:
                self.cal_stop.set()
            return

        if self.inspect_active:
            self._stop_inspect()

        self.cal_stop = threading.Event()
        self.cal_progress_var.set(0.0)
        self.btn_calibrate_bat.configure(text="Cancel Bat Cal", bg=ACCENT_RED)
        self.btn_calibrate.configure(state="disabled")
        self.btn_start_stop.configure(state="disabled")
        self.btn_inspect.configure(state="disabled")
        self._set_status_pill("Bat Calibrating", "#14532d", "#4ade80")
        self._append_log(
            "[BAT CAL] Hold remote hanging down like a bat (button face facing TV)."
        )

        poll_hz = self.config.poll_hz
        stop_ev = self.cal_stop

        def worker() -> None:
            try:
                fwd, right, thresh, cancelled = cb.calibrate_bat_direction(
                    poll_hz=poll_hz,
                    stop_event=stop_ev,
                    on_log=lambda m: self.ui_queue.put(("log", m)),
                    on_stage=lambda txt, p: self.ui_queue.put(("bat_cal_stage", (txt, p))),
                )
                self.ui_queue.put(("bat_cal_done", (fwd, right, thresh, cancelled, None)))
            except Exception as err:
                self.ui_queue.put(("bat_cal_done", (None, None, None, False, str(err))))

        self.cal_thread = threading.Thread(target=worker, daemon=True)
        self.cal_thread.start()

    def _finish_bat_calibration(self, payload: tuple) -> None:
        fwd, right, suggested_thresh, cancelled, err_msg = payload
        self.cal_thread = None
        self.cal_stop = None
        self.btn_calibrate_bat.configure(text="Calibrate Bat Grip (2 Swings)", bg=ACCENT_GREEN)
        self.btn_calibrate.configure(state="normal")
        self.btn_start_stop.configure(state="normal")
        self.btn_inspect.configure(state="normal")
        self._set_status_pill("Stopped", "#334155", "#94a3b8")

        if cancelled:
            self.cal_progress_var.set(0.0)
            self.lbl_last_shot.configure(text="Bat grip calibration cancelled.")
            self._append_log("[BAT CAL] Cancelled.")
            return

        if err_msg or fwd is None or right is None:
            msg = err_msg or "Did not detect two clean bat swings. Please swing firmly and try again."
            self.cal_progress_var.set(0.0)
            self.lbl_last_shot.configure(text="Waiting for your first flick...")
            self._append_log(f"[BAT CAL] {msg}")
            messagebox.showwarning("Bat Calibration Failed", msg, parent=self.root)
            return

        updates: dict = {
            "bat_orientation": "custom",
            "bat_forward_vec": [fwd[0], fwd[1]],
            "bat_right_vec": [right[0], right[1]],
        }
        prompt_msg = (
            f"Calibrated bat axes for your grip:\n"
            f"  Straight Drive raw axis: ({fwd[0]:+.2f}, {fwd[1]:+.2f})\n"
            f"  Off-Side Cut raw axis:   ({right[0]:+.2f}, {right[1]:+.2f})\n\n"
            f"Also update speed threshold to {suggested_thresh} (currently {self.config.swing_threshold:.0f})?"
        )
        if suggested_thresh and messagebox.askyesno(
            "Save Bat Direction & Speed?", prompt_msg, parent=self.root
        ):
            updates["swing_threshold"] = int(suggested_thresh)
            updates["resolution_preset"] = "custom"

        self.config = cb.save_config_fields(self.config_path, updates)
        self._populate_settings_form(self.config)
        self._refresh_guide_view()
        self.lbl_last_shot.configure(text=f"Calibrated bat grip ({fwd[0]:+.2f}, {fwd[1]:+.2f})")
        self._append_log("[BAT CAL] Saved custom bat grip direction to config.json.")

    def _toggle_inspect(self) -> None:
        if self.inspect_active:
            self._stop_inspect()
        else:
            self._start_inspect()

    def _start_inspect(self) -> None:
        self.inspect_active = True
        self.btn_inspect.configure(text="Stop Testing", bg=ACCENT_RED)
        self.btn_start_stop.configure(state="disabled")
        self.btn_calibrate.configure(state="disabled")
        self.btn_calibrate_bat.configure(state="disabled")
        self._set_status_pill("Testing Keys", "#4c1d95", "#c084fc")
        self._append_log("[TEST] Press any Magic Remote button to see its signal...")

        def on_click(_x: int, _y: int, button: mouse.Button, pressed: bool) -> None:
            if pressed:
                self.ui_queue.put(("log", f"[TEST MOUSE] {button.name}"))

        def on_press(key: keyboard.Key | keyboard.KeyCode | None) -> None:
            self.ui_queue.put(("log", f"[TEST KEY] {cb.normalize_key(key)!r}"))

        self.inspect_mouse = mouse.Listener(on_click=on_click)
        self.inspect_key = keyboard.Listener(on_press=on_press)
        self.inspect_mouse.start()
        self.inspect_key.start()

    def _stop_inspect(self) -> None:
        self.inspect_active = False
        if self.inspect_mouse is not None:
            self.inspect_mouse.stop()
            self.inspect_mouse = None
        if self.inspect_key is not None:
            self.inspect_key.stop()
            self.inspect_key = None
        self.btn_inspect.configure(text="Test Buttons", bg=ACCENT_PURPLE)
        self.btn_start_stop.configure(state="normal")
        self.btn_calibrate.configure(state="normal")
        self.btn_calibrate_bat.configure(state="normal")
        self._set_status_pill("Stopped", "#334155", "#94a3b8")
        self._append_log("[TEST] Stopped.")

    def _open_joy_cpl(self) -> None:
        try:
            subprocess.Popen(["control.exe", "joy.cpl"])
        except Exception as exc:
            messagebox.showerror("Error", f"Could not open joy.cpl: {exc}", parent=self.root)

    def _restart_as_admin(self) -> None:
        if self.controller_thread is not None and self.controller_thread.is_alive():
            self._stop_controller()
        if launch_elevated_self(self.config_path):
            self.root.destroy()
        else:
            messagebox.showwarning(
                "Elevation Cancelled",
                "Administrator launch was cancelled or denied.",
                parent=self.root,
            )

    def _drain_queue(self) -> None:
        if self._closing:
            return
        latest_state = None
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "log":
                    self._append_log(str(payload))
                elif kind == "state":
                    latest_state = payload
                elif kind == "cal_progress":
                    self.cal_progress_var.set(float(payload))  # type: ignore[arg-type]
                elif kind == "cal_done":
                    self._finish_calibration(payload)  # type: ignore[arg-type]
                elif kind == "bat_cal_stage":
                    msg_txt, prog = payload  # type: ignore[misc]
                    self.lbl_last_shot.configure(text=str(msg_txt))
                    self.cal_progress_var.set(float(prog))
                elif kind == "bat_cal_done":
                    self._finish_bat_calibration(payload)  # type: ignore[arg-type]
                elif kind == "stopped":
                    if payload == self._session_id:
                        self._cleanup_controller_refs()
        except queue.Empty:
            pass
        if latest_state is not None:
            self._apply_snapshot(latest_state)  # type: ignore[arg-type]
        if not self._closing:
            self.root.after(40, self._drain_queue)

    def _on_close(self) -> None:
        self._closing = True
        if self.cal_stop is not None:
            self.cal_stop.set()
        if self.inspect_active:
            self._stop_inspect()
        if self.controller_thread is not None and self.controller_thread.is_alive():
            self._stop_controller()
        self.root.destroy()


def parse_args() -> argparse.Namespace:
    """Parse optional CLI arguments passed to the GUI executable."""
    parser = argparse.ArgumentParser(description="Cricket 26 Magic Remote Controller GUI.")
    parser.add_argument(
        "--config",
        type=Path,
        default=cb.DEFAULT_CONFIG_PATH,
        help=f"Path to JSON config file (default: {cb.DEFAULT_CONFIG_PATH})",
    )
    return parser.parse_args()


def main() -> int:
    """Launch the desktop GUI."""
    args = parse_args()
    enable_dpi_awareness()
    root = tk.Tk()
    Cricket26BatGUI(root, config_path=args.config)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
