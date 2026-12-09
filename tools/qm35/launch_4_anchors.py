#!/usr/bin/env python3
"""
Non-interactive 4-anchor DL-TDoA launcher for QM35 DK-05 kits.
- Identifies each kit by SoC ID before assigning MAC/role/coordinates.
- Launches anchors sequentially (waiting for 'Starting ranging...') to avoid FT4222 open races.
- Uses --session 42 by default to match DLTDOAReceiver (networkIdentifier = 42).
"""

import argparse
import math
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

UQT_ROOT = Path(__file__).resolve().parents[3]
VENV_PYTHON = UQT_ROOT / ".venv" / "Scripts" / "python.exe"
GET_DEVICE_INFO = UQT_ROOT / "scripts" / "device" / "get_device_info" / "get_device_info.py"
RUN_FIRA_DT = Path(__file__).resolve().parent / "run_fira_dt.py"
LOG_DIR = UQT_ROOT / "anchor_test_logs"

# Known physical kits mapped by SoC ID
# Relative coordinates in --dl-tdoa-anchor-location=1,1,x,y,z are encoded by Qorvo UQT
# as 28-bit/24-bit signed integers in MILLIMETERS (mm).
# Measured via pairwise TWR on 2026-11-14 (all 4 kits at same height z=0):
#   d_AB=0.79m, d_AC=0.76m, d_AD=0.46m, d_BC=0.39m, d_BD=0.77m, d_CD=0.69m
KITS = {
    "A": {
        "soc_id": "ce7740285be6bfdd0073d80cb012a208",
        "mac": "00:a1",
        "role_per_round": "[(0,init)]",
        "dest_per_round": "[(0,[(0xa2,),(0xa3,),(0xa4,)])]",
        "is_time_ref": True,
        "location": "1,1,0,0,0",        # (0.000m, 0.000m, 0.000m) -> 0, 0, 0 mm
    },
    "B": {
        "soc_id": "3b9d9e377a67cc11e3853d079199e8fd",
        "mac": "00:a2",
        "role_per_round": "[(0,resp)]",
        "dest_per_round": None,
        "is_time_ref": False,
        "location": "1,1,790,0,0",      # (0.790m, 0.000m, 0.000m) -> 790, 0, 0 mm
    },
    "C": {
        "soc_id": "e44abf0e89e3ace5b7dc32f548d995c9",
        "mac": "00:a3",
        "role_per_round": "[(0,resp)]",
        "dest_per_round": None,
        "is_time_ref": False,
        "location": "1,1,664,369,0",    # (0.664m, 0.369m, 0.000m) -> 664, 369, 0 mm
    },
    "D": {
        "soc_id": "f94c7c6bf3269b7c7c5632d72389371",
        "mac": "00:a4",
        "role_per_round": "[(0,resp)]",
        "dest_per_round": None,
        "is_time_ref": False,
        "location": "1,1,154,434,0",    # (0.154m, 0.434m, 0.000m) -> 154, 434, 0 mm
    },
}

SYMMETRIC_SESSION_ID = "707406378"  # 0x2A2A2A2A (endian-invariant)
SYMMETRIC_VENDOR = "07:07"
SYMMETRIC_STATIC_STS = "01:01:01:01:01:01"
SYMMETRIC_MACS = {"A": "a1:a1", "B": "a2:a2", "C": "a3:a3", "D": "a4:a4"}
SYMMETRIC_DEST_PER_ROUND = "[(0,[(0xa2a2,),(0xa3a3,),(0xa4a4,)])]"

# Reference WGS-84 point used by --geodetic (preserves measured pairwise geometry)
GEODETIC_REF_LAT = 12.2388
GEODETIC_REF_LON = 109.1967
GEODETIC_REF_ALT = 10.0

DEFAULT_TRANSPORTS = [
    "ftdi://FT4222/V262301094A",
    "ftdi://FT4222/V262301202A",
    "COM408",
    "COM409",
]


def discover_transports(python_exe: str, extra_ports: list[str]) -> dict[str, str]:
    """Probe candidate transports sequentially and map SoC ID -> transport."""
    candidates = list(dict.fromkeys(DEFAULT_TRANSPORTS + extra_ports))
    try:
        import serial.tools.list_ports

        for p in serial.tools.list_ports.comports():
            if p.vid == 0x2DE0 and p.pid == 0x1337 and p.device not in candidates:
                candidates.append(p.device)
    except Exception:
        pass

    soc_to_transport: dict[str, str] = {}
    for transport in candidates:
        print(f"Probing {transport}...", flush=True)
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
                soc_id = m.group(1).lower()
                soc_to_transport[soc_id] = transport
                print(f"  -> Found SoC ID {soc_id} on {transport}", flush=True)
        except Exception as exc:
            print(f"  -> Probe failed on {transport}: {exc}", flush=True)
    return soc_to_transport


