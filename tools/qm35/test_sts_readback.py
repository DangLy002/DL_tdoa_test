import copy
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from uci import App, Status
from uqt_utils.utils import compute_dl_tdoa_anchor_location_value
from run_fira_dt import audit_app_config
from sts_readback import verify
from advertise_dltdoa_oob import build, build_packets
import launch_4_anchors


class StsAuditTests(unittest.TestCase):
    def audit(self, returned=None, status=Status.Ok):
        configs = [(App.VendorId, [7, 8]), (App.StaticStsIv, [1, 2, 3, 4, 5, 6])]
        client = Mock()
        client.session_get_app_config.return_value = (status, returned if returned is not None else [(k, 1, v) for k, v in configs])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "readback.json"
            try:
                report = audit_app_config(client, 42, 42, configs, path)
            except RuntimeError:
                import json
                report = json.loads(path.read_text())
            client.session_get_app_config.assert_called_once_with(42, [App.VendorId, App.StaticStsIv])
            return report

    def test_match(self):
        self.assertEqual(verify(self.audit())["VendorId"], bytes([7, 8]))

    def test_mismatch(self):
        with self.assertRaises(ValueError):
            verify(self.audit([(App.VendorId, 1, [8, 7]), (App.StaticStsIv, 1, [1, 2, 3, 4, 5, 6])]))

    def test_missing(self):
        with self.assertRaises(ValueError):
            verify(self.audit([]))

    def test_unsupported(self):
        report = self.audit(status=next(value for value in Status if value != Status.Ok))
        self.assertFalse(report["ok"])
        with self.assertRaises(ValueError):
            verify(report)

    def test_exception(self):
        report = self.audit()
        report["ok"] = False
        report["error"] = "unsupported GET"
        with self.assertRaises(ValueError):
            verify(report)

    def test_advertiser_consistency(self):
        arrays = {"DeviceMacAddress": [161, 0], "VendorId": [7, 8], "StaticStsIv": [1, 2, 3, 4, 5, 6]}
        text = "Initializing session 42...\n"
        text += "\n".join(f"{key} (0x00): {value}" for key, value in arrays.items())
        text += "\nDeviceRole (0x00): 0x07\nStsConfig (0x00): 0x00\n"
        for name in ("ChannelNumber", "PreambleCodeIndex", "SfdId", "SlotDuration", "RangingDuration", "SlotsPerRr", "RframeConfig", "PsduDataRate", "PrfMode", "StsLength"):
            text += f"{name} (0x00): 0x01\n"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "A.log"
            path.write_text(text)
            data, ad, settings = build(path)
        self.assertEqual(ad[2:], data)
        verify(self.audit(), data)
        corrupt = bytearray(data)
        corrupt[17] ^= 1
        with self.assertRaises(ValueError):
            verify(self.audit(), corrupt)


def _sample_log_text(
    session_id=42,
    mac=(161, 0),
    vendor=(7, 8),
    iv=(1, 2, 3, 4, 5, 6),
    channel=9,
    preamble=10,
    sfd=2,
    slot_duration=2400,
    ranging_duration=250,
    slots_per_rr=10,
):
    return (
        f"Initializing session {session_id}...\n"
        f"DeviceMacAddress (0x06): {list(mac)}\n"
        f"VendorId (0x27): {list(vendor)}\n"
        f"StaticStsIv (0x28): {list(iv)}\n"
        f"DeviceRole (0x11): 0x07\n"
        f"StsConfig (0x02): 0x00\n"
        f"ChannelNumber (0x04): {hex(channel)}\n"
        f"PreambleCodeIndex (0x14): {hex(preamble)}\n"
        f"SfdId (0x15): {hex(sfd)}\n"
        f"SlotDuration (0x08): {hex(slot_duration)}\n"
        f"RangingDuration (0x09): {hex(ranging_duration)}\n"
        f"SlotsPerRr (0x1B): {hex(slots_per_rr)}\n"
        f"RframeConfig (0x12): 0x01\n"
        f"PsduDataRate (0x16): 0x00\n"
        f"PrfMode (0x1F): 0x00\n"
        f"StsLength (0x35): 0x01\n"
    )


def _parse_tlvs(buf: bytes) -> dict[int, bytes]:
    out = {}
    i = 0
    while i < len(buf):
        tag = buf[i]
        length = buf[i + 1]
        out[tag] = buf[i + 2 : i + 2 + length]
        i += 2 + length
    assert i == len(buf)
    return out


