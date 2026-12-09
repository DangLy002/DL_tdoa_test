#!/usr/bin/env python3
"""
Real-time DL-TDoA 2D Positioning GUI with Map for 3 Anchors (A, B, C) + 1 Tag (D).
Supports both:
  - Live Mode: Probes SoC IDs, launches B, C, A (anchors) + D (dt-tag) sequentially, solves (X, Y) live.
  - Replay Mode: Replays the last captured log (anchor_test_logs/tagtest_D.stdout.log) to preview the map/solver.
"""

import math
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk

UQT_ROOT = Path(__file__).resolve().parents[3]
VENV_PYTHON = UQT_ROOT / ".venv" / "Scripts" / "python.exe"
GET_DEVICE_INFO = UQT_ROOT / "scripts" / "device" / "get_device_info" / "get_device_info.py"
RUN_FIRA_DT = Path(__file__).resolve().parent / "run_fira_dt.py"
RUN_FIRA_TWR = UQT_ROOT / "scripts" / "fira" / "run_fira_twr" / "run_fira_twr.py"
LOG_DIR = UQT_ROOT / "anchor_test_logs"

SPEED_OF_LIGHT = 299_792_458.0
FIRA_TICK_HZ = 128.0 * 499.2e6  # 63.8976 GHz
TICK_TO_METERS = SPEED_OF_LIGHT / FIRA_TICK_HZ  # ~0.00469175 m/tick

SOC_IDS = {
    "A": "ce7740285be6bfdd0073d80cb012a208",
    "B": "3b9d9e377a67cc11e3853d079199e8fd",
    "C": "e44abf0e89e3ace5b7dc32f548d995c9",
    "D": "f94c7c6bf3269b7c7c5632d72389371",
}

DEFAULT_TRANSPORTS = [
    "ftdi://FT4222/V262301094A",
    "ftdi://FT4222/V262301202A",
    "COM408",
    "COM409",
]


def discover_transports(python_exe: str) -> dict[str, str]:
    candidates = list(DEFAULT_TRANSPORTS)
    try:
        import serial.tools.list_ports

        for p in serial.tools.list_ports.comports():
            if p.vid == 0x2DE0 and p.pid == 0x1337 and p.device not in candidates:
                candidates.append(p.device)
    except Exception:
        pass

    soc_to_transport: dict[str, str] = {}
    for transport in candidates:
        try:
            res = subprocess.run(
                [python_exe, str(GET_DEVICE_INFO), "-p", transport],
                capture_output=True,
                text=True,
                timeout=15,
            )
            output = res.stdout + "\n" + res.stderr
            m = re.search(r"soc[\s_]+id\s*:\s*([0-9a-fA-F]+)", output, re.IGNORECASE)
            if m and res.returncode == 0:
                soc_to_transport[m.group(1).lower()] = transport
        except Exception:
            pass
    return soc_to_transport


def solve_dltdoa_2d(
    meas_by_mac: dict[int, dict],
    anchor_coords: dict[int, tuple[float, float, float]],
    known_z: float = 0.0,
    init_xy: tuple[float, float] | None = None,
) -> dict | None:
    """
    Solve 2D (x, y) from >= 3 anchor DL-TDoA measurements in a block.
    meas_by_mac[mac] = {"rx": int, "tx": int, "rssi": float}
    """
    valid_macs = [m for m in anchor_coords if m in meas_by_mac]
    if len(valid_macs) < 3:
        return None

    ref_mac = 0x00A1 if 0x00A1 in valid_macs else valid_macs[0]
    ref_rx = meas_by_mac[ref_mac]["rx"]
    ref_tx = meas_by_mac[ref_mac]["tx"]
    ref_elapsed = ref_rx - ref_tx
    ref_pos = anchor_coords[ref_mac]

    others = [m for m in valid_macs if m != ref_mac]
    if len(others) < 2:
        return None

    # Measured range differences dd_i = d_i - d_ref
    dd = {}
    for m in others:
        dt_ticks = (meas_by_mac[m]["rx"] - meas_by_mac[m]["tx"]) - ref_elapsed
        dd[m] = dt_ticks * TICK_TO_METERS

    return solve_dltdoa_2d_from_dd(dd, ref_mac, anchor_coords, known_z=known_z, init_xy=init_xy)