def _parse_relative_location_m(location: str) -> tuple[float, float, float]:
    """Parse a relative '1,1,x_mm,y_mm,z_mm' string into metres."""
    parts = location.split(",")
    return (float(parts[2]) / 1000.0, float(parts[3]) / 1000.0, float(parts[4]) / 1000.0)


def _format_geodetic_location(x_m: float, y_m: float, z_m: float) -> str:
    """Convert relative metres (East, North, Up) into a WGS-84 '1,0,lat,lon,alt' string."""
    lat = GEODETIC_REF_LAT + (y_m / 111132.0)
    lon = GEODETIC_REF_LON + (x_m / (111320.0 * math.cos(math.radians(GEODETIC_REF_LAT))))
    alt = GEODETIC_REF_ALT + z_m
    return f"1,0,{lat:.8f},{lon:.8f},{alt:.3f}"


def _build_dest_per_round(kits: dict) -> str:
    """Build Initiator A's dest_per_round string from the active responders in kits."""
    responders = []
    for name in ("B", "C", "D"):
        if name in kits:
            b0, b1 = (int(part, 16) for part in kits[name]["mac"].split(":"))
            responders.append(f"({hex((b0 << 8) | b1)},)")
    return f"[(0,[{','.join(responders)}])]"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Launch QM35 DK-05 DL-TDoA anchors sequentially (2..4 kits).")
    parser.add_argument("-s", "--session", type=str, default=None,
                        help="Session ID / Network ID (default: 42, or 707406378 with --symmetric-ids)")
    parser.add_argument("-t", "--time", type=int, default=-1, help="Duration in seconds, -1 for until Ctrl+C (default: -1)")
    parser.add_argument("--anchors", nargs="+", default=None,
                        help="Subset of kits to run (e.g. --anchors A C D) or 'auto' to use all connected kits (must include A + >=1 responder)")
    parser.add_argument("--extra-ports", nargs="*", default=[], help="Additional COM/FTDI ports to probe")
    parser.add_argument("--audit-readback", action="store_true", help="GET app config before START; per-kit JSON; fail on missing/mismatched fields")
    parser.add_argument('--ble-oob', action='store_true', help='Publish experimental FFF3 BLE OOB')
    parser.add_argument('--esp32-port', type=str, default=None,
                        help='Use ESP32 DevKit on this COM port (running esp32_fira_oob) for BLE OOB instead of Windows WinRT')
    parser.add_argument('--esp32-alt-ms', type=int, default=150,
                        help='For ESP32 fragmented mode: alternate primary ADV every N ms (default: 150; 0 = ADV+SCAN_RSP)')
    parser.add_argument('--esp32-adv-type', choices=['auto', 'nonconn', 'scan', 'ind'], default='auto',
                        help='ESP32 BLE advertising PDU type (default: auto)')
    parser.add_argument('--oob-mode', choices=['minimal', 'fragmented', 'extended'], default='minimal',
                        help='FiRa BLE OOB packet layout: minimal (29B legacy), fragmented (2-pkt full TLVs on FFF3+FFF4), extended (BLE 5.0 full TLVs)')
    parser.add_argument('--timing-profile', choices=['qm35', 'android-oob'], default='qm35',
                        help='qm35: 200ms/25 slots (unchanged); android-oob: experimental AOSP defaults 250ms/10 slots, NOT verified Apple defaults')
    parser.add_argument('--symmetric-ids', action='store_true',
                        help='Use palindrome Session/Vendor/StaticStsIv/MAC values to rule out byte-order mismatches')
    parser.add_argument('--channel', type=int, default=9, help='UWB channel number (default: 9)')
    parser.add_argument('--preamble', type=int, default=10, help='UWB preamble code index (default: 10)')
    parser.add_argument('--sfd', type=int, default=2, help='UWB SFD ID (default: 2)')
    parser.add_argument('--slot-span', type=int, default=2400, help='Slot duration in RSTU (default: 2400)')
    parser.add_argument('--mode-v2', action='store_true', help='Enable DL-TDoA location/measurement v2 mode')
    parser.add_argument('--tx-active-rounds', action='store_true', help='Include active ranging rounds in DL-TDoA DTM frames')
    parser.add_argument('--tx-ts-conf', type=str, default='0x03',
                        help='DlTdoaTxTimestampConf hex/int value passed to run_fira_dt (default: 0x03)')
    parser.add_argument('--geodetic', action='store_true', help='Encode anchor locations as WGS-84 geodetic coordinates (type 0)')
    parser.add_argument('--nonzero-origin', action='store_true',
                        help='Offset default relative coordinates by (+1m,+1m,+1m) so Anchor A is not (0,0,0)')
    parser.add_argument('--swap-oob-vendor', action='store_true', help='Byte-swap VendorId in BLE OOB payload (diagnostic)')
    parser.add_argument('--swap-oob-mac', action='store_true', help='Byte-swap initiator MAC in BLE OOB payload (diagnostic)')
    for kit in KITS:
        parser.add_argument(f"--location-{kit.lower()}", help="Measured relative coordinates x,y,z in metres; enables location presence in UWB DTM")
    return parser