class FiraOobPacketTests(unittest.TestCase):
    def _write_log(self, directory: str, **kwargs) -> Path:
        path = Path(directory) / "A.stdout.log"
        path.write_text(_sample_log_text(**kwargs), encoding="utf-8")
        return path

    def _mock_report(self, vendor=(7, 8), iv=(1, 2, 3, 4, 5, 6)):
        return {
            "ok": True,
            "status": {"name": "Ok"},
            "fields": [
                {
                    "name": "VendorId",
                    "requested_raw_hex": bytes(vendor).hex(),
                    "returned_raw_hex": bytes(vendor).hex(),
                    "difference": None,
                },
                {
                    "name": "StaticStsIv",
                    "requested_raw_hex": bytes(iv).hex(),
                    "returned_raw_hex": bytes(iv).hex(),
                    "difference": None,
                },
            ],
        }

    def test_fragmented_reassembly_and_tlvs(self):
        with tempfile.TemporaryDirectory() as directory:
            log = self._write_log(directory)
            packets, ads, settings = build_packets(log, mode="fragmented", round_index=0, mode_v2=False)
        self.assertEqual(settings["session_id"], 42)
        self.assertEqual(len(packets), 2)
        self.assertEqual(len(ads), 2)
        for ad in ads:
            self.assertLessEqual(len(ad), 31)
        # Packet 0: UUID 0xFFF3 (LE: F3 FF), fragment header 0xF4 (first, 2 fragments)
        self.assertEqual(packets[0][:3], bytes([0xF3, 0xFF, 0xF4]))
        # Packet 1: UUID 0xFFF4 (LE: F4 FF), fragment header 0xF5 (final, index 1)
        self.assertEqual(packets[1][:3], bytes([0xF4, 0xFF, 0xF5]))

        reassembled = packets[0][3:] + packets[1][3:]
        # Sub-element header: 0x5F (type=5, ext len), 0x1F (ext=31 => total body len = 15 + 31 = 46)
        self.assertEqual(reassembled[:2], bytes([0x5F, 0x1F]))
        self.assertEqual(len(reassembled), 2 + 0x0F + 0x1F)
        # First 2 bytes of sub-body: Profile 0x02 / Config 0x00
        self.assertEqual(reassembled[2:4], bytes([0x02, 0x00]))
        tlvs = _parse_tlvs(reassembled[4:])
        self.assertEqual(tlvs[0x06], bytes([0xA1, 0x00]))
        self.assertEqual(tlvs[0x04], bytes([9]))
        self.assertEqual(tlvs[0x14], bytes([10]))
        self.assertEqual(tlvs[0x27], bytes([7, 8]))
        self.assertEqual(tlvs[0x28], bytes([1, 2, 3, 4, 5, 6]))
        self.assertEqual(tlvs[0x08], struct.pack("<H", 2400))
        self.assertEqual(tlvs[0x1B], bytes([10]))
        self.assertEqual(tlvs[0x09], struct.pack("<I", 250))
        self.assertEqual(tlvs[0x52], bytes([0]))
        self.assertEqual(tlvs[0x9F], struct.pack("<I", 42))
        self.assertNotIn(0x4F, tlvs)

        verify(self._mock_report(), packets)
        # Corrupting a StaticStsIv byte in packet 0 must fail verify
        bad_pkt0 = bytearray(packets[0])
        bad_pkt0[-1] ^= 0xFF
        with self.assertRaises(ValueError):
            verify(self._mock_report(), [bytes(bad_pkt0), packets[1]])

    def test_fragmented_mode_v2_fits_legacy_ble(self):
        with tempfile.TemporaryDirectory() as directory:
            log = self._write_log(directory)
            packets, ads, _ = build_packets(log, mode="fragmented", mode_v2=True)
        self.assertEqual(len(packets), 2)
        for ad in ads:
            self.assertLessEqual(len(ad), 31)
        reassembled = packets[0][3:] + packets[1][3:]
        self.assertEqual(reassembled[2:4], bytes([0x02, 0x00]))
        tlvs = _parse_tlvs(reassembled[4:])
        self.assertEqual(tlvs[0x4F], bytes([0x01]))
        verify(self._mock_report(), packets)

    def test_extended_matches_reassembled_fragmented(self):
        with tempfile.TemporaryDirectory() as directory:
            log = self._write_log(directory)
            frag_pkts, _, _ = build_packets(log, mode="fragmented", mode_v2=False)
            ext_pkts, ext_ads, _ = build_packets(log, mode="extended", mode_v2=False)
        self.assertEqual(len(ext_pkts), 1)
        self.assertEqual(ext_pkts[0][:3], bytes([0xF3, 0xFF, 0xF0]))
        self.assertGreater(len(ext_ads[0]), 31)
        self.assertEqual(ext_pkts[0][3:], frag_pkts[0][3:] + frag_pkts[1][3:])
        verify(self._mock_report(), ext_pkts)

    def test_swap_vendor_and_mac_diagnostics(self):
        with tempfile.TemporaryDirectory() as directory:
            log = self._write_log(directory)
            packets, _, _ = build_packets(log, mode="extended", swap_vendor=True, swap_mac=True)
        # UUID(2) + frag(1) + sub-header(2: 5F 1F) + profile(2: 02 00) = offset 7
        self.assertEqual(packets[0][5:7], bytes([0x02, 0x00]))
        tlvs = _parse_tlvs(packets[0][7:])
        self.assertEqual(tlvs[0x27], bytes([8, 7]))
        self.assertEqual(tlvs[0x06], bytes([0x00, 0xA1]))
        with self.assertRaises(ValueError):
            verify(self._mock_report(vendor=(7, 8)), packets)