def solve_dltdoa_2d_from_dd(
    dd: dict[int, float],
    ref_mac: int,
    anchor_coords: dict[int, tuple[float, float, float]],
    known_z: float = 0.0,
    init_xy: tuple[float, float] | None = None,
) -> dict | None:
    ref_pos = anchor_coords[ref_mac]
    others = [m for m in dd if m in anchor_coords and m != ref_mac]
    if len(others) < 2:
        return None

    # Coarse grid search around anchor bounding box to avoid diverging to far-away local minima
    xs_a = [p[0] for p in anchor_coords.values()]
    ys_a = [p[1] for p in anchor_coords.values()]
    min_x, max_x = min(xs_a) - 2.0, max(xs_a) + 2.0
    min_y, max_y = min(ys_a) - 2.0, max(ys_a) + 2.0
    best_cost = float("inf")
    best_xy = ((min_x + max_x) / 2.0, (min_y + max_y) / 2.0)

    steps = 20
    for ix in range(steps + 1):
        gx = min_x + (max_x - min_x) * ix / steps
        for iy in range(steps + 1):
            gy = min_y + (max_y - min_y) * iy / steps
            d_r = max(1e-4, math.sqrt((gx - ref_pos[0]) ** 2 + (gy - ref_pos[1]) ** 2 + (known_z - ref_pos[2]) ** 2))
            cost = 0.0
            for m in others:
                ax, ay, az = anchor_coords[m]
                d_i = max(1e-4, math.sqrt((gx - ax) ** 2 + (gy - ay) ** 2 + (known_z - az) ** 2))
                err = (d_i - d_r) - dd[m]
                cost += err * err
            if cost < best_cost:
                best_cost = cost
                best_xy = (gx, gy)

    x, y = best_xy
    if init_xy is not None:
        # Check if previous smoothed position is also a good start
        d_r = max(1e-4, math.sqrt((init_xy[0] - ref_pos[0]) ** 2 + (init_xy[1] - ref_pos[1]) ** 2 + (known_z - ref_pos[2]) ** 2))
        cost_init = sum(
            ((max(1e-4, math.sqrt((init_xy[0] - anchor_coords[m][0]) ** 2 + (init_xy[1] - anchor_coords[m][1]) ** 2 + (known_z - anchor_coords[m][2]) ** 2)) - d_r) - dd[m]) ** 2
            for m in others
        )
        if cost_init < best_cost:
            x, y = init_xy

    for _ in range(30):
        d_ref = max(1e-4, math.sqrt((x - ref_pos[0]) ** 2 + (y - ref_pos[1]) ** 2 + (known_z - ref_pos[2]) ** 2))
        h00 = h01 = h11 = 0.0
        g0 = g1 = 0.0

        for m in others:
            ax, ay, az = anchor_coords[m]
            d_i = max(1e-4, math.sqrt((x - ax) ** 2 + (y - ay) ** 2 + (known_z - az) ** 2))
            res = (d_i - d_ref) - dd[m]
            jx = (x - ax) / d_i - (x - ref_pos[0]) / d_ref
            jy = (y - ay) / d_i - (y - ref_pos[1]) / d_ref

            h00 += jx * jx
            h01 += jx * jy
            h11 += jy * jy
            g0 += jx * res
            g1 += jy * res

        lam = 1e-2
        a00 = h00 + lam
        a11 = h11 + lam
        det = a00 * a11 - h01 * h01
        if abs(det) < 1e-12:
            break
        dx = (-a11 * g0 + h01 * g1) / det
        dy = (h01 * g0 - a00 * g1) / det
        x += dx
        y += dy
        if math.hypot(dx, dy) < 1e-4:
            break

    d_ref_f = max(1e-4, math.sqrt((x - ref_pos[0]) ** 2 + (y - ref_pos[1]) ** 2 + (known_z - ref_pos[2]) ** 2))
    sq_err = 0.0
    for m in others:
        ax, ay, az = anchor_coords[m]
        d_i = max(1e-4, math.sqrt((x - ax) ** 2 + (y - ay) ** 2 + (known_z - az) ** 2))
        err = (d_i - d_ref_f) - dd[m]
        sq_err += err * err
    rms = math.sqrt(sq_err / len(others))

    return {"x": x, "y": y, "rms": rms, "dd": dd, "ref_mac": ref_mac}