def resolve_runtime_config(args: argparse.Namespace, parser: argparse.ArgumentParser) -> tuple[dict, str, int, int]:
    """Build per-run kit configs, session ID, ranging interval, and slot count without mutating KITS."""
    selected = list(KITS.keys())
    if args.anchors is not None and [a.lower() for a in args.anchors] != ["auto"]:
        selected = []
        for raw in args.anchors:
            name = raw.upper()
            if name not in KITS:
                parser.error(f"Unknown anchor '{raw}'; valid names are {', '.join(KITS.keys())} or 'auto'")
            if name not in selected:
                selected.append(name)
        if "A" not in selected or len(selected) < 2:
            parser.error("--anchors must include initiator A and at least 1 responder (e.g. --anchors A C D)")

    kits = {k: dict(KITS[k]) for k in selected}
    session_id = args.session if args.session is not None else (SYMMETRIC_SESSION_ID if args.symmetric_ids else "42")

    if args.symmetric_ids:
        for name, cfg in kits.items():
            cfg["mac"] = SYMMETRIC_MACS[name]
    kits["A"]["dest_per_round"] = _build_dest_per_round(kits)

    for kit, cfg in kits.items():
        value = getattr(args, f"location_{kit.lower()}")
        if value is not None:
            try:
                coordinates = [float(v) for v in value.split(",")]
                if len(coordinates) != 3 or not all(math.isfinite(v) for v in coordinates):
                    raise ValueError()
            except ValueError:
                parser.error(f"--location-{kit.lower()} requires three finite numbers in metres: x,y,z")
            coords_m = tuple(coordinates)
        else:
            coords_m = _parse_relative_location_m(cfg["location"])
            if args.nonzero_origin and not args.geodetic:
                coords_m = (coords_m[0] + 1.0, coords_m[1] + 1.0, coords_m[2] + 1.0)

        if args.geodetic:
            cfg["location"] = _format_geodetic_location(*coords_m)
        elif value is not None or args.nonzero_origin:
            # Qorvo UQT encodes relative coordinates as integer millimetres
            cfg["location"] = "1,1," + ",".join(str(round(v * 1000.0)) for v in coords_m)

        if args.ble_oob and cfg["location"].startswith("0,"):
            parser.error(f"--ble-oob requires --location-{kit.lower()} with measured coordinates; absent anchor locations were reported by nearbyd")

    # AOSP android17-release DlTdoaRangingParams.Builder defaults when OOB omits timing:
    # https://android.googlesource.com/platform/packages/modules/Uwb/+/refs/heads/android17-release/ranging/framework/java/android/ranging/uwb/DlTdoaRangingParams.java
    # This is a controlled interoperability experiment, not a claim about Apple defaults.
    interval_ms, slots = (250, 10) if args.timing_profile == "android-oob" else (200, 25)
    return kits, session_id, interval_ms, slots