class LauncherConfigTests(unittest.TestCase):
    def test_defaults_backward_compatible_and_immutable_kits(self):
        orig_kits = copy.deepcopy(launch_4_anchors.KITS)
        parser = launch_4_anchors.build_parser()
        args = parser.parse_args([])
        kits, session_id, interval_ms, slots = launch_4_anchors.resolve_runtime_config(args, parser)
        self.assertEqual(session_id, "42")
        self.assertEqual((interval_ms, slots), (200, 25))
        self.assertEqual(kits["A"]["mac"], "00:a1")
        self.assertEqual(kits["A"]["location"], "1,1,0,0,0")
        self.assertEqual(launch_4_anchors.KITS, orig_kits)

    def test_symmetric_ids_geodetic_and_frame_flags(self):
        parser = launch_4_anchors.build_parser()
        args = parser.parse_args([
            "--symmetric-ids",
            "--timing-profile", "android-oob",
            "--oob-mode", "fragmented",
            "--mode-v2",
            "--tx-active-rounds",
            "--tx-ts-conf", "0x01",
            "--geodetic",
            "--ble-oob",
            "--audit-readback",
        ])
        kits, session_id, interval_ms, slots = launch_4_anchors.resolve_runtime_config(args, parser)
        self.assertEqual(session_id, "707406378")
        self.assertEqual((interval_ms, slots), (250, 10))
        self.assertEqual(kits["A"]["mac"], "a1:a1")
        self.assertEqual(kits["D"]["mac"], "a4:a4")
        self.assertIn("0xa2a2", kits["A"]["dest_per_round"])

        # Geodetic locations must encode cleanly through Qorvo UQT encoder
        for cfg in kits.values():
            parts = cfg["location"].split(",")
            self.assertEqual(parts[:2], ["1", "0"])
            encoded = compute_dl_tdoa_anchor_location_value(
                presence=int(parts[0]),
                coord_type=int(parts[1]),
                coord_x=float(parts[2]),
                coord_y=float(parts[3]),
                coord_z=float(parts[4]),
                z_element_f=0,
                z_element_m=0,
                z_element_h=0,
                z_element_u=0,
            )
            self.assertIsInstance(encoded, int)
            self.assertEqual(encoded & 0x07, 0x01)  # presence=1, coord_type=0 (WGS-84)

        cmd = launch_4_anchors.build_anchor_command(
            "A", kits["A"], "ftdi://FT4222/TEST", args, session_id, interval_ms, slots, "python"
        )
        self.assertIn("--vendor=07:07", cmd)
        self.assertIn("--static-sts=01:01:01:01:01:01", cmd)
        self.assertIn("--mode-v2", cmd)
        self.assertIn("--dl-tdoa-tx-active-ranging-rounds", cmd)
        self.assertIn("--dl_tdoa_tx_timestamp_conf=0x01", cmd)

        ble_cmd = launch_4_anchors.build_ble_command(args, "python")
        self.assertIn("--oob-mode", ble_cmd)
        self.assertEqual(ble_cmd[ble_cmd.index("--oob-mode") + 1], "fragmented")
        self.assertIn("--mode-v2", ble_cmd)
        self.assertIn("--readback-json", ble_cmd)

    def test_nonzero_origin_and_swap_vendor_ble_cmd(self):
        parser = launch_4_anchors.build_parser()
        args = parser.parse_args(["--nonzero-origin", "--swap-oob-vendor", "--audit-readback", "--ble-oob"])
        kits, _, _, _ = launch_4_anchors.resolve_runtime_config(args, parser)
        self.assertEqual(kits["A"]["location"], "1,1,1000,1000,1000")
        self.assertEqual(kits["B"]["location"], "1,1,1790,1000,1000")
        ble_cmd = launch_4_anchors.build_ble_command(args, "python")
        self.assertIn("--swap-vendor", ble_cmd)
        self.assertNotIn("--readback-json", ble_cmd)

    def test_three_anchor_subset_filters_dest_per_round(self):
        parser = launch_4_anchors.build_parser()
        args = parser.parse_args(["--anchors", "A", "C", "D", "--symmetric-ids", "--esp32-port", "COM5"])
        kits, _, _, _ = launch_4_anchors.resolve_runtime_config(args, parser)
        self.assertEqual(list(kits.keys()), ["A", "C", "D"])
        self.assertEqual(kits["A"]["dest_per_round"], "[(0,[(0xa3a3,),(0xa4a4,)])]")
        ble_cmd = launch_4_anchors.build_ble_command(args, "python")
        self.assertIn("--esp32-port", ble_cmd)
        self.assertEqual(ble_cmd[ble_cmd.index("--esp32-port") + 1], "COM5")


if __name__ == "__main__":
    unittest.main()
