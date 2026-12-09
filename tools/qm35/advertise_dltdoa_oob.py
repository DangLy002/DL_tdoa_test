"""FiRa DL-TDoA BLE OOB advertisement builder & WinRT publisher.

Sources:
- Android Ranging / FiRa OOB spec: https://developer.android.com/develop/connectivity/ranging
- AOSP android17-release DlTdoaRangingParams.java & DlTdoaRangingParamsTest.java

Supports three OOB packet modes:
- minimal:    Single 31-byte Legacy ADV packet (UUID 0xFFF3, 0xF0 unfragmented) with
              MAC, VendorId, StaticStsIv, SessionId (FiRa Untracked Navigation Profile 0x02 / Config 0x00).
- fragmented: Two Legacy ADV packets (<= 31 bytes each) matching AOSP DlTdoaRangingParamsTest:
              Packet 1 on UUID 0xFFF3 (frag 0xF4) + Packet 2 on UUID 0xFFF4 (frag 0xF5),
              carrying full PHY/timing TLVs (Channel, Preamble, SlotDuration, SlotsPerRr,
              RangingDuration, InitiatorRoundIndex, and optional MeasurementNtfV2).
- extended:   Single BLE 5.0 Extended ADV packet (UUID 0xFFF3, 0xF0 unfragmented) carrying
              all PHY/timing TLVs in one payload (use_extended_advertisement=True).
"""
import argparse
import asyncio
import ast
import json
import re
import time
from pathlib import Path

UUID_CP = bytes.fromhex("f3 ff")  # FiRa Connector Primary (0xFFF3 LE)
UUID_CS = bytes.fromhex("f4 ff")  # FiRa Connector Secondary (0xFFF4 LE)
LEGACY_MAX_FRAG_PAYLOAD = 26      # 1(len) + 1(type 0x16) + 2(UUID) + 1(frag) + 26 = 31 bytes max