class RangingBlockParser:
    """Incrementally parses '# Ranging Data:' blocks from run_fira_dt.py stdout."""

    def __init__(self):
        self.in_block = False
        self.cur_meas: dict | None = None
        self.block_meas: dict[int, dict] = {}
        self.ok_count = 0
        self.err_count = 0

    def feed_line(self, line: str) -> dict[int, dict] | None:
        s = line.strip()
        if s.startswith("# Ranging Data:"):
            completed = self.flush()
            self.in_block = True
            self.block_meas = {}
            self.cur_meas = None
            return completed

        if not self.in_block:
            return None

        if s.startswith("# Measurement"):
            self._commit_cur()
            self.cur_meas = {}
            return None

        if self.cur_meas is not None:
            if s.startswith("status:"):
                self.cur_meas["ok"] = "Ok" in s
                if self.cur_meas["ok"]:
                    self.ok_count += 1
                else:
                    self.err_count += 1
            elif s.startswith("mac address:"):
                m = re.search(r"([0-9a-fA-F]{2}:[0-9a-fA-F]{2})", s)
                if m:
                    self.cur_meas["mac"] = int(m.group(1).replace(":", ""), 16)
            elif s.startswith("message type:"):
                m = re.search(r"(\d+)", s)
                if m:
                    self.cur_meas["msg_type"] = int(m.group(1))
            elif s.startswith("rx time:"):
                m = re.search(r"(-?\d+)", s)
                if m:
                    self.cur_meas["rx"] = int(m.group(1))
            elif s.startswith("tx time:"):
                m = re.search(r"(-?\d+)", s)
                if m:
                    self.cur_meas["tx"] = int(m.group(1))
            elif s.startswith("rssi:"):
                m = re.search(r"(-?\d+(?:\.\d+)?)", s)
                if m:
                    self.cur_meas["rssi"] = float(m.group(1))
        return None

    def _commit_cur(self):
        if self.cur_meas and self.cur_meas.get("ok") and "mac" in self.cur_meas and "rx" in self.cur_meas and "tx" in self.cur_meas:
            mac = self.cur_meas["mac"]
            # Prefer Poll/Response (msg_type 0 or 1) with valid coordinates over Final (2)
            if mac not in self.block_meas or self.cur_meas.get("msg_type", 9) < self.block_meas[mac].get("msg_type", 9):
                self.block_meas[mac] = self.cur_meas
        self.cur_meas = None

    def flush(self) -> dict[int, dict] | None:
        self._commit_cur()
        if len(self.block_meas) >= 3:
            res = self.block_meas
            self.block_meas = {}
            return res
        self.block_meas = {}
        return None


class DLTDOAMapApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("QM35 DL-TDoA 2D Map — 3 Anchors (A,B,C) + Tag (D)")
        self.root.geometry("1120x720")
        self.root.configure(bg="#0f172a")

        self.ui_queue: queue.Queue = queue.Queue()
        self.procs: list[tuple[str, subprocess.Popen, object, object]] = []
        self.running_live = False
        self.stop_event = threading.Event()
        self.trail: list[tuple[float, float]] = []
        self.smoothed_xy: tuple[float, float] | None = None
        self.latest_solution: dict | None = None
        self.latest_raw_dd: dict[int, float] = {}
        self.dd_bias: dict[int, float] = {}
        self.ok_count = 0
        self.err_count = 0

        # Anchor coordinates (meters)
        self.var_ax = tk.StringVar(value="0.0")
        self.var_ay = tk.StringVar(value="0.0")
        self.var_bx = tk.StringVar(value="3.0")
        self.var_by = tk.StringVar(value="0.0")
        self.var_cx = tk.StringVar(value="0.0")
        self.var_cy = tk.StringVar(value="3.0")
        self.var_session = tk.StringVar(value="42")

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(50, self._poll_queue)
        self._redraw_map()

    def _build_ui(self):
        main = tk.Frame(self.root, bg="#0f172a")
        main.pack(fill=tk.BOTH, expand=True, padx=12, pady=12)

        # Left: 2D Map Canvas
        left = tk.Frame(main, bg="#1e293b", bd=0, highlightthickness=1, highlightbackground="#334155")
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 12))

        header = tk.Frame(left, bg="#1e293b")
        header.pack(fill=tk.X, padx=12, pady=(10, 4))
        tk.Label(header, text="2D Indoor Map (meters)", fg="#f8fafc", bg="#1e293b", font=("Segoe UI", 12, "bold")).pack(side=tk.LEFT)
        self.lbl_status = tk.Label(header, text="IDLE", fg="#94a3b8", bg="#0f172a", padx=10, pady=3, font=("Consolas", 10, "bold"))
        self.lbl_status.pack(side=tk.RIGHT)

        self.canvas = tk.Canvas(left, bg="#0b1220", highlightthickness=0)
        self.canvas.pack(fill=tk.BOTH, expand=True, padx=12, pady=(4, 12))
        self.canvas.bind("<Configure>", lambda e: self._redraw_map())

        # Right: Controls + Telemetry + Logs
        right = tk.Frame(main, bg="#0f172a", width=360)
        right.pack(side=tk.RIGHT, fill=tk.Y)
        right.pack_propagate(False)

        # Controls card
        ctrl = tk.Frame(right, bg="#1e293b", highlightthickness=1, highlightbackground="#334155")
        ctrl.pack(fill=tk.X, pady=(0, 10))
        tk.Label(ctrl, text="Anchor Coordinates (m)", fg="#f8fafc", bg="#1e293b", font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=10, pady=(8, 4))

        grid = tk.Frame(ctrl, bg="#1e293b")
        grid.pack(fill=tk.X, padx=10, pady=4)
        for row_idx, (label, vx, vy) in enumerate([
            ("Anchor A (00:a1)", self.var_ax, self.var_ay),
            ("Anchor B (00:a2)", self.var_bx, self.var_by),
            ("Anchor C (00:a3)", self.var_cx, self.var_cy),
        ]):
            tk.Label(grid, text=label, fg="#cbd5e1", bg="#1e293b", font=("Consolas", 9)).grid(row=row_idx, column=0, sticky="w", pady=2)
            tk.Entry(grid, textvariable=vx, width=6, bg="#0f172a", fg="#f8fafc", insertbackground="#f8fafc", relief="flat").grid(row=row_idx, column=1, padx=4)
            tk.Entry(grid, textvariable=vy, width=6, bg="#0f172a", fg="#f8fafc", insertbackground="#f8fafc", relief="flat").grid(row=row_idx, column=2, padx=4)

        btns = tk.Frame(ctrl, bg="#1e293b")
        btns.pack(fill=tk.X, padx=10, pady=(6, 4))
        self.btn_start = tk.Button(btns, text="Start Live", command=self.start_live, bg="#2563eb", fg="white", relief="flat", padx=10, pady=6, font=("Segoe UI", 9, "bold"))
        self.btn_start.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(0, 4))
        self.btn_stop = tk.Button(btns, text="Stop", command=self.stop_live, bg="#dc2626", fg="white", relief="flat", padx=10, pady=6, font=("Segoe UI", 9, "bold"), state=tk.DISABLED)
        self.btn_stop.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=4)
        self.btn_replay = tk.Button(btns, text="Replay Log", command=self.replay_log, bg="#334155", fg="white", relief="flat", padx=8, pady=6, font=("Segoe UI", 9))
        self.btn_replay.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(4, 0))

        self.btn_calib = tk.Button(ctrl, text="Auto-Calibrate Zone A,B,C (TWR)", command=self.auto_calibrate_zone, bg="#0d9488", fg="white", relief="flat", padx=10, pady=6, font=("Segoe UI", 9, "bold"))
        self.btn_calib.pack(fill=tk.X, padx=10, pady=(2, 4))

        self.btn_bias = tk.Button(ctrl, text="Zero Bias (Place Tag D at Center)", command=self.calibrate_tag_bias_center, bg="#475569", fg="white", relief="flat", padx=10, pady=5, font=("Segoe UI", 9))
        self.btn_bias.pack(fill=tk.X, padx=10, pady=(0, 10))

        # Position Telemetry card
        pos_card = tk.Frame(right, bg="#1e293b", highlightthickness=1, highlightbackground="#334155")
        pos_card.pack(fill=tk.X, pady=(0, 10))
        tk.Label(pos_card, text="Tag D Position (DL-TDoA)", fg="#f8fafc", bg="#1e293b", font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=10, pady=(8, 4))
        self.lbl_xy = tk.Label(pos_card, text="X: -- m    Y: -- m", fg="#38bdf8", bg="#1e293b", font=("Consolas", 14, "bold"))
        self.lbl_xy.pack(anchor="w", padx=10)
        self.lbl_metrics = tk.Label(pos_card, text="RMS: -- m | Ok: 0 | Err: 0", fg="#94a3b8", bg="#1e293b", font=("Consolas", 9))
        self.lbl_metrics.pack(anchor="w", padx=10, pady=(2, 4))
        self.lbl_tdoa = tk.Label(pos_card, text="dB-dA: -- m   dC-dA: -- m", fg="#cbd5e1", bg="#1e293b", font=("Consolas", 9))
        self.lbl_tdoa.pack(anchor="w", padx=10, pady=(0, 8))

        # Log card
        log_card = tk.Frame(right, bg="#1e293b", highlightthickness=1, highlightbackground="#334155")
        log_card.pack(fill=tk.BOTH, expand=True)
        tk.Label(log_card, text="Event Log", fg="#f8fafc", bg="#1e293b", font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=10, pady=(8, 4))
        self.txt_log = tk.Text(log_card, bg="#0b1220", fg="#cbd5e1", font=("Consolas", 8), relief="flat", wrap=tk.WORD)
        self.txt_log.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))

    def get_anchor_coords(self) -> dict[int, tuple[float, float, float]]:
        return {
            0x00A1: (float(self.var_ax.get()), float(self.var_ay.get()), 0.0),
            0x00A2: (float(self.var_bx.get()), float(self.var_by.get()), 0.0),
            0x00A3: (float(self.var_cx.get()), float(self.var_cy.get()), 0.0),
        }

    def log(self, msg: str):
        ts = time.strftime("%H:%M:%S")
        self.txt_log.insert("1.0", f"[{ts}] {msg}\n")

    def _redraw_map(self):
        c = self.canvas
        c.delete("all")
        w = max(100, c.winfo_width())
        h = max(100, c.winfo_height())

        try:
            coords = self.get_anchor_coords()
        except ValueError:
            return

        xs = [p[0] for p in coords.values()] + [p[0] for p in self.trail[-30:]]
        ys = [p[1] for p in coords.values()] + [p[1] for p in self.trail[-30:]]
        min_x, max_x = min(xs) - 1.0, max(xs) + 1.0
        min_y, max_y = min(ys) - 1.0, max(ys) + 1.0
        span = max(max_x - min_x, max_y - min_y, 2.0)
        cx_world = (min_x + max_x) / 2.0
        cy_world = (min_y + max_y) / 2.0

        pad = 40
        scale = min(w - 2 * pad, h - 2 * pad) / span

        def to_px(wx: float, wy: float) -> tuple[float, float]:
            px = w / 2.0 + (wx - cx_world) * scale
            py = h / 2.0 - (wy - cy_world) * scale
            return px, py

        # Grid lines every 1.0m
        gx_start = math.floor(cx_world - span / 2.0)
        gx_end = math.ceil(cx_world + span / 2.0)
        gy_start = math.floor(cy_world - span / 2.0)
        gy_end = math.ceil(cy_world + span / 2.0)

        for gx in range(gx_start, gx_end + 1):
            px, _ = to_px(gx, 0)
            c.create_line(px, 0, px, h, fill="#1e293b", width=1)
            c.create_text(px + 3, h - 12, text=f"{gx}m", fill="#475569", font=("Consolas", 8), anchor="w")

        for gy in range(gy_start, gy_end + 1):
            _, py = to_px(0, gy)
            c.create_line(0, py, w, py, fill="#1e293b", width=1)
            c.create_text(8, py - 8, text=f"{gy}m", fill="#475569", font=("Consolas", 8), anchor="w")

        # Draw Zone Triangle (A-B-C)
        ax_px, ay_px = to_px(coords[0x00A1][0], coords[0x00A1][1])
        bx_px, by_px = to_px(coords[0x00A2][0], coords[0x00A2][1])
        cx_px, cy_px = to_px(coords[0x00A3][0], coords[0x00A3][1])
        c.create_polygon(ax_px, ay_px, bx_px, by_px, cx_px, cy_px, outline="#334155", fill="", dash=(4, 4), width=1.5)

        # Draw Anchors
        names = {0x00A1: "A (00:a1)", 0x00A2: "B (00:a2)", 0x00A3: "C (00:a3)"}
        for mac, (ax, ay, _) in coords.items():
            px, py = to_px(ax, ay)
            c.create_rectangle(px - 8, py - 8, px + 8, py + 8, fill="#f59e0b", outline="#fef3c7", width=2)
            c.create_text(px, py - 16, text=f"{names[mac]}\n({ax:.1f}, {ay:.1f})", fill="#fcd34d", font=("Consolas", 8, "bold"))

        # Draw Trail
        if len(self.trail) >= 2:
            pts = []
            for tx, ty in self.trail[-60:]:
                px, py = to_px(tx, ty)
                pts.extend([px, py])
            c.create_line(*pts, fill="#0284c7", width=2, smooth=True)

        # Draw Solved Tag D
        if self.smoothed_xy is not None:
            tx, ty = self.smoothed_xy
            px, py = to_px(tx, ty)
            c.create_oval(px - 14, py - 14, px + 14, py + 14, outline="#38bdf8", width=2)
            c.create_oval(px - 6, py - 6, px + 6, py + 6, fill="#38bdf8", outline="white", width=1.5)
            c.create_text(px, py + 22, text=f"Tag D ({tx:.2f}, {ty:.2f})", fill="#38bdf8", font=("Consolas", 9, "bold"))

    def start_live(self):
        if self.running_live:
            return
        try:
            coords = self.get_anchor_coords()
        except ValueError:
            self.log("ERROR: Invalid anchor coordinates.")
            return

        self.running_live = True
        self.stop_event.clear()
        self.trail.clear()
        self.smoothed_xy = None
        self.ok_count = 0
        self.err_count = 0
        self.btn_start.config(state=tk.DISABLED)
        self.btn_stop.config(state=tk.NORMAL)
        self.lbl_status.config(text="STARTING...", fg="#facc15")
        threading.Thread(target=self._live_worker, args=(coords,), daemon=True).start()

    def _live_worker(self, coords: dict[int, tuple[float, float, float]]):
        python_exe = str(VENV_PYTHON) if VENV_PYTHON.exists() else sys.executable
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self.ui_queue.put(("log", "Probing 4 kits by SoC ID..."))
        soc_map = discover_transports(python_exe)
        missing = [k for k, sid in SOC_IDS.items() if sid not in soc_map]
        if missing:
            self.ui_queue.put(("log", f"ERROR: Missing kits {missing}. Close Qorvo Explorer!"))
            self.ui_queue.put(("stopped", None))
            return

        sess = self.var_session.get().strip() or "42"
        a_xyz = coords[0x00A1]
        b_xyz = coords[0x00A2]
        c_xyz = coords[0x00A3]

        configs = [
            ("B", ["-p", soc_map[SOC_IDS["B"]], "-s", sess, "-t", "-1", "--role=dt-anchor", "--mac=00:a2", "--role-per-round=[(0,resp)]", f"--dl-tdoa-anchor-location=1,1,{b_xyz[0]},{b_xyz[1]},{b_xyz[2]}"]),
            ("C", ["-p", soc_map[SOC_IDS["C"]], "-s", sess, "-t", "-1", "--role=dt-anchor", "--mac=00:a3", "--role-per-round=[(0,resp)]", f"--dl-tdoa-anchor-location=1,1,{c_xyz[0]},{c_xyz[1]},{c_xyz[2]}"]),
            ("A", ["-p", soc_map[SOC_IDS["A"]], "-s", sess, "-t", "-1", "--role=dt-anchor", "--mac=00:a1", "--role-per-round=[(0,init)]", "--dest-per-round=[(0,[(0xa2,),(0xa3,)])]", "--is-time-ref", f"--dl-tdoa-anchor-location=1,1,{a_xyz[0]},{a_xyz[1]},{a_xyz[2]}"]),
        ]

        for name, extra in configs:
            if self.stop_event.is_set():
                self.ui_queue.put(("stopped", None))
                return
            out_path = LOG_DIR / f"gui_{name}.stdout.log"
            err_path = LOG_DIR / f"gui_{name}.stderr.log"
            out_f = open(out_path, "w", encoding="utf-8", buffering=1)
            err_f = open(err_path, "w", encoding="utf-8", buffering=1)
            cmd = [python_exe, "-u", str(RUN_FIRA_DT)] + extra
            self.ui_queue.put(("log", f"Launching Anchor {name}..."))
            proc = subprocess.Popen(cmd, stdout=out_f, stderr=err_f, stdin=subprocess.PIPE, cwd=str(UQT_ROOT))
            self.procs.append((name, proc, out_f, err_f))

            deadline = time.time() + 15.0
            while time.time() < deadline and not self.stop_event.is_set():
                if proc.poll() is not None:
                    self.ui_queue.put(("log", f"ERROR: Anchor {name} exited ({proc.returncode})"))
                    self.ui_queue.put(("stopped", None))
                    return
                if "Starting ranging..." in out_path.read_text(encoding="utf-8", errors="ignore"):
                    self.ui_queue.put(("log", f"Anchor {name} ranging OK"))
                    break
                time.sleep(0.3)

        # Launch Tag D and stream stdout directly
        err_d = open(LOG_DIR / "gui_D.stderr.log", "w", encoding="utf-8", buffering=1)
        cmd_d = [python_exe, "-u", str(RUN_FIRA_DT), "-p", soc_map[SOC_IDS["D"]], "-s", sess, "-t", "-1", "--role=dt-tag", "--mac=00:b1", "--activity=[0]"]
        self.ui_queue.put(("log", "Launching Tag D..."))
        proc_d = subprocess.Popen(cmd_d, stdout=subprocess.PIPE, stderr=err_d, stdin=subprocess.PIPE, text=True, encoding="utf-8", errors="ignore", cwd=str(UQT_ROOT))
        self.procs.append(("D", proc_d, None, err_d))
        self.ui_queue.put(("live_ready", None))

        parser = RangingBlockParser()
        assert proc_d.stdout is not None
        for line in proc_d.stdout:
            if self.stop_event.is_set():
                break
            block = parser.feed_line(line)
            if block:
                self.ui_queue.put(("block", (block, parser.ok_count, parser.err_count)))

        self.ui_queue.put(("stopped", None))

    def stop_live(self):
        self.stop_event.set()
        for name, proc, out_f, err_f in self.procs:
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()
            if out_f:
                out_f.close()
            if err_f:
                err_f.close()
        self.procs.clear()
        self.running_live = False
        self.btn_start.config(state=tk.NORMAL)
        self.btn_stop.config(state=tk.DISABLED)
        self.lbl_status.config(text="IDLE", fg="#94a3b8")
        self.log("Stopped all kits.")

    def auto_calibrate_zone(self):
        if self.running_live:
            self.log("Stop live ranging before calibrating.")
            return
        self.btn_calib.config(state=tk.DISABLED)
        self.btn_start.config(state=tk.DISABLED)
        self.lbl_status.config(text="CALIBRATING...", fg="#2dd4bf")
        threading.Thread(target=self._calib_worker, daemon=True).start()

    def calibrate_tag_bias_center(self):
        if len(self.latest_raw_dd) < 2:
            self.log("No DL-TDoA data yet — run Start Live or Replay Log first.")
            return
        try:
            coords = self.get_anchor_coords()
        except ValueError:
            self.log("ERROR: Invalid anchor coordinates.")
            return

        cx = sum(p[0] for p in coords.values()) / len(coords)
        cy = sum(p[1] for p in coords.values()) / len(coords)
        ref_mac = 0x00A1 if 0x00A1 in coords else next(iter(coords))
        rx, ry, _ = coords[ref_mac]
        d_ref = math.hypot(cx - rx, cy - ry)

        self.dd_bias = {}
        for m, raw_val in self.latest_raw_dd.items():
            if m in coords and m != ref_mac:
                ax, ay, _ = coords[m]
                dd_theo = math.hypot(cx - ax, cy - ay) - d_ref
                self.dd_bias[m] = raw_val - dd_theo

        self.trail.clear()
        self.smoothed_xy = (cx, cy)
        bias_str = ", ".join(f"{m:#06x}:{b:+.2f}m" for m, b in self.dd_bias.items())
        self.log(f"Zeroed bias at center ({cx:.2f}, {cy:.2f}) -> {bias_str}")
        self._redraw_map()

    def _run_twr_once(self, python_exe: str, port_ctrl: str, port_resp: str) -> list[float]:
        p_resp = subprocess.Popen(
            [python_exe, "-u", str(RUN_FIRA_TWR), "-p", port_resp, "--controlee", "-t", "8"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=str(UQT_ROOT)
        )
        time.sleep(2.5)
        p_ctrl = subprocess.Popen(
            [python_exe, "-u", str(RUN_FIRA_TWR), "-p", port_ctrl, "-t", "4"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="ignore", cwd=str(UQT_ROOT)
        )
        try:
            out_ctrl, _ = p_ctrl.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            p_ctrl.kill()
            out_ctrl, _ = p_ctrl.communicate()

        try:
            p_resp.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p_resp.terminate()
            try:
                p_resp.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p_resp.kill()

        dists = []
        ok = False
        for line in out_ctrl.splitlines():
            s = line.strip()
            if s.startswith("status:"):
                ok = "Ok" in s
            elif ok and s.startswith("distance:"):
                m = re.search(r"(\d+(?:\.\d+)?)", s)
                if m:
                    dist_m = float(m.group(1)) / 100.0  # cm -> meters
                    if 0.02 < dist_m < 200.0:  # Filter out 0xFFFF (655.35m) invalid sentinel
                        dists.append(dist_m)
                ok = False
        return dists

    def _measure_twr_pair(self, python_exe: str, port_ctrl: str, port_resp: str, label: str) -> float | None:
        self.ui_queue.put(("log", f"Measuring TWR {label} (4s)..."))
        dists = self._run_twr_once(python_exe, port_ctrl, port_resp)
        if not dists:
            self.ui_queue.put(("log", f"Retrying TWR {label} with swapped roles..."))
            dists = self._run_twr_once(python_exe, port_resp, port_ctrl)
        if not dists:
            self.ui_queue.put(("log", f"TWR {label}: no valid distance (0xFFFF / timeout)."))
            return None
        dists.sort()
        med = dists[len(dists) // 2]
        self.ui_queue.put(("log", f"TWR {label}: {med:.2f} m ({len(dists)} samples)"))
        return med

    def _calib_worker(self):
        try:
            python_exe = str(VENV_PYTHON) if VENV_PYTHON.exists() else sys.executable
            self.ui_queue.put(("log", "Probing kits for TWR zone calibration..."))
            soc_map = discover_transports(python_exe)
            missing = [k for k in ("A", "B", "C") if SOC_IDS[k] not in soc_map]
            if missing:
                self.ui_queue.put(("log", f"ERROR: Missing kits {missing} for calibration."))
                self.ui_queue.put(("calib_done", None))
                return

            pa, pb, pc = soc_map[SOC_IDS["A"]], soc_map[SOC_IDS["B"]], soc_map[SOC_IDS["C"]]
            d_ab = self._measure_twr_pair(python_exe, pa, pb, "A <-> B")
            d_ac = self._measure_twr_pair(python_exe, pa, pc, "A <-> C")
            d_bc = self._measure_twr_pair(python_exe, pb, pc, "B <-> C")

            if not d_ab or not d_ac or not d_bc or d_ab < 0.05:
                self.ui_queue.put(("log", f"Calibration failed: d_AB={d_ab}, d_AC={d_ac}, d_BC={d_bc}"))
                self.ui_queue.put(("calib_done", None))
                return

            x_c = (d_ab ** 2 + d_ac ** 2 - d_bc ** 2) / (2.0 * d_ab)
            y_c = math.sqrt(max(0.0, d_ac ** 2 - x_c ** 2))
            self.ui_queue.put(("calib_done", (d_ab, d_ac, d_bc, x_c, y_c)))
        except Exception as exc:
            self.ui_queue.put(("log", f"Calibration error: {exc}"))
            self.ui_queue.put(("calib_done", None))

    def replay_log(self):
        log_path = LOG_DIR / "tagtest_D.stdout.log"
        if not log_path.exists():
            self.log(f"Log not found: {log_path}")
            return
        self.trail.clear()
        self.smoothed_xy = None
        self.log(f"Replaying {log_path.name}...")
        threading.Thread(target=self._replay_worker, args=(log_path,), daemon=True).start()

    def _replay_worker(self, log_path: Path):
        parser = RangingBlockParser()
        with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if self.running_live:
                    return
                block = parser.feed_line(line)
                if block:
                    self.ui_queue.put(("block", (block, parser.ok_count, parser.err_count)))
                    time.sleep(0.05)
        self.ui_queue.put(("log", f"Replay finished (Ok={parser.ok_count}, Err={parser.err_count})."))

    def _poll_queue(self):
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "log":
                    self.log(payload)
                elif kind == "live_ready":
                    self.lbl_status.config(text="LIVE", fg="#4ade80")
                    self.log("All 4 kits active! Solving Tag D position...")
                elif kind == "stopped":
                    self.stop_live()
                elif kind == "calib_done":
                    self.btn_calib.config(state=tk.NORMAL)
                    self.btn_start.config(state=tk.NORMAL)
                    self.lbl_status.config(text="IDLE", fg="#94a3b8")
                    if payload is not None:
                        d_ab, d_ac, d_bc, x_c, y_c = payload
                        self.var_ax.set("0.00")
                        self.var_ay.set("0.00")
                        self.var_bx.set(f"{d_ab:.2f}")
                        self.var_by.set("0.00")
                        self.var_cx.set(f"{x_c:.2f}")
                        self.var_cy.set(f"{y_c:.2f}")
                        self.log(f"Zone calibrated! AB={d_ab:.2f}m, AC={d_ac:.2f}m, BC={d_bc:.2f}m -> C=({x_c:.2f}, {y_c:.2f})")
                        self._redraw_map()
                elif kind == "block":
                    block, ok_c, err_c = payload
                    self.ok_count = ok_c
                    self.err_count = err_c
                    try:
                        coords = self.get_anchor_coords()
                    except ValueError:
                        continue
                    ref_mac = 0x00A1 if 0x00A1 in block else next(iter(block))
                    if ref_mac not in block:
                        continue
                    ref_el = block[ref_mac]["rx"] - block[ref_mac]["tx"]
                    raw_dd = {
                        m: ((block[m]["rx"] - block[m]["tx"]) - ref_el) * TICK_TO_METERS
                        for m in coords if m in block and m != ref_mac
                    }
                    if len(raw_dd) < 2:
                        continue
                    self.latest_raw_dd = raw_dd
                    corr_dd = {m: v - self.dd_bias.get(m, 0.0) for m, v in raw_dd.items()}
                    sol = solve_dltdoa_2d_from_dd(corr_dd, ref_mac, coords, init_xy=self.smoothed_xy)
                    if sol:
                        if self.smoothed_xy is None:
                            self.smoothed_xy = (sol["x"], sol["y"])
                        else:
                            alpha = 0.3
                            self.smoothed_xy = (
                                alpha * sol["x"] + (1 - alpha) * self.smoothed_xy[0],
                                alpha * sol["y"] + (1 - alpha) * self.smoothed_xy[1],
                            )
                        self.trail.append(self.smoothed_xy)
                        if len(self.trail) > 100:
                            self.trail.pop(0)
                        sx, sy = self.smoothed_xy
                        self.lbl_xy.config(text=f"X: {sx:.2f} m    Y: {sy:.2f} m")
                        self.lbl_metrics.config(text=f"RMS: {sol['rms']:.2f} m | Ok: {ok_c} | Err: {err_c}")
                        dd_b = sol["dd"].get(0x00A2, 0.0)
                        dd_c = sol["dd"].get(0x00A3, 0.0)
                        self.lbl_tdoa.config(text=f"dB-dA: {dd_b:+.2f} m   dC-dA: {dd_c:+.2f} m")
                        self._redraw_map()
        except queue.Empty:
            pass
        self.root.after(50, self._poll_queue)

    def on_close(self):
        self.stop_live()
        self.root.destroy()


def main():
    root = tk.Tk()
    DLTDOAMapApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