def build_anchor_command(
    name: str,
    cfg: dict,
    transport: str,
    args: argparse.Namespace,
    session_id: str,
    interval_ms: int,
    slots: int,
    python_exe: str,
) -> list[str]:
    """Assemble the run_fira_dt.py subprocess command for one anchor kit."""
    cmd = [
        python_exe,
        "-u",
        str(RUN_FIRA_DT),
        "-p",
        transport,
        "-s",
        session_id,
        "-t",
        str(args.time),
        "--role=dt-anchor",
        "--reset",
        f"--channel={args.channel}",
        f"--preamble-idx={args.preamble}",
        f"--sfd={args.sfd}",
        f"--ranging-span={interval_ms}",
        f"--slots-per-rr={slots}",
        f"--slot-span={args.slot_span}",
        f"--dl_tdoa_tx_timestamp_conf={args.tx_ts_conf}",
        f"--mac={cfg['mac']}",
        f"--role-per-round={cfg['role_per_round']}",
        f"--dl-tdoa-anchor-location={cfg['location']}",
    ]
    if args.symmetric_ids:
        cmd.extend([f"--vendor={SYMMETRIC_VENDOR}", f"--static-sts={SYMMETRIC_STATIC_STS}"])
    if args.mode_v2:
        cmd.append("--mode-v2")
    if args.tx_active_rounds:
        cmd.append("--dl-tdoa-tx-active-ranging-rounds")
    if args.audit_readback:
        cmd.extend(["--readback-json", str(LOG_DIR / f"{name}.readback.json")])
    if cfg["dest_per_round"]:
        cmd.append(f"--dest-per-round={cfg['dest_per_round']}")
    if cfg["is_time_ref"]:
        cmd.append("--is-time-ref")
    return cmd


