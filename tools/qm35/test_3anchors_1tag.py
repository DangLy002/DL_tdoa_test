#!/usr/bin/env python3
"""
Test 3 Anchors (A=init+time-ref, B=resp, C=resp) + 1 DT-Tag (D).
Identifies each kit by SoC ID and launches sequentially to avoid FT4222 open races.
"""

import argparse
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Run 3 anchors (A,B,C) + 1 dt-tag (D).")
    parser.add_argument("-s", "--session", type=str, default="42")
    parser.add_argument("-t", "--time", type=int, default=25)
    args = parser.parse_args()

    python_exe = str(VENV_PYTHON) if VENV_PYTHON.exists() else sys.executable
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    soc_map = discover_transports(python_exe)
    missing = [k for k, sid in SOC_IDS.items() if sid not in soc_map]
    if missing:
        print(f"ERROR: Missing kits {missing}.")
        return 1

    configs = [
        (
            "B",
            [
                "-p", soc_map[SOC_IDS["B"]],
                "-s", args.session,
                "-t", str(args.time),
                "--role=dt-anchor",
                "--mac=00:a2",
                "--role-per-round=[(0,resp)]",
                "--dl-tdoa-anchor-location=1,1,3,0,0",
            ],
        ),
        (
            "C",
            [
                "-p", soc_map[SOC_IDS["C"]],
                "-s", args.session,
                "-t", str(args.time),
                "--role=dt-anchor",
                "--mac=00:a3",
                "--role-per-round=[(0,resp)]",
                "--dl-tdoa-anchor-location=1,1,0,3,0",
            ],
        ),
        (
            "A",
            [
                "-p", soc_map[SOC_IDS["A"]],
                "-s", args.session,
                "-t", str(args.time),
                "--role=dt-anchor",
                "--mac=00:a1",
                "--role-per-round=[(0,init)]",
                "--dest-per-round=[(0,[(0xa2,),(0xa3,)])]",
                "--is-time-ref",
                "--dl-tdoa-anchor-location=1,1,0,0,0",
            ],
        ),
        (
            "D",
            [
                "-p", soc_map[SOC_IDS["D"]],
                "-s", args.session,
                "-t", str(args.time),
                "--role=dt-tag",
                "--mac=00:b1",
                "--activity=[0]",
            ],
        ),
    ]

    procs = []

    def cleanup():
        for name, proc, out_f, err_f in procs:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
            out_f.close()
            err_f.close()

    signal.signal(signal.SIGINT, lambda *_: (cleanup(), sys.exit(0)))

    try:
        for name, extra_args in configs:
            stdout_path = LOG_DIR / f"tagtest_{name}.stdout.log"
            stderr_path = LOG_DIR / f"tagtest_{name}.stderr.log"
            out_f = open(stdout_path, "w", encoding="utf-8", buffering=1)
            err_f = open(stderr_path, "w", encoding="utf-8", buffering=1)
            cmd = [python_exe, "-u", str(RUN_FIRA_DT)] + extra_args
            print(f"Launching Kit {name}...", flush=True)
            proc = subprocess.Popen(cmd, stdout=out_f, stderr=err_f, cwd=str(UQT_ROOT))
            procs.append((name, proc, out_f, err_f))

            deadline = time.time() + 15.0
            while time.time() < deadline:
                if proc.poll() is not None:
                    print(f"ERROR: Kit {name} exited early ({proc.returncode})", flush=True)
                    cleanup()
                    return 1
                if "Starting ranging..." in stdout_path.read_text(encoding="utf-8", errors="ignore"):
                    print(f"  -> Kit {name} is ranging!", flush=True)
                    break
                time.sleep(0.3)

        for name, proc, _, _ in procs:
            proc.wait()
            print(f"Kit {name} finished (rc={proc.returncode})", flush=True)
    finally:
        cleanup()

    # Summarize Kit D (Tag) output
    tag_log = (LOG_DIR / "tagtest_D.stdout.log").read_text(encoding="utf-8", errors="ignore")
    ok_count = len(re.findall(r"status:\s*Ok", tag_log))
    err_count = len(re.findall(r"status:\s*(?!Ok)\w+", tag_log))
    print(f"\n=== Tag D Summary: Ok={ok_count}, Non-Ok={err_count} ===")
    for m in re.finditer(r"mac_address:\s*0x[0-9a-fA-F]+|status:\s*\w+|anchor_location:.*", tag_log):
        pass
    # Print one sample measurement block if available
    idx = tag_log.find("RangingData")
    if idx != -1:
        print("Sample Tag D RangingData:\n" + tag_log[idx : idx + 1200])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