def _encode_uwb_config_sub_element(sub_body: bytes) -> bytes:
    """Encode FiRa UWB Configuration Sub-Element (Type 0x05) with length extension per AOSP parser."""
    length = len(sub_body)
    if length < 0x0F:
        header = bytes([0x50 | length])
    else:
        ext = length - 0x0F
        header = bytes([0x5F]) + (b"\xff" * (ext // 255)) + bytes([ext % 255])
    return header + sub_body


def _parse_initiator_log(log: Path):
    text = log.read_text(encoding="utf-8")

    def array(name):
        match = re.search(r"\b" + name + r"\s*\([^\n]*?\):\s*(\[[^\n]+\])", text)
        if not match:
            raise ValueError(f"Missing {name}")
        return bytes(ast.literal_eval(match.group(1)))

    def integer(name):
        match = re.search(r"\b" + name + r"\s*\([^\n]*?\):\s*(0x[0-9a-fA-F]+)", text)
        if not match:
            raise ValueError(f"Missing {name}")
        return int(match.group(1), 16)

    sid_match = re.search(r"Initializing session (\d+)", text)
    if not sid_match:
        raise ValueError("Missing Initializing session line")
    sid = int(sid_match.group(1))
    mac, vendor, iv = array("DeviceMacAddress"), array("VendorId"), array("StaticStsIv")
    if (len(mac), len(vendor), len(iv)) != (2, 2, 6) or integer("StsConfig") != 0:
        raise ValueError("This documented example requires short MAC and static STS")
    if integer("DeviceRole") != 7:
        raise ValueError("Supply initiator dt-anchor log, not tag/responder")

    settings = {
        "session_id": sid,
        "mac_bytes": mac.hex(" "),
        "vendor_bytes": vendor.hex(" "),
        "sts_iv": iv.hex(" "),
    }
    for name in (
        "ChannelNumber",
        "PreambleCodeIndex",
        "SfdId",
        "SlotDuration",
        "RangingDuration",
        "SlotsPerRr",
        "RframeConfig",
        "PsduDataRate",
        "PrfMode",
        "StsLength",
    ):
        settings[name] = integer(name)
    return sid, mac, vendor, iv, settings


def build_packets(
    log: Path,
    mode: str = "minimal",
    round_index: int = 0,
    mode_v2: bool = False,
    swap_vendor: bool = False,
    swap_mac: bool = False,
):
    """Build one or more FiRa BLE OOB Service Data packets (with 2-byte LE UUID prefix).

    Returns (service_packets, ad_packets, settings).
    """
    sid, mac, vendor, iv, settings = _parse_initiator_log(log)
    if swap_mac:
        mac = mac[::-1]
        settings["mac_bytes"] = mac.hex(" ")
    if swap_vendor:
        vendor = vendor[::-1]
        settings["vendor_bytes"] = vendor.hex(" ")

    if mode == "minimal":
        sub_body = (
            bytes.fromhex("02 00")
            + bytes.fromhex("06 02") + mac
            + bytes.fromhex("27 02") + vendor
            + bytes.fromhex("28 06") + iv
            + bytes.fromhex("9f 04") + sid.to_bytes(4, "little")
        )
        sub_elem = _encode_uwb_config_sub_element(sub_body)
        svc = UUID_CP + bytes([0xF0]) + sub_elem
        ad = bytes([len(svc) + 1, 0x16]) + svc
        return [svc], [ad], settings

    # Full FiRa Untracked Navigation (Profile 0x02, Config ID 0x00) TLV list
    sub_body = bytearray(bytes.fromhex("02 00"))
    sub_body += bytes([0x06, 0x02]) + mac
    sub_body += bytes([0x04, 0x01, settings["ChannelNumber"] & 0xFF])
    sub_body += bytes([0x14, 0x01, settings["PreambleCodeIndex"] & 0xFF])
    sub_body += bytes([0x27, 0x02]) + vendor
    sub_body += bytes([0x28, 0x06]) + iv
    sub_body += bytes([0x08, 0x02]) + int(settings["SlotDuration"]).to_bytes(2, "little")
    sub_body += bytes([0x1B, 0x01, settings["SlotsPerRr"] & 0xFF])
    sub_body += bytes([0x09, 0x04]) + int(settings["RangingDuration"]).to_bytes(4, "little")
    sub_body += bytes([0x52, 0x01, round_index & 0xFF])
    if mode_v2:
        sub_body += bytes([0x4F, 0x01, 0x01])
    sub_body += bytes([0x9F, 0x04]) + sid.to_bytes(4, "little")
    sub_elem = _encode_uwb_config_sub_element(bytes(sub_body))

    if mode == "extended":
        svc = UUID_CP + bytes([0xF0]) + sub_elem
        ad = bytes([len(svc) + 1, 0x16]) + svc
        return [svc], [ad], settings

    if mode == "fragmented":
        # Split cleanly into Legacy ADV fragments (<= 31 bytes total AD each):
        # First fragment on UUID 0xFFF3 (frag 0xF4), second fragment on UUID 0xFFF4 (frag 0xF5),
        # matching AOSP DlTdoaRangingParamsTest.testCreateFromFiraConfigPacket_fragmentedAcrossTwoPackets.
        chunks = [
            sub_elem[i : i + LEGACY_MAX_FRAG_PAYLOAD]
            for i in range(0, len(sub_elem), LEGACY_MAX_FRAG_PAYLOAD)
        ]
        if len(chunks) > 2:
            raise ValueError(f"Fragmented mode supports at most 2 legacy packets, got {len(chunks)}")
        service_packets = []
        ad_packets = []
        for idx, chunk in enumerate(chunks):
            uuid = UUID_CP if idx == 0 else UUID_CS
            frag_hdr = 0xF0 if len(chunks) == 1 else (0xF4 if idx == 0 else 0xF5)
            svc = uuid + bytes([frag_hdr]) + chunk
            ad = bytes([len(svc) + 1, 0x16]) + svc
            service_packets.append(svc)
            ad_packets.append(ad)
        return service_packets, ad_packets, settings

    raise ValueError(f"Unsupported --oob-mode: {mode}")


def build(log):
    """Backward-compatible helper returning (service_data, ad, settings) for minimal mode."""
    service_packets, ad_packets, settings = build_packets(Path(log), mode="minimal")
    return service_packets[0], ad_packets[0], settings


def _make_publisher(data: bytes, use_extended: bool, label: str, verbose: bool = True):
    from winrt.windows.devices.bluetooth.advertisement import (
        BluetoothLEAdvertisementDataSection,
        BluetoothLEAdvertisementPublisher,
    )
    from winrt.windows.storage.streams import DataWriter

    writer = DataWriter()
    writer.write_bytes(data)
    section = BluetoothLEAdvertisementDataSection()
    section.data_type = 0x16
    section.data = writer.detach_buffer()
    publisher = BluetoothLEAdvertisementPublisher()
    if use_extended:
        publisher.use_extended_advertisement = True
    publisher.advertisement.data_sections.append(section)

    def changed(sender, args):
        if verbose or args.error != 0:
            print(f"Publisher[{label}] status={args.status}; error={args.error}", flush=True)

    token = publisher.add_status_changed(changed)
    return publisher, token


async def _wait_stopped(pub, timeout: float = 0.5):
    """Wait until WinRT BluetoothLEAdvertisementPublisher reaches Stopped (4) or Aborted (5)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        # 4 = Stopped, 5 = Aborted, 0 = Created
        if int(pub.status) in (0, 4, 5):
            return
        await asyncio.sleep(0.01)


async def publish(packets, seconds: float, use_extended: bool = False, dwell: float = 0.35):
    if isinstance(packets, (bytes, bytearray)):
        packets = [bytes(packets)]
    if len(packets) == 1:
        pkt = packets[0]
        uuid_hex = pkt[:2][::-1].hex().upper()
        pub, token = _make_publisher(pkt, use_extended=use_extended, label=f"#1:0x{uuid_hex}", verbose=True)
        try:
            pub.start()
            await asyncio.sleep(seconds)
        finally:
            try:
                pub.stop()
            finally:
                pub.remove_status_changed(token)
        return

    # Windows WinRT allows only one active BLE ServiceData publisher at a time
    # (a 2nd concurrent publisher fails with BluetoothError.ResourceInUse = 2).
    # Time-multiplex a single publisher cleanly across fragments so iOS/Android
    # receives both 0xFFF3 (frag 0xF4) and 0xFFF4 (frag 0xF5) with error=0.
    loop = asyncio.get_running_loop()
    end_time = loop.time() + seconds
    print(f"Time-multiplexing {len(packets)} fragmented OOB packets (dwell={dwell:.2f}s each)...", flush=True)
    cycle = 0
    while loop.time() < end_time:
        for idx, pkt in enumerate(packets):
            rem = end_time - loop.time()
            if rem <= 0:
                break
            uuid_hex = pkt[:2][::-1].hex().upper()
            pub, token = _make_publisher(
                pkt,
                use_extended=use_extended,
                label=f"#{idx+1}:0x{uuid_hex}",
                verbose=(cycle == 0),
            )
            try:
                pub.start()
                await asyncio.sleep(min(dwell, rem))
            finally:
                try:
                    pub.stop()
                    await _wait_stopped(pub)
                finally:
                    pub.remove_status_changed(token)
        cycle += 1


def publish_esp32(
    ad_packets: list[bytes],
    port: str,
    seconds: float,
    baudrate: int = 115200,
    alt_ms: int = 150,
    adv_type: str = "auto",
):
    """Configure an ESP32 running esp32_fira_oob over USB Serial to broadcast FiRa OOB from one static MAC."""
    import serial

    if not (1 <= len(ad_packets) <= 2):
        raise ValueError(f"ESP32 legacy ADV supports 1 or 2 packets, got {len(ad_packets)}")
    for idx, pkt in enumerate(ad_packets, 1):
        if len(pkt) > 31:
            raise ValueError(f"ESP32 packet #{idx} is {len(pkt)} bytes (>31B legacy limit); use --oob-mode fragmented or minimal")

    effective_alt_ms = alt_ms if len(ad_packets) == 2 else 0

    def send_expect(ser, cmd: str, expect_prefix: str, timeout: float = 3.0) -> str:
        ser.write((cmd + "\n").encode("ascii"))
        ser.flush()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            raw = ser.readline()
            if not raw:
                continue
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            print(f"[ESP32] {line}", flush=True)
            if line.startswith(expect_prefix):
                return line
            if line.startswith("ERR "):
                raise RuntimeError(f"ESP32 rejected '{cmd}': {line}")
        raise TimeoutError(f"ESP32 did not respond with '{expect_prefix}' to '{cmd}' on {port}")

    print(f"[ESP32] Opening {port} @ {baudrate} baud...", flush=True)
    with serial.Serial(port, baudrate=baudrate, timeout=0.5) as ser:
        # Allow ESP32 auto-reset / boot sequence to settle and drain banner lines
        time.sleep(1.5)
        while ser.in_waiting:
            line = ser.readline().decode("utf-8", errors="replace").strip()
            if line:
                print(f"[ESP32] {line}", flush=True)

        send_expect(ser, f"ADV {ad_packets[0].hex()}", "OK ADV_SET")
        rsp_cmd = f"RSP {ad_packets[1].hex()}" if len(ad_packets) == 2 else "RSP"
        send_expect(ser, rsp_cmd, "OK RSP_SET")
        send_expect(ser, f"ALT {effective_alt_ms}", "OK ALT_SET")
        send_expect(ser, f"ADVTYPE {adv_type.upper()}", "OK ADVTYPE_SET")
        send_expect(ser, "APPLY", "OK ADV_STARTED")
        send_expect(ser, "STATUS", "STATUS ")
        # Drain the ADV=/RSP= status lines
        for _ in range(2):
            line = ser.readline().decode("utf-8", errors="replace").strip()
            if line:
                print(f"[ESP32] {line}", flush=True)

        if len(ad_packets) == 1:
            mode_desc = f"single primary ADV ({adv_type.upper()})"
        elif effective_alt_ms > 0:
            mode_desc = f"alternating primary ADV every {effective_alt_ms}ms (FFF3/FFF4)"
        else:
            mode_desc = f"ADV + SCAN_RSP ({adv_type.upper()})"
        print(f"[ESP32] Broadcasting {mode_desc} from single static BLE MAC for {seconds:.0f}s...", flush=True)
        try:
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                time.sleep(min(0.5, deadline - time.monotonic()))
        except KeyboardInterrupt:
            pass
        finally:
            try:
                ser.write(b"STOP\n")
                ser.flush()
            except Exception:
                pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, required=True, help="Captured initiator anchor configuration log")
    parser.add_argument("--advertise", action="store_true", help="Actually broadcast; default only prints bytes")
    parser.add_argument("--seconds", type=float, default=120)
    parser.add_argument("--readback-json", type=Path, help="Require A GET evidence matching exact bytes before publishing")
    parser.add_argument(
        "--oob-mode",
        choices=["minimal", "fragmented", "extended"],
        default="minimal",
        help="minimal: 31B FFF3 (default); fragmented: 2-pkt FFF3+FFF4 with full PHY/timing TLVs; extended: BLE 5.0 Extended ADV with full TLVs",
    )
    parser.add_argument("--round-index", type=int, default=0, help="Initiator DT-Anchor round index for Tag 0x52 (default: 0)")
    parser.add_argument("--mode-v2", action="store_true", help="Include Tag 0x4F=0x01 (DL_TDOA_MEASUREMENT_NTF_V2) in full TLV modes")
    parser.add_argument("--swap-vendor", action="store_true", help="Reverse 2-byte VendorId in BLE OOB (endianness A/B test)")
    parser.add_argument("--swap-mac", action="store_true", help="Reverse 2-byte DeviceMacAddress in BLE OOB (endianness A/B test)")
    parser.add_argument("--esp32-port", type=str, default=None,
                        help="Publish via ESP32 running esp32_fira_oob over serial (e.g. COM7) instead of Windows WinRT BLE")
    parser.add_argument("--esp32-alt-ms", type=int, default=150,
                        help="For 2-packet fragmented mode on ESP32: alternate primary ADV every N ms (default: 150; 0 = ADV+SCAN_RSP)")
    parser.add_argument("--esp32-adv-type", choices=["auto", "nonconn", "scan", "ind"], default="auto",
                        help="ESP32 BLE advertising PDU type (default: auto = NONCONN for single/ALT, SCAN for ADV+SCAN_RSP)")
    args = parser.parse_args()

    service_packets, ad_packets, settings = build_packets(
        args.log,
        mode=args.oob_mode,
        round_index=args.round_index,
        mode_v2=args.mode_v2,
        swap_vendor=args.swap_vendor,
        swap_mac=args.swap_mac,
    )
    if args.readback_json and not args.swap_vendor:
        from sts_readback import verify
        verify(json.loads(args.readback_json.read_text(encoding="utf-8")), service_packets)
        print("OOB STS: MATCH A GET for exact publisher service-data bytes")
    elif args.readback_json and args.swap_vendor:
        print("OOB STS: --swap-vendor active (intentional endianness A/B override; skipping raw STS equality check)")

    print(json.dumps(settings, indent=2))
    print(f"OOB mode: {args.oob_mode} ({len(service_packets)} packet(s))")
    for idx, (svc, ad) in enumerate(zip(service_packets, ad_packets), 1):
        uuid_hex = svc[:2][::-1].hex().upper()
        print(f"  Packet #{idx} (UUID 0x{uuid_hex}, AD={len(ad)}B): {ad.hex(' ')}")
        print(f"    Service data excluding UUID: {svc[2:].hex(' ')}")
    if args.oob_mode == "minimal":
        print("WARNING: minimal BLE example omits PHY/timing; use --oob-mode fragmented or extended to send full FiRa TLVs.")
    print("Scanner: look for Service Data UUID 0000fff3-0000-1000-8000-00805f9b34fb (and 0000fff4-... in fragmented mode).")
    if args.advertise:
        if args.esp32_port:
            publish_esp32(
                ad_packets,
                port=args.esp32_port,
                seconds=args.seconds,
                alt_ms=args.esp32_alt_ms,
                adv_type=args.esp32_adv_type,
            )
        else:
            asyncio.run(publish(service_packets, args.seconds, use_extended=(args.oob_mode == "extended")))


if __name__ == "__main__":
    main()