def build_ble_command(args: argparse.Namespace, python_exe: str) -> list[str]:
    """Assemble the advertise_dltdoa_oob.py subprocess command."""
    ble_cmd = [
        python_exe, "-u", str(Path(__file__).with_name("advertise_dltdoa_oob.py")),
        "--log", str(LOG_DIR / "A.stdout.log"),
        "--oob-mode", args.oob_mode,
        "--advertise",
        "--seconds", str(args.time if args.time > 0 else 31536000),
    ]
    if args.mode_v2:
        ble_cmd.append("--mode-v2")
    if args.swap_oob_vendor:
        ble_cmd.append("--swap-vendor")
    if args.swap_oob_mac:
        ble_cmd.append("--swap-mac")
    if args.esp32_port:
        ble_cmd.extend(["--esp32-port", args.esp32_port, "--esp32-alt-ms", str(args.esp32_alt_ms), "--esp32-adv-type", args.esp32_adv_type])
    if args.audit_readback and not args.swap_oob_vendor:
        ble_cmd.extend(["--readback-json", str(LOG_DIR / "A.readback.json")])
    return ble_cmd


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    kits, session_id, interval_ms, slots = resolve_runtime_config(args, parser)

    print(
        f"Config: session={session_id}, ch={args.channel}, preamble={args.preamble}, sfd={args.sfd}, "
        f"timing={args.timing_profile} ({interval_ms}ms/{slots} slots/{args.slot_span} RSTU), "
        f"oob={args.oob_mode}, tx_ts={args.tx_ts_conf}, mode_v2={args.mode_v2}, "
        f"tx_active_rounds={args.tx_active_rounds}, geodetic={args.geodetic}, symmetric={args.symmetric_ids}",
        flush=True,
    )
    if args.timing_profile == "android-oob":
        print("EXPERIMENTAL: AOSP OOB timing defaults (250ms/10 slots); Apple defaults remain unverified.", flush=True)

    python_exe = str(VENV_PYTHON) if VENV_PYTHON.exists() else sys.executable
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    soc_map = discover_transports(python_exe, args.extra_ports)
    if args.anchors is not None and [a.lower() for a in args.anchors] == ["auto"]:
        kits = {name: cfg for name, cfg in kits.items() if cfg["soc_id"] in soc_map}
        if "A" not in kits or len(kits) < 2:
            print(f"ERROR: --anchors auto requires initiator A + >=1 responder, found {list(kits.keys())}.")
            return 1
        kits["A"]["dest_per_round"] = _build_dest_per_round(kits)
        print(f"Auto-selected connected anchors: {list(kits.keys())} (dest_per_round={kits['A']['dest_per_round']})", flush=True)
    else:
        missing = [name for name, cfg in kits.items() if cfg["soc_id"] not in soc_map]
        if missing:
            print(f"ERROR: Missing kits {missing}. Make sure Qorvo Explorer is closed and requested kits are connected (or use --anchors A C D / --anchors auto).")
            return 1

    # Launch active responders (D, B, C) first, then initiator/time-ref (A) last
    launch_order = [name for name in ("D", "B", "C") if name in kits] + ["A"]
    procs: list[tuple[str, subprocess.Popen, object, object]] = []

    ble_proc = None

    def cleanup():
        if ble_proc is not None and ble_proc.poll() is None:
            ble_proc.terminate()
            ble_proc.wait(timeout=5)

        for name, proc, out_f, err_f in procs:
            if proc.poll() is None:
                print(f"Stopping Kit {name} (PID {proc.pid})...", flush=True)
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
            out_f.close()
            err_f.close()

    def handle_sig(signum, frame):
        print("\nInterrupted, stopping all anchors...", flush=True)
        cleanup()
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)

    try:
        for name in launch_order:
            cfg = kits[name]
            transport = soc_map[cfg["soc_id"]]
            stdout_path = LOG_DIR / f"{name}.stdout.log"
            stderr_path = LOG_DIR / f"{name}.stderr.log"

            if args.audit_readback:
                (LOG_DIR / f"{name}.readback.json").unlink(missing_ok=True)
            cmd = build_anchor_command(name, cfg, transport, args, session_id, interval_ms, slots, python_exe)

            out_f = open(stdout_path, "w", encoding="utf-8", buffering=1)
            err_f = open(stderr_path, "w", encoding="utf-8", buffering=1)

            print(f"Launching Kit {name} on {transport} (mac={cfg['mac']}, session={session_id})...", flush=True)
            proc = subprocess.Popen(
                cmd,
                stdout=out_f,
                stderr=err_f,
                stdin=subprocess.PIPE,
                cwd=str(UQT_ROOT),
            )
            procs.append((name, proc, out_f, err_f))

            # Wait up to 15s for "Starting ranging..." so FT4222 / COM opens don't race
            deadline = time.time() + 15.0
            ready = False
            while time.time() < deadline:
                if proc.poll() is not None:
                    print(f"ERROR: Kit {name} STS UNVERIFIED (inspect readback JSON); exited early with code {proc.returncode}. Check {stderr_path}", flush=True)
                    cleanup()
                    return 1
                try:
                    content = stdout_path.read_text(encoding="utf-8", errors="ignore")
                    if "Starting ranging..." in content:
                        ready = True
                        break
                except Exception:
                    pass
                time.sleep(0.3)

            if ready:
                print(f"  -> Kit {name} is ranging!", flush=True)
            else:
                print(f"  -> Warning: Kit {name} did not log 'Starting ranging...' within 15s, continuing...", flush=True)

        if args.audit_readback:
            import json
            from sts_readback import verify
            from advertise_dltdoa_oob import build_packets
            baseline = None
            for name in kits:
                try:
                    report = json.loads((LOG_DIR / f"{name}.readback.json").read_text(encoding="utf-8"))
                    sts = verify(report)
                    if baseline is None:
                        baseline = sts
                    elif sts != baseline:
                        raise ValueError("STS differs from A GET")
                    print(f"  -> Kit {name}: GET VendorId / StaticStsIv MATCH requested and A", flush=True)
                except Exception as exc:
                    print(f"  -> Kit {name}: STS UNVERIFIED/FAIL: {exc}", flush=True)
                    return 1
            packets, _, _ = build_packets(
                LOG_DIR / "A.stdout.log",
                mode=args.oob_mode,
                mode_v2=args.mode_v2,
                swap_vendor=args.swap_oob_vendor,
                swap_mac=args.swap_oob_mac,
            )
            if args.swap_oob_vendor:
                print("  -> OOB STS: SKIPPED exact VendorId byte match (--swap-oob-vendor diagnostic enabled)", flush=True)
            else:
                try:
                    verify(json.loads((LOG_DIR / "A.readback.json").read_text(encoding="utf-8")), packets)
                except ValueError as exc:
                    print(f"  -> OOB STS: FAIL/UNVERIFIED: {exc}", flush=True)
                    return 1
                print(
                    f"  -> OOB STS ({args.oob_mode}, {len(packets)} pkt): MATCH A GET (exact service-data bytes; not proof of on-air reception)",
                    flush=True,
                )
        if args.ble_oob:
            from advertise_dltdoa_oob import build_packets
            _, _, settings = build_packets(
                LOG_DIR / "A.stdout.log",
                mode=args.oob_mode,
                mode_v2=args.mode_v2,
                swap_vendor=args.swap_oob_vendor,
                swap_mac=args.swap_oob_mac,
            )
            if settings["session_id"] != int(session_id):
                raise ValueError("BLE and anchor session mismatch")
            ble_cmd = build_ble_command(args, python_exe)
            ble_proc = subprocess.Popen(ble_cmd, cwd=str(UQT_ROOT))
        print("\nAll 4 anchors launched. Ctrl+C stops anchors and BLE.", flush=True)
        while any(p.poll() is None for _, p, _, _ in procs):
            time.sleep(1.0)
    finally:
        cleanup()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

